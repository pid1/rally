"""Push notifications to specific event attendees, via Pushover.

Rally's only scheduled job is the 4:00 AM generator, which is exactly the wrong
instrument for "the dentist is in thirty minutes". This module is the other
one. Three things reach a phone through it: a reminder before an occurrence, an
explicit "notify attendees", and a notice that an event was just added, changed
or removed.

Two things it deliberately does not do:

- **Notify the whole family.** The recipients of any notification are the
  event's attendees who have a Pushover key — narrowed again by each one's own
  preference in ``rally.notification_prefs``. Buzzing four phones for one
  child's appointment is how a notification feature gets muted for good.
- **Raise.** A push failure is recorded and logged. It cannot fail an API
  request and it cannot fail summary generation, the same discipline
  ``fetch_weather()`` follows.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from sqlalchemy.orm import Session

from rally import notification_prefs
from rally.calendars import attendees as event_attendees
from rally.calendars import reminders as event_reminders
from rally.calendars.describe import describe_recurrence
from rally.calendars.native import expand_event
from rally.models import (
    Calendar,
    Event,
    EventNotification,
    EventOverride,
    FamilyMember,
    Setting,
)
from rally.utils.display import (
    display_date,
    display_date_range,
    display_dated_times,
    display_time,
    display_time_range,
    relative_day_label,
)
from rally.utils.settings import local_timezone_name
from rally.utils.timezone import now_utc

PUSHOVER_URL = "https://api.pushover.net/1/messages.json"
PUSHOVER_TIMEOUT_SECONDS = 10

# How late a reminder may still be sent. A push at 4:05 for a 2:30 reminder is
# worse than silence — it is actively misleading about the time — so a window
# missed while Rally was down is dropped rather than replayed.
REMINDER_GRACE_MINUTES = 15

# The furthest ahead a reminder can be scheduled, and therefore how far the
# due-reminder scan has to expand recurrences. One more day than the longest
# reminder, because an all-day reminder is a time of day on a date rather than
# a count of minutes from the start.
MAX_LEAD_MINUTES = event_reminders.MAX_LEAD_MINUTES + 24 * 60

KIND_REMINDER = "reminder"
KIND_MANUAL = "manual"
KIND_CREATED = "created"
KIND_UPDATED = "updated"
KIND_DELETED = "deleted"

# Which per-member preference governs each of them. Five kinds of record, two
# kinds of noise: a reminder fires once before something you are going to, and
# a change notice fires on every edit to every event you are on. Somebody can
# keep the first and drop the second. The manual "notify attendees" is filtered
# too rather than exempted — but the response says who it skipped by name,
# because a button that silently drops a recipient is worse than one that
# reports it.
PREF_KIND = {
    KIND_REMINDER: notification_prefs.EVENT_REMINDER,
    KIND_MANUAL: notification_prefs.EVENT_REMINDER,
    KIND_CREATED: notification_prefs.EVENT_CHANGE,
    KIND_UPDATED: notification_prefs.EVENT_CHANGE,
    KIND_DELETED: notification_prefs.EVENT_CHANGE,
}

# What a change notice calls itself. The three read as a set on a lock screen —
# the word that differs is the first one that matters.
CHANGE_LABELS = {
    KIND_CREATED: "Calendar Addition",
    KIND_UPDATED: "Calendar Modification",
    KIND_DELETED: "Calendar Deletion",
}

# How far a change notice will look for the occurrence to describe. Forward
# first — a new event is nearly always in the future — and only then backwards,
# so correcting the title of last Tuesday's appointment still says which one.
CHANGE_WINDOW_DAYS = 366

# Slack either side of a named occurrence date when hunting for it. An edit can
# move an occurrence off its own date, and the moved instance is the one worth
# describing.
CHANGE_DATE_SLACK_DAYS = 7

NOTIFICATION_RETENTION_DAYS = 30
_LAST_CHECK_KEY = "reminder_last_check_at"


class PushoverError(RuntimeError):
    """The provider rejected a message, or could not be reached."""


def app_token(db: Session) -> str:
    """The install's Pushover application token, or an empty string."""
    row = db.query(Setting).filter(Setting.key == "pushover_app_token").first()
    return (row.value or "").strip() if row else ""


