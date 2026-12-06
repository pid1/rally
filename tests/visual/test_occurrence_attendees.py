"""The event form's `Who's involved` field for one occurrence (#360).

The API's rules are pinned in ``tests/test_occurrence_attendees.py``. What only
a browser can show is the form: that it opens on the occurrence's people and
marks an own list `(changed)`, that a save with nobody checked is refused under
the field before the scope question, that a title-only save sends no
attendees, and that a changed occurrence saves to itself without the scope
question (#362).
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
        page.wait_for_function("typeof openAddEventModal === 'function'")
        yield page
    finally:
        page.close()
        context.close()


def _base(page):
    return page.url.split("/calendar")[0]


def _members(page) -> dict[str, int]:
    return {m["name"]: m["id"] for m in page.request.get(_base(page) + "/api/family").json()}


def _occurrence(page, title, day):
    rows = page.request.get(
        _base(page) + "/api/events",
        params={"start": FIRST.isoformat(), "end": (FIRST + timedelta(weeks=6)).isoformat()},
    ).json()["occurrences"]
    return next(o for o in rows if o["title"] == title and o["start_date"] == day.isoformat())


def _scouts(page, *names):
    """A weekly event with these people, and the second occurrence keeping Jake only."""
    members = _members(page)
    title = f"Scouts {uuid4().hex[:8]}"
    created = page.request.post(
        _base(page) + "/api/events",
        data={
            "title": title,
            "start": f"{FIRST.isoformat()}T19:00",
            "end": f"{FIRST.isoformat()}T20:00",
            "rrule": "FREQ=WEEKLY;BYDAY=TU",
            "attendee_ids": [members[name] for name in names],
        },
    )
    assert created.ok, created.text()
    response = page.request.put(
        _base(page) + f"/api/events/{created.json()['id']}",
        params={"scope": "this", "occurrence_date": SECOND.isoformat()},
        data={"attendee_ids": [members["Jake"]]},
    )
    assert response.ok, response.text()
    return title, created.json()["id"]


def _open_edit(page, occurrence):
    page.evaluate("async o => { await openEditEventModal(o); }", occurrence)


def _checked(page):
    return page.evaluate(
        "[...document.querySelectorAll('#event-attendees input:checked')]"
        ".map(i => i.parentElement.textContent.trim())"
    )


def _check(page, name):
    page.locator("#event-attendees label", has_text=name).locator("input").click()


def _save_with_scope(page, scope):
    page.click("#btn-save-event")
    page.check(f'input[name="event-scope"][value="{scope}"]')
    with page.expect_request(lambda r: r.method == "PUT" and "/api/events/" in r.url) as sent:
        page.click("#btn-scope-confirm")
    return json.loads(sent.value.post_data)


def test_an_occurrence_with_its_own_list_is_marked_changed(page):
    title, _ = _scouts(page, "Mom", "Jake")

    own = _occurrence(page, title, SECOND)
    page.evaluate("o => openDetail(o)", own)
    # The words as written; `.item-mark` draws them uppercase.
    assert page.text_content("#detail-value-who") == "Jake (changed)"
    page.evaluate("hideModalOverlay('detail-modal-overlay')")

    _open_edit(page, own)
    assert _checked(page) == ["Jake"]
    assert page.locator("#event-attendees-changed").is_visible()
    page.evaluate("hideModalOverlay('event-modal-overlay')")

    _open_edit(page, _occurrence(page, title, FIRST))
    assert sorted(_checked(page)) == ["Jake", "Mom"]
    assert page.locator("#event-attendees-changed").is_hidden()


def test_a_save_with_nobody_is_refused_before_the_scope_question(page):
    title, _ = _scouts(page, "Mom", "Jake")
    _open_edit(page, _occurrence(page, title, FIRST))
    _check(page, "Mom")
    _check(page, "Jake")

    page.click("#btn-save-event")

    assert page.inner_text("#event-attendees-message") == "Events need at least one attendee."
    assert page.evaluate(
        "document.getElementById('event-scope-modal-overlay').style.display !== 'flex'"
    )
    _check(page, "Emma")
    assert page.locator("#event-attendees-message").is_hidden()


def test_a_title_only_save_sends_no_attendees(page):
    title, _ = _scouts(page, "Mom", "Jake")
    _open_edit(page, _occurrence(page, title, FIRST))
    page.fill("#event-title", title + " (uniforms)")
    assert "attendee_ids" not in _save_with_scope(page, "this")


def test_a_changed_occurrence_saves_to_itself_without_asking(page):
    """An occurrence with changes of its own saves as `This occurrence`, with
    no scope question (#362): an edit for every event would miss it."""
    title, _ = _scouts(page, "Mom", "Jake")
    members = _members(page)
    _open_edit(page, _occurrence(page, title, SECOND))
    assert page.locator("#event-own-note").is_visible()
    _check(page, "Emma")

    with page.expect_request(lambda r: r.method == "PUT" and "/api/events/" in r.url) as sent:
        page.click("#btn-save-event")

    assert "scope=this" in sent.value.url
    assert sorted(json.loads(sent.value.post_data)["attendee_ids"]) == sorted(
        [members["Jake"], members["Emma"]]
    )
    assert page.evaluate(
        "document.getElementById('event-scope-modal-overlay').style.display !== 'flex'"
    )
