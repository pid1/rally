"""Calendar Search adds an event without leaving the search (#368).

`Add Event` opens the calendar's own modal on today. A save that adds or moves
an event refreshes the search where it stands, clears a Who or When chip that
would hide the event, and announces it with the calendar's words, adding when
the event does not match the search. Everything here is the page's: the API
only ever sees the event.

Each test searches for a token of its own, because the live server keeps one
database for the whole session. Dates sit years ahead, so every one is
Upcoming.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import uuid4

import pytest

YEAR = date.today().year + 3
# A Tuesday in December, and the Wednesday after it.
_DECEMBER = date(YEAR, 12, 1)
TUESDAY = _DECEMBER + timedelta(days=(1 - _DECEMBER.weekday()) % 7 + 7)
WEDNESDAY = TUESDAY + timedelta(days=1)


def _spoken(day: date) -> str:
    """How `formatDate()` words a date in another year, as the page asks for it."""
    return f"{day:%A}, {day:%B} {day.day}, {day.year}"


@pytest.fixture
def search_page(browser, live_server):
    """Calendar Search on a computer, searching a token nothing else holds yet."""
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    try:
        calendar = next(
            c
            for c in page.request.get(live_server + "/api/calendars").json()
            if c["cal_type"] == "native"
        )
        members = page.request.get(live_server + "/api/family").json()
        owner = next(m for m in members if m["id"] == calendar["family_member_id"])
        other = next(m for m in members if m["id"] != calendar["family_member_id"])
        token = uuid4().hex[:8]
        page.goto(live_server + f"/calendar/search?q={token}", wait_until="networkidle")
        yield page, calendar, owner, other, token
    finally:
        page.close()
        context.close()


def _add(page, calendar, title: str, start: str, end: str) -> str:
    """Add an event through the real modal and return what was announced."""
    page.evaluate(
        """({ calendarId, title, start, end }) => {
            document.getElementById('live-status').textContent = '';
            openAddEventModal();
            document.getElementById('event-title').value = title;
            const select = document.getElementById('event-calendar');
            select.value = String(calendarId);
            // As a pick does: it checks the calendar's owner (#360).
            select.dispatchEvent(new Event('change'));
            document.getElementById('event-start-time').value = start;
            document.getElementById('event-end-time').value = end;
            document.getElementById('btn-save-event').click();
        }""",
        {"calendarId": calendar["id"], "title": title, "start": start, "end": end},
    )
    page.wait_for_function("() => document.getElementById('live-status').textContent")
    page.wait_for_load_state("networkidle")
    return page.text_content("#live-status")


def _edit(page, title: str, mutate: str) -> None:
    """Open the result titled `title`, change it and save."""
    page.evaluate(
        """async ({ title, mutate }) => {
            document.getElementById('live-status').textContent = '';
            await openEditEventModal(archive.items.find(o => o.title === title));
            new Function(mutate)();
            document.getElementById('btn-save-event').click();
        }""",
        {"title": title, "mutate": mutate},
    )
    page.wait_for_timeout(600)
    page.wait_for_load_state("networkidle")


def _results(page) -> list[list[str]]:
    return page.evaluate("archive.items.map(o => [o.title, o.start_date])")


def _chips(page, group: str) -> list[str]:
    return page.eval_on_selector_all(
        f"#filter-{group}-chips .filter-chip.active", "chips => chips.map(c => c.dataset.value)"
    )


def test_add_event_opens_on_today_from_the_header(search_page):
    page, _calendar, _owner, _other, _token = search_page

    page.click(".page-header-actions #btn-add-event")

    assert page.is_visible("#event-modal-overlay")
    assert page.text_content("#event-modal-title") == "Add Event"
    today = page.evaluate("todayIso()")
    assert page.input_value("#event-start-time") == f"{today}T09:00"
    assert page.input_value("#event-end-time") == f"{today}T10:00"
    assert page.input_value("#event-title") == ""


def test_an_added_event_appears_in_the_search_and_is_announced(search_page):
    page, calendar, _owner, _other, token = search_page
    title = f"Dentist {token}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _results(page) == [[title, TUESDAY.isoformat()]]
    assert page.text_content("#search-results-count") == f"1 result for “{token}”"
    assert spoken == f"Added {title} on {_spoken(TUESDAY)}."


def test_a_when_chip_that_would_hide_it_is_cleared(search_page):
    page, calendar, _owner, _other, token = search_page
    page.click("#filter-when-chips [data-value='past']")
    page.wait_for_load_state("networkidle")
    title = f"Dentist {token}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _chips(page, "when") == []
    assert _results(page) == [[title, TUESDAY.isoformat()]]
    assert spoken == f"Added {title} on {_spoken(TUESDAY)}. Filters cleared."


def test_a_who_chip_that_would_hide_it_is_cleared(search_page):
    page, calendar, _owner, other, token = search_page
    page.click(f"#filter-member-chips [data-value='{other['name']}']")
    page.wait_for_load_state("networkidle")
    title = f"Dentist {token}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _chips(page, "member") == []
    assert _results(page) == [[title, TUESDAY.isoformat()]]
    assert spoken == f"Added {title} on {_spoken(TUESDAY)}. Filters cleared."


def test_chips_that_show_it_stay_on(search_page):
    page, calendar, owner, _other, token = search_page
    page.click(f"#filter-member-chips [data-value='{owner['name']}']")
    page.click("#filter-when-chips [data-value='upcoming']")
    page.wait_for_load_state("networkidle")
    title = f"Dentist {token}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _chips(page, "member") == [owner["name"]]
    assert _chips(page, "when") == ["upcoming"]
    assert _results(page) == [[title, TUESDAY.isoformat()]]
    assert page.text_content("#search-results-count") == f"1 result for “{token}” (filtered)"
    assert spoken == f"Added {title} on {_spoken(TUESDAY)}."


def test_an_event_that_does_not_match_says_so(search_page):
    page, calendar, _owner, _other, token = search_page
    title = f"Checkup {uuid4().hex[:8]}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _results(page) == []
    assert spoken == f"Added {title} on {_spoken(TUESDAY)}. It doesn't match “{token}”."


def test_a_chip_is_cleared_even_when_it_does_not_match(search_page):
    page, calendar, _owner, _other, token = search_page
    page.click("#filter-when-chips [data-value='past']")
    page.wait_for_load_state("networkidle")
    title = f"Checkup {uuid4().hex[:8]}"

    spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    assert _chips(page, "when") == []
    assert spoken == (
        f"Added {title} on {_spoken(TUESDAY)}. It doesn't match “{token}”. Filters cleared."
    )


def test_moving_a_result_is_announced(search_page):
    page, calendar, _owner, _other, token = search_page
    title = f"Dentist {token}"
    _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    _edit(
        page,
        title,
        f"document.getElementById('event-start-time').value = '{WEDNESDAY}T14:00';"
        f"document.getElementById('event-end-time').value = '{WEDNESDAY}T15:00';",
    )

    assert _results(page) == [[title, WEDNESDAY.isoformat()]]
    assert page.text_content("#live-status") == (
        f"Moved {title} to {_spoken(WEDNESDAY)} at 2:00 PM."
    )


def test_an_edit_that_leaves_the_start_alone_only_refreshes(search_page):
    page, calendar, _owner, _other, token = search_page
    title = f"Dentist {token}"
    _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

    _edit(page, title, "document.getElementById('event-location').value = 'Main St';")

    assert page.evaluate("archive.items.map(o => o.location)") == ["Main St"]
    assert page.text_content("#live-status") == ""


def test_adding_before_a_search_is_still_announced(browser, live_server):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    try:
        calendar = next(
            c
            for c in page.request.get(live_server + "/api/calendars").json()
            if c["cal_type"] == "native"
        )
        page.goto(live_server + "/calendar/search", wait_until="networkidle")
        title = f"Dentist {uuid4().hex[:8]}"

        spoken = _add(page, calendar, title, f"{TUESDAY}T15:00", f"{TUESDAY}T16:00")

        assert spoken == f"Added {title} on {_spoken(TUESDAY)}."
        assert _results(page) == []
    finally:
        page.close()
        context.close()
