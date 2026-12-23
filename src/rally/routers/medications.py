"""Medications router: what each person takes, today's doses, and the history.

The rules about schedules, settling and reminders are in ``rally.medications``.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rally import medications, notification_prefs
from rally.calendars.occurrence import resolve_local
from rally.database import get_db
from rally.models import FamilyMember, Medication, MedicationDose
from rally.schemas import (
    ArchivePage,
    MedicationCreate,
    MedicationDay,
    MedicationDoseCreate,
    MedicationDoseResponse,
    MedicationFields,
    MedicationResponse,
    MedicationUpdate,
)
from rally.utils.display import display_time
from rally.utils.timezone import ensure_utc, now_utc

router = APIRouter(prefix="/api/medications", tags=["medications"])

# What changes which doses are expected; anything else leaves the schedule alone.
SCHEDULE_FIELDS = ("schedule", "times", "weekdays", "start_date", "end_date", "active")


# --- Helpers -------------------------------------------------------------------


def _load(db: Session, medication_id: int) -> Medication:
    med = db.get(Medication, medication_id)
    if med is None:
        raise HTTPException(status_code=404, detail="Medication not found")
    return med


def _check_members(db: Session, fields: MedicationFields) -> None:
    wanted = {fields.member_id, *(fields.recipient_ids or [])}
    known = {id for (id,) in db.query(FamilyMember.id).filter(FamilyMember.id.in_(wanted))}
    if wanted - known:
        raise HTTPException(status_code=422, detail="That family member doesn't exist.")


def _responses(db: Session, meds: list[Medication]) -> list[MedicationResponse]:
    now, tz = now_utc(), medications.zone(db)
    today = now.astimezone(tz).date()
    members = {member.id: member for member in db.query(FamilyMember).all()}
    ids = [med.id for med in meds]
    recipients = medications.recipient_ids(db, ids)
    last = medications.last_taken(db, ids)
    wants = {
        id: notification_prefs.wants(db, member, notification_prefs.MEDICATION_REMINDER)
        for id, member in members.items()
    }
    result = []
    for med in meds:
        people = [id for id in recipients.get(med.id, []) if id in members]
        taken_at = last.get(med.id)
        next_ok = None
        if taken_at and med.min_hours_between:
            next_ok = taken_at + timedelta(hours=med.min_hours_between)
            if next_ok <= now:
                next_ok = None
        result.append(
            MedicationResponse(
                id=med.id,
                member_id=med.member_id,
                member_name=members[med.member_id].name if med.member_id in members else "",
                name=med.name,
                dose=med.dose,
                instructions=med.instructions,
                schedule=med.schedule,
                times=med.times or [],
                weekdays=med.weekdays,
                start_date=med.start_date,
                end_date=med.end_date,
                min_hours_between=med.min_hours_between,
                remind=med.remind,
                follow_up_minutes=med.follow_up_minutes,
                recipient_ids=people,
                active=med.active,
                created_at=med.created_at,
                updated_at=med.updated_at,
                schedule_label=medications.schedule_label(med, today),
                ended=bool(med.end_date and med.end_date < today.isoformat()),
                reminds=[members[id].name for id in people if wants[id]],
                not_reached=[members[id].name for id in people if not wants[id]],
                last_taken_at=taken_at,
                last_taken_label=medications.moment_label(taken_at, now, tz) if taken_at else None,
                next_ok_at=next_ok,
                next_ok_label=(
                    medications.moment_label(next_ok, now, tz, name_today=False)
                    if next_ok
                    else None
                ),
            )
        )
    return result


def _dose_response(
    db: Session, med: Medication, member_name: str, day: str, hhmm: str | None, status: str, row
) -> MedicationDoseResponse:
    taken_at = ensure_utc(row.taken_at) if row is not None and row.taken_at else None
    label = None
    if taken_at:
        local = taken_at.astimezone(medications.zone(db))
        label = display_time(local)
        if local.date().isoformat() != day:
            label = medications.moment_label(taken_at, now_utc(), medications.zone(db))
    return MedicationDoseResponse(
        id=row.id if row is not None else None,
        medication_id=med.id,
        member_id=med.member_id,
        member_name=member_name,
        name=med.name,
        dose=med.dose,
        instructions=med.instructions,
        date=day,
        time=hhmm,
        time_label=medications.time_label(hhmm) if hhmm else None,
        status=status,
        taken_at=taken_at,
        taken_label=label,
        note=row.note if row is not None else None,
    )


def _member_names(db: Session) -> dict[int, str]:
    return dict(db.query(FamilyMember.id, FamilyMember.name).all())


def _ordered(db: Session) -> list[Medication]:
    """Every medication, by person and then name."""
    names = _member_names(db)
    return sorted(
        db.query(Medication).all(),
        key=lambda med: (names.get(med.member_id, "").lower(), med.name.lower(), med.id),
    )


# --- Reading -------------------------------------------------------------------


@router.get("", response_model=list[MedicationResponse])
def list_medications(db: Session = Depends(get_db)):
    """Every medication, by person: its schedule in words, whether a reminder
    reaches anybody, and when it was last taken. Paused and finished ones
    are included (``active``, ``ended``)."""
    medications.check_once_per_minute(db)
    return _responses(db, _ordered(db))


@router.get("/today", response_model=MedicationDay)
def get_medications_today(db: Session = Depends(get_db)):
    """Today's doses in time order, each ``upcoming``, ``due``, ``late`` (past
    due and not marked), ``taken`` or ``skipped``, plus the as-needed
    medications and when each may next be taken by the gap set on it."""
    medications.check_once_per_minute(db)
    now, tz = now_utc(), medications.zone(db)
    medications.settle_past_days(db, now)
    today = now.astimezone(tz).date()
    names = _member_names(db)
    meds = _ordered(db)
    by_id = {med.id: med for med in meds}
    doses = [
        _dose_response(
            db, view.med, names.get(view.med.member_id, ""), today.isoformat(), view.time,
            view.status, view.row,
        )
        for view in medications.doses_on(db, meds, today, now, tz)
    ]  # fmt: skip
    for row in (
        db.query(MedicationDose)
        .filter(MedicationDose.dose_date == today.isoformat(), MedicationDose.dose_time.is_(None))
        .all()
    ):
        med = by_id.get(row.medication_id)
        if med is not None:
            doses.append(
                _dose_response(
                    db, med, names.get(med.member_id, ""), row.dose_date, None, row.status, row
                )
            )

    def when(dose: MedicationDoseResponse) -> str:
        return dose.time or dose.taken_at.astimezone(tz).strftime("%H:%M")

    doses.sort(key=lambda dose: (when(dose), dose.member_name.lower(), dose.name.lower()))
    as_needed = [
        med
        for med in meds
        if med.schedule == medications.AS_NEEDED
        and med.active
        and not (med.end_date and med.end_date < today.isoformat())
        and not (med.start_date and med.start_date > today.isoformat())
    ]
    return MedicationDay(date=today.isoformat(), doses=doses, as_needed=_responses(db, as_needed))


@router.get("/doses", response_model=ArchivePage[MedicationDoseResponse])
def list_medication_doses(
    search: str | None = Query(None, description="Case-insensitive, over the name and note"),
    member_id: list[int] = Query(default=[], description="Whose doses; empty means everyone's"),
    status: list[str] = Query(default=[], description="taken | skipped | missed; empty means all"),
    medication_id: int | None = Query(None, description="One medication's doses"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """Doses from days before today, newest first."""
    now, tz = now_utc(), medications.zone(db)
    medications.settle_past_days(db, now)
    query = (
        db.query(MedicationDose, Medication)
        .join(Medication, Medication.id == MedicationDose.medication_id)
        .filter(MedicationDose.dose_date < now.astimezone(tz).date().isoformat())
    )
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(Medication.name.ilike(term), MedicationDose.note.ilike(term)))
    if member_id:
        query = query.filter(Medication.member_id.in_(member_id))
    if status:
        query = query.filter(MedicationDose.status.in_(status))
    if medication_id is not None:
        query = query.filter(Medication.id == medication_id)
    total = query.count()
    rows = (
        query.order_by(
            MedicationDose.dose_date.desc(),
            MedicationDose.dose_time.desc(),
            MedicationDose.id.desc(),
        )
        .offset(offset)
        .limit(limit + 1)
        .all()
    )
    names = _member_names(db)
    return ArchivePage[MedicationDoseResponse](
        items=[
            _dose_response(
                db, med, names.get(med.member_id, ""), row.dose_date, row.dose_time, row.status, row
            )
            for row, med in rows[:limit]
        ],
        has_more=len(rows) > limit,
        total=total,
    )


@router.get("/{medication_id}", response_model=MedicationResponse)
def get_medication(medication_id: int, db: Session = Depends(get_db)):
    """One medication."""
    return _responses(db, [_load(db, medication_id)])[0]


# --- Writing -------------------------------------------------------------------


def _apply(med: Medication, fields: MedicationFields) -> None:
    for key, value in fields.model_dump(exclude={"recipient_ids"}).items():
        if getattr(med, key) != value:
            setattr(med, key, value)


@router.post("", response_model=MedicationResponse, status_code=201)
def create_medication(body: MedicationCreate, db: Session = Depends(get_db)):
    """Add a medication. Its doses count from now: a time already past today
    isn't expected until tomorrow."""
    _check_members(db, body)
    med = Medication(settled_at=now_utc())
    _apply(med, body)
    db.add(med)
    db.flush()
    recipients = [body.member_id] if body.recipient_ids is None else body.recipient_ids
    medications.set_recipients(db, med.id, recipients)
    db.commit()
    return _responses(db, [med])[0]


