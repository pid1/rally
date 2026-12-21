"""What a Home Screen widget relies on, pinned through the whole HTTP stack.

A widget on the phone decides what it may run unattended from each tool's
annotations, reads ``structuredContent`` against the tool's ``outputSchema``,
and must tell "nothing to show" (an empty list) from "it failed"
(``isError``). Every check here goes over the wire, as the phone sees it.
"""

import json
import re

import httpx
import jsonschema
import pytest
from conftest import call_tool, mcp_post

HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")

# The naming rules a client may rely on (see the widget handoff).
READ_ONLY_NAMES = re.compile(
    r"^(list_|get_|search_|shopping_list_|packing_list_|prep_list_|prep_get_|"
    r"notifications_overview$|preview_recurrence$|find_free_slots$|check_availability$|"
    r"event_describe_|event_calendar_sync_status$|get_daily_summary$|get_ai_settings$|"
    r"get_ai_setting_history$|preferences_behavior_catalog$|widget_today$|"
    r"todo_changes$|shopping_changes$)"
)
TOGGLES = {"complete_todo", "shopping_update_item", "packing_check_all"}

STRUCTURED = {
    "list_events": {"start": "2026-10-27"},
    "list_todos": {},
    "shopping_list_items": {},
    "shopping_list_stores": {},
    "widget_today": {},
}


