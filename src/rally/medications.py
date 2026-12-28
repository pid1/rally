"""Medications: which doses a day holds, and the reminders for them.

A dose is worked out from its medication's schedule until somebody answers for
it, or its day passes; then it is a row. ``settle`` is what turns an unanswered
dose into a ``missed`` row, and it runs before a schedule changes and when a
day is over, so history says what was scheduled then rather than now.

Reminders go to the people each medication names, not to the household, when a
dose is due and at most once more if nobody has marked it. They ride the same
minute loop as event reminders (``python -m rally.notifications``) with the
same opportunistic hook for an instance that has no loop.

A push leaves the house through Pushover and lands on a lock screen, so by
default it says who and when but not what. Naming the medication is a switch
in Settings.

Rally reminds and records. It never judges a dose or an interaction; the one
number it holds a person to is the gap they typed in themselves.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rally import dose, notification_prefs
from rally.calendars.occurrence import resolve_local
from rally.models import (
    FamilyMember,
    Medication,
    MedicationDose,
    MedicationRecipient,
    MedicationReminder,
    Setting,
)
from rally.utils.display import display_date, display_time, relative_day_label
from rally.utils.settings import local_timezone_name
from rally.utils.timezone import ensure_utc, now_utc

SCHEDULED = "scheduled"
AS_NEEDED = "as_needed"

TAKEN = "taken"
SKIPPED = "skipped"
MISSED = "missed"
UPCOMING = "upcoming"
DUE = "due"
LATE = "late"

# How long an unanswered dose reads "due" before it reads "not marked".
DUE_MINUTES = 60

# How late a reminder may still go out. The push names the dose's own time, so
# one held up by a restart is still true; one from hours ago is only noise.
GRACE_MINUTES = 60

# A claim older than this was left by a process that died mid-send.
CLAIM_MINUTES = 5

# How far back an instance that was switched off fills in missed doses.
MAX_SETTLE_DAYS = 60

REMINDER = "reminder"
FOLLOW_UP = "follow_up"

NAMES_KEY = "medication_notify_names"
_LAST_CHECK_KEY = "medication_last_check_at"

WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# Who a medication nobody is checked for (member_ids empty) reads as being for.
ANYONE = "Anyone"


def zone(db: Session) -> ZoneInfo:
    return ZoneInfo(local_timezone_name(db))


# --- The schedule --------------------------------------------------------------


def instant(day: date, hhmm: str, tz: ZoneInfo) -> datetime:
    """When a dose is due, in UTC. A time the clocks skip lands after the gap."""
    local = datetime.combine(day, time.fromisoformat(hhmm))
    return resolve_local(local, tz).astimezone(UTC)


def scheduled_times(med: Medication, day: date) -> list[str]:
    """The times the schedule, as it stands, puts on a day."""
    if med.schedule != SCHEDULED:
        return []
    iso = day.isoformat()
    if (med.start_date and iso < med.start_date) or (med.end_date and iso > med.end_date):
        return []
    if med.weekdays is not None and day.weekday() not in med.weekdays:
        return []
    return list(med.times or [])


def _rows(db: Session, med_ids: Iterable[int], first: str, last: str) -> dict:
    """Recorded scheduled doses between two dates, by medication, date and time."""
    rows = (
        db.query(MedicationDose)
        .filter(
            MedicationDose.medication_id.in_(list(med_ids)),
            MedicationDose.dose_date >= first,
            MedicationDose.dose_date <= last,
            MedicationDose.dose_time.isnot(None),
        )
        .all()
    )
    return {(row.medication_id, row.dose_date, row.dose_time): row for row in rows}


def settle(db: Session, med: Medication, until: datetime, tz: ZoneInfo) -> int:
    """Record every unanswered dose up to ``until`` as missed. Does not commit."""
    since = ensure_utc(med.settled_at)
    if not med.active or since >= until:
        return 0
    last = until.astimezone(tz).date()
    day = max(since.astimezone(tz).date(), last - timedelta(days=MAX_SETTLE_DAYS))
    known = _rows(db, [med.id], day.isoformat(), last.isoformat())
    added = 0
    while day <= last:
        for hhmm in scheduled_times(med, day):
            key = (med.id, day.isoformat(), hhmm)
            if key not in known and since < instant(day, hhmm, tz) <= until:
                row = MedicationDose(
                    medication_id=med.id,
                    member_id=med.person_id,
                    dose_date=key[1],
                    dose_time=hhmm,
                    status=MISSED,
                )
                record_medication(row, med)
                db.add(row)
                added += 1
        day += timedelta(days=1)
    med.settled_at = until
    return added


def settle_past_days(db: Session, now: datetime | None = None) -> None:
    """Close every day before today, for every medication. Commits if it did anything."""
    now = (now or now_utc()).astimezone(UTC)
    tz = zone(db)
    today = now.astimezone(tz).date()
    # Up to, not including, midnight: a dose at 12:00 AM is today's.
    until = instant(today, "00:00", tz) - timedelta(microseconds=1)
    stale = [
        med
        for med in db.query(Medication).filter(Medication.active.is_(True)).all()
        if ensure_utc(med.settled_at) < until
    ]
    if not stale:
        return
    for med in stale:
        settle(db, med, until, tz)
    try:
        db.commit()
    except IntegrityError:
        # The minute loop and a page load closed the same day at once; the
        # other one's rows are the ones we were about to write.
        db.rollback()


def before_schedule_change(db: Session, med: Medication, now: datetime, tz: ZoneInfo) -> list[str]:
    """Settle up to now, and return today's times still to come and unanswered."""
    settle(db, med, now, tz)
    today = now.astimezone(tz).date()
    if not med.active:
        return []
    known = _rows(db, [med.id], today.isoformat(), today.isoformat())
    return [
        hhmm
        for hhmm in scheduled_times(med, today)
        if instant(today, hhmm, tz) > now and (med.id, today.isoformat(), hhmm) not in known
    ]


