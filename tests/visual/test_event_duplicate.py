"""Duplicate, and the ⋯ menu it lives in (#370).

The detail view's ⋯ menu holds `Notify attendees` (moved out of the button
row) and `Duplicate`. Duplicate opens Add Event filled in from the occurrence
the detail view showed, and saves as any add does. The payload is the
evidence: the form only sends what changed from what it opened on, so a
duplicate that took the copied values as its baseline would drop them
without a sound, and only the page builds the payload.
"""

from __future__ import annotations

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


def _native_calendar(page, member_id) -> int:
    calendars = page.request.get(_base(page) + "/api/calendars").json()
    return next(
        c["id"]
        for c in calendars
        if c["cal_type"] == "native" and c["family_member_id"] == member_id
    )


def _occurrences(page, event_id):
    rows = page.request.get(
        _base(page) + "/api/events",
        params={"start": FIRST.isoformat(), "end": (FIRST + timedelta(weeks=6)).isoformat()},
    ).json()["occurrences"]
    return [o for o in rows if o["event_id"] == event_id]


def _occurrence(page, event_id, day):
    return next(o for o in _occurrences(page, event_id) if o["occurrence_date"] == day.isoformat())


def _dentist(page, **extra) -> tuple[str, int]:
    """A weekly dentist series on Emma's calendar, with Emma and Mom."""
    members = _members(page)
    title = f"Dentist {uuid4().hex[:8]}"
    created = page.request.post(
        _base(page) + "/api/events",
        data={
            "title": title,
            "location": "Maple Hollow Family Dental",
            "description": "Bring the insurance card.",
            "start": f"{FIRST.isoformat()}T15:30",
            "end": f"{FIRST.isoformat()}T16:30",
            "rrule": "FREQ=WEEKLY;BYDAY=TU",
            "calendar_id": _native_calendar(page, members["Emma"]),
            "attendee_ids": [members["Emma"], members["Mom"]],
            "reminders": [{"minutes_before": 1440}],
            **extra,
        },
    )
    assert created.ok, created.text()
    return title, created.json()["id"]


def _open(page, occurrence):
    page.evaluate("o => openDetail(o)", occurrence)


def _duplicate(page):
    page.click("#btn-detail-menu")
    page.click("#btn-detail-duplicate")
    page.wait_for_selector("#event-modal-overlay", state="visible")


def _menu_items(page) -> list[str]:
    return page.eval_on_selector_all(
        "#detail-menu [role=menuitem]",
        "items => items.filter(i => !i.hidden).map(i => i.textContent)",
    )


# --- The menu ---------------------------------------------------------


def test_the_menu_holds_notify_and_duplicate_and_the_row_does_not(page):
    _, event_id = _dentist(page)
    _open(page, _occurrence(page, event_id, FIRST))

    assert page.is_hidden("#detail-menu")
    assert page.get_attribute("#btn-detail-menu", "aria-expanded") == "false"
    page.click("#btn-detail-menu")
    assert page.is_visible("#detail-menu")
    assert page.get_attribute("#btn-detail-menu", "aria-expanded") == "true"
    assert _menu_items(page) == ["Notify attendees", "Duplicate"]
    # Notify attendees left the button row.
    actions = page.inner_text("#detail-modal-overlay .modal-actions")
    assert "Notify" not in actions


def test_the_menu_is_closed_each_time_the_detail_view_opens(page):
    _, event_id = _dentist(page)
    occurrence = _occurrence(page, event_id, FIRST)
    _open(page, occurrence)
    page.click("#btn-detail-menu")
    page.click("#btn-close-detail")

    _open(page, occurrence)

    assert page.is_hidden("#detail-menu")


def test_the_keyboard_opens_moves_and_closes_the_menu(page):
    _, event_id = _dentist(page)
    _open(page, _occurrence(page, event_id, FIRST))

    page.focus("#btn-detail-menu")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.id") == "btn-notify-attendees"
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.id") == "btn-detail-duplicate"
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.id") == "btn-notify-attendees"

    page.keyboard.press("Escape")
    assert page.is_hidden("#detail-menu")
    assert page.evaluate("document.activeElement.id") == "btn-detail-menu"
    # Escape closes the menu, not the detail view it sits in.
    assert page.is_visible("#detail-modal-overlay")


def test_a_click_outside_closes_the_menu(page):
    _, event_id = _dentist(page)
    _open(page, _occurrence(page, event_id, FIRST))
    page.click("#btn-detail-menu")

    page.click("#detail-body")

    assert page.is_hidden("#detail-menu")


def test_notify_attendees_reports_under_the_rows_and_keeps_the_view_open(page):
    _, event_id = _dentist(page)
    _open(page, _occurrence(page, event_id, FIRST))

    page.click("#btn-detail-menu")
    page.click("#btn-notify-attendees")

    page.wait_for_selector("#detail-notify-result .notify-result")
    assert page.is_visible("#detail-modal-overlay")
    assert page.is_hidden("#detail-menu")


def test_an_event_with_nobody_to_notify_leaves_notify_out(page):
    _, event_id = _dentist(page)
    occurrence = _occurrence(page, event_id, FIRST)
    occurrence["attendees"] = []
    _open(page, occurrence)

    page.click("#btn-detail-menu")

    assert _menu_items(page) == ["Duplicate"]


def test_the_menu_button_is_a_full_target(page):
    _, event_id = _dentist(page)
    _open(page, _occurrence(page, event_id, FIRST))

    box = page.locator("#btn-detail-menu").bounding_box()
    target = page.evaluate(
        "parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--target-min'))"
        " * parseFloat(getComputedStyle(document.documentElement).fontSize)"
    )
    assert box["width"] >= target - 0.5 and box["height"] >= target - 0.5


