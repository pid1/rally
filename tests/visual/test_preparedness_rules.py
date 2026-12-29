"""Location guidance and rules on /preparedness, used in a browser."""

from __future__ import annotations

import contextlib

import pytest

VIEWPORTS = {"mobile": (390, 844), "desktop": (1440, 900)}
API = "/api/preparedness"
GUIDANCE = "Shade side only.\n" + "Nothing glass, nothing that melts, nothing that leaks. " * 6
OCTOBER = {"category": "medicine", "mode": "annual", "months": [10]}


@contextlib.contextmanager
def _page(browser, live_server, viewport):
    width, height = VIEWPORTS[viewport]
    phone = viewport == "mobile"
    context = browser.new_context(
        viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone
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
def boat(browser, live_server):
    """A location with a rule, one item that follows it and one that doesn't."""
    context = browser.new_context()
    api = context.request
    base = live_server + API
    place = api.post(
        base + "/locations",
        data={"name": "Boat", "sort_order": 0, "guidance": GUIDANCE, "rules": [OCTOBER]},
    ).json()
    fields = {"location_id": place["id"], "category": "medicine"}
    api.post(base + "/items", data={"name": "Seasick pills", **fields})
    api.post(
        base + "/items",
        data={
            "name": "Sun cream",
            **fields,
            "refresh_mode": "interval",
            "refresh_interval_months": 6,
        },
    )

    def items():
        listed = api.get(base + "/items").json()
        return {i["name"]: i for i in listed if i["location_id"] == place["id"]}

    yield items
    for item in items().values():
        api.delete(f"{base}/items/{item['id']}")
    api.delete(f"{base}/locations/{place['id']}")
    context.close()


def _row(page, name):
    return page.locator("#groups-container .prep-row", has_text=name)


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_guidance_folds_and_an_item_follows_the_rule(browser, live_server, boat, viewport):
    with _page(browser, live_server, viewport) as page:
        group = page.locator(".section-group", has=page.locator("h3", has_text="Boat"))
        guidance = group.locator(".prep-guidance")
        folded = guidance.bounding_box()["height"]
        guidance.get_by_text("View more").click()
        assert guidance.bounding_box()["height"] > folded
        assert "Boat rule: October" in _row(page, "Seasick pills").inner_text()
        assert "Own schedule" in _row(page, "Sun cream").inner_text()

        page.click("#btn-add-item")
        page.fill("#item-name", "Ginger chews")
        page.select_option("#item-location", label="Boat")
        assert page.input_value("#item-mode") == "none"
        page.select_option("#item-category", "medicine")
        assert page.input_value("#item-mode") == "inherit"
        page.locator("#item-schedule-preview", has_text="Boat rule: October").wait_for()
        # A category the boat has no rule for goes back to having no schedule.
        page.select_option("#item-category", "gear")
        assert page.input_value("#item-mode") == "none"
        page.select_option("#item-category", "medicine")
        page.locator("#item-modal-overlay button[type=submit]").click()
        _row(page, "Ginger chews").get_by_text("Boat rule: October").wait_for()
        assert boat()["Ginger chews"]["refresh_mode"] == "inherit"


def test_one_tap_returns_an_item_to_the_rule(browser, live_server, boat):
    with _page(browser, live_server, "mobile") as page:
        _row(page, "Sun cream").get_by_role("button", name="Edit").click()
        page.get_by_role("button", name="Use the Boat rule: October").click()
        assert page.input_value("#item-mode") == "inherit"
        assert not page.locator("#item-own-schedule").is_visible()
        page.locator("#item-schedule-preview", has_text="Boat rule: October").wait_for()
        page.locator("#item-modal-overlay button[type=submit]").click()
        _row(page, "Sun cream").get_by_text("Boat rule: October").wait_for()


def test_a_chosen_schedule_is_left_alone(browser, live_server, boat):
    with _page(browser, live_server, "desktop") as page:
        page.click("#btn-add-item")
        page.select_option("#item-mode", "interval")
        page.select_option("#item-location", label="Boat")
        page.select_option("#item-category", "medicine")
        assert page.input_value("#item-mode") == "interval"
        assert page.locator("#item-own-schedule").is_visible()


@pytest.mark.parametrize("viewport", list(VIEWPORTS))
def test_changing_a_rule_says_what_moves_first(browser, live_server, boat, viewport):
    before = boat()
    with _page(browser, live_server, viewport) as page:
        page.click("#btn-manage-locations")
        manage = page.locator("#location-modal-overlay")
        assert "Medicine: October" in manage.inner_text()
        page.get_by_role("button", name="Edit Boat").click()
        months = manage.get_by_role("group", name="Months for Medicine")
        months.get_by_label("October").uncheck()
        manage.get_by_role("button", name="Save").click()
        assert "at least one month" in page.locator("#location-rule-medicine-message").inner_text()

        months.get_by_label("April").check()
        manage.get_by_role("button", name="Save").click()
        dialog = page.locator("#dialog-modal-overlay")
        dialog.get_by_text("1 item will get a new refresh date").wait_for()
        assert "Seasick pills" in dialog.inner_text()
        assert "Sun cream" not in dialog.inner_text()
        dialog.get_by_role("button", name="Cancel").click()
        assert boat() == before
        assert months.get_by_label("April").is_checked(), "a cancel keeps what was picked"

        manage.get_by_role("button", name="Save").click()
        dialog.get_by_role("button", name="Save").click()
        manage.get_by_text("Medicine: April").wait_for()
        after = boat()
        assert after["Seasick pills"]["refresh_reason"] == "Boat rule: April"
        assert after["Sun cream"]["next_refresh_date"] == before["Sun cream"]["next_refresh_date"]
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