def send_pushover(
    token: str,
    user_key: str,
    message: str,
    *,
    title: str = "Rally",
    device: str | None = None,
) -> None:
    """Deliver one message. Raises ``PushoverError`` on any failure.

    Pushover answers ``200`` with ``{"status": 1}`` on success and a ``4xx``
    with an ``errors`` array otherwise; a ``200`` that is not ``status: 1`` is
    still a failure, which is the case a naive ``raise_for_status`` misses.
    """
    payload = {"token": token, "user": user_key, "message": message, "title": title}
    if device:
        payload["device"] = device

    try:
        response = requests.post(PUSHOVER_URL, data=payload, timeout=PUSHOVER_TIMEOUT_SECONDS)
    except Exception as exc:
        raise PushoverError(str(exc)) from exc

    try:
        body = response.json()
    except Exception:
        body = {}

    if response.status_code != 200 or body.get("status") != 1:
        errors = body.get("errors")
        detail = "; ".join(errors) if errors else f"HTTP {response.status_code}"
        raise PushoverError(detail)


def recipients_for_event(
    db: Session,
    event_id: int,
    occurrence_date: str | None = None,
    *,
    also: Iterable[int] = (),
) -> tuple[list[FamilyMember], list[str]]:
    """Split an event's attendees into the reachable and the unreachable.

    Returning both is the point: the UI has to be able to say *sent to Emma,
    Jon has no Pushover key* rather than reporting a bare success while one
    phone stayed silent. A member without a key is not an error — it is the
    default state, and the honest thing is to name it.

    ``occurrence_date`` reads that occurrence's list, its own when it keeps one
    (#360); None reads the series'. ``also`` adds people who are not on it,
    such as the ones a save just took off.
    """
    ids = set(event_attendees.member_ids(db, event_id, occurrence_date)) | set(also)
    if not ids:
        return [], []

    members = (
        db.query(FamilyMember)
        .filter(FamilyMember.id.in_(ids))
        .order_by(FamilyMember.name.asc())
        .all()
    )

    reachable = [m for m in members if (m.pushover_user_key or "").strip()]
    skipped = [m.name for m in members if not (m.pushover_user_key or "").strip()]
    return reachable, skipped


def format_message(event: Event, occurrence, tz: ZoneInfo, now: datetime | None = None) -> str:
    """The body of a push: when, and where if known.

    The day is named relative to when the push goes out (#336): ``Tomorrow
    3:30 PM``, ``All day Saturday``, ``Dec 5 2:00 PM``. A bare weekday read as
    today when a week-ahead reminder arrived on the same weekday, and an
    all-day event was ``All day today`` however early the push went.
    """
    today = (now or now_utc()).astimezone(tz).date()
    if occurrence.all_day:
        if occurrence.start_local_date:
            day = date.fromisoformat(occurrence.start_local_date)
            when = f"All day {relative_day_label(day, today)}"
        else:
            when = "All day"
    else:
        local = occurrence.start.astimezone(tz)
        when = f"{relative_day_label(local.date(), today, capitalized=True)} {display_time(local)}"
    parts = [when]
    if event.location:
        parts.append(f"at {event.location}")
    return " · ".join(parts)


def when_label(occurrence, tz: ZoneInfo) -> str:
    """When an occurrence happens, and for how long, on this server's clock.

    Dates are read from the occurrence's own local dates rather than re-derived
    from the instants, which is what keeps an all-day event off the day before.
    Times are rendered in the install's configured local zone — the same clock
    the calendar screens use — and name that zone, because a bare "5:30 PM" is
    only unambiguous to somebody who already knows which zone the server keeps.

    The dates themselves read the way they do everywhere else in Rally
    (``rally.utils.display``): ``Friday, Aug 14, 2026``.
    """
    if occurrence.all_day:
        dates = display_date_range(occurrence.start_local_date, occurrence.end_local_date)
        return f"{dates} · All day"

    start = occurrence.local_start(tz)
    end = occurrence.local_end(tz)
    zone = start.strftime("%Z") or getattr(tz, "key", "")

    if occurrence.spans_days():
        # Each time needs its own date or the range is a riddle: "Friday, Aug 14
        # – Sunday, Aug 16, 2026 · 5:30 PM – 9:00 AM" does not say which end is
        # which.
        spans = display_dated_times(
            occurrence.start_local_date,
            display_time(start),
            occurrence.end_local_date,
            display_time(end),
        )
        return f"{spans} {zone}".strip()

    day = display_date(occurrence.start_local_date)
    return f"{day} · {display_time_range(start, end)} {zone}".strip()