# --- Duplicate ----------------------------------------------------------


def test_duplicate_opens_add_event_filled_in_and_sends_everything(page):
    template = page.request.post(
        _base(page) + "/api/packing-list-templates", data={"name": f"Kit {uuid4().hex[:6]}"}
    ).json()
    title, event_id = _dentist(
        page, packing_lists=[{"packing_list_template_ids": [template["id"]]}]
    )
    page.evaluate("fetchPackingTemplates()")
    original = _occurrence(page, event_id, FIRST)
    _open(page, original)

    _duplicate(page)

    assert page.is_hidden("#detail-modal-overlay")
    assert page.text_content("#event-modal-title") == "Add Event"
    assert page.is_hidden("#btn-delete-event")
    assert page.input_value("#event-title") == title
    assert page.input_value("#event-start-time") == f"{FIRST.isoformat()}T15:30"
    assert page.input_value("#event-end-time") == f"{FIRST.isoformat()}T16:30"
    assert page.input_value("#event-repeat") == "weekly"

    payload = page.evaluate("formPayload()")
    members = _members(page)
    assert payload["title"] == title
    assert payload["location"] == "Maple Hollow Family Dental"
    assert payload["description"] == "Bring the insurance card."
    assert payload["start"] == f"{FIRST.isoformat()}T15:30"
    assert payload["rrule"] == "FREQ=WEEKLY;BYDAY=TU"
    assert payload["calendar_id"] == original["calendar_id"]
    assert sorted(payload["attendee_ids"]) == sorted([members["Emma"], members["Mom"]])
    assert payload["reminders"] == [{"minutes_before": 1440}]
    # By name and templates, without the original event's key.
    assert payload["packing_lists"] == [
        {"name": template["name"], "packing_list_template_ids": [template["id"]]}
    ]


def test_duplicate_copies_what_the_occurrence_shows_not_the_series(page):
    _, event_id = _dentist(page)
    page.request.put(
        _base(page) + f"/api/events/{event_id}",
        params={"scope": "this", "occurrence_date": SECOND.isoformat()},
        data={"title": "Dentist — cleaning", "location": "Downtown office"},
    )
    _open(page, _occurrence(page, event_id, SECOND))

    _duplicate(page)

    assert page.input_value("#event-title") == "Dentist — cleaning"
    assert page.input_value("#event-location") == "Downtown office"
    assert page.input_value("#event-start-time") == f"{SECOND.isoformat()}T15:30"


def test_a_rule_the_controls_cannot_show_is_still_sent(page):
    _, event_id = _dentist(page, rrule="FREQ=MONTHLY;BYDAY=TU,WE;BYSETPOS=2")
    _open(page, _occurrences(page, event_id)[0])

    _duplicate(page)

    assert page.input_value("#event-repeat") == "other"
    assert page.evaluate("formPayload().rrule") == "FREQ=MONTHLY;BYDAY=TU,WE;BYSETPOS=2"


def test_saving_a_duplicate_adds_an_event_and_leaves_the_original(page):
    title, event_id = _dentist(page)
    before = page.request.get(_base(page) + f"/api/events/{event_id}").json()
    _open(page, _occurrence(page, event_id, FIRST))
    _duplicate(page)

    page.fill("#event-title", f"{title} copy")
    page.click("#btn-save-event")
    page.wait_for_selector("#event-modal-overlay", state="hidden")

    after = page.request.get(_base(page) + f"/api/events/{event_id}").json()
    assert after == before
    rows = page.request.get(
        _base(page) + "/api/events",
        params={"start": FIRST.isoformat(), "end": FIRST.isoformat()},
    ).json()["occurrences"]
    copy = next(o for o in rows if o["title"] == f"{title} copy")
    assert copy["event_id"] != event_id
    assert copy["rrule"] == "FREQ=WEEKLY;BYDAY=TU"
    assert copy["location"] == "Maple Hollow Family Dental"
    assert [r["minutes_before"] for r in copy["reminders"]] == [1440]


def test_an_external_event_duplicates_with_its_feeds_owner_and_no_calendar(page):
    members = _members(page)
    feed = page.request.post(
        _base(page) + "/api/calendars",
        data={
            "label": f"School {uuid4().hex[:6]}",
            "url": "http://127.0.0.1:9/school.ics",
            "family_member_id": members["Jake"],
            "cal_type": "ics",
        },
    ).json()
    page.evaluate("fetchNativeCalendars()")
    page.wait_for_function(f"calendarOwners[{feed['id']}] === {members['Jake']}")
    # An external occurrence as the page receives one: not editable, its
    # owner by name, no attendee ids.
    external = {
        **_occurrence(page, _dentist(page)[1], FIRST),
        "source": "ics",
        "editable": False,
        "event_id": None,
        "calendar_id": feed["id"],
        "calendar_label": feed["label"],
        "attendees": ["Jake"],
        "attendee_ids": [],
        "reminders": [],
        "packing_lists": [],
        "rrule": None,
        "recurring": False,
        "recurrence_text": "",
        "title": "Science fair",
    }
    _open(page, external)

    page.click("#btn-detail-menu")
    assert _menu_items(page) == ["Duplicate"]
    page.click("#btn-detail-duplicate")

    assert page.input_value("#event-title") == "Science fair"
    assert page.evaluate("checkedAttendeeIds()") == [members["Jake"]]
    # A feed cannot hold an event, so whose calendar is still the question.
    if page.evaluate("nativeCalendars.length") > 1:
        assert page.input_value("#event-calendar") == ""