@router.put("/{medication_id}", response_model=MedicationResponse)
def update_medication(medication_id: int, body: MedicationUpdate, db: Session = Depends(get_db)):
    """Change a medication; only the fields sent. A new schedule applies from
    now, and what was recorded before stays as it was. ``active`` false
    pauses it: no doses are expected and nobody is reminded."""
    med = _load(db, medication_id)
    current = {key: getattr(med, key) for key in MedicationFields.model_fields if key != "recipient_ids"}  # fmt: skip
    current["recipient_ids"] = medications.recipient_ids(db, [med.id]).get(med.id, [])
    sent = body.model_dump(exclude_unset=True)
    # Null means "clear" only where empty is a state.
    for key in ("member_id", "name", "schedule", "times", "remind", "recipient_ids", "active"):
        if key in sent and sent[key] is None:
            del sent[key]
    try:
        fields = MedicationFields(**{**current, **sent})
    except ValidationError as exc:
        words = [error["msg"].removeprefix("Value error, ") for error in exc.errors()]
        raise HTTPException(status_code=422, detail=" ".join(words)) from exc
    _check_members(db, fields)

    now, tz = now_utc(), medications.zone(db)
    rescheduled = any(getattr(fields, key) != getattr(med, key) for key in SCHEDULE_FIELDS)
    pending = medications.before_schedule_change(db, med, now, tz) if rescheduled else []
    _apply(med, fields)
    if rescheduled:
        medications.after_schedule_change(db, med, pending, now, tz)
    medications.set_recipients(db, med.id, fields.recipient_ids or [])
    db.commit()
    return _responses(db, [med])[0]