def change_title(event_title: str, kind: str) -> str:
    """The push title for a change notice: what happened, then to what."""
    return f"{CHANGE_LABELS.get(kind, 'Calendar Update')}: {event_title}"


def attendee_names(db: Session, event_id: int, occurrence_date: str | None = None) -> list[str]:
    """Every attendee's name, in the order they were put on the event.

    All of them, not only the reachable ones: the list describes the event, and
    somebody without a Pushover key is still going to the dentist.
    ``occurrence_date`` reads that occurrence's list, as ``recipients_for_event``.
    """
    ids = event_attendees.member_ids(db, event_id, occurrence_date)
    if not ids:
        return []

    names = {
        member.id: member.name
        for member in db.query(FamilyMember).filter(FamilyMember.id.in_(ids)).all()
    }
    return [names[member_id] for member_id in ids if member_id in names]


def format_change_message(
    event: Event, occurrence, tz: ZoneInfo, *, attendees: Sequence[str]
) -> str:
    """The body of a change notice: when, where, and who it is for.

    One body for everybody, deliberately. The recipients are the event's
    attendees, so a message addressed to no one in particular is still
    addressed to exactly the right people — and it is the same text the family
    can compare notes on rather than four slightly different ones.
    """
    lines = [f"When: {when_label(occurrence, tz)}"]
    if event.location:
        lines.append(f"Where: {event.location}")
    if attendees:
        lines.append(f"Attendees: {', '.join(attendees)}")
    if occurrence.recurring:
        # A sentence rather than a fourth ``Label: value`` line, because it
        # qualifies the whole notice instead of adding another field to it.
        lines.append(f"This event repeats {describe_recurrence(event.rrule)}".rstrip())
    return "\n".join(lines)


def _record(
    db: Session,
    *,
    event_id: int,
    occurrence_date: str,
    member_id: int,
    kind: str,
    status: str,
    detail: str | None = None,
    reminder_key: str = "",
) -> None:
    """Write the send-once row, rewriting a previous failure in place.

    A failed attempt must not consume the dedupe slot, or a brief provider
    outage would permanently swallow the reminder it happened to collide with.
    """
    existing = (
        db.query(EventNotification)
        .filter(
            EventNotification.event_id == event_id,
            EventNotification.occurrence_date == occurrence_date,
            EventNotification.family_member_id == member_id,
            EventNotification.kind == kind,
            EventNotification.reminder_key == reminder_key,
        )
        .first()
    )
    if existing:
        existing.status = status
        existing.detail = detail
        existing.created_at = now_utc()
        return

    db.add(
        EventNotification(
            event_id=event_id,
            occurrence_date=occurrence_date,
            family_member_id=member_id,
            kind=kind,
            reminder_key=reminder_key,
            status=status,
            detail=detail,
        )
    )


def _deliver(
    db: Session,
    members: Sequence[FamilyMember],
    *,
    body: str,
    title: str,
    kind: str,
    event_id: int,
    occurrence_date: str,
    skipped: Sequence[str] = (),
    record: bool = True,
    reminder_key: str = "",
) -> dict:
    """Send one body to several people, recording each outcome.

    The single place a push is attempted, so the reporting, the send-once row,
    the per-member preference filter and the "a failure is data, not an
    exception" rule each exist once.

    ``record=False`` is for a notice about an event that no longer exists: its
    ``event_notifications`` rows were cascaded away with it, and writing a fresh
    one would leave an orphan pointing at a deleted id.

    ``muted`` sits beside ``skipped`` rather than inside it because they are
    different claims: *skipped* is "no Pushover key", *muted* is "asked not to
    hear this one". Collapsing them would make the settings page lie about
    which problem a silent phone has.
    """
    result: dict[str, list] = {"sent": [], "skipped": list(skipped), "failed": [], "muted": []}

    # The audience rule chose these people; the preference can only narrow it.
    members, result["muted"] = notification_prefs.filter_recipients(
        db, members, PREF_KIND.get(kind, notification_prefs.EVENT_REMINDER)
    )
    if not members:
        return result

    token = app_token(db)
    if not token:
        # Not an error worth failing a request over: the family simply has not
        # configured Pushover yet, and every attendee is unreachable for the
        # same reason.
        result["skipped"] = sorted(result["skipped"] + [m.name for m in members])
        result["error"] = "No Pushover application token configured"
        return result

    for member in members:
        try:
            send_pushover(
                token,
                member.pushover_user_key.strip(),
                body,
                title=title,
                device=(member.pushover_device or "").strip() or None,
            )
        except PushoverError as exc:
            print(f"  Pushover failed for {member.name}: {exc}")
            if record:
                _record(
                    db,
                    event_id=event_id,
                    occurrence_date=occurrence_date,
                    member_id=member.id,
                    kind=kind,
                    status="failed",
                    detail=str(exc)[:200],
                    reminder_key=reminder_key,
                )
            result["failed"].append(member.name)
        else:
            if record:
                _record(
                    db,
                    event_id=event_id,
                    occurrence_date=occurrence_date,
                    member_id=member.id,
                    kind=kind,
                    status="sent",
                    reminder_key=reminder_key,
                )
            result["sent"].append(member.name)

    db.commit()
    return result


