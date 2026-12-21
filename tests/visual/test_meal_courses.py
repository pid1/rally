"""The Meal Planner's day box as a prix fixe menu (#374), in a real browser.

The date leads, then each meal type is stated once, as a small heading for its
meals, rather than as a bold `Lunch:` on every meal. What is checked here is
what only the page decides: which headings a day gets and in what order, that a
meal saved without a type sits under Dinner (once, not as a second Dinner
course after Snacks), that the dish outweighs its course, and that the Meal
Type filter drops a course with its meals.
"""

from __future__ import annotations

import json
import urllib.request

import pytest

# Far ahead so the day stays on the planner, and alone on its date so the day
# box holds only these meals.
PLAN_DATE = "2099-05-06"
MARKER = "rally-visual-courses"

MEALS = [
    # Out of order on purpose: the page sorts them.
    ("Dinner", f"{MARKER} BBQ night"),
    ("Lunch", f"{MARKER} Grilled cheese"),
    ("Snacks", f"{MARKER} Apple slices"),
    ("", f"{MARKER} Leftover chili"),  # no type reads as Dinner
    ("Lunch", f"{MARKER} Pasta bowl"),
]

DATE = "other:date-label date-label--heading"

READ_DAY_JS = r"""(id) => {
  const box = document.querySelector(`.day-box-entry[data-id="${id}"]`).closest('.day-box');
  return {
    order: Array.from(box.children).map((el) => {
      if (el.matches('.course-heading')) return 'heading:' + el.textContent.trim();
      if (el.matches('.day-box-entry')) {
        return 'meal:' + el.querySelector('.editable-item-title').textContent.trim();
      }
      return 'other:' + el.className;
    }),
  };
}"""


def _post(live_server: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"{live_server}/api/meal-planner",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.load(resp)


def _delete_probe_plans(live_server: str) -> None:
    """This suite shares one session-scoped database; leave it as it was found."""
    with urllib.request.urlopen(f"{live_server}/api/meal-planner", timeout=5) as resp:
        plans = json.load(resp)
    for plan in plans:
        if MARKER in (plan.get("plan") or ""):
            req = urllib.request.Request(
                f"{live_server}/api/meal-planner/{plan['id']}", method="DELETE"
            )
            urllib.request.urlopen(req, timeout=5).close()


@pytest.fixture
def day(browser, live_server):
    """A day with two lunches, two dinners (one saved with no type) and a snack."""
    _delete_probe_plans(live_server)
    ids = [
        _post(live_server, {"date": PLAN_DATE, "meal_type": t, "plan": name})["id"]
        for t, name in MEALS
    ]
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    try:
        page.goto(f"{live_server}/meal-planner", wait_until="networkidle")
        page.wait_for_selector(f'.day-box-entry[data-id="{ids[0]}"]')
        yield page, ids
    finally:
        context.close()
        _delete_probe_plans(live_server)


def test_each_meal_type_is_one_course_heading_over_its_meals(day):
    page, ids = day
    state = page.evaluate(READ_DAY_JS, ids[0])

    def meal(name):
        return f"meal:{MARKER} {name}"

    # One heading per type, in meal type order, every course headed (Snacks
    # has one meal), the typeless meal under Dinner rather than a second
    # Dinner after Snacks, and no meal repeating its type.
    assert state["order"] == [
        DATE,
        "heading:Lunch",
        meal("Grilled cheese"),
        meal("Pasta bowl"),
        "heading:Dinner",
        meal("BBQ night"),
        meal("Leftover chili"),
        "heading:Snacks",
        meal("Apple slices"),
    ]


def test_the_day_leads_and_the_dish_outweighs_its_course(day):
    page, ids = day
    size = "el => parseFloat(getComputedStyle(el).fontSize)"
    entry = page.locator(f'.day-box-entry[data-id="{ids[0]}"]')
    box = page.locator(".day-box", has=entry)
    course = box.locator(".course-heading").first
    dish = entry.locator(".editable-item-title")
    assert course.evaluate("el => el.tagName") == "H4"
    assert box.locator(":scope > .date-label").evaluate("el => el.tagName") == "H3"
    assert dish.evaluate(size) > course.evaluate(size)
    # Beside its dishes where there is room, over them on a phone.
    assert course.bounding_box()["x"] + course.bounding_box()["width"] <= dish.bounding_box()["x"]
    page.set_viewport_size({"width": 390, "height": 844})
    assert course.bounding_box()["y"] < dish.bounding_box()["y"]
    assert course.bounding_box()["x"] == dish.bounding_box()["x"]


def test_meal_type_filter_drops_a_course_with_its_meals(day):
    page, ids = day
    page.click('#meal-type-filters .filter-chip[data-meal="Dinner"]')
    state = page.evaluate(READ_DAY_JS, ids[0])
    assert state["order"] == [
        DATE,
        "heading:Dinner",
        f"meal:{MARKER} BBQ night",
        f"meal:{MARKER} Leftover chili",
    ]
