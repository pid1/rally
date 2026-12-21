"""The recipe book and the meal modal's recipe field, driven in a real browser.

Served from a database of its own, with more recipes than one page of the API,
so nothing here depends on the sample data.
"""

from __future__ import annotations

import datetime
import json
import urllib.request

import pytest

from .conftest import VIEWPORTS, serve_rally
from .probes import MEASURE_JS

FILLERS = 120  # past the API's default page of 100
FILL = f"""
from rally.database import SessionLocal
from rally.models import Recipe
def recipe(n, slug, name, course, items, steps=("Cook it.",), **more):
    return Recipe(position=n, slug=slug, name=name, course=course, steps=list(steps),
                  ingredients=[{{"heading": None, "items": items}}], tags=[], **more)
with SessionLocal() as db:
    db.add(recipe(1, "oat-bowl", "Oat Bowl", "Breakfast", ["Oats", "Crème fraîche"],
                  description="Good _cold_ <b>too</b>.", yield_text="Serves 2"))
    db.add(recipe(2, "bean-chili", "Bean Chili", "Mains", ["Beans", "Oats to thicken"],
                  steps=["Soak overnight.", "Simmer for 2 hours."]))
    for n in range({FILLERS}):
        db.add(recipe(10 + n, f"filler-{{n}}", f"Filler {{n}}", "Sides", ["Water"]))
    db.commit()
"""
TOTAL = FILLERS + 2
FUTURE = "2099-03-04"


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with serve_rally(tmp_path_factory.mktemp("recipes") / "rally.db", FILL) as base:
        yield base


