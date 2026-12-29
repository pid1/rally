"""Deleting a family member, and what they leave on the calendar (#361).

A member owns calendars and is on events. Deleting them settles both:

- **Each calendar they own** gets an answer: ``delete`` (it goes, with every
  event on it), ``move`` (a Rally calendar's events move to another member's
  Rally calendar, then it goes) or ``give`` (another member owns it; its name
  and events stay).
- **The events only they are on** can be deleted (``solo``). An event counts
  when it has an occurrence from today on with the member on it, and only
  they are on its upcoming occurrences; acting on it deletes the whole series.
- **Every attendee row of theirs goes**, past dates included, so every event
  keeps at least one attendee who exists: a list it leaves with nobody gets
  its calendar's owner. (A member's id is never reused, #379, so a row left
  behind would name nobody rather than somebody new.)

The member also comes off what grants access (#380), so nothing is left naming nobody:
every connection they authorized loses them (an enabled one is disabled
first), their OAuth sign-ins keep only their email, and they leave the
access-alert list. ``plan`` lists those connections, and whether they are the
last alert recipient, so the page can say so before anything changes. Every
connection that acts for them (#378) is disabled and set to act for
Everyone; the page names those itself, from ``GET /api/connections``, so
their names stay out of the delete question MCP can read.

The medications only they take go with them, every dose they took is deleted,
shared medications lose them (never becoming Anyone's), and they stop being
reminded about anybody else's.

Deleting events takes their packing lists off days. A day nobody else uses is
the #313 question, asked once for the whole delete (``ReleaseNeeded``) until
``release`` answers it.

Nothing here sends a notice: one per event, many times over, says nothing.
Each connection the delete disables or takes off them is an access alert,
though, sent by the caller after its commit (``Removed.changed_connections``).

``delete_event_rows`` and ``delete_calendar`` are also the one way a whole
event or a Rally calendar is deleted elsewhere (``DELETE /api/events/{id}``,
``DELETE /api/calendars/{id}``), so an event's reminders and packing list
links never outlive it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.orm import Session

from rally import connections, medications, member_prefs, notification_prefs, packing_lists
from rally.audit import alerts
from rally.calendars import attendees as event_attendees
from rally.calendars import reminders as event_reminders
from rally.calendars.cache import cache_window
from rally.calendars.native import collect_native
from rally.calendars.occurrence import resolve_local
from rally.models import (
    Calendar,
    CalendarCache,
    Event,
    EventAttendee,
    EventNotification,
    EventOverride,
    FamilyMember,
)

DELETE = "delete"
MOVE = "move"
GIVE = "give"

NATIVE = "native"


class Refused(Exception):
    """An answer that cannot be carried out. The message is the reason, in
    words the page can show."""


@dataclass(frozen=True)
class CalendarAnswer:
    action: str
    target: int | None = None


def parse_answers(raw: Iterable[str]) -> dict[int, CalendarAnswer]:
    """``<calendar id>:delete``, ``<calendar id>:move:<calendar id>`` or
    ``<calendar id>:give:<member id>``, one per calendar."""
    answers: dict[int, CalendarAnswer] = {}
    for value in raw:
        parts = value.split(":")
        try:
            calendar_id = int(parts[0])
            if parts[1:] == [DELETE]:
                answer = CalendarAnswer(DELETE)
            elif len(parts) == 3 and parts[1] in (MOVE, GIVE):
                answer = CalendarAnswer(parts[1], int(parts[2]))
            else:
                raise ValueError
        except IndexError, ValueError:
            raise Refused(f'"{value}" is not an answer for a calendar.') from None
        if calendar_id in answers:
            raise Refused("Each calendar takes one answer.")
        answers[calendar_id] = answer
    return answers


# --- Deleting events and calendars ------------------------------------------


def delete_event_rows(db: Session, event: Event, today: date, release: str | None) -> None:
    """Delete a whole event and everything kept for it. Does not commit.

    SQLite does not enforce the references, so the cascade is by hand. Its
    packing lists come off every day from today on; a day nobody else uses is
    ``ReleaseNeeded`` until ``release`` answers (past days stay).
    """
    event_attendees.delete(db, event.id)
    db.query(EventOverride).filter(EventOverride.event_id == event.id).delete(
        synchronize_session=False
    )
    db.query(EventNotification).filter(EventNotification.event_id == event.id).delete(
        synchronize_session=False
    )
    event_reminders.delete(db, event.id)
    packing_lists.release_event_packing_lists(db, event.id, today, release=release)
    db.delete(event)
    db.flush()


def delete_events(db: Session, events: list[Event], today: date, release: str | None) -> None:
    """Delete several whole events, asking about their packing lists once.

    One at a time, a day two of them share is only a question at the second,
    after the first is gone; so the question is asked up front for them all.
    """
    asked = packing_lists.releases_for_events(db, [event.id for event in events], today)
    if asked and release is None:
        raise packing_lists.ReleaseNeeded(asked)
    for event in events:
        # With nothing asked every day keeps another event, so either answer
        # leaves it there.
        delete_event_rows(db, event, today, release or packing_lists.RELEASE_KEEP)


def calendar_events(db: Session, calendar_id: int) -> list[Event]:
    return db.query(Event).filter(Event.calendar_id == calendar_id).order_by(Event.id).all()


def delete_calendar(db: Session, calendar: Calendar, today: date, release: str | None) -> None:
    """Delete a calendar, and a Rally calendar's events with it. Does not commit."""
    if (calendar.cal_type or "ics") == NATIVE:
        delete_events(db, calendar_events(db, calendar.id), today, release)
    _forget_calendar(db, calendar)


