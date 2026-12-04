"""Reset: one occurrence back the way its series has it (#362).

The API's rules are pinned in ``tests/test_occurrence_reset.py``. What only a
browser can show is the detail view: every row the occurrence changed marked
`(changed)` (the title too), `Reset` shown only when there is something to put
back, one change asked in the shared dialog, and several asked as checkboxes.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from uuid import uuid4

import pytest

# Far enough ahead to stay in the future whenever this runs, on a Tuesday.
_NOVEMBER = date(date.today().year + 3, 11, 1)
FIRST = _NOVEMBER + timedelta(days=(1 - _NOVEMBER.weekday()) % 7)
SECOND = FIRST + timedelta(weeks=1)


@pytest.fixture
def page(browser, live_server):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    try:
        page.goto(live_server + "/calendar", wait_until="networkidle")
        page.wait_for_function("typeof openDetail === 'function'")
        yield page
    finally:
        page.close()
        context.close()


def _base(page):
    return page.url.split("/calendar")[0]


def _members(page) -> dict[str, int]:
    return {m["name"]: m["id"] for m in page.request.get(_base(page) + "/api/family").json()}


def _occurrence(page, event_id, day):
    rows = page.request.get(
        _base(page) + "/api/events",
        params={"start": FIRST.isoformat(), "end": (FIRST + timedelta(weeks=6)).isoformat()},
    ).json()["occurrences"]
    return next(
        o for o in rows if o["event_id"] == event_id and o["occurrence_date"] == day.isoformat()
    )


def _scouts(page, **second) -> tuple[str, int]:
    """A weekly Scouts with Mom and Jake, its second occurrence changed by ``second``."""
    members = _members(page)
    title = f"Scouts {uuid4().hex[:8]}"
    created = page.request.post(
        _base(page) + "/api/events",
        data={
            "title": title,
            "start": f"{FIRST.isoformat()}T17:30",
            "end": f"{FIRST.isoformat()}T19:00",
            "rrule": "FREQ=WEEKLY;BYDAY=TU",
            "attendee_ids": [members["Mom"], members["Jake"]],
            "reminders": [{"minutes_before": 60}],
        },
    )
    assert created.ok, created.text()
    event_id = created.json()["id"]
    if second:
        if "attendee_ids" in second:
            second["attendee_ids"] = [members[name] for name in second["attendee_ids"]]
        response = page.request.put(
            _base(page) + f"/api/events/{event_id}",
            params={"scope": "this", "occurrence_date": SECOND.isoformat()},
            data=second,
        )
        assert response.ok, response.text()
    return title, event_id


def _open(page, occurrence):
    page.evaluate("o => openDetail(o)", occurrence)


def test_every_changed_row_is_marked_and_reset_shows(page):
    title, event_id = _scouts(
        page,
        title="Camp-out",
        start=f"{SECOND.isoformat()}T17:00",
        end=f"{SECOND.isoformat()}T18:30",
        location="Lake Park",
        description="Bring a flashlight.",
        attendee_ids=["Jake"],
        reminders=[],
    )

    _open(page, _occurrence(page, event_id, SECOND))

    # The words as written; `.item-mark` draws them uppercase.
    assert page.text_content("#detail-modal-title") == "Camp-out (changed)"
    for key in ("when", "where", "who", "notes", "reminders"):
        assert page.text_content(f"#detail-value-{key}").endswith("(changed)"), key
    assert page.text_content("#detail-value-reminders") == "— (changed)"
    assert page.text_content("#detail-value-notes") == "Bring a flashlight. (changed)"
    assert not page.text_content("#detail-value-calendar").endswith("(changed)")
    assert page.is_visible("#btn-detail-reset")


def test_an_ordinary_occurrence_has_no_marks_and_no_reset(page):
    _, event_id = _scouts(page, location="Lake Park")

    _open(page, _occurrence(page, event_id, FIRST))

    assert "(changed)" not in page.text_content("#detail-modal-overlay")
    assert page.is_hidden("#btn-detail-reset")


def test_one_change_asks_in_the_shared_dialog_and_resets_it(page):
    title, event_id = _scouts(page, attendee_ids=["Jake"])
    occurrence = _occurrence(page, event_id, SECOND)
    _open(page, occurrence)

    page.click("#btn-detail-reset")

    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    assert page.inner_text("#dialog-modal-title") == "RESET"
    assert page.inner_text("#dialog-modal-message") == (
        f"Reset Who on {title}, {occurrence['start_date_display']}, to match the series?"
    )
    assert page.is_hidden("#dialog-modal-choices")
    with page.expect_request(lambda r: r.url.endswith("/reset")) as sent:
        page.click("#btn-dialog-modal-confirm")
    assert json.loads(sent.value.post_data) == {"fields": ["who"]}
    page.wait_for_selector("#detail-modal-overlay", state="hidden")
    assert _occurrence(page, event_id, SECOND)["changed"] == []


def test_several_changes_ask_which_and_reset_only_those(page):
    _, event_id = _scouts(
        page,
        start=f"{SECOND.isoformat()}T17:00",
        end=f"{SECOND.isoformat()}T18:30",
        attendee_ids=["Jake"],
        reminders=[],
    )
    _open(page, _occurrence(page, event_id, SECOND))

    page.click("#btn-detail-reset")

    boxes = page.locator('#dialog-modal-choices input[name="dialog-modal-choice"]')
    assert page.evaluate(
        "[...document.querySelectorAll('#dialog-modal-choices label')].map(l => l.textContent.trim())"
    ) == ["All", "When", "Who", "Reminders"]
    assert page.is_disabled("#btn-dialog-modal-confirm")
    boxes.nth(0).check()
    boxes.nth(2).check()
    with page.expect_request(lambda r: r.url.endswith("/reset")) as sent:
        page.click("#btn-dialog-modal-confirm")
    assert json.loads(sent.value.post_data) == {"fields": ["when", "reminders"]}
    page.wait_for_selector("#detail-modal-overlay", state="hidden")
    assert _occurrence(page, event_id, SECOND)["changed"] == ["who"]


# --- Editing a changed occurrence ------------------------------------------------


def _open_edit(page, occurrence):
    page.evaluate("async o => { await openEditEventModal(o); }", occurrence)


def test_the_form_opens_on_the_occurrences_own_title_and_keeps_it(page):
    """A save that leaves the title alone sends none, so a time change no
    longer writes the series' title over the occurrence's own."""
    _, event_id = _scouts(page, title="Camp-out", location="Lake Park")
    _open_edit(page, _occurrence(page, event_id, SECOND))
    assert page.input_value("#event-title") == "Camp-out"
    assert page.input_value("#event-location") == "Lake Park"

    page.fill("#event-end-time", f"{SECOND.isoformat()}T19:30")
    with page.expect_request(lambda r: r.method == "PUT" and "/api/events/" in r.url) as sent:
        page.click("#btn-save-event")

    body = json.loads(sent.value.post_data)
    assert "title" not in body and "location" not in body and "description" not in body
    page.wait_for_selector("#event-modal-overlay", state="hidden")
    saved = _occurrence(page, event_id, SECOND)
    assert saved["title"] == "Camp-out"
    assert saved["changed"] == ["title", "when", "where"]


def test_an_ordinary_occurrence_edited_once_changes_only_what_was_edited(page):
    _, event_id = _scouts(page)
    _open_edit(page, _occurrence(page, event_id, SECOND))
    assert page.locator("#event-own-note").is_hidden()

    page.fill("#event-end-time", f"{SECOND.isoformat()}T19:30")
    page.click("#btn-save-event")
    page.check('input[name="event-scope"][value="this"]')
    with page.expect_request(lambda r: r.method == "PUT" and "/api/events/" in r.url):
        page.click("#btn-scope-confirm")

    page.wait_for_selector("#event-modal-overlay", state="hidden")
    assert _occurrence(page, event_id, SECOND)["changed"] == ["when"]


def test_a_changed_occurrence_saves_to_itself_and_says_so(page):
    _, event_id = _scouts(page, location="Lake Park")
    _open_edit(page, _occurrence(page, event_id, SECOND))

    assert page.inner_text("#event-own-note") == (
        "This event differs from its series, so changes apply to it only. "
        "Reset it to change every event."
    )
    page.fill("#event-title", "Scouts at the lake")
    with page.expect_request(lambda r: r.method == "PUT" and "/api/events/" in r.url) as sent:
        page.click("#btn-save-event")

    assert "scope=this" in sent.value.url
    assert json.loads(sent.value.post_data)["title"] == "Scouts at the lake"
    page.wait_for_selector("#event-modal-overlay", state="hidden")
    # The series and its other occurrences are untouched.
    assert _occurrence(page, event_id, FIRST)["title"].startswith("Scouts ")


def test_add_event_has_no_note_and_sends_its_title(page):
    _, event_id = _scouts(page, location="Lake Park")
    _open_edit(page, _occurrence(page, event_id, SECOND))
    page.evaluate("hideModalOverlay('event-modal-overlay')")
    page.evaluate("openAddEventModal()")

    assert page.locator("#event-own-note").is_hidden()
    assert page.evaluate("formPayload().title") == ""


def test_all_checks_every_part_and_resets_them(page):
    _, event_id = _scouts(page, location="Lake Park", attendee_ids=["Jake"])
    _open(page, _occurrence(page, event_id, SECOND))
    page.click("#btn-detail-reset")

    page.check("#dialog-modal-choice-all")

    assert page.evaluate(
        "[...document.querySelectorAll('#dialog-modal-choices input[name=\"dialog-modal-choice\"]')]"
        ".every(i => i.checked)"
    )
    with page.expect_request(lambda r: r.url.endswith("/reset")) as sent:
        page.click("#btn-dialog-modal-confirm")
    assert json.loads(sent.value.post_data) == {"fields": ["where", "who"]}
    page.wait_for_selector("#detail-modal-overlay", state="hidden")
    assert _occurrence(page, event_id, SECOND)["changed"] == []


def test_one_change_has_no_all(page):
    _, event_id = _scouts(page, location="Lake Park")
    _open(page, _occurrence(page, event_id, SECOND))
    page.click("#btn-detail-reset")

    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    assert page.locator("#dialog-modal-choice-all").count() == 0


def test_a_moved_occurrence_says_where_it_moved_from(page):
    wednesday = SECOND + timedelta(days=1)
    _, event_id = _scouts(
        page, start=f"{wednesday.isoformat()}T17:30", end=f"{wednesday.isoformat()}T19:00"
    )
    moved = _occurrence(page, event_id, SECOND)

    _open(page, moved)

    assert page.text_content("#detail-value-repeats") == (
        f"Weekly on Tuesday · moved from {moved['moved_from_display']}"
    )
    _open(page, _occurrence(page, event_id, FIRST))
    assert page.text_content("#detail-value-repeats") == "Weekly on Tuesday"