def notify_occurrence(
    db: Session,
    event: Event,
    occurrence,
    *,
    kind: str,
    tz: ZoneInfo,
    message: str | None = None,
    reminder_key: str = "",
    now: datetime | None = None,
) -> dict:
    """Push one occurrence to its attendees, recording each outcome.

    Returns ``{"sent": [...], "skipped": [...], "failed": [...], "muted": [...]}``
    with names, never raising. An attendee who turned this kind off is reported
    as *muted* — named, not silently dropped.
    """
    reachable, skipped = recipients_for_event(db, event.id, occurrence.occurrence_date)
    return _deliver(
        db,
        reachable,
        body=message or format_message(event, occurrence, tz, now),
        title=event.title,
        kind=kind,
        event_id=event.id,
        occurrence_date=occurrence.occurrence_date or occurrence.start_local_date,
        skipped=skipped,
        reminder_key=reminder_key,
    )


def _expand(db: Session, event: Event, window_start: datetime, window_end: datetime, tz: ZoneInfo):
    overrides = db.query(EventOverride).filter(EventOverride.event_id == event.id).all()
    return expand_event(
        event,
        overrides=overrides,
        window_start=window_start,
        window_end=window_end,
        local_tz=tz,
    )


def change_occurrence(
    db: Session,
    event: Event,
    *,
    tz: ZoneInfo,
    occurrence_date: str | None = None,
    now: datetime | None = None,
):
    """The occurrence a change notice should describe, or ``None``.

    An edit scoped to one occurrence is about *that* one, so a named date wins.
    Otherwise the next occurrence that has not finished yet is the one people
    need to know about — "the dentist moved" means the next dentist. A series
    whose occurrences are all in the past falls back to the most recent, which
    is better than a notice that names no date at all.

    Without a named date the notice goes to the series' attendees, so an
    occurrence that keeps its own list (#360) is passed over while another
    will do: its date beside the series' names would describe nobody's day.
    """
    now = (now or now_utc()).astimezone(UTC)

    if occurrence_date:
        try:
            target = date.fromisoformat(occurrence_date)
        except ValueError:
            target = None
        if target is not None:
            slack = timedelta(days=CHANGE_DATE_SLACK_DAYS)
            # A wide window and a match on identity, rather than a one-day
            # window: an override can move an occurrence clean off its own date,
            # and the moved instance is the one being asked about.
            found = [
                occurrence
                for occurrence in _expand(
                    db,
                    event,
                    datetime.combine(target, datetime.min.time(), tzinfo=UTC) - slack,
                    datetime.combine(target, datetime.max.time(), tzinfo=UTC) + slack,
                    tz,
                )
                if occurrence.occurrence_date == occurrence_date
            ]
            if found:
                return found[0]

    own = {
        override.occurrence_date
        for override in db.query(EventOverride).filter(
            EventOverride.event_id == event.id, EventOverride.own_attendees.is_(True)
        )
    }

    def series_first(found):
        return next((o for o in found if o.occurrence_date not in own), found[0])

    window = timedelta(days=CHANGE_WINDOW_DAYS)
    upcoming = [o for o in _expand(db, event, now, now + window, tz) if o.end >= now]
    if upcoming:
        return series_first(upcoming)

    past = _expand(db, event, now - window, now, tz)
    return series_first(past[::-1]) if past else None


