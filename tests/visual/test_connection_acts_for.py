"""The Connections page's Acts for and Calendar fields (#378), as the page draws and sends them.

``GET /api/connections`` is answered here, so the household, its Rally
calendars and the connections are fixed: Dad has two Rally calendars, Jake
one, Emma none. Saving is answered too and only the request is checked.
"""

from __future__ import annotations

import json

DESKTOP = {"width": 1280, "height": 900}

MEMBERS = [
    {"id": 1, "name": "Dad"},
    {"id": 2, "name": "Mom"},
    {"id": 3, "name": "Jake"},
    {"id": 4, "name": "Emma"},
]
CALENDARS = [
    {"id": 11, "label": "Dad's Calendar", "family_member_id": 1},
    {"id": 12, "label": "Mom's Calendar", "family_member_id": 2},
    {"id": 13, "label": "Jake's Calendar", "family_member_id": 3},
    {"id": 14, "label": "Dad's Work Calendar", "family_member_id": 1},
]


def _connection(**overrides):
    base = {
        "id": "c-1",
        "name": "Jake's study helper",
        "auth_method": "token",
        "preset": "custom",
        "tools": ["create_todo"] * 6,
        "ip_allowlist": ["34.67.146.145/32"],
        "status": "enabled",
        "legacy": False,
        "authorized_by": "Mom",
        "authorized_by_id": 2,
        "acts_for": "Jake",
        "acts_for_id": 3,
        "calendar_id": None,
        "calendar": None,
        "endpoint_path": "/mcp/c/abc123",
        "endpoint_url": "https://mcp.example.com/mcp/c/abc123",
        "token_hint": "rly_8f2c",
        "expires_at": None,
        "expired": False,
        "first_used_at": None,
        "last_seen_at": None,
        "last_ip": None,
        "created_at": "2026-12-01T00:00:00Z",
        "revoked_at": None,
        "sign_ins": [],
    }
    return {**base, **overrides}


STATE = {
    "mcp_enabled": True,
    "public_url": "https://mcp.example.com",
    "presets": [
        {"id": "full", "label": "Full access", "tools": ["create_todo"]},
        {"id": "busy", "label": "Busy-only", "tools": []},
        {"id": "custom", "label": "Custom", "tools": []},
    ],
    "ip_presets": [],
    "catalog": [
        {"name": "create_todo", "scope": "todos:write", "label": "To-dos", "summary": "Create"}
    ],
    "members": MEMBERS,
    "calendars": CALENDARS,
    "connections": [
        _connection(),
        _connection(
            id="c-2",
            name="Dentist voice agent",
            authorized_by="Dad",
            authorized_by_id=1,
            acts_for="Dad",
            acts_for_id=1,
            calendar_id=14,
            calendar="Dad's Work Calendar",
            endpoint_path="/mcp/c/def456",
            endpoint_url="https://mcp.example.com/mcp/c/def456",
        ),
        _connection(
            id="legacy",
            name="Claude (legacy)",
            auth_method="oauth",
            legacy=True,
            authorized_by=None,
            authorized_by_id=None,
            acts_for="Everyone",
            acts_for_id=None,
            endpoint_path="/mcp",
            endpoint_url="https://mcp.example.com/mcp",
        ),
    ],
}


CLOSED = "() => document.getElementById('connection-modal-overlay').style.display === 'none'"


def _open(browser, live_server, sent):
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()

    def answer(route):
        if route.request.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(STATE))
            return
        sent.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(
            status=201, content_type="application/json", body=json.dumps(_connection(id="c-new"))
        )

    page.route("**/api/connections", answer)
    page.goto(f"{live_server}/connections")
    page.wait_for_selector("#connections-list .editable-item")
    return context, page


def test_each_row_says_who_it_acts_for(browser, live_server):
    context, page = _open(browser, live_server, [])
    try:
        lines = page.locator("#connections-list .assignee-label").all_inner_texts()
        # Jake has one calendar, so none is named; Dad has two, so his is.
        assert lines[0].startswith("Acts for Jake · Token rly_8f2c… created by Mom, no expiry")
        assert lines[2].startswith("Acts for Dad (Dad's Work Calendar) · Token")
        # Everyone with four Rally calendars names the one it would use.
        assert lines[4].startswith("Acts for Everyone (Dad's Calendar) · OAuth, any household")
    finally:
        context.close()


def test_the_calendar_field_follows_acts_for(browser, live_server):
    context, page = _open(browser, live_server, [])
    try:
        page.click("#btn-new-connection")
        acts_for = page.locator("#connection-acts-for")
        calendar = page.locator("#connection-calendar")
        group = page.locator("#connection-calendar-group")
        assert acts_for.locator("option").all_inner_texts() == [
            "Choose…",
            "Everyone",
            "Dad",
            "Mom",
            "Jake",
            "Emma",
        ]
        assert acts_for.input_value() == ""
        assert group.is_hidden()

        acts_for.select_option("1")  # Dad: two calendars, a choice to make
        assert group.is_visible()
        assert calendar.locator("option").all_inner_texts() == [
            "Dad's Calendar",
            "Dad's Work Calendar",
        ]
        assert calendar.input_value() == "11"

        acts_for.select_option("3")  # Jake: one, used without asking
        assert group.is_hidden()
        acts_for.select_option("4")  # Emma: none, one is made on the first event
        assert group.is_hidden()

        acts_for.select_option("everyone")  # every Rally calendar, by owner
        assert group.is_visible()
        assert calendar.locator("optgroup").evaluate_all("gs => gs.map(g => g.label)") == [
            "Dad",
            "Mom",
            "Jake",
        ]
        assert calendar.input_value() == "11"
    finally:
        context.close()


def test_save_refuses_no_choice_then_sends_it(browser, live_server):
    sent = []
    context, page = _open(browser, live_server, sent)
    try:
        page.click("#btn-new-connection")
        page.fill("#connection-name", "Dentist voice agent")
        page.click("#connection-form button[type=submit]")
        message = page.locator("#connection-acts-for-message")
        assert message.is_visible()
        assert message.inner_text() == "Choose who this connection acts for."
        assert sent == []

        page.locator("#connection-acts-for").select_option("1")
        page.locator("#connection-calendar").select_option("14")
        page.click("#connection-form button[type=submit]")
        page.wait_for_function(CLOSED)
        assert sent and sent[0]["acts_for"] == 1 and sent[0]["calendar_id"] == 14

        # Everyone, left on the default calendar, sends null for both.
        page.click("#btn-new-connection")
        page.fill("#connection-name", "Household helper")
        page.locator("#connection-acts-for").select_option("everyone")
        page.click("#connection-form button[type=submit]")
        page.wait_for_function(CLOSED)
        assert sent[-1]["acts_for"] is None and sent[-1]["calendar_id"] is None
    finally:
        context.close()


def test_edit_starts_at_the_connections_values(browser, live_server):
    context, page = _open(browser, live_server, [])
    try:
        page.click("[data-edit='c-2']")
        assert page.locator("#connection-acts-for").input_value() == "1"
        assert page.locator("#connection-calendar").input_value() == "14"
    finally:
        context.close()