def after_schedule_change(
    db: Session, med: Medication, pending: list[str], now: datetime, tz: ZoneInfo
) -> None:
    """Start the new schedule from now, keeping a dose that moved into the past.

    At 7:30, moving 8:00 AM to 7:00 AM must not drop today's dose: 8:00 is gone
    and 7:00 has been. For each pending time the change took away and didn't
    put later today instead, one new time already behind us is kept for
    today, unanswered.
    """
    med.settled_at = now
    if not med.active:
        return
    today = now.astimezone(tz).date()
    times = scheduled_times(med, today)
    known = _rows(db, [med.id], today.isoformat(), today.isoformat())
    removed = [hhmm for hhmm in pending if hhmm not in times]
    behind = [
        hhmm
        for hhmm in times
        if instant(today, hhmm, tz) <= now and (med.id, today.isoformat(), hhmm) not in known
    ]
    moved_later = [hhmm for hhmm in times if hhmm not in pending and instant(today, hhmm, tz) > now]
    owed = min(len(behind), max(0, len(removed) - len(moved_later)))
    for hhmm in behind[len(behind) - owed :]:
        row = MedicationDose(
            medication_id=med.id,
            member_id=med.person_id,
            dose_date=today.isoformat(),
            dose_time=hhmm,
            status=MISSED,
        )
        record_medication(row, med)
        db.add(row)


# --- A day's doses -------------------------------------------------------------


@dataclass
class DoseView:
    """One scheduled dose on one day, answered or not."""

    med: Medication
    day: date
    time: str
    at: datetime
    status: str
    row: MedicationDose | None = None
    on_schedule: bool = True

    @property
    def unanswered(self) -> bool:
        return self.row is None or self.row.status == MISSED


def doses_on(
    db: Session, meds: list[Medication], day: date, now: datetime, tz: ZoneInfo
) -> list[DoseView]:
    """Every scheduled dose on a day: the recorded ones, and those still expected."""
    iso = day.isoformat()
    today = now.astimezone(tz).date()
    known = _rows(db, [med.id for med in meds], iso, iso)
    views = []
    for med in meds:
        expected = scheduled_times(med, day) if med.active else []
        recorded = [key[2] for key in known if key[0] == med.id]
        for hhmm in sorted(set(expected) | set(recorded)):
            row = known.get((med.id, iso, hhmm))
            at = instant(day, hhmm, tz)
            if row is None and at <= ensure_utc(med.settled_at):
                continue  # before it was added or changed: never expected
            if row is not None and row.status != MISSED:
                status = row.status
            elif day < today:
                status = MISSED
            elif at > now:
                status = UPCOMING
            elif now - at < timedelta(minutes=DUE_MINUTES):
                status = DUE
            else:
                status = LATE
            views.append(DoseView(med, day, hhmm, at, status, row, hhmm in expected))
    return views