@dataclass
class ChangeNotice:
    """A change notice worked out in full before the change lands.

    Deletion is why this is a two-step. A delete destroys the very things the
    message is made of — the occurrence, the attendee list, sometimes the event
    row itself — so the text and the recipients have to be resolved *first* and
    delivered *after*, once the change is safely committed. Additions and edits
    do not need the split, but they take the same path rather than growing a
    second one.
    """

    title: str
    body: str
    kind: str
    event_id: int
    occurrence_date: str
    members: list[FamilyMember] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    record: bool = True


def plan_change_notice(
    db: Session,
    event: Event,
    *,
    kind: str,
    occurrence_date: str | None = None,
    now: datetime | None = None,
    record: bool = True,
    removed: Iterable[int] = (),
    series_list: bool = False,
) -> ChangeNotice | None:
    """Work out what to say about a change, and to whom, before making it.

    Returns ``None`` when there is nothing truthful to say — no occurrence to
    describe — rather than a notice with a hole in it. Never raises: this runs
    inside a write request, and the calendar edit is what the user asked for.

    A change scoped to one occurrence (``occurrence_date``) goes to that
    occurrence's attendees; any other goes to the series' (#360), as does
    one with ``series_list`` (deleting from a date on). ``removed`` is the
    people the change took off it, who are told too, though the ``Attendees``
    line no longer names them.
    """
    try:
        tz = ZoneInfo(local_timezone_name(db))
        occurrence = change_occurrence(db, event, tz=tz, occurrence_date=occurrence_date, now=now)
        if occurrence is None:
            return None

        audience = None if series_list else occurrence_date
        reachable, skipped = recipients_for_event(db, event.id, audience, also=removed)
        return ChangeNotice(
            title=change_title(event.title, kind),
            body=format_change_message(
                event, occurrence, tz, attendees=attendee_names(db, event.id, audience)
            ),
            kind=kind,
            event_id=event.id,
            occurrence_date=occurrence.occurrence_date or occurrence.start_local_date,
            members=list(reachable),
            skipped=list(skipped),
            record=record,
        )
    except Exception as exc:  # pragma: no cover - defensive
        print(f"Event {kind} notice could not be prepared: {exc}")
        return None


def send_change_notice(db: Session, notice: ChangeNotice | None) -> dict:
    """Deliver a planned notice. A no-op on ``None``, and never raises."""
    if notice is None:
        return {"sent": [], "skipped": [], "failed": [], "muted": []}

    try:
        return _deliver(
            db,
            notice.members,
            body=notice.body,
            title=notice.title,
            kind=notice.kind,
            event_id=notice.event_id,
            occurrence_date=notice.occurrence_date,
            skipped=notice.skipped,
            record=notice.record,
        )
    except Exception as exc:  # pragma: no cover - defensive
        print(f"Event {notice.kind} notification failed: {exc}")
        return {"sent": [], "skipped": [], "failed": [], "muted": [], "error": str(exc)}


def notify_event_change(
    db: Session,
    event: Event,
    *,
    kind: str,
    occurrence_date: str | None = None,
    now: datetime | None = None,
    removed: Iterable[int] = (),
) -> dict:
    """Tell an event's attendees it was added or changed, in one call.

    For the paths where the event survives the write. The one thing that has
    to be captured ahead of it is who the write took off, which the caller
    hands in as ``removed``. A deletion plans and sends separately.
    """
    return send_change_notice(
        db,
        plan_change_notice(
            db, event, kind=kind, occurrence_date=occurrence_date, now=now, removed=removed
        ),
    )


def _already_sent(
    db: Session, event_id: int, occurrence_date: str, member_ids: list[int], reminder_key: str
) -> bool:
    """Whether every reachable attendee already has this reminder, successfully."""
    if not member_ids:
        return True
    sent = {
        row.family_member_id
        for row in db.query(EventNotification)
        .filter(
            EventNotification.event_id == event_id,
            EventNotification.occurrence_date == occurrence_date,
            EventNotification.kind == KIND_REMINDER,
            EventNotification.reminder_key == reminder_key,
            EventNotification.status == "sent",
        )
        .all()
    }
    return all(member_id in sent for member_id in member_ids)


