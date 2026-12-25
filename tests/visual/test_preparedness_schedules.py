"""Notes, printed dates and yearly schedules on /preparedness, used in a browser.

Each viewport adds its own item and removes it, so the shared sample data is as
it was for the next module.
"""

from __future__ import annotations

import contextlib
from datetime import date

import pytest

VIEWPORTS = {"mobile": (390, 844), "desktop": (1440, 900)}
NEXT_YEAR = date.today().year + 1
ITEMS = "/api/preparedness/items"


@contextlib.contextmanager
def _page(browser, live_server, viewport):
    width, height = VIEWPORTS[viewport]
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=viewport == "mobile",
        has_touch=viewport == "mobile",
    )
    page = context.new_page()
    page.set_default_timeout(8000)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(live_server + "/preparedness", wait_until="networkidle")
        yield page
        assert errors == []
    finally:
        context.close()


@pytest.fixture
def item(browser, live_server):
    """Add an item through the API, and delete whatever the test leaves behind."""
    context = browser.new_context()
    made: list[int] = []

    def _add(**fields):
        response = context.request.post(live_server + ITEMS, data=fields)
        assert response.ok, response.text()
        made.append(response.json()["id"])
        return response.json()

    _add.get = lambda item_id: context.request.get(f"{live_server}{ITEMS}/{item_id}").json()
    _add.made = made
    yield _add
    for item_id in made:
        context.request.delete(f"{live_server}{ITEMS}/{item_id}")
    context.close()


def _row(page, name):
    return page.locator("#groups-container .prep-row", has_text=name)


def _no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_notes_fold_keep_their_lines_and_open_for_a_search(browser, live_server, item, viewport):
    item(name="Field kit", notes="Lid: gauze\nTray: <b>zinc</b> tape")
    with _page(browser, live_server, viewport) as page:
        row = _row(page, "Field kit")
        notes, summary = row.locator(".prep-notes"), row.locator("summary")
        assert not notes.is_visible()
        assert summary.bounding_box()["height"] >= (44 if viewport == "mobile" else 36)
        assert _row(page, "Wool blankets").locator("summary").count() == 0

        summary.click()
        assert notes.is_visible()
        assert notes.inner_text() == "Lid: gauze\nTray: <b>zinc</b> tape"

        # The page redraws itself every minute; what was opened stays open.
        page.evaluate("load()")
        page.wait_for_load_state("networkidle")
        assert notes.is_visible()
        summary.click()
        assert not notes.is_visible()

        with page.expect_response(lambda r: "search=zinc" in r.url):
            page.fill("#search-input", "zinc")
        notes.wait_for(state="visible")
        assert _no_sideways_scroll(page)


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_a_yearly_item_from_add_to_refreshed(browser, live_server, item, viewport):
    name = f"Burn gel {viewport}"
    with _page(browser, live_server, viewport) as page:
        page.click("#btn-add-item")
        page.select_option("#item-mode", "annual")
        page.fill("#item-printed-year", str(NEXT_YEAR))
        save = page.locator("#item-modal-overlay button[type=submit]")
        save.click()
        # Everything missing is said at once.
        for message in ("name", "printed", "months"):
            assert page.locator(f"#item-{message}-message").is_visible(), message

        page.fill("#item-name", name)
        page.get_by_label("October", exact=True).check()
        page.fill("#item-printed-year", "")
        preview = page.locator("#item-schedule-preview")
        page.wait_for_function(
            "document.getElementById('item-schedule-preview').textContent.includes('Every October')"
        )

        # A month on its own, with a two-digit year, sooner than October.
        page.select_option("#item-printed-month", "03")
        page.fill("#item-printed-year", str(NEXT_YEAR)[2:])
        page.wait_for_function(
            "document.getElementById('item-schedule-preview').textContent.includes('Printed date')"
        )
        assert "Mar 31" in preview.inner_text()

        with page.expect_response(lambda r: r.url.endswith(ITEMS)) as saved:
            save.click()
        made = saved.value.json()
        item.made.append(made["id"])
        assert made["expires_on"] == f"{NEXT_YEAR}-03-31"
        row = _row(page, name)
        row.wait_for()
        assert "Printed date" in row.inner_text()

        # Its printed date went with the old stock, so Rally asks for the new.
        row.get_by_role("button", name="Refreshed").click()
        dialog = page.locator("#refresh-modal-overlay .modal-content")
        assert name in dialog.inner_text()
        page.select_option("#refresh-printed-month", "02")
        page.fill("#refresh-printed-day", "31")
        page.fill("#refresh-printed-year", str(NEXT_YEAR + 3))
        dialog.get_by_role("button", name="Refreshed").click()
        assert "no day 31" in page.locator("#refresh-printed-message").inner_text()
        page.fill("#refresh-printed-day", "")
        assert _no_sideways_scroll(page)
        dialog.get_by_role("button", name="Refreshed").click()
        dialog.wait_for(state="hidden")
        row.get_by_text("Every October").wait_for()
        assert item.get(made["id"])["expires_on"].startswith(f"{NEXT_YEAR + 3}-02-")

        # Opened again, the form holds what was saved.
        row.get_by_role("button", name="Edit").click()
        assert page.locator("#item-months input:checked").count() == 1
        assert page.input_value("#item-printed-month") == "02"
        assert page.input_value("#item-printed-year") == str(NEXT_YEAR + 3)


def test_an_item_without_a_printed_date_is_still_one_tap(browser, live_server, item):
    made = item(name="Tap test", refresh_mode="interval", refresh_interval_months=2)
    with _page(browser, live_server, "mobile") as page:
        with page.expect_response(lambda r: r.url.endswith("/refresh")):
            _row(page, "Tap test").get_by_role("button", name="Refreshed").click()
        assert not page.locator("#refresh-modal-overlay .modal-content").is_visible()
    assert item.get(made["id"])["last_refreshed_on"]


def test_the_month_fits_its_box_on_a_phone(browser, live_server):
    with _page(browser, live_server, "mobile") as page:
        page.click("#btn-add-item")
        page.select_option("#item-printed-month", "09")
        assert page.locator("#item-printed-month").bounding_box()["width"] >= 125


def test_months_show_whole_on_a_small_phone(browser, live_server):
    with _page(browser, live_server, "mobile") as page:
        page.set_viewport_size({"width": 320, "height": 700})
        page.click("#btn-add-item")
        page.select_option("#item-mode", "annual")
        edge = page.locator("#item-mode").bounding_box()
        assert page.locator("#item-printed-month").bounding_box()["width"] >= 125
        for label in page.locator("#item-months label").all():
            box = label.bounding_box()
            assert box["x"] + box["width"] <= edge["x"] + edge["width"] + 1
