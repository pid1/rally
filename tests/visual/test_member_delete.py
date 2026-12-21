"""Settings → Delete on a family member (#361), as the page draws and sends it.

The server is shared by the whole session, so the delete itself is answered
here rather than carried out: what is checked is what the modal asks, what it
shows as the answers change, and the request it sends.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

DESKTOP = {"width": 1280, "height": 900}


def _question(calendar_id, *, deleted=False, solo=False):
    """What the server would say: one Rally calendar of three events, one of
    them on a day of its own with a packing list."""
    return {
        "calendars": [
            {"id": calendar_id, "label": "Mom's Calendar", "cal_type": "native", "event_count": 3}
        ],
        "solo_count": 0 if deleted else 1,
        "packing_lists": (
            {
                "count": 2,
                "message": "This takes 2 packing lists off their days.",
                "keep_label": "Keep all 2 packing lists",
                "remove_label": "Remove all 2 packing lists",
            }
            if deleted or solo
            else {"count": 0, "message": "", "keep_label": "", "remove_label": ""}
        ),
        "connections": [],
        "last_alert_recipient": False,
    }


def test_the_modal_asks_for_every_answer_and_sends_them(browser, live_server):
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()
    sent = []
    try:
        page.goto(f"{live_server}/settings#all")
        page.wait_for_selector("#family-list .editable-item")
        page.wait_for_selector("#calendar-list .editable-item")
        mom = page.evaluate("() => familyMembers.find(m => m.name === 'Mom')")
        calendar_id = page.evaluate(
            "id => calendars.find(c => c.family_member_id === id && c.cal_type === 'native').id",
            mom["id"],
        )

        def answer_question(route):
            query = parse_qs(urlparse(route.request.url).query)
            body = _question(
                calendar_id,
                deleted=f"{calendar_id}:delete" in query.get("calendar", []),
                solo="solo" in query,
            )
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

        def answer_delete(route):
            if route.request.method != "DELETE":
                route.continue_()
                return
            sent.append(parse_qs(urlparse(route.request.url).query))
            route.fulfill(status=204, body="")

        page.route(f"**/api/family/{mom['id']}/delete-question*", answer_question)
        page.route(f"**/api/family/{mom['id']}?*", answer_delete)

        page.evaluate("id => confirmDeleteMember(id)", mom["id"])
        confirm = page.locator("#btn-member-delete-confirm")
        page.wait_for_function("() => document.getElementById('member-delete-intro').textContent")

        assert page.locator("#member-delete-intro").inner_text() == (
            "Delete Mom? Choose what happens to Mom's calendars."
        )
        action = page.locator(f"#member-delete-cal-{calendar_id}")
        assert action.locator("option").all_inner_texts()[:2] == [
            "Choose…",
            "Delete it and its 3 events",
        ]
        assert confirm.is_disabled()
        assert page.locator("#member-delete-solo-label").inner_text() == (
            "Delete 1 event only Mom is on"
        )
        assert page.locator("#member-delete-packing-group").is_hidden()
        assert page.locator("#member-delete-connections").is_hidden()
        assert page.locator("#member-delete-alerts").is_hidden()

        # Moving needs somewhere to go before it is an answer.
        action.select_option("move")
        target = page.locator(f"[data-calendar-id='{calendar_id}'] [data-role='target']")
        assert target.is_visible()
        assert confirm.is_disabled()
        target.select_option(index=1)
        page.wait_for_function(
            "() => !document.getElementById('btn-member-delete-confirm').disabled"
        )

        # Deleting the only-Mom event asks about its packing lists.
        page.locator("#member-delete-solo").check()
        page.wait_for_selector("#member-delete-packing-group:not([hidden])")
        assert page.locator("#member-delete-keep-label").inner_text() == "Keep all 2 packing lists"
        assert confirm.is_disabled()

        # Deleting the calendar takes that event with it.
        action.select_option("delete")
        page.wait_for_selector("#member-delete-solo-group[hidden]", state="attached")
        assert target.is_hidden()
        page.locator("input[name='member-delete-release'][value='remove']").check()
        assert confirm.is_enabled()

        confirm.click()
        page.wait_for_function(
            "() => getComputedStyle(document.getElementById('member-delete-modal-overlay')).display === 'none'"
        )
        assert sent == [{"calendar": [f"{calendar_id}:delete"], "release": ["remove"]}]
    finally:
        context.close()


def test_the_modal_lists_their_connections_and_the_last_alert_recipient(browser, live_server):
    """#380: read-only blocks that say what the delete does to access, and
    never hold Delete back. A member with no calendar opens the modal for them
    alone."""
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()
    try:
        page.goto(f"{live_server}/settings#all")
        page.wait_for_selector("#family-list .editable-item")
        mom = page.evaluate("() => familyMembers.find(m => m.name === 'Mom')")
        body = {
            "calendars": [],
            "solo_count": 0,
            "packing_lists": {"count": 0, "message": "", "keep_label": "", "remove_label": ""},
            "connections": [
                {"id": "a", "name": "Study <helper>", "auth_method": "oauth", "status": "enabled"},
                {"id": "b", "name": "Homework timer", "auth_method": "token", "status": "enabled"},
                {"id": "c", "name": "Old tablet", "auth_method": "oauth", "status": "disabled"},
                {"id": "d", "name": "Chore bot", "auth_method": "token", "status": "disabled"},
            ],
            "last_alert_recipient": True,
        }
        page.route(
            f"**/api/family/{mom['id']}/delete-question*",
            lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps(body)
            ),
        )

        page.evaluate("id => confirmDeleteMember(id)", mom["id"])
        page.wait_for_selector("#member-delete-connections:not([hidden])")

        assert page.locator("#member-delete-connections-list p").all_inner_texts() == [
            "These will be disabled, since Mom set them up:",
            "Study <helper> · OAuth",
            "Homework timer · Token",
            "Already disabled; whoever signs in first after it's enabled will own it:",
            "Old tablet · OAuth",
            "Already disabled, and can't be turned back on:",
            "Chore bot · Token",
        ]
        assert page.locator("#member-delete-alerts").is_visible()
        assert page.locator("#member-delete-alerts-message").inner_text() == (
            "Mom is the only one who gets access alerts. After this, nobody will until "
            "someone is chosen under Settings → Claude (MCP)."
        )
        # Nothing to answer, so Delete is ready.
        assert page.locator("#btn-member-delete-confirm").is_enabled()
        page.locator("#btn-member-delete-cancel").click()
    finally:
        context.close()


def _connections_body(rows):
    """Just what the member-delete modal reads from GET /api/connections."""
    return {"connections": rows}


def _route_access(page, member_id, question_connections, connection_rows):
    body = {
        "calendars": [],
        "solo_count": 0,
        "packing_lists": {"count": 0, "message": "", "keep_label": "", "remove_label": ""},
        "connections": question_connections,
        "last_alert_recipient": False,
    }
    page.route(
        f"**/api/family/{member_id}/delete-question*",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)
        ),
    )
    page.route(
        "**/api/connections",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_connections_body(connection_rows)),
        ),
    )


def test_the_modal_names_connections_that_act_for_them(browser, live_server):
    """#378: the connections that act for the member, from GET /api/connections,
    on a line above the buttons. One Mom set up that also acts for her is named
    once, in the #380 list, and says so."""
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()
    try:
        page.goto(f"{live_server}/settings#all")
        page.wait_for_selector("#family-list .editable-item")
        mom = page.evaluate("() => familyMembers.find(m => m.name === 'Mom')")
        dad = page.evaluate("() => familyMembers.find(m => m.name === 'Dad')")
        _route_access(
            page,
            mom["id"],
            [{"id": "c-both", "name": "Mom's Claude", "auth_method": "oauth", "status": "enabled"}],
            [
                {
                    "id": "c-both",
                    "name": "Mom's Claude",
                    "status": "enabled",
                    "acts_for_id": mom["id"],
                },
                {
                    "id": "c-voice",
                    "name": "Dentist voice agent",
                    "status": "enabled",
                    "acts_for_id": mom["id"],
                },
                {
                    "id": "c-help",
                    "name": "Mom's <helper>",
                    "status": "enabled",
                    "acts_for_id": mom["id"],
                },
                {
                    "id": "c-old",
                    "name": "Old tutor",
                    "status": "disabled",
                    "acts_for_id": mom["id"],
                },
                {"id": "c-gone", "name": "Retired", "status": "revoked", "acts_for_id": mom["id"]},
                {
                    "id": "c-dad",
                    "name": "Dad's agent",
                    "status": "enabled",
                    "acts_for_id": dad["id"],
                },
            ],
        )

        page.evaluate("id => confirmDeleteMember(id)", mom["id"])
        page.wait_for_selector("#member-delete-acts-for:not([hidden])")

        assert page.locator("#member-delete-connections-list p").all_inner_texts() == [
            "These will be disabled, since Mom set them up:",
            "Mom's Claude · OAuth · also acts for Mom",
        ]
        assert page.locator("#member-delete-acts-for p").all_inner_texts() == [
            'Disables 2 connections that act for Mom: "Dentist voice agent" and "Mom\'s <helper>".',
            '"Old tutor" acts for Mom, and will act for Everyone.',
        ]
        assert page.locator("#btn-member-delete-confirm").is_enabled()
        page.locator("#btn-member-delete-cancel").click()
    finally:
        context.close()


def test_one_connection_acting_for_them_opens_the_modal(browser, live_server):
    """Nothing else to settle, but a connection acts for them: the modal, not
    the shared dialog, so it can say so."""
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()
    try:
        page.goto(f"{live_server}/settings#all")
        page.wait_for_selector("#family-list .editable-item")
        mom = page.evaluate("() => familyMembers.find(m => m.name === 'Mom')")
        _route_access(
            page,
            mom["id"],
            [],
            [
                {
                    "id": "c-voice",
                    "name": "Dentist voice agent",
                    "status": "enabled",
                    "acts_for_id": mom["id"],
                }
            ],
        )

        page.evaluate("id => confirmDeleteMember(id)", mom["id"])
        page.wait_for_selector("#member-delete-acts-for:not([hidden])")
        assert page.locator("#member-delete-connections").is_hidden()
        assert page.locator("#member-delete-acts-for p").all_inner_texts() == [
            'Disables "Dentist voice agent", which acts for Mom.'
        ]
        page.locator("#btn-member-delete-cancel").click()
    finally:
        context.close()