def check_due_reminders(db: Session, now: datetime | None = None) -> int:
    """Send every reminder whose moment has arrived. Returns the count sent.

    Pure over the database plus a clock, so the whole behavior is testable
    without a scheduler: the caller decides what "now" is. An occurrence can
    have several reminders (#336); each one is due on its own, and the
    send-once record is keyed on which reminder it was.
    """
    now = (now or now_utc()).astimezone(UTC)
    tz = ZoneInfo(local_timezone_name(db))

    event_ids = event_reminders.event_ids_with_reminders(db)
    if not event_ids:
        return 0
    events = db.query(Event).filter(Event.id.in_(event_ids)).all()
    series, own, owning = event_reminders.for_occurrences(db, event_ids)
    # Who each occurrence reaches is its own list when it keeps one (#360).
    people, own_people, owning_people = event_attendees.for_occurrences(db, event_ids)
    reachable_ids = {
        member.id
        for member in db.query(FamilyMember).all()
        if (member.pushover_user_key or "").strip()
    }

    calendars = {calendar.id: calendar for calendar in db.query(Calendar).all()}
    sent_count = 0

    # Reminders point backwards from a start, so the scan window runs from now
    # to the furthest lead time ahead, plus the grace period behind.
    window_start = now - timedelta(minutes=REMINDER_GRACE_MINUTES + 1)
    window_end = now + timedelta(minutes=MAX_LEAD_MINUTES)

    for event in events:
        # Everybody any occurrence of this event could reach: the series' list
        # and every occurrence's own.
        candidates = set(people.get(event.id, []))
        for (event_id, _date), ids in own_people.items():
            if event_id == event.id:
                candidates.update(ids)
        reachable = (
            db.query(FamilyMember).filter(FamilyMember.id.in_(candidates & reachable_ids)).all()
        )
        # Narrow to the attendees who still want reminders *before* the
        # send-once check. Counting a muted attendee as outstanding would leave
        # the occurrence permanently "not yet sent", and the scan would rebuild
        # its expansion every minute for a push nobody is going to receive.
        wanting, _muted = notification_prefs.filter_recipients(
            db, reachable, notification_prefs.EVENT_REMINDER
        )
        if not wanting:
            continue
        wanting_ids = {member.id for member in wanting}

        overrides = db.query(EventOverride).filter(EventOverride.event_id == event.id).all()
        calendar = calendars.get(event.calendar_id)
        occurrences = expand_event(
            event,
            overrides=overrides,
            window_start=window_start,
            window_end=window_end,
            local_tz=tz,
            calendar_label=calendar.label if calendar else "Rally",
        )

        for occurrence in occurrences:
            occurrence_date = occurrence.occurrence_date or occurrence.start_local_date
            attending, _own_list = event_attendees.resolve(
                people, own_people, owning_people, event.id, occurrence.occurrence_date
            )
            member_ids = [member_id for member_id in attending if member_id in wanting_ids]
            if not member_ids:
                continue
            reminders, _own = event_reminders.resolve(
                series,
                own,
                owning,
                event.id,
                occurrence.occurrence_date,
                all_day=occurrence.all_day,
            )
            for reminder in reminders:
                due_at = reminder.due_at(occurrence, tz)
                if due_at is None or due_at > now:
                    continue
                if due_at < now - timedelta(minutes=REMINDER_GRACE_MINUTES):
                    continue
                if _already_sent(db, event.id, occurrence_date, member_ids, reminder.key):
                    continue
                outcome = notify_occurrence(
                    db,
                    event,
                    occurrence,
                    kind=KIND_REMINDER,
                    tz=tz,
                    reminder_key=reminder.key,
                    now=now,
                )
                sent_count += len(outcome["sent"])

    return sent_count


def purge_old_notifications(db: Session, today_local: str) -> int:
    """Drop notification records older than the retention window."""
    cutoff = (
        (datetime.fromisoformat(today_local) - timedelta(days=NOTIFICATION_RETENTION_DAYS))
        .date()
        .isoformat()
    )
    deleted = (
        db.query(EventNotification)
        .filter(EventNotification.occurrence_date < cutoff)
        .delete(synchronize_session=False)
    )
    if deleted:
        db.commit()
    return deleted


