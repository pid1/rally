"""What Home Screen widgets need from Rally, and the rules they share with MCP.

A widget runs on a phone with no person watching it: a handful of calls per
refresh, small responses, every thirty minutes. This module holds the pieces
the widget endpoint (``rally.routers.widget``) and the list endpoints share:

- **Deep links.** ``RALLY_PUBLIC_URL`` is the https:// address Rally is reached
  at (Tailscale Serve's ``https://<machine>.<tailnet>.ts.net``). When it is
  set, every to-do, shopping item and event carries a ``url`` that opens it in
  Rally; when it is not, ``url`` is null and nothing links anywhere.
- **Lateness.** ``days_late`` and the order a glance reads to-dos in, both in
  the household's time zone.
- **The next event.** The same rule the widget used on the phone.
- **Change checks.** ``changed_since`` answers "has anything on this list
  changed since I last looked?" so a poll that finds nothing new is one tiny
  request instead of a full list.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from rally.models import AuditEvent
from rally.utils.timezone import ensure_utc, now_utc

PUBLIC_URL_ENV = "RALLY_PUBLIC_URL"

# A to-do more than this many days late is "stale": still open, but read after
# everything else rather than at the top of a small screen forever.
LATE_WINDOW_DAYS = 21

# An event already under way gives way to the next one this close to its start,
# unless it only just began itself.
NEXT_EVENT_HANDOFF = timedelta(minutes=10)

# A timed event this long ("Out of office" for two weeks) is a backdrop, not
# something to be on time for: it never hides the shorter events inside it.
BACKDROP_EVENT = timedelta(hours=24)


# --- Deep links ----------------------------------------------------------------


def public_base_url() -> str | None:
    """Rally's public https:// base URL, without a trailing slash, or None.

    Only https is accepted: a widget may only open https links on a fixed host,
    and a mistyped http:// value would otherwise produce links that never work.
    """
    value = (os.environ.get(PUBLIC_URL_ENV) or "").strip().rstrip("/")
    if not value.lower().startswith("https://") or len(value) <= len("https://"):
        return None
    return value


def _link(path: str, query: dict | None = None) -> str | None:
    base = public_base_url()
    if base is None:
        return None
    suffix = f"?{urlencode(query)}" if query else ""
    return f"{base}{path}{suffix}"


def todo_url(todo_id: int) -> str | None:
    return _link(f"/todos/{todo_id}")


def shopping_item_url(item_id: int) -> str | None:
    return _link(f"/shopping/items/{item_id}")


def event_url(event_id: int | None, local_date: str | None) -> str | None:
    """A Rally event opens on its own day; an external one opens its day."""
    if event_id is not None:
        return _link(f"/calendar/events/{event_id}", {"date": local_date} if local_date else None)
    if local_date:
        return _link("/calendar", {"date": local_date})
    return None


# --- To-dos --------------------------------------------------------------------


def days_late(due_date: str | None, today: date) -> int | None:
    """Whole days past due in the household's zone: 0 when due today or later.

    None when the to-do has no due date (or one Rally cannot read).
    """
    if not due_date:
        return None
    try:
        due = date.fromisoformat(due_date)
    except ValueError:
        return None
    return max(0, (today - due).days)


def glance_rank(due_date: str | None, created_at: datetime | None, today: date) -> tuple:
    """Sort key for open to-dos on a small screen.

    Late (up to three weeks) first, most late first; then due today; then
    dated, soonest first; then undated, newest first; then stale ones, more
    than three weeks late, at the bottom.
    """
    late = days_late(due_date, today)
    created = -(ensure_utc(created_at).timestamp()) if created_at else 0.0
    if late is None:
        return (3, 0, created)
    due = date.fromisoformat(due_date)
    if late > LATE_WINDOW_DAYS:
        return (4, -late, created)
    if late > 0:
        return (0, -late, created)
    if due == today:
        return (1, 0, created)
    return (2, (due - today).days, created)


# --- Events --------------------------------------------------------------------


def pick_next_event(events: list[dict], now: datetime) -> dict | None:
    """The event a glance should lead with.

    ``events`` carry ``start``/``end`` as aware datetimes and ``all_day``.
    Timed events are preferred: an all-day event is only "next" when nothing
    timed is left today or tomorrow, and a timed event of 24 hours or more only
    when there is nothing else at all. An event under way stays next until the
    following one starts within ten minutes, unless the current one began
    less than ten minutes ago.
    """
    ahead = sorted((e for e in events if e["end"] > now), key=lambda e: e["start"])
    timed = [e for e in ahead if not e["all_day"] and e["end"] - e["start"] < BACKDROP_EVENT]
    if not timed:
        all_day = [e for e in ahead if e["all_day"]]
        return next(iter(all_day or ahead), None)
    current = [e for e in timed if e["start"] <= now]
    upcoming = [e for e in timed if e["start"] > now]
    if not current:
        return upcoming[0]
    latest = max(current, key=lambda e: e["start"])
    if not upcoming:
        return latest
    following = upcoming[0]
    following_soon = following["start"] - now <= NEXT_EVENT_HANDOFF
    current_just_began = now - latest["start"] < NEXT_EVENT_HANDOFF
    if following_soon and not current_just_began:
        return following
    return latest


def epoch_ms(value: datetime) -> int:
    return int(ensure_utc(value).timestamp() * 1000)


# --- Change checks ---------------------------------------------------------------


def changed_since(db: Session, tables: tuple[str, ...], since: datetime, tz: ZoneInfo) -> bool:
    """Whether anything in ``tables`` was written after ``since``.

    Answered from the audit log, which records every create, update and delete
    (deletes included, which no ``updated_at`` can show). A new local day since
    ``since`` always counts as a change: completed items leave the list at
    midnight without anything being written.

    The query reads the audit table through Core, so it is not itself recorded
    as a read of the audit log; only its answer ever leaves Rally.
    """
    since_utc = ensure_utc(since)
    now = now_utc()
    if since_utc > now:
        return True  # a clock ahead of Rally's: don't promise nothing changed
    if since_utc.astimezone(tz).date() != now.astimezone(tz).date():
        return True
    table = AuditEvent.__table__
    query = (
        select(table.c.id)
        .where(
            table.c.entity_type.in_(tables),
            table.c.occurred_at > since_utc.replace(tzinfo=None),
            table.c.outcome == "success",
            table.c.action.not_like("%.read"),
        )
        .limit(1)
    )
    return db.execute(query).first() is not None