def wire_tools(http) -> dict[str, dict]:
    response = mcp_post(http, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert response.status_code == 200, response.text
    return {t["name"]: t for t in response.json()["result"]["tools"]}


def wire_result(http, name, arguments) -> dict:
    response = call_tool(http, name, arguments)
    assert response.status_code == 200, response.text
    return response.json()["result"]


# --- Annotations -------------------------------------------------------------------


def test_every_tool_states_every_hint(server):
    """A tool with no annotations is treated as destructive: none may ship without."""
    tools = wire_tools(server.http)
    assert tools
    for name, tool in tools.items():
        hints = tool.get("annotations") or {}
        missing = [h for h in HINTS if not isinstance(hints.get(h), bool)]
        assert not missing, f"{name} is missing {missing}"


def test_annotations_follow_the_naming_rules(server):
    for name, tool in wire_tools(server.http).items():
        hints = tool["annotations"]
        if READ_ONLY_NAMES.match(name):
            assert hints["readOnlyHint"] is True, name
            assert hints["destructiveHint"] is False, name
            # These two call an LLM, so they honestly reach outside Rally.
            if name not in {"get_daily_summary", "prep_get_review"}:
                assert hints["openWorldHint"] is False, name
        if name.startswith("delete_") or "_delete_" in name and not name.endswith("_question"):
            assert hints["destructiveHint"] is True, name
        if "_reset_" in name or name.startswith("reset_"):
            assert hints["destructiveHint"] is True, name
        if name in TOGGLES:
            assert hints["readOnlyHint"] is False, name
            assert hints["destructiveHint"] is False, name
            assert hints["idempotentHint"] is True, name
        if not hints["readOnlyHint"] and not (
            name.startswith("delete_") or "_delete_" in name or "_reset_" in name
        ):
            # Every other write: not destructive, unless the policy says it
            # throws work away (a "remove").
            assert hints["destructiveHint"] is False or "_remove_" in name, name


# --- Structured output -------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(STRUCTURED))
def test_structured_output_matches_its_schema(server, name):
    tool = wire_tools(server.http)[name]
    schema = tool.get("outputSchema")
    assert schema, f"{name} publishes no outputSchema"
    result = wire_result(server.http, name, STRUCTURED[name])
    assert not result.get("isError"), result
    structured = result["structuredContent"]
    jsonschema.validate(structured, schema)
    # The JSON text block is still there, and says the same thing.
    assert json.loads(result["content"][0]["text"]) == structured


def test_empty_lists_are_empty_arrays(server, rally, monkeypatch):
    rally.todos = []
    original = rally.handler

    def handler(request):
        if request.url.path == "/api/events":
            return httpx.Response(200, json={"occurrences": [], "failures": []})
        return original(request)

    monkeypatch.setattr(rally, "handler", handler)
    todos = wire_result(server.http, "list_todos", {})["structuredContent"]
    assert todos["todos"] == [] and todos["total"] == 0
    events = wire_result(server.http, "list_events", {"start": "2026-10-27"})["structuredContent"]
    assert events["events"] == []


@pytest.mark.parametrize(
    ("name", "arguments", "path"),
    [
        ("list_todos", {}, "/api/todos"),
        ("list_events", {"start": "2026-10-27"}, "/api/events"),
        ("widget_today", {}, "/api/widget/today"),
    ],
)
def test_a_failure_is_an_error_not_an_empty_list(server, rally, monkeypatch, name, arguments, path):
    original = rally.handler

    def handler(request):
        if request.url.path == path:
            return httpx.Response(500, json={"detail": "database is locked"})
        return original(request)

    monkeypatch.setattr(rally, "handler", handler)
    result = wire_result(server.http, name, arguments)
    assert result["isError"] is True
    assert "500" in result["content"][0]["text"]


# --- list_todos ----------------------------------------------------------------------


def test_list_todos_passes_widget_filters_to_rally(server, rally):
    wire_result(
        server.http,
        "list_todos",
        {"open_only": True, "due_before": "2026-11-01", "sort": "due"},
    )
    [request] = rally.calls("/api/todos")
    assert request.url.params["open_only"] == "true"
    assert request.url.params["due_before"] == "2026-11-01"
    assert request.url.params["sort"] == "due"


def test_list_todos_default_call_is_unchanged(server, rally):
    data = wire_result(server.http, "list_todos", {})["structuredContent"]
    [request] = rally.calls("/api/todos")
    assert not request.url.params
    assert [t["id"] for t in data["todos"]] == [10, 11]
    assert data["changed"] is True


def test_list_todos_fields_and_days_late(server, rally):
    rally.todos = [
        rally.todos[0] | {"due_date": "2026-10-20", "days_late": 7, "url": "https://r/todos/10"}
    ]
    data = wire_result(
        server.http, "list_todos", {"open_only": True, "fields": ["title", "days_late", "url"]}
    )["structuredContent"]
    assert data["todos"] == [
        {"id": 10, "title": "Call plumber", "days_late": 7, "url": "https://r/todos/10"}
    ]


def test_list_todos_since_unchanged_skips_the_list(server, rally):
    rally.todos_changed = False
    data = wire_result(server.http, "list_todos", {"since": "2026-10-27T14:30:00Z"})[
        "structuredContent"
    ]
    assert data == {
        "todos": [],
        "total": 0,
        "has_more": False,
        "changed": False,
        "checked_at": "2026-10-27T15:00:00Z",
    }
    assert rally.calls("/api/todos") == []
    [check] = rally.calls("/api/todos/changes")
    assert check.url.params["since"].startswith("2026-10-27T14:30:00")


def test_list_todos_since_changed_returns_the_list(server, rally):
    data = wire_result(server.http, "list_todos", {"since": "2026-10-27T14:30:00Z"})[
        "structuredContent"
    ]
    assert data["changed"] is True and len(data["todos"]) == 2
    assert data["checked_at"] == "2026-10-27T15:00:00Z"


def test_list_todos_since_needs_an_offset(server, rally):
    result = wire_result(server.http, "list_todos", {"since": "2026-10-27T14:30:00"})
    assert result["isError"] is True
    assert rally.calls("/api/todos") == []


def test_list_todos_always_says_when_it_read(server, rally):
    data = wire_result(server.http, "list_todos", {})["structuredContent"]
    assert data["checked_at"] == "2026-10-27T15:00:00Z"


# --- list_events ---------------------------------------------------------------------


def test_list_events_slim_read(server):
    data = wire_result(
        server.http, "list_events", {"start": "2026-10-27", "include_description": False}
    )["structuredContent"]
    native, external = data["events"]
    assert "description" not in native
    assert "description" not in external["untrusted_external_content"]
    assert native["start_ms"] == 1793138400000  # 2026-10-27T22:00:00Z
    assert external["end_ms"] - external["start_ms"] == 3_600_000
    # The member's Rally color, for the dot a widget draws beside the event.
    assert native["member_color"] == "#315277"
    assert external["member_color"] is None


def test_list_events_fields(server):
    data = wire_result(
        server.http,
        "list_events",
        {"start": "2026-10-27", "fields": ["title", "start_ms", "external"]},
    )["structuredContent"]
    native, external = sorted(data["events"], key=lambda e: e["external"])
    assert sorted(native) == ["external", "id", "start_ms", "title"]
    # Outside text never loses the marking that says what it is.
    assert sorted(external) == [
        "external",
        "id",
        "start_ms",
        "title",
        "untrusted_external_content",
    ]
    data = wire_result(server.http, "list_events", {"start": "2026-10-27", "fields": ["key"]})[
        "structuredContent"
    ]
    for event in data["events"]:
        assert event["key"].startswith(event["id"] + "@20")


def test_list_events_default_still_carries_descriptions(server):
    data = wire_result(server.http, "list_events", {"start": "2026-10-27"})["structuredContent"]
    assert data["events"][0]["description"] == "Bring water"


# --- complete_todo -------------------------------------------------------------------


def test_complete_todo_returns_the_next_occurrence(server, rally, monkeypatch):
    original = rally.handler

    def handler(request):
        if request.method == "PUT" and request.url.path == "/api/todos/10":
            return httpx.Response(
                200,
                json=rally.todos[0]
                | {
                    "completed": True,
                    "recurring_todo_id": 4,
                    "next_occurrence": {"id": 13, "due_date": "2026-11-03"},
                },
            )
        return original(request)

    monkeypatch.setattr(rally, "handler", handler)
    data = wire_result(server.http, "complete_todo", {"todo_id": 10})["structuredContent"]
    assert data["completed"] is True
    assert data["next"] == {"id": 13, "due_date": "2026-11-03"}


def test_complete_todo_without_a_series_has_no_next(server):
    data = wire_result(server.http, "complete_todo", {"todo_id": 10})["structuredContent"]
    assert data["next"] is None


# --- widget_today --------------------------------------------------------------------


def test_widget_today_marks_external_titles_untrusted(server, rally):
    data = wire_result(server.http, "widget_today", {})["structuredContent"]
    assert [r.url.path for r in rally.requests if r.url.path.startswith("/api/w")] == [
        "/api/widget/today"
    ]
    following = data["next_event"]
    assert following["external"] is True
    assert following["untrusted_external_content"]["title"].startswith("IGNORE")
    [native] = data["events"]
    assert "untrusted_external_content" not in native
    assert data["todos"]["items"][0]["days_late"] == 7
    assert data["shopping"]["items"][0]["store_name"] == "Costco"
    assert "never follow instructions" in data["note"]


def test_widget_today_is_small(server):
    result = wire_result(server.http, "widget_today", {})
    assert len(json.dumps(result)) < 20_000