@pytest.fixture
def page(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    errors: list[str] = []
    opened = context.new_page()
    opened.on("pageerror", lambda error: errors.append(str(error)))
    yield opened
    context.close()
    assert not errors


def _api(server: str, path: str, method: str = "GET", body: dict | None = None):
    request = urllib.request.Request(
        server + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def _meal(server: str, name: str) -> dict:
    return next(p for p in _api(server, "/api/meal-planner") if p["plan"] == name)


def _recipe_id(server: str, slug: str) -> int:
    items = _api(server, f"/api/recipes?search={slug.replace('-', '%20')}")["items"]
    return next(r["id"] for r in items if r["slug"] == slug)


def _rows(page) -> list[str]:
    return page.locator("#list-container .editable-item-title").all_text_contents()


# ── The list ─────────────────────────────────────────────────────────────────


def test_every_recipe_can_be_reached(page, server):
    page.goto(f"{server}/recipes", wait_until="networkidle")
    assert page.inner_text("#search-results-count") == f"{TOTAL} recipes"
    seen = 0
    while page.locator("#btn-load-more").is_visible():
        assert page.locator("a.editable-item").count() > seen
        seen = page.locator("a.editable-item").count()
        page.click("#btn-load-more")
        page.wait_for_function(
            "n => document.querySelectorAll('a.editable-item').length > n", arg=seen
        )
        page.wait_for_function("() => !document.getElementById('btn-load-more').disabled")
    assert len(_rows(page)) == TOTAL
    # Book order, one heading per course, each with the whole course's count.
    headings = page.locator(".list-group-header").all_inner_texts()
    assert [h.split("\n")[0].strip().lower() for h in headings] == ["breakfast", "mains", "sides"]
    assert f"{FILLERS} recipes" in headings[2]


def test_a_row_is_plain_text_with_its_facts(page, server):
    page.goto(f"{server}/recipes", wait_until="networkidle")
    oats, chili = page.locator("a.editable-item").nth(0), page.locator("a.editable-item").nth(1)
    assert "Good cold <b>too</b>." in oats.inner_text()
    assert "Serves 2" in oats.inner_text() and "Start ahead" not in oats.inner_text()
    assert "Start ahead" in chili.inner_text()
    chili.click()
    page.wait_for_url("**/recipes/bean-chili")
    assert page.inner_text("h2") == "Bean Chili"


def test_search_finds_ingredients_without_accents_and_combines_with_courses(page, server):
    page.goto(f"{server}/recipes", wait_until="networkidle")
    page.fill("#search-input", "creme fraiche")
    page.wait_for_function(
        "() => document.querySelectorAll('a.editable-item').length === 1", timeout=5000
    )
    assert _rows(page) == ["Oat Bowl"]

    page.fill("#search-input", "oats")
    page.wait_for_function("() => document.querySelectorAll('a.editable-item').length === 2")
    page.click(".filter-chip >> text=Mains")
    page.wait_for_function("() => document.querySelectorAll('a.editable-item').length === 1")
    assert _rows(page) == ["Bean Chili"]
    assert page.inner_text("#search-results-count") == "1 recipe for “oats” (filtered)"

    # Back from a recipe finds the list as it was left.
    page.click("a.editable-item")
    page.wait_for_url("**/recipes/bean-chili")
    page.go_back(wait_until="networkidle")
    assert page.input_value("#search-input") == "oats"
    assert _rows(page) == ["Bean Chili"]

    page.click("#filter-clear")
    page.wait_for_function("() => document.querySelectorAll('a.editable-item').length === 2")
    assert page.input_value("#search-input") == "oats"


def test_no_match_and_failure_say_so(page, server):
    page.goto(f"{server}/recipes", wait_until="networkidle")
    page.fill("#search-input", "zzz")
    page.wait_for_selector("text=No recipes match the current search.")
    page.route("**/api/recipes?**", lambda route: route.fulfill(status=500, body="{}"))
    page.fill("#search-input", "oats")
    page.wait_for_selector("text=Could not load recipes. Please try again.")
    assert not page.locator("#search-results-count").is_visible()


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
def test_a_recipe_page_keeps_the_design_rules(browser, server, viewport):
    width, height = VIEWPORTS[viewport]
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=(viewport == "mobile"),
        has_touch=(viewport != "desktop"),
    )
    page = context.new_page()
    try:
        page.goto(f"{server}/recipes/bean-chili", wait_until="networkidle")
        data = page.evaluate(MEASURE_JS)
        assert not data["frame"]["horizontalOverflow"]
        assert len(set(data["leftEdges"].values())) == 1
        if viewport == "mobile":
            assert not [t for t in data["targets"] if t["w"] < 44 or t["h"] < 44]
        # Read from a counter: a size up from body text.
        assert page.eval_on_selector(".recipe-step", "el => getComputedStyle(el).fontSize") == (
            "22px"
        )
    finally:
        context.close()


def test_a_recipe_prints_without_the_site_around_it(page, server):
    page.goto(f"{server}/recipes/bean-chili", wait_until="networkidle")
    page.emulate_media(media="print")
    for gone in (".sidebar", ".menu-button", ".page-header-meta"):
        assert not page.locator(gone).is_visible(), gone
    for kept in ("h2", "#ahead-heading", ".recipe-ingredient >> nth=0", ".recipe-step >> nth=0"):
        assert page.locator(kept).is_visible(), kept


# ── The meal modal ───────────────────────────────────────────────────────────


def _open_add(page, server):
    page.goto(f"{server}/meal-planner", wait_until="networkidle")
    page.click("#btn-add-meal")
    page.fill("#plan-date", FUTURE)


def _pick(page, typed: str):
    page.click("#plan-recipe")
    page.keyboard.type(typed)
    page.wait_for_selector(".autocomplete-option")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    page.wait_for_selector(".field-chip", state="visible")


def test_a_pick_names_the_meal_and_enter_saves_and_starts_another(page, server):
    _open_add(page, server)
    _pick(page, "oat")
    assert page.inner_text(".field-chip-text") == "Oat Bowl"  # named for it, so first
    assert page.input_value("#plan-text") == "Oat Bowl"
    with page.expect_response("**/api/meal-planner"):
        page.keyboard.press("Enter")
    page.wait_for_function("() => document.getElementById('plan-text').value === ''")
    assert page.locator("#modal-overlay").is_visible()
    assert page.locator("#plan-recipe").is_visible(), "the recipe was kept for the next meal"
    assert page.evaluate("document.activeElement.id") == "plan-date"
    assert _meal(server, "Oat Bowl")["recipe"]["slug"] == "oat-bowl"


def test_a_pick_never_renames_a_meal(page, server):
    _open_add(page, server)
    page.fill("#plan-text", "Campfire supper")
    _pick(page, "bean chili")
    assert page.input_value("#plan-text") == "Campfire supper"
    page.click("#plan-form button[type=submit] >> nth=0")
    page.wait_for_selector("#modal-overlay", state="hidden")
    assert _meal(server, "Campfire supper")["recipe"]["slug"] == "bean-chili"


def test_typed_text_nobody_picked_is_refused_not_dropped(page, server):
    _open_add(page, server)
    page.fill("#plan-text", "Mystery stew")
    page.fill("#plan-recipe", "zzz")
    page.wait_for_selector("text=No recipes match.")
    page.press("#plan-recipe", "Enter")
    page.wait_for_selector("text=Pick a recipe from the list, or clear this field.")
    assert not [p for p in _api(server, "/api/meal-planner") if p["plan"] == "Mystery stew"]
    page.fill("#plan-recipe", "")
    assert not page.locator("#plan-recipe-message").is_visible()
    with page.expect_response("**/api/meal-planner"):
        page.press("#plan-recipe", "Enter")
    assert _meal(server, "Mystery stew")["recipe_id"] is None


def test_editing_shows_the_recipe_and_clearing_it_unlinks(page, server):
    body = {"date": FUTURE, "plan": "Linked meal", "recipe_id": _recipe_id(server, "bean-chili")}
    meal = _api(server, "/api/meal-planner", "POST", body)
    page.goto(f"{server}/meal-planner", wait_until="networkidle")
    row = page.locator(f".day-box-entry[data-id='{meal['id']}']")
    assert row.locator("a").get_attribute("href") == "/recipes/bean-chili"
    row.get_by_role("button", name="Edit").click()
    assert page.inner_text(".field-chip-text") == "Bean Chili"
    page.get_by_role("button", name="Clear recipe").click()
    page.click("#plan-form button[type=submit] >> nth=0")
    page.wait_for_selector("#modal-overlay", state="hidden")
    assert _meal(server, "Linked meal")["recipe_id"] is None
    row.locator("a").wait_for(state="detached")


def test_previous_meals_link_to_the_recipe_too(page, server):
    past = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    linked = {"date": past, "plan": "Old chili", "recipe_id": _recipe_id(server, "bean-chili")}
    _api(server, "/api/meal-planner", "POST", linked)
    _api(server, "/api/meal-planner", "POST", {"date": past, "plan": "Old takeout"})
    page.goto(f"{server}/meal-planner/previous", wait_until="networkidle")
    chili = page.locator(".history-card", has_text="Old chili")
    assert chili.locator("a").get_attribute("href") == "/recipes/bean-chili"
    assert page.locator(".history-card", has_text="Old takeout").locator("a").count() == 0
    # An unrelated edit keeps the link.
    chili.get_by_role("button", name="Edit", exact=True).click()
    page.fill("#plan-notes", "Doubled")
    page.click("#plan-form button[type=submit] >> nth=0")
    page.wait_for_selector("#modal-overlay", state="hidden")
    meal = _meal(server, "Old chili")
    assert meal["notes"] == "Doubled" and meal["recipe"]["slug"] == "bean-chili"


# ── Writing recipes ──────────────────────────────────────────────────────────


@pytest.fixture(params=["desktop", "mobile"])
def sized(request, browser):
    """The page at each size a person writes a recipe on, a phone with touch."""
    width, height = VIEWPORTS[request.param]
    phone = request.param == "mobile"
    context = browser.new_context(
        viewport={"width": width, "height": height}, is_mobile=phone, has_touch=phone
    )
    errors: list[str] = []
    opened = context.new_page()
    opened.on("pageerror", lambda error: errors.append(str(error)))
    opened.size = request.param
    yield opened
    overflow = opened.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    context.close()
    assert not errors
    assert not overflow


def test_a_recipe_is_added_edited_and_deleted(sized, server):
    page, name = sized, f"Toast {sized.size}"
    page.goto(f"{server}/recipes", wait_until="networkidle")
    page.click("text=Add Recipe")
    page.wait_for_url("**/recipes/new")
    page.fill("#recipe-name", name)
    page.fill("#recipe-course", "breakfast")
    page.fill("#ingredients-0", "- Bread\n\n* Butter")
    page.click("#btn-add-group")
    page.fill("#heading-1", "For the top")
    page.fill("#ingredients-1", "Jam")
    page.fill("#recipe-steps", "1. Toast.\n2. Spread.")
    assert page.inner_text("#steps-count") == "2 steps"
    page.click("#recipe-form [type=submit]")
    page.wait_for_url(f"**/recipes/toast-{page.size}")

    rid = _recipe_id(server, f"toast-{page.size}")
    saved = _api(server, f"/api/recipes/{rid}")
    assert saved["course"] == "Breakfast" and saved["status"] == "book"
    assert saved["ingredients"] == [
        {"heading": None, "items": ["Bread", "Butter"]},
        {"heading": "For the top", "items": ["Jam"]},
    ]
    assert saved["steps"] == ["Toast.", "Spread."]

    # Only what changed is sent.
    page.click("a.btn >> text=Edit")
    page.wait_for_url("**/edit")
    page.fill("#recipe-notes", "Watch it")
    with page.expect_request(lambda r: r.method == "PUT") as sent:
        page.click("#recipe-form [type=submit]")
    assert json.loads(sent.value.post_data) == {"notes": "Watch it"}
    page.wait_for_url(f"**/recipes/toast-{page.size}")

    page.click("a.btn >> text=Edit")
    page.wait_for_url("**/edit")
    page.click("#btn-delete")
    assert name in page.inner_text("#dialog-modal-message")
    page.click("#btn-dialog-modal-confirm")
    page.wait_for_url("**/recipes")
    assert not [r for r in _api(server, "/api/recipes?search=toast")["items"] if r["id"] == rid]


def test_a_form_missing_everything_says_so_at_once(sized, server):
    sized.goto(f"{server}/recipes/new", wait_until="networkidle")
    sized.click("#recipe-form [type=submit]")
    assert sized.locator(".form-message:visible").all_text_contents() == [
        "A name can't be empty.",
        "A recipe in the book needs a course.",
        "Add at least one ingredient.",
        "Add at least one step.",
    ]
    assert sized.evaluate("document.activeElement.id") == "recipe-name"


def test_a_failed_save_keeps_what_was_typed_and_leaving_asks(sized, server):
    page = sized
    page.goto(f"{server}/recipes/bean-chili/edit", wait_until="networkidle")
    page.fill("#recipe-notes", "Half typed")
    page.route("**/api/recipes/*", lambda route: route.fulfill(status=500, body="{}"))
    page.click("#recipe-form [type=submit]")
    page.wait_for_selector("text=Could not save this recipe.")
    page.click("#btn-dialog-modal-confirm")
    assert page.input_value("#recipe-notes") == "Half typed"
    assert page.locator("#recipe-form [type=submit]").is_enabled()

    page.click("#btn-cancel")
    page.click("#btn-dialog-modal-cancel")
    assert page.url.endswith("/edit")
    page.click("#btn-cancel")
    page.click("#btn-dialog-modal-confirm")
    page.wait_for_url("**/recipes/bean-chili")


def test_a_draft_is_found_and_saved_to_the_book(sized, server):
    page = sized
    draft = {
        "name": f"Friday Soup {page.size}",
        "ingredients": [{"heading": None, "items": ["Water"]}],
        "steps": ["Boil."],
    }
    meal = {"date": FUTURE, "plan": f"Soup {page.size}", "recipe": draft}
    slug = _api(server, "/api/meal-planner", "POST", meal)["recipe"]["slug"]

    page.goto(f"{server}/recipes", wait_until="networkidle")
    page.click("#view-filters >> text=Drafts")
    row = page.locator("a.editable-item", has_text=draft["name"])
    row.wait_for()
    assert "Planned for" in row.inner_text()
    assert not page.locator("#course-group").is_visible()
    row.click()
    page.wait_for_url(f"**/recipes/{slug}")

    page.click("#btn-save-to-book")
    page.click("#book-form [type=submit]")
    page.wait_for_selector("text=A recipe in the book needs a course.")
    page.fill("#book-course", "mains")
    page.click("#book-form [type=submit]")
    page.locator("#btn-save-to-book").wait_for(state="detached")
    [saved] = _api(server, f"/api/recipes?search=friday%20{page.size}")["items"]
    assert saved["course"] == "Mains"


def test_food_says_who_is_allergic_beside_it(sized, server):
    page = sized
    everyone = _api(server, "/api/family")
    ada = next((m for m in everyone if m["name"] == "Ada"), None) or _api(
        server, "/api/family", "POST", {"name": "Ada"}
    )
    _api(
        server,
        f"/api/family-allergies/{ada['id']}",
        "PUT",
        {"allergies": [{"allergen": "egg", "criticality": "high"}]},
    )
    name = f"Omelet {page.size}"
    meal = _api(server, "/api/meal-planner", "POST", {"date": FUTURE, "plan": name})
    page.goto(f"{server}/meal-planner", wait_until="networkidle")
    row = page.locator(f".day-box-entry[data-id='{meal['id']}']")
    assert row.locator(".meal-allergies").inner_text() == "Allergies: Ada (egg)"

    page.goto(f"{server}/shopping", wait_until="networkidle")
    page.click("#btn-add-item")
    page.fill("#item-name", f"Egg noodles {page.size}")
    page.click("#item-modal-overlay .btn--primary")
    note = page.locator("#added-allergy-note")
    note.wait_for(state="visible")
    assert note.inner_text() == f"Added Egg noodles {page.size}. Allergies: Ada (egg)."


def test_start_ahead_is_a_field_with_suggestions(sized, server):
    page = sized
    page.goto(f"{server}/recipes/new", wait_until="networkidle")
    page.fill("#recipe-name", f"Rye {page.size}")
    page.fill("#recipe-course", "Breakfast")
    page.fill("#ingredients-0", "Flour")
    page.fill("#recipe-steps", "Rise overnight.\nBake 30 minutes.")
    page.fill("#recipe-ahead", "Feed the starter")
    page.wait_for_selector("#ahead-found-list >> text=Rise overnight.")
    page.click("#btn-add-ahead")
    assert page.input_value("#recipe-ahead") == "Feed the starter\nRise overnight."
    assert not page.locator("#ahead-found").is_visible()
    page.click("#recipe-form [type=submit]")
    page.wait_for_url(f"**/recipes/rye-{page.size}")
    rows = [" ".join(t.split()) for t in page.locator(".recipe-ahead-item").all_inner_texts()]
    assert rows == ["Feed the starter", "Step 1 Rise overnight."]
    # The form opens with what the box says.
    page.click("a.btn >> text=Edit")
    page.wait_for_url("**/edit")
    assert page.input_value("#recipe-ahead") == "Feed the starter\nRise overnight."
