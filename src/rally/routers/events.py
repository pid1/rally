"""Calendar events API.

Two shapes travel through here and they are deliberately different:

- an **event** is the stored rule (`GET /api/events/{id}`), which is what the
  edit form reads;
- an **occurrence** is one dated instance of it (`GET /api/events`), which is
  what every view renders.

Collapsing the two is how an edit gets applied to the wrong thing, so nothing
in this module returns one where the other is meant.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from rally import connections, member_removal, packing_lists
from rally.calendars import (
    Occurrence,
    RecurrenceError,
    collect_native,
    collect_occurrences,
    dates_covered,
    expand_event,
    series_end_date,
    validate_rrule,
)
from rally.calendars import attendees as event_attendees
from rally.calendars import cache as calendar_cache
from rally.calendars import reminders as event_reminders
from rally.calendars.describe import describe_recurrence
from rally.calendars.inputs import EventTimeError, local_form_values, resolve_event_times
from rally.calendars.search import search_occurrences
from rally.database import get_db
from rally.models import (
    Calendar,
    Event,
    EventOverride,
    EventPackingList,
    FamilyMember,
    PackingListTemplate,
)
from rally.notifications import (
    KIND_CREATED,
    KIND_DELETED,
    KIND_MANUAL,
    KIND_UPDATED,
    notify_event_change,
    notify_occurrence,
    plan_change_notice,
    run_due_reminders_once_per_minute,
    send_change_notice,
)
from rally.schemas import (
    RESET_PARTS,
    UNSET,
    EventCreate,
    EventNotifyRequest,
    EventNotifyResponse,
    EventOverrideResponse,
    EventPackingListResponse,
    EventResetRequest,
    EventResponse,
    EventSearchPage,
    EventUpdate,
    OccurrencePackingList,
    OccurrencePage,
    OccurrenceResponse,
    RecurrenceDescribeRequest,
    RecurrenceDescribeResponse,
    ReminderResponse,
    ReminderSpec,
)
from rally.utils.display import display_date, display_time
from rally.utils.settings import local_timezone_name, today_local_str
from rally.utils.timezone import now_utc, today_local

router = APIRouter(prefix="/api/events", tags=["events"])

# A year at a time is plenty for a month grid or an agenda, and it bounds the
# work an unbounded recurrence can be asked to do in one request.
MAX_WINDOW_DAYS = 366

SCOPE_THIS = "this"
SCOPE_FOLLOWING = "following"
SCOPE_ALL = "all"
SCOPES = (SCOPE_THIS, SCOPE_FOLLOWING, SCOPE_ALL)


# --- Helpers ---------------------------------------------------------------


def _tz(db: Session) -> ZoneInfo:
    return ZoneInfo(local_timezone_name(db))


def _default_native_calendar(db: Session) -> Calendar:
    """The calendar a new event lands on when the client did not pick one.

    Creating one on demand keeps the API usable on a fresh install: the
    migration seeds a native calendar per existing family member, but a family
    that has not added anybody yet still needs somewhere to put an event.
    """
    calendar = (
        db.query(Calendar).filter(Calendar.cal_type == "native").order_by(Calendar.id.asc()).first()
    )
    if calendar:
        return calendar

    member = db.query(FamilyMember).order_by(FamilyMember.id.asc()).first()
    calendar = Calendar(
        label=f"{member.name}'s Calendar" if member else "Family Calendar",
        url="",
        family_member_id=member.id if member else 0,
        cal_type="native",
    )
    db.add(calendar)
    db.commit()
    db.refresh(calendar)
    return calendar


def _require_native_calendar(db: Session, calendar_id: int | None) -> Calendar | None:
    """Resolve a client-supplied ``calendar_id``, or refuse it.

    ``None`` means "not supplied" and is the caller's problem, not an error.
    Anything else has to be a native calendar: an event written onto an
    external or missing one is not merely mislabeled, it **disappears**.
    ``sources.py`` expands only the calendars it found with
    ``cal_type == 'native'``, so the row survives in the database and still
    loads in the edit form while showing up on no grid, no agenda and under no
    filter — with a successful save behind it. Every write path that accepts
    the field goes through here for that reason.
    """
    if calendar_id is None:
        return None
    calendar = (
        db.query(Calendar).filter(Calendar.id == calendar_id, Calendar.cal_type == "native").first()
    )
    if calendar is None:
        raise HTTPException(status_code=422, detail="Unknown native calendar")
    return calendar


def _required_attendees(db: Session, member_ids: list[int] | None) -> list[int] | None:
    """A write's attendees, or ``None`` to leave them alone (#360).

    Every event needs at least one: a list with nobody on it, or nobody who is
    a family member, is a ``422`` in the words the form shows under the field.
    """
    if member_ids is None:
        return None
    valid = event_attendees.valid_ids(db, member_ids)
    if not valid:
        raise HTTPException(status_code=422, detail=event_attendees.AT_LEAST_ONE)
    return valid


def _calendar_owner_ids(db: Session, calendar: Calendar) -> list[int]:
    """The calendar's owner, as the attendee list of an event that named nobody."""
    return event_attendees.valid_ids(db, [calendar.family_member_id])


def _overrides(db: Session, event_id: int) -> list[EventOverride]:
    return (
        db.query(EventOverride)
        .filter(EventOverride.event_id == event_id)
        .order_by(EventOverride.occurrence_date.asc())
        .all()
    )


def _event_response(db: Session, event: Event) -> EventResponse:
    tz = ZoneInfo(event.tzid) if event.tzid else _tz(db)
    start, end = local_form_values(event, tz)
    return EventResponse(
        id=event.id,
        calendar_id=event.calendar_id,
        uid=event.uid,
        title=event.title,
        description=event.description,
        location=event.location,
        all_day=bool(event.all_day),
        start=start,
        end=end,
        start_date=event.start_date,
        end_date=event.end_date,
        tzid=event.tzid,
        rrule=event.rrule,
        series_end_date=event.series_end_date,
        reminders=[
            ReminderResponse(**reminder.as_dict())
            for reminder in event_reminders.series_reminders(db, event.id)
        ],
        attendee_ids=event_attendees.series_ids(db, event.id),
        packing_lists=[
            EventPackingListResponse(
                key=spec.key, name=spec.name, packing_list_template_ids=list(spec.template_ids)
            )
            for spec in (
                packing_lists.live_spec(db, event.id, spec)
                for spec in packing_lists.series_specs(packing_lists._event_rows(db, event.id))
            )
        ],
        booked_by_connection=bool(event.source),
        pending_confirmation=bool(event.pending_confirmation),
        contact_name=event.contact_name,
        contact_phone=event.contact_phone,
        overrides=[
            EventOverrideResponse(
                occurrence_date=override.occurrence_date,
                cancelled=bool(override.cancelled),
                title=override.title,
                start_date=override.start_date,
                end_date=override.end_date,
                calendar_id=override.calendar_id,
                own_reminders=bool(override.own_reminders),
                own_attendees=bool(override.own_attendees),
            )
            for override in _overrides(db, event.id)
        ],
        created_at=event.created_at,
        updated_at=event.updated_at,
    )


