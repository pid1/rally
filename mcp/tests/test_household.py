"""The household's context and allergies: in the instructions, as a resource, and inline.

Each part goes only to a connection Rally gave the matching tool, and every
read is made under that tool's name so Rally checks and audits it.
"""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import FAMILY_CONTEXT_TEXT, call_tool, mcp_post

from rally_mcp import household
from rally_mcp.server import INSTRUCTIONS

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def initialize(http, path="/mcp/c/c-claude"):
    response = mcp_post(http, INIT, path=path)
    assert response.status_code == 200, response.text
    return response.json()["result"]["instructions"]


def structured(response):
    body = response.json()
    assert not body["result"].get("isError"), body
    return body["result"]["structuredContent"]


def test_a_full_access_session_starts_with_the_household(server, rally):
    instructions = initialize(server.http)
    assert instructions.startswith(INSTRUCTIONS)  # the safety lines stay first
    assert "Household context" in instructions
    assert "Kit: allergic to milk (high, confirmed), walnut (high, confirmed)" in instructions
    assert FAMILY_CONTEXT_TEXT in instructions
    (read,) = rally.calls("/api/family-context")
    assert read.headers["X-Rally-Mcp-Tool"] == "get_family_context"


def test_each_session_reads_it_fresh(server, rally):
    initialize(server.http)
    rally.family_context = {**rally.family_context, "text": "Now we keep kosher."}
    assert "Now we keep kosher." in initialize(server.http)


def test_a_connection_without_it_gets_the_usual_instructions(server, rally):
    assert initialize(server.http, "/mcp/c/c-shopping") == INSTRUCTIONS
    assert not rally.calls("/api/family-context")
    assert not rally.calls("/api/family-allergies")


def test_allergies_alone_without_the_context(server, rally):
    rally.connections["c-allergies"] = {
        **rally.connections["c-shopping"],
        "tools": ["shopping_list_items", "list_family_allergies"],
    }
    instructions = initialize(server.http, "/mcp/c/c-allergies")
    assert "allergic to milk" in instructions
    assert FAMILY_CONTEXT_TEXT not in instructions
    assert not rally.calls("/api/family-context")


def test_rally_down_still_starts_the_session(server, rally, monkeypatch):
    real = rally.handler

    def broken(request):
        if request.url.path == "/api/family-context":
            return httpx.Response(500, json={"detail": "boom"})
        return real(request)

    monkeypatch.setattr(rally, "handler", broken)
    assert initialize(server.http) == INSTRUCTIONS


def test_a_long_context_is_cut_and_the_allergies_kept_whole():
    allergies = {
        "members": [
            {
                "member": "Kit",
                "allergies": [{"allergen": "milk", "criticality": "high", "verified": True}],
            }
        ],
        "note": "Not a guarantee.",
    }
    text = "x" * 10_000
    out = household.compose(INSTRUCTIONS, text, allergies)
    assert len(out) <= household.MAX_INSTRUCTIONS
    assert "Kit: allergic to milk (high, confirmed)" in out
    assert out.endswith("call get_family_context for the rest)")
    short = household.compose(INSTRUCTIONS, "We eat at six.", allergies)
    assert short.endswith("We eat at six.")
    assert household.compose(INSTRUCTIONS, None, None) == INSTRUCTIONS


def test_food_tools_carry_the_household(server, rally):
    result = structured(call_tool(server.http, "shopping_list_items", {}, path="/mcp/c/c-claude"))
    assert result["household"] == {
        "allergies": [
            {
                "member": "Kit",
                "allergies": ["milk (high, confirmed)", "walnut (high, confirmed)"],
            }
        ],
        "more": "Call get_family_context for the household's full context.",
    }
    (read,) = rally.calls("/api/family-allergies")
    assert read.headers["X-Rally-Mcp-Tool"] == "list_family_allergies"
    # Cached briefly: a second food call does not read them again.
    call_tool(server.http, "list_recipes", {}, path="/mcp/c/c-claude")
    assert len(rally.calls("/api/family-allergies")) == 1


@pytest.mark.parametrize("name", ["list_notes", "list_todos"])
def test_other_tools_do_not(server, rally, name):
    result = structured(call_tool(server.http, name, {}, path="/mcp/c/c-claude"))
    assert "household" not in result


def test_a_connection_without_the_permissions_gets_no_household(server, rally):
    response = call_tool(server.http, "shopping_list_items", {}, path="/mcp/c/c-shopping")
    assert "household" not in response.text
    assert not rally.calls("/api/family-allergies")


def test_food_tool_descriptions_point_to_the_context(server):
    response = mcp_post(
        server.http,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        path="/mcp/c/c-claude",
    )
    tools = {t["name"]: t for t in response.json()["result"]["tools"]}
    for name in ("create_meal_plan", "list_recipes", "shopping_create_item"):
        assert "get_family_context" in tools[name]["description"], name
    assert "get_family_context" not in tools["list_notes"]["description"]
    assert "household" in tools["get_recipe"]["outputSchema"]["properties"]


def test_the_resource_goes_with_the_tool(server, rally):
    listing = mcp_post(
        server.http,
        {"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}},
        path="/mcp/c/c-claude",
    ).json()["result"]["resources"]
    assert [r["uri"] for r in listing] == [household.RESOURCE_URI]
    read = mcp_post(
        server.http,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": household.RESOURCE_URI},
        },
        path="/mcp/c/c-claude",
    ).json()["result"]["contents"][0]
    assert json.loads(read["text"])["history_id"] == 29

    hidden = mcp_post(
        server.http,
        {"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}},
        path="/mcp/c/c-shopping",
    ).json()["result"]["resources"]
    assert hidden == []
    refused = mcp_post(
        server.http,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": household.RESOURCE_URI},
        },
        path="/mcp/c/c-shopping",
    ).json()
    assert "error" in refused
    assert len(rally.calls("/api/family-context")) == 1