def _forget_calendar(db: Session, calendar: Calendar) -> None:
    """The calendar row and what points at it by a plain integer."""
    # An occurrence moved onto it reads from its series' calendar again, which
    # is how a missing one already reads; clearing it keeps a later calendar
    # that takes the id from picking it up.
    db.query(EventOverride).filter(EventOverride.calendar_id == calendar.id).update(
        {EventOverride.calendar_id: None}, synchronize_session=False
    )
    # The cache row is keyed by a plain integer, not a foreign key, so nothing
    # removes it for us. Leaving it behind froze `fetched_at` at the moment of
    # deletion, and both the freshness banner and the staleness check counted
    # that row forever after.
    db.query(CalendarCache).filter(CalendarCache.calendar_id == calendar.id).delete(
        synchronize_session=False
    )
    db.delete(calendar)
    db.flush()


def calendar_releases(db: Session, calendar: Calendar, today: date) -> list[dict]:
    """The days deleting this calendar would take a list off, nobody else using them."""
    if (calendar.cal_type or "ics") != NATIVE:
        return []
    return packing_lists.releases_for_events(
        db, [event.id for event in calendar_events(db, calendar.id)], today
    )


def release_question(releases: list[dict]) -> dict:
    """The packing list question for a delete of many events (#361), counting
    the lists rather than naming them: ``count`` is how many would come off a
    day nobody else uses, and ``0`` asks nothing."""
    count = len(releases)
    if not count:
        return {"count": 0, "message": "", "keep_label": "", "remove_label": ""}
    lists = "1 packing list" if count == 1 else f"{count} packing lists"
    where = "its day" if count == 1 else "their days"
    return {
        "count": count,
        "message": f"This takes {lists} off {where}.",
        **packing_lists.release_count_labels(count),
    }


# --- What a member is on -----------------------------------------------------


def _upcoming_attendees(db: Session, tz: ZoneInfo, today: date) -> dict[int, set[int]]:
    """Every Rally event with an occurrence from today on, and everyone on
    those occurrences, by member id.

    Repeating events are read as far ahead as the calendar cache (a year), so
    a series with no end stops there; one-time events wherever they fall,
    since each is a single row.
    """
    _, end_day = cache_window(tz)
    start = resolve_local(datetime.combine(today, time.min), tz)
    end = resolve_local(datetime.combine(end_day, time.min), tz)
    occurrences = collect_native(db, window_start=start, window_end=end, local_tz=tz)
    later = [
        row.id
        for row in db.query(Event.id)
        .filter(or_(Event.rrule.is_(None), Event.rrule == ""))
        .filter(Event.start_date >= end_day.isoformat())
        .all()
    ]
    if later:
        occurrences += collect_native(
            db,
            window_start=end,
            window_end=end + timedelta(days=366 * 100),
            local_tz=tz,
            event_ids=later,
        )

    people: dict[int, set[int]] = {}
    for occurrence in occurrences:
        if occurrence.event_id is None or occurrence.end_local_date < today.isoformat():
            continue
        people.setdefault(occurrence.event_id, set()).update(occurrence.attendee_ids)
    return people


