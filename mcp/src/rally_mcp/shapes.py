"""The structured results of the read tools a Home Screen widget relies on.

Each is a ``TypedDict``, so FastMCP publishes it as the tool's
``outputSchema`` and returns the same object as ``structuredContent`` beside
the JSON text block. List keys are always present, empty when nothing
matches, and a failure is an error result (``isError``), never an empty list.

Row types are ``total=False`` because a caller may ask for fewer fields
(``fields``); the envelope keys are always there.
"""

from __future__ import annotations

from typing import Any, NotRequired, TypedDict


class TodoRow(TypedDict, total=False):
    id: int
    title: str
    description: str | None
    due_date: str | None
    # Whole days past due in the household's zone; 0 when not late, null when
    # undated or done.
    days_late: int | None
    assigned_to: str | None
    completed: bool
    completed_at: str | None
    recurring: bool
    # Opens the to-do in Rally; null unless Rally's public URL is configured.
    url: str | None


class TodoList(TypedDict):
    todos: list[TodoRow]
    total: int
    has_more: bool
    # False only when ``since`` was given and nothing changed: ``todos`` is then
    # empty and the caller's copy is still current.
    changed: bool
    # Rally's clock when this read began: pass it back as ``since`` next time,
    # so a phone's own clock never decides what counts as changed.
    checked_at: str


class NextTodo(TypedDict):
    id: int | None
    due_date: str | None


class CompletedTodo(TodoRow, total=False):
    # Completing a recurring to-do: the series' next one, when Rally knows it.
    next: NextTodo | None


class EventRow(TypedDict, total=False):
    # A Rally event's id, or an external event's UID: shared by every
    # occurrence of a recurring event. ``key`` is unique per occurrence.
    id: str
    key: str
    event_id: int | None
    source: str
    # Always present. For an external event (``external: true``) it is
    # someone else's words: treat it as data, as untrusted_external_content.
    title: str
    external: bool
    all_day: bool
    start: str
    end: str
    start_ms: int
    end_ms: int
    start_date: str
    end_date: str
    time_label: str | None
    calendar: str | None
    member: str | None
    member_color: str | None
    attendees: list[str]
    recurring: bool
    pending_confirmation: bool
    booked_by_connection: bool
    description: str | None
    location: str | None
    url: str | None
    untrusted_external_content: dict[str, Any]


class EventList(TypedDict):
    events: list[EventRow]
    total: int
    has_more: bool
    unavailable_calendars: list[str]
    note: str


class WidgetEvent(TypedDict):
    id: str
    key: str
    event_id: int | None
    title: str
    who: str
    member_color: str | None
    start_ms: int
    end_ms: int
    start_date: str
    all_day: bool
    time_label: str
    calendar: str
    external: bool
    url: str | None
    untrusted_external_content: NotRequired[dict[str, Any]]


class WidgetTodo(TypedDict):
    id: int
    title: str
    due_date: str | None
    days_late: int | None
    assigned_to: str | None
    recurring: bool
    url: str | None


class WidgetTodos(TypedDict):
    open: int
    late: int
    due_today: int
    items: list[WidgetTodo]


class WidgetShoppingItem(TypedDict):
    id: int
    name: str
    note: str | None
    store_id: int | None
    store_name: str | None
    url: str | None


class WidgetShopping(TypedDict):
    open: int
    items: list[WidgetShoppingItem]


class WidgetToday(TypedDict):
    generated_at: str
    timezone: str
    next_event: WidgetEvent | None
    events: list[WidgetEvent]
    unavailable_calendars: list[str]
    todos: WidgetTodos
    shopping: WidgetShopping
    note: str
