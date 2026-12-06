"""The Meal Planner's day box as a prix fixe menu (#374), in a real browser.

Each meal type is stated once, as a centered course heading over its meals,
rather than as a bold `Lunch:` on every meal. What is checked here is what only
the page decides: which headings a day gets and in what order, that a meal
saved without a type sits under Dinner (once, not as a second Dinner course
after Snacks), that the heading is a real heading whose hairlines a screen
reader never hears, that it is centered and does not look like the date
footer, and that the Meal Type filter drops a course with its meals.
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

READ_DAY_JS = r"""(id) => {
  const entry = document.querySelector(`.day-box-entry[data-id="${id}"]`);
  const box = entry.closest('.day-box');
  const px = (v) => Math.round(v * 10) / 10;
  return {
    order: Array.from(box.children).map((el) => {
      if (el.matches('.list-group-header--centered')) {
        return 'heading:' + el.querySelector('.list-group-name').textContent.trim();
      }
      if (el.matches('.day-box-entry')) {
        return 'meal:' + el.querySelector('.editable-item-title').textContent.trim();
      }
      return 'other:' + el.className;
    }),
    headings: Array.from(box.querySelectorAll('.list-group-header--centered')).map((h) => {
      const name = h.querySelector('.list-group-name');
      const rules = Array.from(h.querySelectorAll('.list-group-rule'));
      const hr = h.getBoundingClientRect();
      const nr = name.getBoundingClientRect();
      const ruleStyle = getComputedStyle(rules[0]);
      return {
        tag: h.tagName,
        rulesHidden: rules.map((r) => r.getAttribute('aria-hidden')),
        nameOffCenter: px(Math.abs((nr.left + nr.right) / 2 - (hr.left + hr.right) / 2)),
        ruleColor: ruleStyle.borderBottomColor,
        nameFont: getComputedStyle(name).fontFamily,
        nameColor: getComputedStyle(name).color,
        nameWeight: getComputedStyle(name).fontWeight,
      };
    }),
    footer: (() => {
      const f = box.querySelector(':scope > .date-label');
      const s = getComputedStyle(f);
      return { color: s.color, fontFamily: s.fontFamily, fontWeight: s.fontWeight };
    })(),
    subtle: getComputedStyle(document.documentElement).getPropertyValue('--rule-subtle').trim(),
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


def _rgb(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgb({r}, {g}, {b})"


def test_each_meal_type_is_one_course_heading_over_its_meals(day):
    page, ids = day
    state = page.evaluate(READ_DAY_JS, ids[0])

    def meal(name):
        return f"meal:{MARKER} {name}"

    # One heading per type, in meal type order, every course headed (Snacks
    # has one meal), the typeless meal under Dinner rather than a second
    # Dinner after Snacks, and no meal repeating its type.
    assert state["order"] == [
        "heading:Lunch",
        meal("Grilled cheese"),
        meal("Pasta bowl"),
        "heading:Dinner",
        meal("BBQ night"),
        meal("Leftover chili"),
        "heading:Snacks",
        meal("Apple slices"),
        "other:date-label",
    ]


def test_course_heading_is_a_centered_h4_unlike_the_date_footer(day):
    page, ids = day
    state = page.evaluate(READ_DAY_JS, ids[0])

    for heading in state["headings"]:
        assert heading["tag"] == "H4"
        # A screen reader hears the course, not two empty rules.
        assert heading["rulesHidden"] == ["true", "true"]
        assert heading["nameOffCenter"] <= 1
        assert heading["ruleColor"] == _rgb(state["subtle"])
        assert "Playfair Display" in heading["nameFont"]
        # Not the footer's style: the issue's whole point (#374).
        assert (heading["nameColor"], heading["nameWeight"]) != (
            state["footer"]["color"],
            state["footer"]["fontWeight"],
        )


def test_meal_type_filter_drops_a_course_with_its_meals(day):
    page, ids = day
    page.click('#meal-type-filters .filter-chip[data-meal="Dinner"]')
    state = page.evaluate(READ_DAY_JS, ids[0])
    assert state["order"] == [
        "heading:Dinner",
        f"meal:{MARKER} BBQ night",
        f"meal:{MARKER} Leftover chili",
        "other:date-label",
    ]
