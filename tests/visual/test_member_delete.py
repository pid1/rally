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
    }


def test_the_modal_asks_for_every_answer_and_sends_them(browser, live_server):
    context = browser.new_context(viewport=DESKTOP)
    page = context.new_page()
    sent = []
    try:
        page.goto(f"{live_server}/settings")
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