def _occurrence_response(occurrence: Occurrence, tz: ZoneInfo) -> OccurrenceResponse:
    start_form, end_form = occurrence.form_values(tz)
    return OccurrenceResponse(
        uid=occurrence.uid,
        source=occurrence.source,
        title=occurrence.title,
        description=occurrence.description,
        location=occurrence.location,
        all_day=occurrence.all_day,
        start=occurrence.start,
        end=occurrence.end,
        start_date=occurrence.start_local_date,
        end_date=occurrence.end_local_date,
        time_label=occurrence.time_label(tz),
        end_time_label=("" if occurrence.all_day else display_time(occurrence.local_end(tz))),
        start_form=start_form,
        end_form=end_form,
        dates=dates_covered(occurrence),
        calendar_id=occurrence.calendar_id,
        calendar_label=occurrence.calendar_label,
        member=occurrence.member,
        member_color=occurrence.member_color,
        attendees=list(occurrence.attendees),
        attendee_ids=list(occurrence.attendee_ids),
        attendees_own=occurrence.attendees_own,
        event_id=occurrence.event_id,
        occurrence_date=occurrence.occurrence_date,
        recurring=occurrence.recurring,
        rrule=occurrence.rrule,
        recurrence_text=describe_recurrence(occurrence.rrule),
        editable=occurrence.editable,
        booked_by_connection=occurrence.booked_by_connection,
        pending_confirmation=occurrence.pending_confirmation,
        contact_name=occurrence.contact_name,
        contact_phone=occurrence.contact_phone,
    )


def _with_reminders(db: Session, responses: list[OccurrenceResponse]) -> list[OccurrenceResponse]:
    """Fill in each native occurrence's reminders, in one pass for the page (#336)."""
    native = [response for response in responses if response.event_id is not None]
    if not native:
        return responses
    series, own, owning = event_reminders.for_occurrences(
        db, (response.event_id for response in native)
    )
    for response in native:
        found, is_own = event_reminders.resolve(
            series,
            own,
            owning,
            response.event_id,
            response.occurrence_date,
            all_day=response.all_day,
        )
        response.reminders = [ReminderResponse(**reminder.as_dict()) for reminder in found]
        response.reminders_own = is_own
    return responses


# The override columns each part of an occurrence is held in (#362). Who,
# Packing lists and Reminders are held in rows of their own instead.
_OVERRIDE_COLUMNS = {
    "title": ("title",),
    "when": ("all_day", "start_utc", "end_utc", "start_date", "end_date"),
    "where": ("location",),
    "calendar": ("calendar_id",),
    "notes": ("description",),
}


def _changed_parts(override: EventOverride | None, own_packing_lists: bool) -> list[str]:
    """What one occurrence holds differently from its series, in
    ``RESET_PARTS`` order. A value set back to the series' own still counts:
    it is still the occurrence's, and a later series change would not reach it."""
    found: set[str] = set()
    if override is not None and not override.cancelled:
        for part, columns in _OVERRIDE_COLUMNS.items():
            if any(getattr(override, column) is not None for column in columns):
                found.add(part)
        if override.own_attendees:
            found.add("who")
        if override.own_reminders:
            found.add("reminders")
    if own_packing_lists:
        found.add("packing_lists")
    return [part for part in RESET_PARTS if part in found]


OWN_CHANGES = (
    "This occurrence differs from its series, so an edit can only apply to it. "
    "Reset it to change every event."
)


def _refuse_series_edit_of_changed(db: Session, event: Event, occurrence_date: str) -> None:
    """A ``following`` or ``all`` edit made from an occurrence that differs
    from its series is a ``422`` (#362): its own values win, so the edit would
    miss the very occurrence it was made from, and a time edit would move the
    series' start to its date. ``scope=this`` and Reset are the ways on."""
    override = (
        db.query(EventOverride)
        .filter(
            EventOverride.event_id == event.id,
            EventOverride.occurrence_date == occurrence_date,
        )
        .first()
    )
    own_lists = (
        db.query(EventPackingList.id)
        .filter(
            EventPackingList.event_id == event.id,
            EventPackingList.occurrence_date == occurrence_date,
        )
        .first()
        is not None
    )
    if _changed_parts(override, own_lists):
        raise HTTPException(status_code=422, detail=OWN_CHANGES)


def _with_changes(db: Session, responses: list[OccurrenceResponse]) -> list[OccurrenceResponse]:
    """Fill in what each occurrence of a repeating Rally event changed from
    its series (#362), in one pass for the page."""
    repeating = [
        response
        for response in responses
        if response.event_id is not None and response.occurrence_date and response.recurring
    ]
    if not repeating:
        return responses
    event_ids = {response.event_id for response in repeating}
    overrides = {
        (override.event_id, override.occurrence_date): override
        for override in db.query(EventOverride).filter(EventOverride.event_id.in_(event_ids))
    }
    own_lists = {
        (event_id, occurrence_date)
        for event_id, occurrence_date in db.query(
            EventPackingList.event_id, EventPackingList.occurrence_date
        ).filter(
            EventPackingList.event_id.in_(event_ids),
            EventPackingList.occurrence_date.isnot(None),
        )
    }
    for response in repeating:
        pair = (response.event_id, response.occurrence_date)
        response.changed = _changed_parts(overrides.get(pair), pair in own_lists)
    return responses


def _validated_reminders(raw, *, all_day: bool) -> list[event_reminders.Reminder] | None:
    """A write's reminders checked against the kind of event they go on, or
    ``None`` to leave them alone. A list the API refuses is a ``422`` whose
    words the form shows under the field."""
    if raw is None:
        return None
    try:
        return event_reminders.validated(raw, all_day=bool(all_day))
    except event_reminders.ReminderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _with_packing_lists(
    db: Session, responses: list[OccurrenceResponse]
) -> list[OccurrenceResponse]:
    """Fill in each native occurrence's packing lists, in one pass for the page."""
    pairs = [
        (response.event_id, response.occurrence_date)
        for response in responses
        if response.event_id is not None and response.occurrence_date
    ]
    lists = packing_lists.occurrence_packing_lists(db, pairs)
    for response in responses:
        found = lists.get((response.event_id, response.occurrence_date))
        if found:
            response.packing_lists = [OccurrencePackingList(**item) for item in found]
    return responses