def _external_event_count(db: Session, calendar: Calendar, today: date) -> int:
    """Distinct events in a feed's cache with an occurrence from today on."""
    row = db.query(CalendarCache).filter(CalendarCache.calendar_id == calendar.id).first()
    if row is None:
        return 0
    today_iso = today.isoformat()
    return len(
        {
            raw.get("uid")
            for raw in row.occurrences or []
            if (raw.get("end_local_date") or "") >= today_iso
        }
    )


# --- The plan ----------------------------------------------------------------


@dataclass
class Plan:
    """What deleting a member would do, given the answers so far."""

    calendars: list[dict] = field(default_factory=list)
    solo_event_ids: list[int] = field(default_factory=list)
    doomed_event_ids: list[int] = field(default_factory=list)
    releases: list[dict] = field(default_factory=list)
    # Every non-revoked connection they authorized (``id``, ``name``,
    # ``auth_method``, ``status``), and whether nobody else gets access alerts.
    connections: list[dict] = field(default_factory=list)
    last_alert_recipient: bool = False


@dataclass
class Removed:
    """What a delete did that its caller acts on after the commit."""

    changed_connections: list[connections.MemberChange] = field(default_factory=list)


def owned_calendars(db: Session, member_id: int) -> list[Calendar]:
    return (
        db.query(Calendar)
        .filter(Calendar.family_member_id == member_id)
        .order_by(Calendar.label.asc(), Calendar.id.asc())
        .all()
    )


def plan(
    db: Session,
    member: FamilyMember,
    answers: dict[int, CalendarAnswer],
    *,
    solo: bool,
    tz: ZoneInfo,
    today: date,
) -> Plan:
    """Count what the answers so far would do. An unanswered calendar is
    counted as staying, which is what every answer but ``delete`` does to the
    events on it."""
    calendars = owned_calendars(db, member.id)
    people = _upcoming_attendees(db, tz, today)
    upcoming_ids = list(people)
    event_calendar = {
        row.id: row.calendar_id
        for row in db.query(Event.id, Event.calendar_id).filter(Event.id.in_(upcoming_ids)).all()
    }

    result = Plan()
    deleted = {calendar_id for calendar_id, answer in answers.items() if answer.action == DELETE}
    doomed: list[int] = []
    for calendar in calendars:
        if (calendar.cal_type or "ics") == NATIVE:
            count = sum(1 for cal_id in event_calendar.values() if cal_id == calendar.id)
            if calendar.id in deleted:
                doomed += [event.id for event in calendar_events(db, calendar.id)]
        else:
            count = _external_event_count(db, calendar, today)
        result.calendars.append(
            {
                "id": calendar.id,
                "label": calendar.label,
                "cal_type": calendar.cal_type or "ics",
                "event_count": count,
            }
        )

    result.solo_event_ids = sorted(
        event_id
        for event_id, ids in people.items()
        if ids == {member.id} and event_calendar.get(event_id) not in deleted
    )
    if solo:
        doomed += result.solo_event_ids
    result.doomed_event_ids = list(dict.fromkeys(doomed))
    result.releases = packing_lists.releases_for_events(db, result.doomed_event_ids, today)
    result.connections = [
        {"id": conn.id, "name": conn.name, "auth_method": conn.auth_method, "status": conn.status}
        for conn in connections.authorized_by_member(db, member.id)
    ]
    result.last_alert_recipient = alerts.is_last_recipient(db, member.id)
    return result