def record_medication(row: MedicationDose, med: Medication, amount: str | None = None) -> None:
    """Save the medication on a dose as it is now: its name, the amount given
    (``amount``, else the medication's) and its unit. Every dose written,
    taken, skipped or missed, goes through here, so history never reads a
    medication's later name or dose."""
    row.med_name = med.name
    row.dose_amount = amount or med.dose_amount
    row.dose_unit = med.dose_unit


def taker_id(med: Medication, row: MedicationDose) -> int | None:
    """Who took a dose. Every dose records it; the medication's one person is
    only a fallback."""
    return row.member_id if row.member_id is not None else med.person_id


def last_taken(db: Session, med_ids: Iterable[int]) -> dict[int, datetime]:
    """When each medication was last taken, where a time is known."""
    latest: dict[int, datetime] = {}
    rows = (
        db.query(MedicationDose.medication_id, MedicationDose.taken_at)
        .filter(
            MedicationDose.medication_id.in_(list(med_ids)),
            MedicationDose.status == TAKEN,
            MedicationDose.taken_at.isnot(None),
        )
        .order_by(MedicationDose.taken_at.asc())
        .all()
    )
    for med_id, taken_at in rows:
        latest[med_id] = ensure_utc(taken_at)
    return latest


def last_taken_by(db: Session, med_ids: Iterable[int]) -> dict[int, dict[int, datetime]]:
    """For shared medications (several people, or Anyone): when each person
    last took each one."""
    latest: dict[int, dict[int, datetime]] = defaultdict(dict)
    rows = (
        db.query(MedicationDose.medication_id, MedicationDose.member_id, MedicationDose.taken_at)
        .filter(
            MedicationDose.medication_id.in_(list(med_ids)),
            MedicationDose.member_id.isnot(None),
            MedicationDose.status == TAKEN,
            MedicationDose.taken_at.isnot(None),
        )
        .order_by(MedicationDose.taken_at.asc())
        .all()
    )
    for med_id, member_id, taken_at in rows:
        latest[med_id][member_id] = ensure_utc(taken_at)
    return latest


def too_close(
    db: Session,
    med: Medication,
    taken_at: datetime,
    member_id: int | None = None,
    *,
    skip_id: int | None = None,
) -> datetime | None:
    """The dose that ``taken_at`` would fall within the minimum gap of, if any.

    Looks both ways, so a dose logged late is held to the same gap. For a
    shared medication the gap is ``member_id``'s own: Emma's dose doesn't
    hold Jake back. The same holds for a medication several people take.
    ``skip_id`` leaves out the dose being corrected.
    """
    if not med.min_hours_between:
        return None
    gap = timedelta(hours=med.min_hours_between)
    query = db.query(MedicationDose).filter(
        MedicationDose.medication_id == med.id,
        MedicationDose.status == TAKEN,
        MedicationDose.taken_at > taken_at - gap,
        MedicationDose.taken_at < taken_at + gap,
    )
    if med.person_id is None:
        query = query.filter(MedicationDose.member_id == member_id)
    if skip_id is not None:
        query = query.filter(MedicationDose.id != skip_id)
    row = query.order_by(MedicationDose.taken_at.desc()).first()
    return ensure_utc(row.taken_at) if row else None


# --- Words ---------------------------------------------------------------------


def join_names(words: list[str]) -> str:
    """``Mom``, ``Mom and Dad``, ``Mom, Dad, and Emma``."""
    if len(words) < 3:
        return " and ".join(words)
    return f"{', '.join(words[:-1])}, and {words[-1]}"


def time_label(hhmm: str) -> str:
    return display_time(datetime.combine(date(2000, 1, 1), time.fromisoformat(hhmm)))


def moment_label(at: datetime, now: datetime, tz: ZoneInfo, *, name_today: bool = True) -> str:
    """``today at 2:10 PM``, ``yesterday at 9:00 PM``, ``Dec 5 at 9:00 PM``.

    With ``name_today`` off, a time today is only ``2:10 PM``.
    """
    local, today = at.astimezone(tz), now.astimezone(tz).date()
    if local.date() == today and not name_today:
        return display_time(local)
    if local.date() == today - timedelta(days=1):
        day = "yesterday"
    elif local.date() < today:
        day = display_date(
            local.date().isoformat(), weekday=False, year="unless_this_year", today=today
        )
    else:
        day = relative_day_label(local.date(), today)
    return f"{day} at {display_time(local)}"


def hours_label(hours: float) -> str:
    return "1 hour" if hours == 1 else f"{hours:g} hours"


