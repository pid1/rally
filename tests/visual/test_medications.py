"""Medications, driven in a real browser at desktop and phone width.

Served from a database of its own whose zone is picked so that it is about
noon there, so "8:00 AM" is behind us and "8:00 PM" ahead whenever this runs.
"""

from __future__ import annotations

import datetime

import pytest

from .conftest import VIEWPORTS, serve_rally
from .probes import MEASURE_JS

# Etc/GMT+5 is UTC-5: the sign is POSIX's.
_offset = 12 - datetime.datetime.now(datetime.UTC).hour
ZONE = f"Etc/GMT{-_offset:+d}" if _offset else "Etc/GMT"

FILL = f"""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from rally.database import SessionLocal
from rally.models import *
from rally.utils.timezone import now_utc
with SessionLocal() as db:
    db.add(Setting(key="local_timezone", value="{ZONE}"))
    lee = FamilyMember(name="Lee", color="#3b8c61", pushover_user_key="u-demo")
    robin = FamilyMember(name="Robin", color="#af2c3d")
    db.add_all([lee, robin]); db.flush()
    med = Medication(member_id=robin.id, name="Testamine", dose="5 mL", times=["08:00", "20:00"],
                     instructions="With food", settled_at=now_utc() - timedelta(days=2))
    db.add(med); db.flush()
    db.add(MedicationRecipient(medication_id=med.id, member_id=lee.id))
    db.commit()
"""


@pytest.fixture(params=["desktop", "mobile"])
def page(browser, tmp_path, request):
    width, height = VIEWPORTS[request.param]
    phone = request.param == "mobile"
    with serve_rally(tmp_path / "rally.db", FILL) as base:
        context = browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=phone,
            has_touch=phone,
            base_url=base,
        )
        errors: list[str] = []
        opened = context.new_page()
        opened.on("pageerror", lambda error: errors.append(str(error)))
        opened.goto("/medications")
        opened.wait_for_selector("[data-dose]")
        yield opened
        context.close()
        assert not errors


def _row(page, text):
    return page.locator("#today-container [data-dose]", has_text=text)


def _message(page):
    return page.locator("#dialog-modal-overlay .modal-content")


def test_mark_a_dose_and_take_it_back(page):
    row = _row(page, "8:00 AM")
    assert "Not marked" in row.inner_text() or "NOT MARKED" in row.inner_text()
    row.get_by_role("button", name="Taken").click()
    undo = row.get_by_role("button", name="Undo")
    undo.wait_for()
    assert page.locator("#today-count").inner_text() == "1 of 2 marked"
    # The keyboard stays where it was, on the row that changed.
    assert undo.evaluate("el => el === document.activeElement")
    undo.click()
    row.get_by_role("button", name="Skip").wait_for()


def test_a_dose_somebody_else_marked_says_so(page):
    med = page.request.get("/api/medications").json()[0]
    page.request.post(f"/api/medications/{med['id']}/doses", data={"time": "08:00"})
    _row(page, "8:00 AM").get_by_role("button", name="Taken").click()
    _message(page).wait_for()
    assert "already marked taken" in _message(page).inner_text()
    _row(page, "8:00 AM").get_by_role("button", name="Undo", include_hidden=True).wait_for(
        state="attached"
    )


def test_add_edit_pause_and_delete(page):
    page.locator("#btn-add-medication").click()
    save = page.locator("#medication-modal-overlay").get_by_role("button", name="Save")
    page.locator("[data-remove-time]").click()
    save.click()
    # Every refusal at once.
    for field in ("member", "name", "times", "recipients"):
        assert page.locator(f"#med-{field}-message").is_visible(), field

    page.locator("#med-member").select_option(label="Robin")
    # Robin has no Pushover key, and is who gets reminded until somebody else is picked.
    assert "Robin has no Pushover key" in page.locator("#med-recipients-note").inner_text()
    page.locator("#med-recipients").get_by_text("Robin").click()
    page.locator("#med-recipients").get_by_text("Lee").click()
    assert page.locator("#med-recipients-note").inner_text() == ""
    page.locator("#med-name").fill("<b>Placebin</b>")
    page.locator("#btn-add-time").click()
    page.locator("#med-times input").fill("21:30")
    save.click()
    row = page.locator("#all-container [data-medication]", has_text="<b>Placebin</b>")
    row.wait_for()
    assert "Every day at 9:30 PM" in row.inner_text()
    assert "Reminds Lee" in row.inner_text()

    row.get_by_role("button", name="Pause").click()
    row.get_by_role("button", name="Resume").wait_for()
    assert _row(page, "Placebin").count() == 0

    row.get_by_role("button", name="Edit").click()
    page.locator("#med-dose").fill("2 tablets")
    save.click()
    row.get_by_text("2 tablets").wait_for()

    row.get_by_role("button", name="Edit").click()
    page.locator("#btn-delete-medication").click()
    assert "pause it instead" in _message(page).inner_text()
    _message(page).get_by_role("button", name="Delete").click()
    row.wait_for(state="detached")


def test_an_as_needed_dose_too_soon_is_asked_about(page):
    robin = next(m for m in page.request.get("/api/family").json() if m["name"] == "Robin")
    page.request.post(
        "/api/medications",
        data={
            "member_id": robin["id"],
            "name": "Sample syrup",
            "schedule": "as_needed",
            "min_hours_between": 6,
        },
    )
    page.reload()
    log = page.locator("#as-needed-container").get_by_role("button", name="Log a dose")
    save = page.locator("#log-modal-overlay").get_by_role("button", name="Save")
    log.click()
    save.click()
    page.locator("#as-needed-container", has_text="Last taken today").wait_for()
    log.click()
    page.locator("#log-note").fill("Second one")
    save.click()
    _message(page).get_by_text("at least 6 hours between doses").wait_for()
    _message(page).get_by_role("button", name="Cancel").click()
    # Cancelled: still open, with what was typed, and nothing logged.
    assert page.locator("#log-note").input_value() == "Second one"
    assert page.locator("#today-container", has_text="Second one").count() == 0
    save.click()
    _message(page).get_by_role("button", name="Log anyway").click()
    page.locator("#today-container", has_text="Second one").wait_for()


def test_the_forms_fit_the_screen(page):
    page.locator("#btn-add-medication").click()
    found = page.evaluate(MEASURE_JS)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert found
    box = page.locator("#medication-modal-overlay .modal-content").bounding_box()
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= page.viewport_size["width"]


def test_history_filters_and_corrects_a_missed_dose(page):
    page.get_by_role("link", name="View history").click()
    rows = page.locator("#history-container [data-dose]")
    rows.first.wait_for()
    before = rows.count()
    page.get_by_role("button", name="Missed", exact=True).click()
    page.wait_for_function(f"document.querySelectorAll('[data-dose]').length === {before}")
    rows.first.get_by_role("button", name="Taken").click()
    page.wait_for_function(f"document.querySelectorAll('[data-dose]').length === {before - 1}")
    page.get_by_role("button", name="Clear Filters").click()
    page.wait_for_function(f"document.querySelectorAll('[data-dose]').length === {before}")


def test_a_household_with_none_is_told_what_to_do(page):
    med = page.request.get("/api/medications").json()[0]
    page.request.delete(f"/api/medications/{med['id']}")
    page.reload()
    page.get_by_text("No medications yet. Add the first one").wait_for()