def _list_specs(db: Session, payload) -> list[packing_lists.ListSpec] | None:
    """The packing lists a write sends, as specs (#281), or ``None`` to leave
    them alone.

    ``packing_lists`` names each list and the templates it includes; the #270
    shorthand ``packing_list_template_ids`` makes one list per template, named
    after it. Every template id must be a template (``422``): SQLite would
    store a stray id happily, and the list would then include nothing. A list
    with no name takes its first template's; one with neither is a ``422``.
    Two lists with one key are one list, the first kept. A list the event
    already has comes back with its ``key``, so a list renamed on its day
    stays the same list.
    """
    if payload.packing_lists is not None:
        raw = [
            (spec.name, spec.packing_list_template_ids, spec.key) for spec in payload.packing_lists
        ]
    elif payload.packing_list_template_ids is not None:
        raw = [(None, [template_id], None) for template_id in payload.packing_list_template_ids]
    else:
        return None
    wanted = {tid for _, ids, _ in raw for tid in ids}
    templates = {
        row.id: row.name
        for row in db.query(PackingListTemplate.id, PackingListTemplate.name).filter(
            PackingListTemplate.id.in_(wanted)
        )
    }
    if len(templates) != len(wanted):
        raise HTTPException(status_code=422, detail="Unknown packing list template")
    specs: dict[str, packing_lists.ListSpec] = {}
    for name, ids, sent_key in raw:
        ids = list(dict.fromkeys(ids))
        name = name or (templates[ids[0]] if ids else None)
        if not name:
            raise HTTPException(status_code=422, detail="A packing list needs a name.")
        key = sent_key or packing_lists.list_key(name)
        specs.setdefault(
            key, packing_lists.ListSpec(key=key, name=name.strip(), template_ids=tuple(ids))
        )
    return list(specs.values())


def _sync_packing_lists(
    db: Session,
    event: Event,
    *,
    adopt: bool = False,
    added: set[str] | None = None,
    occurrence_date: str | None = None,
    asking=None,
    release: str | None = None,
    dated: bool = True,
) -> None:
    """Bring an event's packing list days in line with it, or refuse the write.

    Runs before the write is committed. A refusal rolls the whole write back,
    so the event and its packing lists change together or not at all.
    ``added`` is what this write adds to the series, or to ``occurrence_date``
    when it is set; adding a list where it could never land is a ``422``.
    ``asking`` picks out the links this write itself takes off a day; one whose
    day would go is a ``409`` with ``releases`` until ``release`` says whether
    the day stays (#313). ``dated`` words that question by date.
    """
    tz = _tz(db)
    today = now_utc().astimezone(tz).date()
    try:
        packing_lists.refuse_lists_added_to_the_past(
            db, event, added or set(), today, tz, occurrence_date
        )
        packing_lists.sync_event_packing_lists(
            db, event, today, tz=tz, adopt=adopt, asking=asking, release=release
        )
    except packing_lists.ReleaseNeeded as exc:
        db.rollback()
        raise _release_needed(exc, dated=dated) from exc
    except packing_lists.AdoptNeeded as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail={"message": packing_lists.adopt_message(exc.adopts), "adopts": exc.adopts},
        ) from exc
    except (packing_lists.MovedIntoPast, packing_lists.AddedToPast) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _release_needed(exc: packing_lists.ReleaseNeeded, *, dated: bool = True) -> HTTPException:
    """The ``409`` that asks whether lists an event lets go stay on their days.
    A join the same save makes is said first, and then the choices name the
    lists, since "it" could mean either."""
    question = packing_lists.release_question(exc.releases, dated=dated, named=bool(exc.adopts))
    message = question["message"]
    if exc.adopts:
        message = packing_lists.adopt_sentences(exc.adopts) + " " + message
    return HTTPException(
        status_code=409,
        detail={
            "message": message,
            "keep_label": question["keep_label"],
            "remove_label": question["remove_label"],
            "releases": exc.releases,
            "adopts": exc.adopts,
        },
    )


RELEASE_QUERY = Query(
    None,
    pattern="^(keep|remove)$",
    description="Whether a list this takes off a day stays there (keep) or goes (remove)",
)


def _load_event(db: Session, event_id: int) -> Event:
    event = db.query(Event).filter(Event.id == event_id).first()
    if not event:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


def _apply_times(payload: dict, *, start: str, end: str | None, all_day: bool, tzid: str) -> None:
    try:
        payload.update(resolve_event_times(start=start, end=end, all_day=all_day, tzid=tzid))
    except EventTimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validated_rrule(rrule: str | None) -> str | None:
    try:
        return validate_rrule(rrule)
    except RecurrenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _until_value(event: Event, last_day: date) -> str:
    """An RRULE ``UNTIL`` that stops a series after ``last_day``.

    UNTIL is compared against the occurrence's own DTSTART, so for a timed
    series it must carry a time late enough to include that day's occurrence
    and early enough to exclude the next one — end of day in UTC does both.
    """
    if event.all_day:
        return last_day.strftime("%Y%m%d")
    boundary = datetime.combine(last_day, datetime.max.time()).replace(tzinfo=UTC)
    return boundary.strftime("%Y%m%dT%H%M%SZ")


def _truncate_series(event: Event, before: date) -> None:
    """End ``event``'s recurrence the day before ``before``."""
    last_day = before - timedelta(days=1)
    parts = [p for p in (event.rrule or "").split(";") if p and not p.upper().startswith("UNTIL=")]
    parts = [p for p in parts if not p.upper().startswith("COUNT=")]
    parts.append(f"UNTIL={_until_value(event, last_day)}")
    event.rrule = ";".join(parts)
    event.series_end_date = last_day.isoformat()


# --- Occurrences -----------------------------------------------------------


@router.get("", response_model=OccurrencePage)
def list_occurrences(
    start: str | None = Query(None, description="First local date, YYYY-MM-DD"),
    end: str | None = Query(None, description="Exclusive last local date, YYYY-MM-DD"),
    member: list[str] = Query(default=[]),
    source: str = Query("all", pattern="^(all|native|external)$"),
    db: Session = Depends(get_db),
):
    """Expanded occurrences across a window, from every configured source.

    This is also where due reminders get a chance to fire. The 4 AM job lives
    in ``entrypoint.sh`` and only runs under Docker, so without an
    opportunistic hook a `dev`-served instance would never send one — the same
    reasoning, and the same once-per-period gate, as the shopping purge.
    """
    tz = _tz(db)
    today = now_utc().astimezone(tz).date()

    try:
        start_day = date.fromisoformat(start) if start else today
        end_day = date.fromisoformat(end) if end else start_day + timedelta(days=30)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Dates must be YYYY-MM-DD") from exc

    if end_day <= start_day:
        end_day = start_day + timedelta(days=1)
    if (end_day - start_day).days > MAX_WINDOW_DAYS:
        raise HTTPException(status_code=422, detail=f"Window may not exceed {MAX_WINDOW_DAYS} days")

    run_due_reminders_once_per_minute(db)

    # Keep the cache warm from the read path as well as the minute loop. The
    # container loop only exists under Docker, so without this a `dev` instance
    # would serve an ever-staler calendar — the same reasoning as reminders.
    # This never blocks on the network unless the interval has actually
    # elapsed, and never on a cache that is merely warm.
    try:
        calendar_cache.sync_if_stale(db, tz)
    except Exception as exc:  # pragma: no cover - a sync must not fail a read
        print(f"Calendar sync failed: {exc}")

    sources = None if source == "all" else {source}
    result = collect_occurrences(
        db,
        start_day=start_day,
        end_day_exclusive=end_day,
        local_tz=tz,
        sources=sources,
        use_cache=True,
    )

    occurrences = result.occurrences
    if member:
        # Match on attendees alone. ``attendees`` already falls back to the
        # calendar's owner when an occurrence has no explicit list, so ORing the
        # owner in as well would make every event on a shared native calendar
        # match its owner — including the ones explicitly assigned to somebody
        # else.
        occurrences = [
            occurrence for occurrence in occurrences if _matches_members(occurrence, member)
        ]

    return OccurrencePage(
        occurrences=_with_changes(
            db,
            _with_reminders(
                db,
                _with_packing_lists(
                    db, [_occurrence_response(occurrence, tz) for occurrence in occurrences]
                ),
            ),
        ),
        failures=result.failures,
    )