def schedule_label(med: Medication, today: date) -> str:
    """The schedule as a sentence: ``Every day at 8:00 AM and 8:00 PM``."""
    if med.schedule == AS_NEEDED:
        label = "As needed"
        if med.min_hours_between:
            label += f", at least {hours_label(med.min_hours_between)} apart"
    else:
        if med.weekdays is None:
            days = "Every day"
        elif med.weekdays == [0, 1, 2, 3, 4]:
            days = "Weekdays"
        else:
            days = join_names([WEEKDAY_NAMES[day] for day in med.weekdays])
        label = f"{days} at {join_names([time_label(hhmm) for hhmm in med.times])}"

    def words(iso: str) -> str:
        return display_date(iso, weekday=False, year="unless_this_year", today=today)

    if med.start_date and med.start_date > today.isoformat():
        label += f", from {words(med.start_date)}"
    if med.end_date:
        label += f", until {words(med.end_date)}"
    return label


# --- People --------------------------------------------------------------------


def recipient_ids(db: Session, med_ids: Iterable[int]) -> dict[int, list[int]]:
    found: dict[int, list[int]] = defaultdict(list)
    for row in (
        db.query(MedicationRecipient)
        .filter(MedicationRecipient.medication_id.in_(list(med_ids)))
        .order_by(MedicationRecipient.id)
        .all()
    ):
        found[row.medication_id].append(row.member_id)
    return found


def set_recipients(db: Session, med_id: int, member_ids: Iterable[int]) -> None:
    """Make the recipients exactly these, keeping the rows that stay. Does not commit."""
    wanted = list(member_ids)
    rows = db.query(MedicationRecipient).filter(MedicationRecipient.medication_id == med_id).all()
    for row in rows:
        if row.member_id not in wanted:
            db.delete(row)
    have = {row.member_id for row in rows}
    for member_id in wanted:
        if member_id not in have:
            db.add(MedicationRecipient(medication_id=med_id, member_id=member_id))


def count_for(db: Session, member_id: int) -> int:
    """Medications only this person takes, which deleting them deletes."""
    return sum(1 for med in db.query(Medication).all() if med.member_ids == [member_id])


def delete_medication(db: Session, med: Medication) -> None:
    """Delete a medication and everything recorded for it. Does not commit."""
    for model in (MedicationDose, MedicationReminder, MedicationRecipient):
        db.query(model).filter(model.medication_id == med.id).delete(synchronize_session=False)
    db.delete(med)


def clear_member(db: Session, member_id: int) -> None:
    """Forget a member being deleted: the medications only they take, their
    place on shared ones, every dose they took, and reminders to them."""
    for med in db.query(Medication).all():
        if med.member_ids == [member_id]:
            delete_medication(db, med)
        elif member_id in (med.member_ids or []):
            # Mom and Dad's acetaminophen becomes Mom's; never Anyone's.
            med.member_ids = [id for id in med.member_ids if id != member_id]
    for model in (MedicationDose, MedicationRecipient, MedicationReminder):
        db.query(model).filter(model.member_id == member_id).delete(synchronize_session=False)
    db.flush()


# --- Reminders -----------------------------------------------------------------


def names_in_push(db: Session) -> bool:
    """Whether a push may name the medication and dose. Off until turned on."""
    row = db.query(Setting).filter(Setting.key == NAMES_KEY).first()
    return bool(row) and (row.value or "").strip().lower() == "true"


def _due_kind(view: DoseView, now: datetime) -> str | None:
    """Which reminder a dose is owed right now, if any.

    Only the later one once both are owed: after an outage, "due" and "still
    not marked" arriving together would say the same thing twice.
    """
    grace = timedelta(minutes=GRACE_MINUTES)
    if view.med.follow_up_minutes:
        follow_up = view.at + timedelta(minutes=view.med.follow_up_minutes)
        if now >= follow_up:
            return FOLLOW_UP if now < follow_up + grace else None
    return REMINDER if view.at <= now < view.at + grace else None


def _claim(db: Session, view: DoseView, member_id: int, kind: str, now: datetime) -> int | None:
    """Take the right to send one reminder, or None when it is sent or being sent.

    Committed before the push goes out, so the minute loop and a page load
    checking at the same moment cannot both send it.
    """
    key = {
        "medication_id": view.med.id,
        "dose_date": view.day.isoformat(),
        "dose_time": view.time,
        "member_id": member_id,
        "kind": kind,
    }
    row = db.query(MedicationReminder).filter_by(**key).first()
    if row is not None:
        abandoned = ensure_utc(row.created_at) < now - timedelta(minutes=CLAIM_MINUTES)
        if row.status == "sent" or (row.status == "sending" and not abandoned):
            return None
        row.status = "sending"
        row.created_at = now
    else:
        row = MedicationReminder(**key, status="sending", created_at=now)
        db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return row.id