def check_answers(db: Session, member: FamilyMember, answers: dict[int, CalendarAnswer]) -> None:
    """Refuse answers that are missing, or that cannot be carried out."""
    calendars = {calendar.id: calendar for calendar in owned_calendars(db, member.id)}
    for calendar_id in answers:
        if calendar_id not in calendars:
            raise Refused(f"{member.name} doesn't own a calendar with id {calendar_id}.")
    for calendar in calendars.values():
        answer = answers.get(calendar.id)
        if answer is None:
            raise Refused(f'Choose what happens to "{calendar.label}".')
        if answer.action == MOVE:
            if (calendar.cal_type or "ics") != NATIVE:
                raise Refused(f'"{calendar.label}" is a feed, so its events can\'t be moved.')
            target = db.query(Calendar).filter(Calendar.id == answer.target).first()
            if (
                target is None
                or (target.cal_type or "ics") != NATIVE
                or target.family_member_id == member.id
            ):
                raise Refused(
                    f"Move \"{calendar.label}\"'s events to another family member's Rally calendar."
                )
        elif answer.action == GIVE:
            target = db.query(FamilyMember).filter(FamilyMember.id == answer.target).first()
            if target is None or target.id == member.id:
                raise Refused(f'Give "{calendar.label}" to another family member.')


def delete_member(
    db: Session,
    member: FamilyMember,
    answers: dict[int, CalendarAnswer],
    *,
    solo: bool,
    release: str | None,
    tz: ZoneInfo,
    today: date,
) -> Removed:
    """Carry the answers out and delete the member. Does not commit.

    Raises ``Refused`` for a missing or impossible answer and
    ``packing_lists.ReleaseNeeded`` while the packing list question is
    unanswered, both before anything is written. The connections it changed
    come back in ``Removed``, for their alerts once the caller has committed.
    """
    check_answers(db, member, answers)
    planned = plan(db, member, answers, solo=solo, tz=tz, today=today)
    if planned.releases and release is None:
        raise packing_lists.ReleaseNeeded(planned.releases)
    release = release or packing_lists.RELEASE_KEEP

    doomed = db.query(Event).filter(Event.id.in_(planned.doomed_event_ids)).order_by(Event.id).all()
    delete_events(db, doomed, today, release)

    for calendar in owned_calendars(db, member.id):
        answer = answers[calendar.id]
        if answer.action == GIVE:
            calendar.family_member_id = answer.target
        elif answer.action == MOVE:
            db.query(Event).filter(Event.calendar_id == calendar.id).update(
                {Event.calendar_id: answer.target}, synchronize_session=False
            )
            db.query(EventOverride).filter(EventOverride.calendar_id == calendar.id).update(
                {EventOverride.calendar_id: answer.target}, synchronize_session=False
            )
            _forget_calendar(db, calendar)
        else:
            # Its events went with the rest above.
            _forget_calendar(db, calendar)
    db.flush()

    _take_off_events(db, member.id)

    notification_prefs.delete_preferences(db, member.id)
    member_prefs.delete_member_preferences(db, member.id)
    packing_lists.clear_member(db, member.id)
    medications.clear_member(db, member.id)
    removed = Removed(changed_connections=connections.clear_member(db, member))
    alerts.remove_recipient(db, member.id)
    db.delete(member)
    db.flush()
    return removed


def _take_off_events(db: Session, member_id: int) -> None:
    """Delete every attendee row of the member's, and give a list it leaves
    with nobody its calendar's owner."""
    rows = db.query(EventAttendee).filter(EventAttendee.family_member_id == member_id).all()
    lists = {(row.event_id, row.occurrence_date) for row in rows}
    for row in rows:
        db.delete(row)
    db.flush()

    for event_id, occurrence_date in sorted(lists, key=lambda pair: (pair[0], pair[1] or "")):
        event = db.query(Event).filter(Event.id == event_id).first()
        if event is None:
            continue
        override = None
        if occurrence_date is not None:
            override = (
                db.query(EventOverride)
                .filter(
                    EventOverride.event_id == event_id,
                    EventOverride.occurrence_date == occurrence_date,
                )
                .first()
            )
            # Rows on a date that keeps no list of its own are read by nothing.
            if override is None or not override.own_attendees:
                continue
        if event_attendees.member_ids(db, event_id, occurrence_date):
            continue
        owner = _owner(db, override.calendar_id if override else None) or _owner(
            db, event.calendar_id
        )
        if owner is not None and owner != member_id:
            event_attendees.set_attendees(db, event_id, occurrence_date, [owner])
    db.flush()


def _owner(db: Session, calendar_id: int | None) -> int | None:
    if calendar_id is None:
        return None
    calendar = db.query(Calendar).filter(Calendar.id == calendar_id).first()
    return calendar.family_member_id if calendar is not None else None
