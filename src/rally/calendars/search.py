"""Calendar Search (#358): every past and upcoming event that matches a phrase.

The calendar's own views ask for a window of dates. Search asks for a phrase
instead, and reads as far as Rally can see:

- **External calendars** and **Rally's repeating events** over the cache's
  whole window (``cache.cache_window()``, two years back and one ahead), so a
  series with no end stops there rather than expanding forever.
- **Rally's one-time events** wherever they are: one from five years ago is
  still found, since it is a single row and costs nothing to expand.

Matching is the archive pages' rule: the exact phrase, anywhere, ignoring case,
in the title, the location or the notes. An external calendar's HTML notes are
matched as the words a reader sees (``rich_text.plain_text``).
"""

from __future__ import annotations

from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.orm import Session

from rally.calendars.cache import cache_window
from rally.calendars.merge import merge_occurrences
from rally.calendars.native import collect_native
from rally.calendars.occurrence import FetchResult, Occurrence
from rally.calendars.sources import collect_occurrences, window_bounds
from rally.models import Calendar, Event
from rally.rich_text import plain_text


def matches(occurrence: Occurrence, term: str) -> bool:
    """Whether the phrase appears in the occurrence's title, location or notes."""
    needle = term.strip().casefold()
    if not needle:
        return False
    haystacks = (
        occurrence.title or "",
        occurrence.location or "",
        plain_text(occurrence.description, source=occurrence.source),
    )
    return any(needle in text.casefold() for text in haystacks)


def _one_offs_outside(db: Session, start_day: date, end_day: date) -> list[int]:
    """Rally one-time events that fall wholly outside ``[start_day, end_day)``.

    Compared on the stored local dates (``end_date`` is inclusive), which are
    what the window's days are.
    """
    native_ids = [
        calendar.id for calendar in db.query(Calendar).filter(Calendar.cal_type == "native").all()
    ]
    if not native_ids:
        return []
    rows = (
        db.query(Event.id)
        .filter(Event.calendar_id.in_(native_ids))
        .filter(or_(Event.rrule.is_(None), Event.rrule == ""))
        .filter(
            or_(
                Event.end_date < start_day.isoformat(),
                Event.start_date >= end_day.isoformat(),
            )
        )
        .all()
    )
    return [row.id for row in rows]


def search_occurrences(db: Session, term: str, local_tz: ZoneInfo) -> FetchResult:
    """Every occurrence matching ``term``, oldest first, and the failing feeds."""
    result = FetchResult()
    if not term or not term.strip():
        return result

    start_day, end_day = cache_window(local_tz)
    found = collect_occurrences(
        db,
        start_day=start_day,
        end_day_exclusive=end_day,
        local_tz=local_tz,
        use_cache=True,
    )
    result.failures = found.failures

    groups: list[list[Occurrence]] = [found.occurrences]
    outside = _one_offs_outside(db, start_day, end_day)
    if outside:
        # Each is one occurrence, so the widest span covering them all costs
        # nothing extra to expand.
        events = db.query(Event).filter(Event.id.in_(outside)).all()
        span_start, span_end = window_bounds(
            date.fromisoformat(min(event.start_date for event in events)),
            date.fromisoformat(max(event.end_date for event in events)) + timedelta(days=1),
            local_tz,
        )
        groups.append(
            collect_native(
                db,
                window_start=span_start,
                window_end=span_end,
                local_tz=local_tz,
                event_ids=outside,
            )
        )

    merged = merge_occurrences(groups) if len(groups) > 1 else found.occurrences
    result.occurrences = [occurrence for occurrence in merged if matches(occurrence, term)]
    return result