SEARCH_PAGE_SIZE = 50
SEARCH_MAX_PAGE = 200


def _matches_members(occurrence: Occurrence, members: list[str]) -> bool:
    """OR over names, matched on attendees alone (see ``list_occurrences``)."""
    wanted = {name.strip().lower() for name in members if name.strip()}
    if not wanted:
        return True
    return bool({name.lower() for name in occurrence.attendees} & wanted)


@router.get("/search", response_model=EventSearchPage)
def search_events(
    search: str | None = Query(None, description="Phrase to find in titles, notes and locations"),
    member: list[str] = Query(default=[]),
    when: str | None = Query(None, pattern="^(past|upcoming)$"),
    limit: int = Query(SEARCH_PAGE_SIZE, ge=1, le=SEARCH_MAX_PAGE),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """Calendar Search (#358): every past and upcoming event matching a phrase.

    Oldest first. ``member`` narrows to attendees, as ``GET /api/events`` does;
    ``when`` narrows by date — ``past`` is an occurrence over before today,
    ``upcoming`` one that ends today or later, so an event still going today
    is upcoming though its row sits under the day it started. ``total`` counts what the filters leave.
    """
    tz = _tz(db)
    try:
        calendar_cache.sync_if_stale(db, tz)
    except Exception as exc:  # pragma: no cover - a sync must not fail a read
        print(f"Calendar sync failed: {exc}")

    result = search_occurrences(db, search or "", tz)
    today = today_local_str(db)
    occurrences = [
        occurrence
        for occurrence in result.occurrences
        if _matches_members(occurrence, member)
        and (when is None or (when == "past") == (occurrence.end_local_date < today))
    ]
    page = occurrences[offset : offset + limit]
    return EventSearchPage(
        items=_with_changes(
            db,
            _with_reminders(
                db,
                _with_packing_lists(
                    db, [_occurrence_response(occurrence, tz) for occurrence in page]
                ),
            ),
        ),
        has_more=offset + limit < len(occurrences),
        total=len(occurrences),
        failures=result.failures,
    )


def _reject_impossible_bound(db: Session, event: Event) -> None:
    """Refuse an `Ends` value that contradicts the event it bounds.

    `Starts` and `Ends` are independent fields, so "ends before it begins" is a
    contradiction the form can express and whose result the user cannot see: the
    series stores cleanly, draws the original occurrence and nothing else, and
    says nothing about why.

    This is a comparison and not an expansion, which is worth stating because
    the opposite looks stricter. Expanding to check for an empty series detects
    nothing at all: ``recurring_ical_events`` always emits ``DTSTART``, whether
    or not it satisfies the rule's own ``BYxxx`` parts and regardless of
    ``COUNT``, so every rule "produces" at least one occurrence. A rule like
    ``BYMONTHDAY=31`` bounded inside a 30-day month is therefore left alone: it
    yields exactly the event itself, which is odd but not wrong, and rejecting
    it would be guessing at intent.
    """
    if not event.rrule:
        return

    ends_on = series_end_date(event.rrule)
    if ends_on and ends_on < event.start_date:
        today = today_local(local_timezone_name(db))
        ends, starts = (
            display_date(day, year="unless_this_year", today=today)
            for day in (ends_on, event.start_date)
        )
        raise HTTPException(
            status_code=422,
            detail=f"This repeat ends on {ends}, before the event starts on {starts}.",
        )

    for part in event.rrule.split(";"):
        name, _, value = part.partition("=")
        if name.strip().upper() != "COUNT":
            continue
        try:
            times = int(value)
        except ValueError:
            break
        if times < 1:
            raise HTTPException(
                status_code=422,
                detail="A repeat has to happen at least once.",
            )
        break


# --- Event CRUD ------------------------------------------------------------


@router.post("", response_model=EventResponse, status_code=201)
def create_event(
    payload: EventCreate,
    adopt: bool = Query(False, description="Go ahead when a list joins a day already there"),
    db: Session = Depends(get_db),
):
    """Create a single event or a recurring series."""
    tz_name = payload.tzid or local_timezone_name(db)
    calendar = _require_native_calendar(db, payload.calendar_id)
    if calendar is None:
        # Through an MCP connection that acts for someone, or names a
        # calendar, it goes there (#378); otherwise where it always has.
        calendar = connections.acting_calendar(db) or _default_native_calendar(db)

    fields: dict = {}
    _apply_times(
        fields, start=payload.start, end=payload.end, all_day=payload.all_day, tzid=tz_name
    )
    rrule = _validated_rrule(payload.rrule)
    reminders = _validated_reminders(payload.reminders, all_day=fields["all_day"]) or []
    specs = _list_specs(db, payload) or []
    # Every event has somebody on it (#360): naming nobody puts it on its
    # calendar's owner, which is whose it reads as anyway.
    attendee_ids = event_attendees.valid_ids(db, payload.attendee_ids) or _calendar_owner_ids(
        db, calendar
    )

    event = Event(
        calendar_id=calendar.id,
        uid=f"rally-{uuid.uuid4().hex[:16]}@rally.local",
        title=payload.title.strip(),
        description=payload.description,
        location=payload.location,
        rrule=rrule,
        series_end_date=series_end_date(rrule),
        **fields,
    )
    _reject_impossible_bound(db, event)
    db.add(event)
    # Flushed, not committed: the event needs an id for its attendees and
    # packing lists, and a refused packing list sync must leave nothing behind.
    db.flush()

    event_attendees.set_attendees(db, event.id, None, attendee_ids)
    event_reminders.set_reminders(db, event.id, None, reminders)
    if specs:
        packing_lists.set_series_lists(db, event.id, specs)
        _sync_packing_lists(db, event, adopt=adopt, added={spec.key for spec in specs})
    db.commit()
    db.refresh(event)

    # After the commit, never before: the event exists whether or not a phone
    # buzzes, and ``notify_event_change`` cannot raise.
    notify_event_change(db, event, kind=KIND_CREATED)
    return _event_response(db, event)


@router.get("/{event_id}", response_model=EventResponse)
def get_event(event_id: int, db: Session = Depends(get_db)):
    """The stored series row plus its overrides."""
    return _event_response(db, _load_event(db, event_id))


@router.post("/{event_id}/confirm", response_model=EventResponse)
def confirm_event(event_id: int, db: Session = Depends(get_db)):
    """Confirm an appointment booked through a connection, so it stops showing as pending.

    Confirming is the family's call, so it is not one of the busy-only tools:
    an agent can book pending appointments, never confirm
    them. Confirming an event that is not pending changes nothing.
    """
    event = _load_event(db, event_id)
    if event.pending_confirmation:
        event.pending_confirmation = False
        db.commit()
        db.refresh(event)
    return _event_response(db, event)


@router.get("/{event_id}/occurrences", response_model=list[OccurrenceResponse])
def list_event_occurrences(
    event_id: int,
    start: str | None = None,
    end: str | None = None,
    db: Session = Depends(get_db),
):
    """Occurrences of one series, so the UI can show what a change affects.

    Expanded as the calendar and Calendar Search expand it (``collect_native``),
    so each carries its calendar, owner and attendees: Calendar Search reads
    them to tell whether a filter hides an event it just saved (#368).
    """
    event = _load_event(db, event_id)
    tz = _tz(db)
    today = now_utc().astimezone(tz).date()

    try:
        start_day = date.fromisoformat(start) if start else today
        end_day = date.fromisoformat(end) if end else start_day + timedelta(days=90)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Dates must be YYYY-MM-DD") from exc

    from rally.calendars.sources import window_bounds

    window_start, window_end = window_bounds(start_day, end_day, tz)
    occurrences = collect_native(
        db,
        window_start=window_start,
        window_end=window_end,
        local_tz=tz,
        event_ids=[event.id],
    )
    return _with_changes(
        db,
        _with_reminders(
            db,
            _with_packing_lists(
                db, [_occurrence_response(occurrence, tz) for occurrence in occurrences]
            ),
        ),
    )


def _require_occurrence_date(event: Event, scope: str, occurrence_date: str | None) -> date:
    if not event.rrule:
        raise HTTPException(
            status_code=422,
            detail=f"scope={scope} only applies to a recurring event",
        )
    if not occurrence_date:
        raise HTTPException(
            status_code=422, detail=f"occurrence_date is required for scope={scope}"
        )
    try:
        return date.fromisoformat(occurrence_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="occurrence_date must be YYYY-MM-DD") from exc


@router.put("/{event_id}", response_model=EventResponse)
def update_event(
    event_id: int,
    payload: EventUpdate,
    scope: str = Query(SCOPE_ALL, pattern="^(this|following|all)$"),
    occurrence_date: str | None = None,
    adopt: bool = Query(False, description="Go ahead when a move adopts a packing list day"),
    release: str | None = RELEASE_QUERY,
    db: Session = Depends(get_db),
):
    """Edit an event at one of three scopes.

    ``all`` updates the series and **keeps existing overrides** — a soccer
    practice the family already moved to Thursday must not snap back to Tuesday
    because somebody corrected the title.

    ``following`` splits the series: the original is truncated with ``UNTIL``
    and a new event carries the edited values forward, taking the overrides at
    or after the split with it. Splitting on a *date* rather than an occurrence
    index matters — an index shifts the moment an earlier occurrence is
    cancelled.

    Every scope announces itself to the attendees afterwards. Which occurrence
    the notice names differs by scope, and that is the point: a change to one
    Tuesday says that Tuesday, while a change to the series says the next one
    people will actually turn up to.

    Packing lists follow the same scopes (``packing_lists.set_series_lists`` /
    ``set_occurrence_lists``), and the event's packing list days are synced
    before anything is committed. A move that would adopt a list already there
    is a ``409`` unless ``adopt``; a move of an occurrence with packing lists
    into the past is a ``422``. Taking a list off a day nobody else uses is a
    ``409`` with ``releases`` until ``release`` says whether the day stays.
    Either way nothing is written.

    A ``following`` or ``all`` edit from an occurrence with changes of its own
    (``occurrence_date`` naming one) is a ``422`` (#362).
    """
    event = _load_event(db, event_id)
    tz_name = payload.tzid or event.tzid or local_timezone_name(db)
    specs = _list_specs(db, payload)

    if scope == SCOPE_THIS:
        split_day = _require_occurrence_date(event, scope, occurrence_date)
        occurrence = split_day.isoformat()
        added: set[str] = set()
        removed: set[str] = set()
        if specs is not None:
            before = packing_lists.occurrence_lists(db, event.id, occurrence)
            added = {spec.key for spec in specs} - before
            removed = before - {spec.key for spec in specs}
        # Who this save takes off, found before the write (#360).
        before = event_attendees.member_ids(db, event.id, occurrence)
        _update_single_occurrence(db, event, payload, split_day, tz_name)
        if specs is not None:
            packing_lists.set_occurrence_lists(db, event.id, occurrence, specs)
        _sync_packing_lists(
            db,
            event,
            adopt=adopt,
            added=added,
            occurrence_date=occurrence,
            asking=lambda link: link.occurrence_date == occurrence and link.list_key in removed,
            release=release,
        )
        db.commit()
        db.refresh(event)
        removed = set(before) - set(event_attendees.member_ids(db, event.id, occurrence))
        notify_event_change(
            db, event, kind=KIND_UPDATED, occurrence_date=occurrence, removed=removed
        )
        return _event_response(db, event)

    if scope == SCOPE_FOLLOWING:
        split_day = _require_occurrence_date(event, scope, occurrence_date)
        _refuse_series_edit_of_changed(db, event, split_day.isoformat())
        before = event_attendees.series_ids(db, event.id)
        response = _split_series(db, event, payload, split_day, tz_name, specs, adopt, release)
        # The edit now lives on the tail series, so that is what gets described.
        tail = db.query(Event).filter(Event.id == response.id).first()
        if tail is not None:
            removed = set(before) - set(event_attendees.series_ids(db, tail.id))
            notify_event_change(db, tail, kind=KIND_UPDATED, removed=removed)
        return response

    # `all` needs no occurrence, but one named is the one it was made from.
    if occurrence_date and event.rrule:
        _refuse_series_edit_of_changed(
            db, event, _require_occurrence_date(event, scope, occurrence_date).isoformat()
        )
    before = event_attendees.series_ids(db, event.id)
    _apply_event_fields(db, event, payload, tz_name)
    # The fields are already staged on the session, so a rejection has to undo
    # them explicitly. Letting `get_db` discard them on close would work in the
    # app and not in anything that reuses a session — and a rejected write that
    # depends on teardown to stay rejected is not really rejected.
    try:
        _reject_impossible_bound(db, event)
    except HTTPException:
        db.rollback()
        raise
    added: set[str] = set()
    removed: set[str] = set()
    if specs is not None:
        before = packing_lists.series_lists(db, event.id)
        added = {spec.key for spec in specs} - before
        removed = before - {spec.key for spec in specs}
        packing_lists.set_series_lists(db, event.id, specs)
    db.flush()
    _sync_packing_lists(
        db,
        event,
        adopt=adopt,
        added=added,
        asking=lambda link: link.list_key in removed,
        release=release,
    )
    db.commit()
    db.refresh(event)
    # Somebody taken off the series is told, even one still on an
    # occurrence's own list: they are off every other date (#360).
    removed = set(before) - set(event_attendees.series_ids(db, event.id))
    notify_event_change(db, event, kind=KIND_UPDATED, removed=removed)
    return _event_response(db, event)


@router.post("/{event_id}/occurrences/{occurrence_date}/reset", response_model=EventResponse)
def reset_occurrence(
    event_id: int,
    occurrence_date: str,
    payload: EventResetRequest,
    adopt: bool = Query(False, description="Go ahead when a move adopts a packing list day"),
    release: str | None = RELEASE_QUERY,
    db: Session = Depends(get_db),
):
    """Put parts of one occurrence of a repeating event back the way its
    series has them (#362).

    ``fields`` names the parts, by the detail view's rows: ``title``,
    ``when``, ``where``, ``who``, ``packing_lists``, ``calendar``, ``notes``
    and ``reminders``. Each is cleared on the occurrence: its override columns
    go back to NULL ("inherit"), its own attendee or reminder list goes with
    its flag, and its own packing list additions and removals are deleted. An
    override left holding nothing is deleted. A part the occurrence does not
    change is left alone, so a reset is idempotent.

    Putting ``when`` back is a move and putting ``packing_lists`` back can add
    or take off lists, so both go through the packing list sync exactly as a
    ``This occurrence`` edit does: ``adopt`` and ``release`` answer the same
    ``409`` questions, and a move of an occurrence with packing lists into the
    past is a ``422``. A reset that changed anything announces itself to the
    occurrence's attendees, and to anyone it took off.
    """
    event = _load_event(db, event_id)
    if not event.rrule:
        raise HTTPException(
            status_code=422, detail="Only an occurrence of a repeating event has a series to match."
        )
    try:
        occurrence = date.fromisoformat(occurrence_date).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="occurrence_date must be YYYY-MM-DD") from exc
    parts = set(payload.fields)
    override = (
        db.query(EventOverride)
        .filter(EventOverride.event_id == event.id, EventOverride.occurrence_date == occurrence)
        .first()
    )
    if override is not None and override.cancelled:
        raise HTTPException(status_code=404, detail="That occurrence was deleted")

    own_list_rows = [
        row for row in packing_lists._event_rows(db, event.id) if row.occurrence_date == occurrence
    ]
    changing = set(_changed_parts(override, bool(own_list_rows))) & parts
    if not changing:
        return _event_response(db, event)

    before = event_attendees.member_ids(db, event.id, occurrence)
    lists_before = packing_lists.occurrence_lists(db, event.id, occurrence)

    if override is not None:
        was_all_day = bool(event.all_day if override.all_day is None else override.all_day)
        for part in changing & set(_OVERRIDE_COLUMNS):
            for column in _OVERRIDE_COLUMNS[part]:
                setattr(override, column, None)
        if "who" in changing:
            override.own_attendees = False
            event_attendees.set_attendees(db, event.id, occurrence, [])
        if "reminders" in changing:
            override.own_reminders = False
            event_reminders.set_reminders(db, event.id, occurrence, [])
        elif override.own_reminders and bool(event.all_day) != was_all_day:
            # Back to the series' kind of time with a list of the other kind:
            # a change between timed and all-day clears them, as an edit does.
            event_reminders.set_reminders(db, event.id, occurrence, [])
        if not _changed_parts(override, False):
            db.delete(override)

    if "packing_lists" in changing:
        for row in own_list_rows:
            db.delete(row)
    db.flush()

    lists_after = packing_lists.occurrence_lists(db, event.id, occurrence)
    added = lists_after - lists_before
    removed_lists = lists_before - lists_after
    _sync_packing_lists(
        db,
        event,
        adopt=adopt,
        added=added,
        occurrence_date=occurrence,
        asking=lambda link: link.occurrence_date == occurrence and link.list_key in removed_lists,
        release=release,
    )
    db.commit()
    db.refresh(event)
    removed = set(before) - set(event_attendees.member_ids(db, event.id, occurrence))
    notify_event_change(db, event, kind=KIND_UPDATED, occurrence_date=occurrence, removed=removed)
    return _event_response(db, event)