@router.delete("/{medication_id}", status_code=204)
def delete_medication(medication_id: int, db: Session = Depends(get_db)):
    """Delete a medication and every dose recorded for it. Pausing it
    (``active`` false) keeps the history."""
    medications.delete_medication(db, _load(db, medication_id))
    db.commit()
    return None


@router.post("/{medication_id}/doses", response_model=MedicationDoseResponse, status_code=201)
def log_medication_dose(
    medication_id: int, body: MedicationDoseCreate, db: Session = Depends(get_db)
):
    """Record a dose as taken or skipped.

    A scheduled dose is named by its ``time`` (and ``date``, today when left
    out). It is a ``409`` when somebody already answered for it, so two people
    can't both give it; undo the first answer to change it. An as-needed dose
    has no ``time``, and is a ``409`` inside the medication's minimum gap
    unless ``early`` is true."""
    med = _load(db, medication_id)
    now, tz = now_utc(), medications.zone(db)
    today = now.astimezone(tz).date().isoformat()

    taken_at = body.taken_at
    if taken_at is not None:
        taken_at = (taken_at if taken_at.tzinfo else resolve_local(taken_at, tz)).astimezone(UTC)
        if taken_at > now + timedelta(minutes=1):
            raise HTTPException(status_code=422, detail="A dose can't be taken in the future.")
    if body.date and body.date > today:
        raise HTTPException(status_code=422, detail="A dose can't be marked before its day.")

    if med.schedule == medications.AS_NEEDED and body.time is None:
        if body.status != medications.TAKEN:
            raise HTTPException(status_code=422, detail="An as-needed dose can only be taken.")
        taken_at = taken_at or now
        close = medications.too_close(db, med, taken_at)
        if close and not body.early:
            raise HTTPException(
                status_code=409,
                detail=f"{med.name} was taken {medications.moment_label(close, now, tz)}, and is "
                f"set to at least {medications.hours_label(med.min_hours_between)} between doses.",
            )
        row = MedicationDose(
            medication_id=med.id,
            dose_date=taken_at.astimezone(tz).date().isoformat(),
            status=medications.TAKEN,
        )
        db.add(row)
    else:
        if body.time is None:
            raise HTTPException(status_code=422, detail="Say which scheduled time this dose is.")
        day = body.date or today
        row = (
            db.query(MedicationDose)
            .filter_by(medication_id=med.id, dose_date=day, dose_time=body.time)
            .first()
        )
        if row is None:
            on_schedule = medications.scheduled_times(med, datetime.fromisoformat(day).date())
            if body.time not in on_schedule:
                raise HTTPException(
                    status_code=422, detail="This medication has no dose at that time."
                )
            row = MedicationDose(medication_id=med.id, dose_date=day, dose_time=body.time)
            db.add(row)
        elif row.status != medications.MISSED:
            raise HTTPException(status_code=409, detail=_answered(med, row, now, tz))
        row.status = body.status
        if body.status == medications.SKIPPED:
            taken_at = None
        elif taken_at is None and day == today:
            taken_at = now  # an earlier day's real time is not known, so none is made up
    row.taken_at = taken_at
    row.note = body.note
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Somebody just answered for this dose."
        ) from exc
    name = _member_names(db).get(med.member_id, "")
    return _dose_response(db, med, name, row.dose_date, row.dose_time, row.status, row)


def _answered(med: Medication, row: MedicationDose, now: datetime, tz) -> str:
    if row.status == medications.TAKEN and row.taken_at:
        when = medications.moment_label(ensure_utc(row.taken_at), now, tz)
        return f"{med.name} is already marked taken, {when}."
    return f"{med.name} is already marked {row.status}."


@router.delete("/{medication_id}/doses/{dose_id}", status_code=204)
def delete_medication_dose(medication_id: int, dose_id: int, db: Session = Depends(get_db)):
    """Take back an answer. A scheduled dose goes back to not marked (missed,
    on an earlier day); an as-needed one is removed."""
    med = _load(db, medication_id)
    row = db.query(MedicationDose).filter_by(id=dose_id, medication_id=med.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Dose not found")
    if row.dose_time is None:
        db.delete(row)
    else:
        # Kept, not deleted: the schedule may have changed since, and then
        # nothing else remembers that this dose was expected.
        row.status, row.taken_at, row.note = medications.MISSED, None, None
    db.commit()
    return None