def run_due_reminders_once_per_minute(db: Session, now: datetime | None = None) -> int:
    """Opportunistic hook for the API, gated to at most one pass a minute.

    The 4 AM container job lives in ``entrypoint.sh`` and only runs under
    Docker, so a ``dev``-served instance would otherwise never send a reminder
    at all. Same reasoning as the shopping list's retention purge, and the same
    mechanism: a settings row as the gate.
    """
    now = (now or now_utc()).astimezone(UTC)
    stamp = now.strftime("%Y-%m-%dT%H:%M")

    row = db.query(Setting).filter(Setting.key == _LAST_CHECK_KEY).first()
    if row and row.value == stamp:
        return 0

    if row:
        row.value = stamp
    else:
        db.add(Setting(key=_LAST_CHECK_KEY, value=stamp))
    db.commit()

    try:
        return check_due_reminders(db, now)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"Reminder check failed: {exc}")
        return 0


def main() -> int:
    """Run one notification pass. Entry point for the container's minute loop.

    Four jobs share this loop rather than each growing a scheduler:

    - Event reminders, which need minute resolution.
    - The preparedness refresh digest, which needs day resolution but has to be
      checked often enough to catch its configured send time. It gates itself
      on a settings row, so calling it every minute costs one indexed read.
    - Shopping list additions, which need minute resolution for the opposite
      reason: the settle window is what turns nine adds into one push, and it
      can only expire between passes.
    - Medication reminders, due at a dose's own minute.

    A failure in any of them is logged and does not stop the others.
    """
    from rally.database import SessionLocal
    from rally.medications import send_due_reminders as send_medication_reminders
    from rally.preparedness import run_daily_digest
    from rally.shopping_notifications import scan_once as scan_shopping_additions

    db = SessionLocal()
    sent = 0
    failed = False
    try:
        # Keep the calendar cache warm. This is the reliable path; the API also
        # syncs opportunistically so a dev instance is not left behind. Both
        # gate on the configured interval, so calling this every minute costs
        # one indexed read on all but one pass in five.
        try:
            from zoneinfo import ZoneInfo

            from rally.calendars import cache as calendar_cache
            from rally.utils.settings import local_timezone_name

            summary = calendar_cache.sync_if_stale(db, ZoneInfo(local_timezone_name(db)))
            if summary and (summary["synced"] or summary["failed"]):
                line = (
                    f"Calendar sync: {summary['synced']} updated, "
                    f"{summary['unchanged']} unchanged, {summary['failed']} failed"
                )
                # Worth its own word in the log: a rate-limited feed is not
                # broken, and it is the one failure that stops being retried
                # next pass, so a silent one looks like a feed that vanished.
                if summary.get("rate_limited"):
                    line += f" ({summary['rate_limited']} rate limited, backing off)"
                print(line)
        except Exception as exc:  # pragma: no cover - the loop must not die
            print(f"Calendar sync failed: {exc}")

        try:
            sent = check_due_reminders(db)
        except Exception as exc:  # pragma: no cover - the loop must not die
            print(f"Reminder check failed: {exc}")
            failed = True

        try:
            digest = run_daily_digest(db)
            if digest.sent:
                print(f"Sent preparedness digest for {digest.count} item(s)")
        except Exception as exc:  # pragma: no cover - the loop must not die
            print(f"Preparedness digest failed: {exc}")
            failed = True

        try:
            additions = scan_shopping_additions(db)
            if additions.sent:
                print(
                    f"Announced {additions.count} shopping list addition(s) to "
                    f"{', '.join(additions.sent_to)}"
                )
        except Exception as exc:  # pragma: no cover - the loop must not die
            print(f"Shopping list notification failed: {exc}")
            failed = True

        try:
            doses = send_medication_reminders(db)
            if doses:
                # A count only: the container's log is no place for health data.
                print(f"Sent {doses} medication reminder(s)")
        except Exception as exc:  # pragma: no cover - the loop must not die
            print(f"Medication reminders failed: {exc}")
            failed = True
    finally:
        db.close()

    if sent:
        print(f"Sent {sent} reminder(s)")
    return 1 if failed else 0


if __name__ == "__main__":
    import sys

    sys.exit(main())