def _apply_event_fields(db: Session, event: Event, payload: EventUpdate, tz_name: str) -> None:
    """Fold an update payload onto a series row."""
    was_all_day = bool(event.all_day)
    all_day = was_all_day if payload.start is None or payload.all_day is None else payload.all_day
    # Checked before anything is staged, so a refused list writes nothing.
    reminders = _validated_reminders(payload.reminders, all_day=all_day)
    attendee_ids = _required_attendees(db, payload.attendee_ids)
    if payload.title is not None:
        event.title = payload.title.strip()
    if payload.description is not UNSET:
        event.description = payload.description
    if payload.location is not UNSET:
        event.location = payload.location
    if payload.rrule is not UNSET:
        event.rrule = _validated_rrule(payload.rrule)
        event.series_end_date = series_end_date(event.rrule)
    if payload.calendar_id is not None:
        _require_native_calendar(db, payload.calendar_id)
        event.calendar_id = payload.calendar_id

    if payload.start is not None:
        all_day = event.all_day if payload.all_day is None else payload.all_day
        end = payload.end if payload.end is not UNSET else None
        fields: dict = {}
        _apply_times(fields, start=payload.start, end=end, all_day=all_day, tzid=tz_name)
        for key, value in fields.items():
            setattr(event, key, value)

    # The series' list only: an occurrence with its own keeps it (#360).
    if attendee_ids is not None:
        event_attendees.set_attendees(db, event.id, None, attendee_ids)

    if reminders is not None:
        event_reminders.set_reminders(db, event.id, None, reminders)
    elif bool(event.all_day) != was_all_day:
        # A minute offset and a day at a time of day do not convert one to one,
        # so a change between timed and all-day clears them, as the form does.
        event_reminders.set_reminders(db, event.id, None, [])


