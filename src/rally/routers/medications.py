"""Medications router: what each person takes, today's doses, and the history.

The rules about schedules, settling and reminders are in ``rally.medications``.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rally import dose, medications, notification_prefs
from rally.calendars.occurrence import resolve_local
from rally.database import get_db
from rally.models import FamilyMember, Medication, MedicationDose
from rally.schemas import (
    ArchivePage,
    MedicationCreate,
    MedicationDay,
    MedicationDoseCreate,
    MedicationDosePlan,
    MedicationDoseResponse,
    MedicationDoseUpdate,
    MedicationFields,
    MedicationResponse,
    MedicationTaker,
    MedicationUpdate,
)
from rally.utils.display import display_time
from rally.utils.timezone import ensure_utc, now_utc

router = APIRouter(prefix="/api/medications", tags=["medications"])

# What a change settles the past before: which doses are expected, and what a
# dose records (its name, amount and unit), so a missed dose from before the
# change is written as the medication was then. Anything else leaves both alone.
SETTLE_FIELDS = (
    "member_ids",
    "schedule",
    "times",
    "weekdays",
    "start_date",
    "end_date",
    "active",
    "name",
    "dose_amount",
    "dose_unit",
)


# --- Helpers -------------------------------------------------------------------


def _load(db: Session, medication_id: int) -> Medication:
    med = db.get(Medication, medication_id)
    if med is None:
        raise HTTPException(status_code=404, detail="Medication not found")
    return med


def _check_members(db: Session, fields: MedicationFields) -> None:
    wanted = {*fields.member_ids, *(fields.recipient_ids or [])}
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
    last_by = medications.last_taken_by(db, [med.id for med in meds if med.person_id is None])
    wants = {
        id: notification_prefs.wants(db, member, notification_prefs.MEDICATION_REMINDER)
        for id, member in members.items()
    }
    result = []
    for med in meds:
        people = [id for id in recipients.get(med.id, []) if id in members]
        shared = med.person_id is None

        def wait_until(taken_at, med=med):
            if not (taken_at and med.min_hours_between):
                return None
            next_ok = taken_at + timedelta(hours=med.min_hours_between)
            return next_ok if next_ok > now else None

        def label(at):
            return medications.moment_label(at, now, tz, name_today=False) if at else None

        taken_at = None if shared else last.get(med.id)
        next_ok = wait_until(taken_at)
        takers = [
            MedicationTaker(
                member_id=id,
                member_name=members[id].name,
                last_taken_at=at,
                last_taken_label=medications.moment_label(at, now, tz),
                next_ok_at=wait_until(at),
                next_ok_label=label(wait_until(at)),
            )
            for id, at in last_by.get(med.id, {}).items()
            if id in members
        ]
        takers.sort(key=lambda taker: taker.member_name.lower())
        result.append(
            MedicationResponse(
                id=med.id,
                member_ids=list(med.member_ids or []),
                member_name=_people(med, members),
                name=med.name,
                dose_amount=med.dose_amount,
                dose_unit=med.dose_unit,
                dose_unit_label=dose.neutral(med.dose_unit),
                dose=dose.label(med.dose_amount, med.dose_unit),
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
                next_ok_label=label(next_ok),
                takers=takers,
            )
        )
    return result


def _people(med: Medication, members: dict) -> str:
    """Who takes it, in words: ``Emma``, ``Mom and Dad``, ``Anyone``."""
    names = [members[id].name for id in med.member_ids or [] if id in members]
    return medications.join_names(names) if names else medications.ANYONE


def _dose_response(
    db: Session, med: Medication, names: dict, day: str, hhmm: str | None, status: str, row
) -> MedicationDoseResponse:
    member_id = medications.taker_id(med, row) if row is not None else med.person_id
    # A recorded dose reads as the medication was when it was written; one still
    # to come, as the medication is now.
    name = row.med_name if row is not None and row.med_name else med.name
    amount = row.dose_amount if row is not None and row.dose_amount else med.dose_amount
    unit = row.dose_unit if row is not None and row.dose_unit else med.dose_unit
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
        member_id=member_id,
        member_name=names.get(member_id, ""),
        name=name,
        dose=dose.label(amount, unit),
        dose_amount=amount,
        dose_unit_label=dose.neutral(unit),
        instructions=med.instructions,
        date=day,
        time=hhmm,
        time_label=medications.time_label(hhmm) if hhmm else None,
        extra=bool(row is not None and row.extra),
        status=status,
        taken_at=taken_at,
        taken_label=label,
        taken_time=taken_at.astimezone(medications.zone(db)).strftime("%H:%M")
        if taken_at
        else None,
        note=row.note if row is not None else None,
    )


def _member_names(db: Session) -> dict[int, str]:
    return dict(db.query(FamilyMember.id, FamilyMember.name).all())


def _ordered(db: Session) -> list[Medication]:
    """Every medication: each person's own by person, then shared ones, then
    Anyone's; by name within each."""
    names = _member_names(db)

    def key(med: Medication):
        ids = med.member_ids or []
        kind = 0 if len(ids) == 1 else 1 if ids else 2
        return (kind, " ".join(names.get(id, "") for id in ids).lower(), med.name.lower(), med.id)

    return sorted(db.query(Medication).all(), key=key)


