"""Who a connection acts for (#378), as rally-mcp's tools carry it.

Rally applies the defaults: a to-do with no assignee goes to the member the
connection acts for, and a busy check with no members asks about them. So the
tools must tell Rally apart "named nobody" (the key left out, or no
``members``) from ``Everyone`` (``assigned_to`` null, ``members=["Everyone"]``),
and their descriptions must say both, so the model knows.
"""

import asyncio
import json

from conftest import call_tool
from test_tools import result

from rally_mcp.rally import ConnectionInfo


def _tools(server):
    return {t.name: t for t in asyncio.run(server.mcp.list_tools(run_middleware=False))}


def _param(tool, name):
    return tool.parameters["properties"][name]["description"]


def test_create_todo_leaves_the_assignee_out_when_nobody_is_named(server, rally):
    result(call_tool(server.http, "create_todo", {"title": "Finish the worksheet"}))
    body = json.loads(rally.calls("/api/todos")[-1].content)
    assert "assigned_to" not in body


def test_create_todo_sends_null_for_everyone(server, rally):
    result(
        call_tool(
            server.http,
            "create_todo",
            {"title": "Return the library books", "assigned_to": "everyone"},
        )
    )
    body = json.loads(rally.calls("/api/todos")[-1].content)
    assert body["assigned_to"] is None


def test_update_todo_sends_null_for_everyone_and_ids_for_names(server, rally):
    result(call_tool(server.http, "update_todo", {"todo_id": 10, "assigned_to": "Everyone"}))
    assert json.loads(rally.calls("/api/todos/10")[-1].content) == {"assigned_to": None}
    result(call_tool(server.http, "update_todo", {"todo_id": 10, "assigned_to": "Sarah"}))
    assert json.loads(rally.calls("/api/todos/10")[-1].content) == {"assigned_to": 2}


def test_busy_tools_pass_everyone_and_leave_out_no_members(server, rally):
    window = {"start": "2026-10-29T00:00:00-05:00", "end": "2026-10-30T00:00:00-05:00"}
    result(call_tool(server.http, "check_availability", window))
    result(call_tool(server.http, "check_availability", {**window, "members": ["Everyone"]}))
    first, second = rally.calls("/api/busy/availability")
    assert "members" not in first.url.params
    assert second.url.params.get_list("members") == ["Everyone"]


def test_descriptions_state_the_default_and_the_everyone_value(server):
    tools = _tools(server)
    for name in ("create_todo", "update_todo"):
        assert "Everyone" in _param(tools[name], "assigned_to")
    assert "acts for" in _param(tools["create_todo"], "assigned_to")
    for name in ("check_availability", "find_free_slots", "book_appointment"):
        described = _param(tools[name], "members")
        assert "Everyone" in described and "acts for" in described, name
    attendees = _param(tools["create_event"], "attendees")
    assert "Everyone is not accepted" in attendees and "acts for" in attendees
    assert "acts for" in tools["create_event"].description


def test_connection_info_carries_who_it_acts_for():
    info = ConnectionInfo.from_rally(
        {
            "id": "c-1",
            "name": "Dentist voice agent",
            "auth_method": "token",
            "tools": [],
            "scopes": [],
            "acts_for": "Dad",
            "acts_for_id": 2,
            "calendar_id": 7,
            "calendar": "Dad's Calendar",
        }
    )
    assert (info.acts_for, info.calendar) == ("Dad", "Dad's Calendar")
    legacy = ConnectionInfo.from_rally(
        {"id": "legacy", "name": "Claude", "auth_method": "oauth", "legacy": True}
    )
    assert (legacy.acts_for, legacy.calendar) == ("Everyone", None)