def _update_single_occurrence(
    db: Session, event: Event, payload: EventUpdate, split_day: date, tz_name: str
) -> None:
    """Write an override for one occurrence, leaving the series alone. Flushes;
    the caller commits once the packing lists have been synced."""
    override = (
        db.query(EventOverride)
        .filter(
            EventOverride.event_id == event.id,
            EventOverride.occurrence_date == split_day.isoformat(),
        )
        .first()
    )
    was_all_day = bool(
        event.all_day if override is None or override.all_day is None else override.all_day
    )
    all_day = was_all_day if payload.start is None or payload.all_day is None else payload.all_day
    # Checked before the override is staged, so a refused list writes nothing.
    reminders = _validated_reminders(payload.reminders, all_day=all_day)
    attendee_ids = _required_attendees(db, payload.attendee_ids)

    if override is None:
        override = EventOverride(event_id=event.id, occurrence_date=split_day.isoformat())
        db.add(override)

    override.cancelled = False
    if payload.calendar_id is not None:
        _require_native_calendar(db, payload.calendar_id)
        # Storing the series' own calendar as an override would be a lie that
        # outlives the series moving: keep NULL meaning "inherit".
        override.calendar_id = (
            None if payload.calendar_id == event.calendar_id else payload.calendar_id
        )
    if payload.title is not None:
        override.title = payload.title.strip()
    if payload.description is not UNSET:
        override.description = payload.description
    if payload.location is not UNSET:
        override.location = payload.location

    if payload.start is not None:
        all_day = event.all_day if payload.all_day is None else payload.all_day
        end = payload.end if payload.end is not UNSET else None
        fields: dict = {}
        _apply_times(fields, start=payload.start, end=end, all_day=all_day, tzid=tz_name)
        override.all_day = fields["all_day"]
        override.start_utc = fields["start_utc"]
        override.end_utc = fields["end_utc"]
        override.start_date = fields["start_date"]
        override.end_date = fields["end_date"]

    # Attendees and reminders (#360, #336): the occurrence keeps a whole list
    # of its own, which a later change to the series' list does not reach.
    if attendee_ids is not None:
        override.own_attendees = True
        event_attendees.set_attendees(db, event.id, split_day.isoformat(), attendee_ids)

    if reminders is None and bool(all_day) != was_all_day and override.own_reminders:
        reminders = []
    if reminders is not None:
        override.own_reminders = True
        event_reminders.set_reminders(db, event.id, split_day.isoformat(), reminders)

    db.flush()