# --- Reading -------------------------------------------------------------------


@router.get("", response_model=list[MedicationResponse])
def list_medications(db: Session = Depends(get_db)):
    """Every medication, by person: its schedule in words, whether a reminder
    reaches anybody, and when it was last taken. Suspended and finished ones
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
            db, view.med, names, today.isoformat(), view.time,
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
            doses.append(_dose_response(db, med, names, row.dose_date, None, row.status, row))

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
        # The name the dose was recorded with, and the medication's name now.
        query = query.filter(
            or_(
                MedicationDose.med_name.ilike(term),
                Medication.name.ilike(term),
                MedicationDose.note.ilike(term),
            )
        )
    if member_id:
        query = query.filter(MedicationDose.member_id.in_(member_id))  # who took it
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
            _dose_response(db, med, names, row.dose_date, row.dose_time, row.status, row)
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
    if body.recipient_ids is not None:
        recipients = body.recipient_ids
    else:
        recipients = [] if med.person_id is None else [med.person_id]
    medications.set_recipients(db, med.id, recipients)
    db.commit()
    return _responses(db, [med])[0]


@router.put("/{medication_id}", response_model=MedicationResponse)
def update_medication(medication_id: int, body: MedicationUpdate, db: Session = Depends(get_db)):
    """Change a medication; only the fields sent. A new schedule applies from
    now, and what was recorded before stays as it was. ``active`` false
    suspends it: no doses are expected and nobody is reminded."""
    med = _load(db, medication_id)
    current = {key: getattr(med, key) for key in MedicationFields.model_fields if key != "recipient_ids"}  # fmt: skip
    current["recipient_ids"] = medications.recipient_ids(db, [med.id]).get(med.id, [])
    sent = body.model_dump(exclude_unset=True)
    # Null means "clear" only where empty is a state.
    for key in ("member_ids", "name", "dose_amount", "dose_unit", "schedule", "times", "remind", "recipient_ids", "active"):  # fmt: skip
        if key in sent and sent[key] is None:
            del sent[key]
    try:
        fields = MedicationFields(**{**current, **sent})
    except ValidationError as exc:
        words = [error["msg"].removeprefix("Value error, ") for error in exc.errors()]
        raise HTTPException(status_code=422, detail=" ".join(words)) from exc
    _check_members(db, fields)

    now, tz = now_utc(), medications.zone(db)
    rescheduled = any(getattr(fields, key) != getattr(med, key) for key in SETTLE_FIELDS)
    pending = medications.before_schedule_change(db, med, now, tz) if rescheduled else []
    _apply(med, fields)
    if rescheduled:
        medications.after_schedule_change(db, med, pending, now, tz)
    # Shared reminds nobody: there is no schedule, and no one person to remind.
    medications.set_recipients(
        db, med.id, [] if len(fields.member_ids) != 1 else fields.recipient_ids or []
    )
    db.commit()
    return _responses(db, [med])[0]


@router.delete("/{medication_id}", status_code=204)
def delete_medication(medication_id: int, db: Session = Depends(get_db)):
    """Delete a medication and every dose recorded for it. Suspending it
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
    unless ``early`` is true. ``extra`` logs a scheduled medication taken
    outside its schedule the same way, with no ``time``."""
    med = _load(db, medication_id)
    if body.extra and body.time is not None:
        raise HTTPException(status_code=422, detail="An extra dose has no scheduled time.")
    now, tz = now_utc(), medications.zone(db)
    today = now.astimezone(tz).date().isoformat()
    names = _member_names(db)

    taker = _taker(med, body.member_id, names)

    taken_at = _taken_at(body.taken_at, now, tz)
    if body.date and body.date > today:
        raise HTTPException(status_code=422, detail="A dose can't be marked before its day.")
    if (body.date and body.date < today) or (taken_at and taken_at.astimezone(tz).date().isoformat() < today):  # fmt: skip
        raise HTTPException(status_code=403, detail=PAST)

    planned_note = None  # a note planned on an unmarked scheduled dose
    unscheduled = body.time is None and (med.schedule == medications.AS_NEEDED or body.extra)
    if unscheduled:
        if body.status != medications.TAKEN:
            raise HTTPException(
                status_code=422, detail="A dose outside a schedule can only be taken."
            )
        taken_at = taken_at or now
        if not body.early:
            _refuse_too_close(db, med, taken_at, taker, names, now, tz)
        row = MedicationDose(
            medication_id=med.id,
            member_id=taker,
            dose_date=taken_at.astimezone(tz).date().isoformat(),
            status=medications.TAKEN,
            extra=med.schedule == medications.SCHEDULED,
        )
        medications.record_medication(row, med, body.dose_amount)
        db.add(row)
    else:
        if body.time is None:
            raise HTTPException(
                status_code=422,
                detail="Say which scheduled time this dose is, or log it as an extra dose.",
            )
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
            row = MedicationDose(
                medication_id=med.id, member_id=taker, dose_date=day, dose_time=body.time
            )
            db.add(row)
        elif row.status != medications.MISSED:
            raise HTTPException(status_code=409, detail=_answered(med, row, now, tz))
        # An unmarked dose may carry an amount and note planned for it (Edit on
        # Today); marking it keeps them unless the answer brings its own.
        planned_amount = row.dose_amount if row.id is not None else None
        if row.id is not None:
            planned_note = row.note
        row.status = body.status
        # As the medication is now, and the amount given (or planned); a skipped
        # dose records the amount it would have been.
        medications.record_medication(row, med, body.dose_amount or planned_amount)
        if body.status == medications.SKIPPED:
            taken_at = None
        elif taken_at is None and day == today:
            taken_at = now  # an earlier day's real time is not known, so none is made up
    row.taken_at = taken_at
    row.note = body.note if body.note is not None else planned_note
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Somebody just answered for this dose."
        ) from exc
    return _dose_response(db, med, _member_names(db), row.dose_date, row.dose_time, row.status, row)


@router.put("/{medication_id}/doses/plan", response_model=MedicationDoseResponse)
def plan_medication_dose(
    medication_id: int, body: MedicationDosePlan, db: Session = Depends(get_db)
):
    """Set the amount or note of one of today's scheduled doses before anybody
    marks it. It stays unmarked, still reminded and still missed if nobody
    answers; Taken or Skip later records it with this amount and note. An
    answered dose is a ``409``: correct it with ``PUT .../doses/{dose_id}``."""
    med = _load(db, medication_id)
    now, tz = now_utc(), medications.zone(db)
    today = now.astimezone(tz).date()
    sent = body.model_dump(exclude_unset=True, exclude={"time"})
    row = (
        db.query(MedicationDose)
        .filter_by(medication_id=med.id, dose_date=today.isoformat(), dose_time=body.time)
        .first()
    )
    if row is None:
        if body.time not in medications.scheduled_times(med, today) or not med.active:
            raise HTTPException(status_code=422, detail="This medication has no dose at that time today.")  # fmt: skip
        # Unmarked, so it reads as due, late or upcoming by its time as before.
        row = MedicationDose(
            medication_id=med.id,
            member_id=med.person_id,
            dose_date=today.isoformat(),
            dose_time=body.time,
            status=medications.MISSED,
        )
        medications.record_medication(row, med)
        db.add(row)
    elif row.status != medications.MISSED:
        raise HTTPException(status_code=409, detail=_answered(med, row, now, tz))
    if "dose_amount" in sent:
        row.dose_amount = sent["dose_amount"] or med.dose_amount
    if "note" in sent:
        row.note = sent["note"]
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Somebody just answered for this dose.") from exc  # fmt: skip
    status = next(
        view.status
        for view in medications.doses_on(db, [med], today, now, tz)
        if view.time == body.time
    )
    return _dose_response(db, med, _member_names(db), row.dose_date, row.dose_time, status, row)


PAST = "Doses from before today can't be changed."


def _taker(med: Medication, member_id: int | None, names: dict) -> int:
    """Who took a dose. A medication for one person is theirs; a shared one
    needs to be told, and only by someone it is for (anyone, for Anyone)."""
    if med.person_id is not None:
        if member_id not in (None, med.person_id):
            raise HTTPException(
                status_code=422, detail=f"{med.name} is {names.get(med.person_id, '')}'s."
            )
        return med.person_id
    if member_id is None:
        raise HTTPException(status_code=422, detail="Choose who took it.")
    if member_id not in names or (med.member_ids and member_id not in med.member_ids):
        raise HTTPException(
            status_code=422,
            detail=f"{names.get(member_id, 'They')} isn't one of the people {med.name} is for.",
        )
    return member_id


def _taken_at(value: datetime | None, now: datetime, tz) -> datetime | None:
    """A taken time in UTC (no offset is the family's local time), never in the future."""
    if value is None:
        return None
    value = (value if value.tzinfo else resolve_local(value, tz)).astimezone(UTC)
    if value > now + timedelta(minutes=1):
        raise HTTPException(status_code=422, detail="A dose can't be taken in the future.")
    return value


def _refuse_too_close(
    db: Session, med, taken_at, member_id, names, now, tz, skip_id: int | None = None
) -> None:
    """A ``409`` when ``taken_at`` falls inside the medication's gap."""
    close = medications.too_close(db, med, taken_at, member_id, skip_id=skip_id)
    if not close:
        return
    shared = med.person_id is None
    who = f"{names.get(member_id, '')} took {med.name}" if shared else f"{med.name} was taken"
    verb = "it's" if shared else "is"
    raise HTTPException(
        status_code=409,
        detail=f"{who} {medications.moment_label(close, now, tz)}, and {verb} "
        f"set to at least {medications.hours_label(med.min_hours_between)} between doses.",
    )


@router.put("/{medication_id}/doses/{dose_id}", response_model=MedicationDoseResponse)
def update_medication_dose(
    medication_id: int, dose_id: int, body: MedicationDoseUpdate, db: Session = Depends(get_db)
):
    """Correct an answer given today: the amount (in the medication's unit),
    when it was taken (today), who took it (Anyone only) and the note. A
    skipped dose takes only its amount and note. Doses from before today are history, and
    are a ``403``. A new time or person inside the minimum gap is a ``409``
    unless ``early`` is true."""
    med = _load(db, medication_id)
    row = db.query(MedicationDose).filter_by(id=dose_id, medication_id=med.id).first()
    if row is None or row.status == medications.MISSED:
        raise HTTPException(status_code=404, detail="Dose not found")
    now, tz = now_utc(), medications.zone(db)
    today = now.astimezone(tz).date().isoformat()
    if row.dose_date < today:
        raise HTTPException(status_code=403, detail=PAST)
    names = _member_names(db)
    sent = body.model_dump(exclude_unset=True, exclude={"early"})
    taken = row.status == medications.TAKEN

    if not taken and sent.keys() - {"note", "dose_amount"}:
        raise HTTPException(status_code=422, detail="A skipped dose takes only its amount and note.")  # fmt: skip
    if "member_id" in sent:
        row.member_id = _taker(med, sent["member_id"], names)
    if "taken_at" in sent:
        taken_at = _taken_at(sent["taken_at"], now, tz)
        if taken_at is None:
            raise HTTPException(status_code=422, detail="Enter when it was taken.")
        if taken_at.astimezone(tz).date().isoformat() != today:
            raise HTTPException(status_code=403, detail=PAST)
        row.taken_at = taken_at
        if row.dose_time is None:
            row.dose_date = today
    if "dose_amount" in sent:
        # A correction keeps the name and unit the dose was recorded with; null
        # puts the amount back to what it would have been, the medication's.
        row.dose_amount = sent["dose_amount"] or med.dose_amount
    if "note" in sent:
        row.note = sent["note"]

    moved = ("taken_at" in sent or "member_id" in sent) and row.dose_time is None
    if moved and not body.early and row.taken_at:
        try:
            _refuse_too_close(
                db, med, ensure_utc(row.taken_at), row.member_id, names, now, tz, skip_id=row.id
            )
        except HTTPException:
            db.rollback()
            raise
    db.commit()
    return _dose_response(db, med, names, row.dose_date, row.dose_time, row.status, row)


def _answered(med: Medication, row: MedicationDose, now: datetime, tz) -> str:
    if row.status == medications.TAKEN and row.taken_at:
        when = medications.moment_label(ensure_utc(row.taken_at), now, tz)
        return f"{med.name} is already marked taken, {when}."
    return f"{med.name} is already marked {row.status}."


@router.delete("/{medication_id}/doses/{dose_id}", status_code=204)
def delete_medication_dose(medication_id: int, dose_id: int, db: Session = Depends(get_db)):
    """Take back an answer given today. A scheduled dose goes back to not
    marked; an as-needed or extra one is removed. Doses from before today are history,
    and are a ``403``."""
    med = _load(db, medication_id)
    row = db.query(MedicationDose).filter_by(id=dose_id, medication_id=med.id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Dose not found")
    if row.dose_date < now_utc().astimezone(medications.zone(db)).date().isoformat():
        raise HTTPException(status_code=403, detail=PAST)
    if row.dose_time is None:
        db.delete(row)
    else:
        # Kept, not deleted: the schedule may have changed since, and then
        # nothing else remembers that this dose was expected.
        row.status, row.taken_at, row.note = medications.MISSED, None, None
        medications.record_medication(row, med)
    db.commit()
    return None