def compose(person: str, views: list[DoseView], kind: str, *, named: bool) -> tuple[str, str]:
    """The title and body for one person's doses at one time."""
    when = time_label(views[0].time)
    count = len(views)
    if kind == FOLLOW_UP:
        title = "Medication not marked yet"
        verb = "isn't" if count == 1 else "aren't"
        head = f"{person}'s {when} dose{'' if count == 1 else 's'} {verb} marked taken"
    else:
        title = "Medication reminder"
        head = (
            f"Time for {person}'s {when} medication"
            if count == 1
            else f"Time for {person}'s {count} medications at {when}"
        )
    if not named:
        return title, f"{head}."
    lines = []
    for view in views:
        amount = dose.label(view.med.dose_amount, view.med.dose_unit)
        lines.append(f"• {view.med.name}{f', {amount}' if amount else ''}")
    return title, "\n".join([f"{head}:", *lines])[:1024]


def send_due_reminders(db: Session, now: datetime | None = None) -> int:
    """Send every reminder owed now. Returns how many pushes went out.

    Everything one person is owed about one family member at one time is a
    single push. Never raises for a failed push: it is recorded and tried
    again on the next pass, until the grace period is over.
    """
    from rally.notifications import PushoverError, app_token, send_pushover

    now = (now or now_utc()).astimezone(UTC)
    settle_past_days(db, now)
    token = app_token(db)
    if not token or not notification_prefs.switch_enabled(
        db, notification_prefs.MEDICATION_REMINDER
    ):
        return 0
    meds = (
        db.query(Medication)
        .filter(
            Medication.active.is_(True),
            Medication.remind.is_(True),
            Medication.schedule == SCHEDULED,
        )
        .order_by(Medication.name, Medication.id)
        .all()
    )
    if not meds:
        return 0

    tz = zone(db)
    today = now.astimezone(tz).date()
    members = {member.id: member for member in db.query(FamilyMember).all()}
    recipients = recipient_ids(db, [med.id for med in meds])
    owed: dict[tuple, list[DoseView]] = defaultdict(list)
    # Yesterday too: a dose just before midnight is followed up after it.
    for day in (today - timedelta(days=1), today):
        for view in doses_on(db, meds, day, now, tz):
            kind = _due_kind(view, now) if view.unanswered and view.on_schedule else None
            if kind is None:
                continue
            for member_id in recipients.get(view.med.id, []):
                owed[(member_id, view.med.person_id, view.at, kind)].append(view)

    named = names_in_push(db)
    sent = 0
    for (member_id, taker_id, _at, kind), views in owed.items():
        member, taker = members.get(member_id), members.get(taker_id)
        if member is None or taker is None:
            continue
        if not notification_prefs.wants(db, member, notification_prefs.MEDICATION_REMINDER):
            continue
        claims = [(view, _claim(db, view, member_id, kind, now)) for view in views]
        claims = [(view, claim) for view, claim in claims if claim is not None]
        if not claims:
            continue
        title, body = compose(taker.name, [view for view, _ in claims], kind, named=named)
        status, detail = "sent", None
        try:
            send_pushover(
                token,
                member.pushover_user_key.strip(),
                body,
                title=title,
                device=(member.pushover_device or "").strip() or None,
            )
            sent += 1
        except PushoverError as exc:
            status, detail = "failed", str(exc)[:200]
        for row in db.query(MedicationReminder).filter(
            MedicationReminder.id.in_([claim for _, claim in claims])
        ):
            row.status, row.detail = status, detail
        db.commit()
    return sent


def check_once_per_minute(db: Session, now: datetime | None = None) -> None:
    """The API's hook, at most once a minute, for an instance with no loop.

    Never raises: the page that triggered it only asked for a list.
    """
    now = (now or now_utc()).astimezone(UTC)
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    row = db.query(Setting).filter(Setting.key == _LAST_CHECK_KEY).first()
    if row and row.value == stamp:
        return
    try:
        if row:
            row.value = stamp
        else:
            db.add(Setting(key=_LAST_CHECK_KEY, value=stamp))
        db.commit()
        send_due_reminders(db, now)
    except Exception as exc:
        db.rollback()
        print(f"Medication reminders failed: {type(exc).__name__}")