def _split_series(
    db: Session,
    event: Event,
    payload: EventUpdate,
    split_day: date,
    tz_name: str,
    specs: list[packing_lists.ListSpec] | None = None,
    adopt: bool = False,
    release: str | None = None,
) -> EventResponse:
    """Truncate the original series and carry the edit forward on a new one.

    Nothing is committed until both series' packing lists are synced, so a
    refused sync leaves no tail behind.
    """
    original_rrule = event.rrule
    tz = ZoneInfo(event.tzid or tz_name)
    # The tail is a new row, so a bad calendar id would create an event that
    # renders nowhere rather than failing the request. Check before the split.
    _require_native_calendar(db, payload.calendar_id)

    # The new series starts at the split occurrence unless the edit moves it.
    if payload.start is not None:
        new_start, new_end = payload.start, (payload.end if payload.end is not UNSET else None)
    elif event.all_day:
        new_start, new_end = (
            split_day.isoformat(),
            (
                split_day
                + (date.fromisoformat(event.end_date) - date.fromisoformat(event.start_date))
            ).isoformat(),
        )
    else:
        start_local = event.start_utc.replace(tzinfo=UTC).astimezone(tz)
        duration = event.end_utc - event.start_utc
        moved = datetime.combine(split_day, start_local.time())
        new_start = moved.strftime("%Y-%m-%dT%H:%M")
        new_end = (moved + duration).strftime("%Y-%m-%dT%H:%M")

    all_day = event.all_day if payload.all_day is None else payload.all_day
    reminders = _validated_reminders(payload.reminders, all_day=all_day)
    attendee_ids = _required_attendees(db, payload.attendee_ids)
    fields: dict = {}
    _apply_times(fields, start=new_start, end=new_end, all_day=all_day, tzid=tz_name)

    rrule = original_rrule if payload.rrule is UNSET else _validated_rrule(payload.rrule)
    # A COUNT on the tail would restart the count, so the split drops it and
    # relies on the original UNTIL, if any.
    if rrule:
        rrule = ";".join(p for p in rrule.split(";") if not p.upper().startswith("COUNT="))

    tail = Event(
        calendar_id=payload.calendar_id or event.calendar_id,
        uid=f"rally-{uuid.uuid4().hex[:16]}@rally.local",
        title=(payload.title if payload.title is not None else event.title),
        description=(event.description if payload.description is UNSET else payload.description),
        location=(event.location if payload.location is UNSET else payload.location),
        rrule=rrule,
        series_end_date=series_end_date(rrule),
        **fields,
    )
    _reject_impossible_bound(db, tail)
    db.add(tail)
    db.flush()

    # Overrides on or after the split describe occurrences that now belong to
    # the tail; earlier ones stay with the head.
    for override in _overrides(db, event.id):
        if override.occurrence_date >= split_day.isoformat():
            override.event_id = tail.id

    # The tail starts with the series' reminders and takes the occurrences'
    # own lists along with their overrides; the edit then applies to it.
    event_attendees.split(db, event.id, tail.id, split_day.isoformat(), attendee_ids)
    event_reminders.split(db, event.id, tail.id, split_day.isoformat())
    if reminders is not None:
        event_reminders.set_reminders(db, tail.id, None, reminders)
    elif bool(all_day) != bool(event.all_day):
        event_reminders.set_reminders(db, tail.id, None, [])

    added: set[str] = set()
    removed: set[str] = set()
    if specs is not None:
        before = packing_lists.series_lists(db, event.id)
        added = {spec.key for spec in specs} - before
        removed = before - {spec.key for spec in specs}
    packing_lists.split_event_packing_lists(db, event.id, tail.id, split_day.isoformat())
    if specs is not None:
        packing_lists.set_series_lists(db, tail.id, specs)

    _truncate_series(event, split_day)
    db.flush()
    _sync_packing_lists(db, event, adopt=adopt)
    _sync_packing_lists(
        db,
        tail,
        adopt=adopt,
        added=added,
        asking=lambda link: link.list_key in removed,
        release=release,
    )
    db.commit()
    db.refresh(tail)
    return _event_response(db, tail)


@router.get("/{event_id}/delete-question")
def delete_question(
    event_id: int,
    scope: str = Query(SCOPE_ALL, pattern="^(this|following|all)$"),
    occurrence_date: str | None = None,
    db: Session = Depends(get_db),
):
    """What deleting at this scope would ask: the packing lists it would take
    off days nobody else uses, and the Keep or Remove question about them
    (#313). ``releases`` is empty when it would ask nothing. Writes nothing:
    the delete is tried and rolled back, so the answer is the delete's own."""
    event = _load_event(db, event_id)
    try:
        _delete(db, event, scope, occurrence_date, release=None)
    except HTTPException as exc:
        db.rollback()
        if exc.status_code == 409 and isinstance(exc.detail, dict):
            return exc.detail
        raise
    db.rollback()
    return {"message": "", "keep_label": "", "remove_label": "", "releases": [], "adopts": []}


@router.delete("/{event_id}", status_code=204)
def delete_event(
    event_id: int,
    scope: str = Query(SCOPE_ALL, pattern="^(this|following|all)$"),
    occurrence_date: str | None = None,
    release: str | None = RELEASE_QUERY,
    db: Session = Depends(get_db),
):
    """Delete one occurrence, the tail of a series, or the whole event.

    Each scope announces the deletion to the attendees. The notice is *planned*
    before the delete and *sent* after it: a delete destroys the occurrence, the
    attendee list and sometimes the event row, so there is nothing left to build
    a message from afterwards — and announcing it beforehand would risk naming a
    deletion that then failed.

    A delete that would take a packing list off a day nobody else uses is a
    ``409`` with ``releases`` until ``release`` says whether the day stays
    (#313); ``GET /delete-question`` asks the same without writing.
    """
    event = _load_event(db, event_id)
    notice = _delete(db, event, scope, occurrence_date, release=release)
    db.commit()
    send_change_notice(db, notice)
    return None


