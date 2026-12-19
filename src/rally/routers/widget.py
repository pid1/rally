"""Everything a Home Screen glance needs, in one small response.

``GET /api/widget/today`` is what a phone widget calls every half hour: the
next event, today's and tomorrow's events, the open to-dos in the order a
small screen should read them, and the open shopping list, all in the
household's time zone and with no descriptions. It reads only Rally's own
tables and the calendar cache, never the network or an LLM, so it stays cheap
however often it is polled.

Titles of events from external calendars (and of bookings made through the
busy-only tools) are someone else's words: each such event says
``external: true``, and rally-mcp's ``widget_today`` tool marks them as
untrusted content for Claude.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rally import widget
from rally.calendars.occurrence import SOURCE_NATIVE
from rally.calendars.sources import collect_occurrences
from rally.database import get_db
from rally.models import FamilyMember, ShoppingItem, ShoppingStore, Todo
from rally.recurrence import process_recurring_todos
from rally.utils.settings import local_timezone_name
from rally.utils.timezone import now_utc

router = APIRouter(prefix="/api/widget", tags=["widget"])

MAX_EVENTS = 30
MAX_TODOS = 20
MAX_SHOPPING = 40
# Long enough for any real title; a pasted paragraph is cut, not shipped whole.
MAX_TITLE = 120


def _clip(text: str | None) -> str:
    text = (text or "").strip()
    return text if len(text) <= MAX_TITLE else text[: MAX_TITLE - 1].rstrip() + "…"


def _events(db: Session, tz: ZoneInfo, now: datetime) -> tuple[list[dict], list[str]]:
    today = now.astimezone(tz).date()
    result = collect_occurrences(
        db,
        start_day=today,
        end_day_exclusive=today + timedelta(days=2),
        local_tz=tz,
        use_cache=True,
        cache_only=True,
    )
    events = []
    for o in sorted(result.occurrences, key=lambda o: o.sort_key):
        if o.end <= now:
            continue
        who = list(o.attendees) or ([o.member] if o.member else [])
        events.append(
            {
                "id": str(o.event_id) if o.event_id is not None else o.uid,
                # Unique per occurrence; a recurring event's occurrences share id.
                "key": f"{o.event_id if o.event_id is not None else o.uid}@{o.start_local_date}",
                "event_id": o.event_id,
                "title": _clip(o.title),
                "who": ", ".join(who),
                "member_color": o.member_color,
                "start": o.start,
                "end": o.end,
                "start_ms": widget.epoch_ms(o.start),
                "end_ms": widget.epoch_ms(o.end),
                "start_date": o.start_local_date,
                "all_day": o.all_day,
                "time_label": o.time_label(tz),
                "calendar": o.calendar_label,
                "external": o.source != SOURCE_NATIVE or o.booked_by_connection,
                "url": widget.event_url(o.event_id, o.start_local_date),
            }
        )
    failures = [_clip(str(f)) for f in result.failures]
    return events[:MAX_EVENTS], failures


def _public(event: dict | None) -> dict | None:
    if event is None:
        return None
    return {k: v for k, v in event.items() if k not in ("start", "end")}


def _todos(db: Session, tz: ZoneInfo, now: datetime) -> dict:
    today = now.astimezone(tz).date()
    members = dict(db.query(FamilyMember.id, FamilyMember.name).all())
    open_todos = db.query(Todo).filter(Todo.completed == False).all()  # noqa: E712
    ranked = sorted(open_todos, key=lambda t: widget.glance_rank(t.due_date, t.created_at, today))
    late = 0
    due_today = 0
    for todo in open_todos:
        days = widget.days_late(todo.due_date, today)
        if days:
            late += 1
        elif todo.due_date == today.isoformat():
            due_today += 1
    return {
        "open": len(open_todos),
        "late": late,
        "due_today": due_today,
        "items": [
            {
                "id": t.id,
                "title": _clip(t.title),
                "due_date": t.due_date,
                "days_late": widget.days_late(t.due_date, today),
                "assigned_to": members.get(t.assigned_to) if t.assigned_to else None,
                "recurring": t.recurring_todo_id is not None,
                "url": widget.todo_url(t.id),
            }
            for t in ranked[:MAX_TODOS]
        ],
    }


def _shopping(db: Session) -> dict:
    stores = dict(db.query(ShoppingStore.id, ShoppingStore.name).all())
    items = (
        db.query(ShoppingItem)
        .filter(ShoppingItem.completed == False)  # noqa: E712
        .order_by(ShoppingItem.sort_order.asc(), ShoppingItem.created_at.desc())
        .all()
    )

    # The list page's order: named stores A-Z, "Anywhere" last, and each
    # store's items as they were arranged.
    def group(item: ShoppingItem) -> tuple:
        name = stores.get(item.store_id)
        return (1, "") if name is None else (0, name.casefold())

    ordered = sorted(items, key=group)  # stable: keeps the hand order inside a store
    return {
        "open": len(items),
        "items": [
            {
                "id": i.id,
                "name": _clip(i.name),
                "note": _clip(i.note) or None,
                "store_id": i.store_id if i.store_id in stores else None,
                "store_name": stores.get(i.store_id),
                "url": widget.shopping_item_url(i.id),
            }
            for i in ordered[:MAX_SHOPPING]
        ],
    }


@router.get("/today")
def widget_today(db: Session = Depends(get_db)):
    """A Home Screen glance: next event, today and tomorrow, open to-dos and shopping.

    Times are in the household's zone; events carry epoch milliseconds too.
    Lists are always present (empty when there is nothing) and capped: 30
    events, 20 to-dos, 40 shopping items, with the full counts alongside.
    """
    tz_name = local_timezone_name(db)
    tz = ZoneInfo(tz_name)
    now = now_utc()
    # The list endpoint does the same: a series due today appears on its own.
    process_recurring_todos(db)
    events, failures = _events(db, tz, now)
    return {
        "generated_at": now.astimezone(tz).isoformat(timespec="seconds"),
        "timezone": tz_name,
        "next_event": _public(widget.pick_next_event(events, now)),
        "events": [_public(e) for e in events],
        "unavailable_calendars": failures,
        "todos": _todos(db, tz, now),
        "shopping": _shopping(db),
    }