def _delete(db: Session, event: Event, scope: str, occurrence_date: str | None, *, release):
    """Everything a delete writes, short of the commit. Returns the notice."""
    if scope == SCOPE_THIS:
        split_day = _require_occurrence_date(event, scope, occurrence_date)
        occurrence = split_day.isoformat()
        notice = plan_change_notice(db, event, kind=KIND_DELETED, occurrence_date=occurrence)
        override = (
            db.query(EventOverride)
            .filter(
                EventOverride.event_id == event.id,
                EventOverride.occurrence_date == occurrence,
            )
            .first()
        )
        if override is None:
            override = EventOverride(event_id=event.id, occurrence_date=occurrence)
            db.add(override)
        override.cancelled = True
        db.flush()
        _sync_packing_lists(
            db,
            event,
            asking=lambda link: link.occurrence_date == occurrence,
            release=release,
        )
        return notice

    if scope == SCOPE_FOLLOWING:
        split_day = _require_occurrence_date(event, scope, occurrence_date)
        split = split_day.isoformat()
        # The first occurrence being removed is the one worth naming: everything
        # from here on is going, and that is the date people had in their heads.
        notice = plan_change_notice(
            db, event, kind=KIND_DELETED, occurrence_date=split, series_list=True
        )
        _truncate_series(event, split_day)
        db.query(EventOverride).filter(
            EventOverride.event_id == event.id,
            EventOverride.occurrence_date >= split,
        ).delete(synchronize_session=False)
        event_reminders.delete(db, event.id, from_date=split)
        event_attendees.delete(db, event.id, from_date=split)
        db.query(EventPackingList).filter(
            EventPackingList.event_id == event.id,
            EventPackingList.occurrence_date >= split,
        ).delete(synchronize_session=False)
        db.flush()
        # A series' days are many and far off, so the question names the
        # lists rather than every date.
        _sync_packing_lists(
            db,
            event,
            asking=lambda link: link.occurrence_date >= split,
            release=release,
            dated=False,
        )
        return notice

    # ``record=False``: the notification rows for this event are about to be
    # cascaded away, so writing another would leave an orphan behind.
    notice = plan_change_notice(db, event, kind=KIND_DELETED, record=False)

    # The one whole-event delete, shared with deleting a calendar or a family
    # member (#361): attendees, overrides, notifications, reminders and its
    # packing lists go with it. Its lists come off every day from today on;
    # past days stay.
    tz = _tz(db)
    try:
        member_removal.delete_event_rows(db, event, now_utc().astimezone(tz).date(), release)
    except packing_lists.ReleaseNeeded as exc:
        db.rollback()
        raise _release_needed(exc, dated=not event.rrule) from exc
    return notice


# --- Notifications ---------------------------------------------------------


@router.post("/{event_id}/notify", response_model=EventNotifyResponse)
def notify_event(
    event_id: int,
    payload: EventNotifyRequest | None = None,
    db: Session = Depends(get_db),
):
    """Push this event to its attendees now.

    Defaults to the next upcoming occurrence, because "notify about the
    dentist" almost always means the one that has not happened yet.
    """
    event = _load_event(db, event_id)
    payload = payload or EventNotifyRequest()
    tz = _tz(db)
    now = now_utc()

    from rally.calendars.sources import window_bounds

    if payload.occurrence_date:
        try:
            target = date.fromisoformat(payload.occurrence_date)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail="occurrence_date must be YYYY-MM-DD"
            ) from exc
        window_start, window_end = window_bounds(target, target + timedelta(days=1), tz)
    else:
        today = now.astimezone(tz).date()
        window_start, window_end = window_bounds(today, today + timedelta(days=MAX_WINDOW_DAYS), tz)

    occurrences = expand_event(
        event,
        overrides=_overrides(db, event.id),
        window_start=window_start,
        window_end=window_end,
        local_tz=tz,
    )
    if not occurrences:
        raise HTTPException(status_code=404, detail="No occurrence found to notify about")

    upcoming = [o for o in occurrences if o.end >= now]
    occurrence = upcoming[0] if upcoming else occurrences[-1]

    outcome = notify_occurrence(
        db, event, occurrence, kind=KIND_MANUAL, tz=tz, message=payload.message
    )
    return EventNotifyResponse(**outcome)


@router.post("/describe-reminder", response_model=ReminderResponse)
def describe_reminder(payload: ReminderSpec) -> ReminderResponse:
    """Word an **unsaved** reminder the way a saved one reads (#336).

    The event form collapses a `Custom…` row into a picked reminder as soon as
    it loses focus, and the label it shows has to be Rally's own
    (``lead_time_label`` / ``lead_days_label``) rather than a second copy of
    the wording in JavaScript. Timed or all-day is read from which fields are
    sent. A reminder a save would refuse — over 35 days, below 0, a malformed
    time — is a ``422`` in the same words, so the form shows them in place.
    """
    reminder = _validated_reminders([payload], all_day=payload.days_before is not None)[0]
    return ReminderResponse(**reminder.as_dict())


@router.post("/describe-recurrence", response_model=RecurrenceDescribeResponse)
def describe_rule(payload: RecurrenceDescribeRequest) -> RecurrenceDescribeResponse:
    """Read an **unsaved** rule back as the phrase the form would use.

    The modal needs to describe a rule that does not exist server-side yet, and
    the alternative is a second implementation of the vocabulary in JavaScript —
    which is how the two drift. Same reasoning as
    ``POST /api/recurring-todos/preview``: one place knows what a rule means.

    A malformed rule is *described* rather than rejected. The form asks this on
    every keystroke, so a half-typed rule is the normal case, not an error; the
    save path still validates through ``validate_rrule``.
    """
    try:
        rrule = validate_rrule(payload.rrule)
    except RecurrenceError:
        return RecurrenceDescribeResponse(description="")
    return RecurrenceDescribeResponse(description=describe_recurrence(rrule))


@router.get("/sync/status")
def calendar_sync_status(db: Session = Depends(get_db)):
    """How fresh the cached calendars are, and which are failing."""
    status = calendar_cache.cache_status(db)
    return {
        "cached": status["cached"],
        "expected": status["expected"],
        "oldest_fetched_at": status["oldest_fetched_at"],
        "failing": status["failing"],
        "interval_minutes": calendar_cache.sync_interval_minutes(db),
    }


@router.post("/sync")
def calendar_sync_now(db: Session = Depends(get_db)):
    """Force a refresh of every external calendar.

    The button behind this exists because the alternative to a cache is not
    "always fresh" but "always slow": somebody who has just added an event
    upstream needs a way to pull it in now without waiting out the interval.
    """
    tz = _tz(db)
    try:
        return calendar_cache.sync_calendars(db, tz)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Sync failed: {exc}") from exc
