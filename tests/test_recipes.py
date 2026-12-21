"""The recipe book: list, search and get, and what a recipe needs ahead of time."""

import pytest

from rally.models import AuditEvent, Recipe
from rally.recipes import longest_minutes, plan_ahead, slugify


@pytest.fixture
def make_recipe(db_session):
    def _make(name="Soup", *, items=("1 onion",), steps=("Cook.",), **kwargs):
        recipe = Recipe(
            slug=slugify(name),
            name=name,
            ingredients=kwargs.pop("ingredients", [{"heading": None, "items": list(items)}]),
            steps=list(steps),
            **kwargs,
        )
        db_session.add(recipe)
        db_session.commit()
        return recipe

    return _make


@pytest.fixture
def book(make_recipe):
    """Four recipes, added out of book order."""
    make_recipe("Iced Tea", course="Drinks", position=4, items=["4 tea bags"])
    make_recipe(
        "Jalapeño Poppers", course="Sides", position=3, items=["2 jalapeños", "1 cup breadcrumbs"]
    )
    make_recipe("Oat Pancakes", course="Breakfast", position=1, items=["2 eggs"], tags=["quick"])
    make_recipe(
        "Peach Chicken",
        course="Mains",
        position=2,
        description="A summer dinner.",
        ingredients=[
            {"heading": "For the glaze", "items": ["3 peaches"]},
            {"heading": None, "items": ["2 pounds thighs"]},
        ],
        notes="Special equipment: Dutch oven",
    )


def names(client, **params):
    response = client.get("/api/recipes", params=params)
    assert response.status_code == 200, response.text
    return [r["name"] for r in response.json()["items"]]


# --- List and search -------------------------------------------------------------


def test_list_is_in_book_order_with_the_courses_counted(client, book, make_recipe):
    make_recipe("Muffins", course="Breakfast", position=5)
    make_recipe("Unplaced")

    page = client.get("/api/recipes").json()

    assert [r["name"] for r in page["items"]] == [
        "Oat Pancakes",
        "Peach Chicken",
        "Jalapeño Poppers",
        "Iced Tea",
        "Muffins",
        "Unplaced",
    ]
    assert page["courses"] == [
        {"name": "Breakfast", "count": 2},
        {"name": "Mains", "count": 1},
        {"name": "Sides", "count": 1},
        {"name": "Drinks", "count": 1},
    ]
    assert (page["total"], page["has_more"]) == (6, False)


def test_an_empty_book(client):
    assert client.get("/api/recipes").json() == {
        "items": [],
        "has_more": False,
        "total": 0,
        "courses": [],
    }


@pytest.mark.parametrize(
    "search, found",
    [
        ("chicken", ["Peach Chicken"]),
        ("BREADCRUMBS", ["Jalapeño Poppers"]),  # an ingredient
        ("chicken peaches", ["Peach Chicken"]),  # each word in a different part
        ("chicken, peaches", ["Peach Chicken"]),
        ("chicken breadcrumbs", []),  # every word must match
        ("jalapeno", ["Jalapeño Poppers"]),
        ("JALAPEÑO", ["Jalapeño Poppers"]),
        ("glaze", ["Peach Chicken"]),  # a group's heading
        ("dutch oven", ["Peach Chicken"]),  # the notes
        ("summer", ["Peach Chicken"]),
        ("quick", ["Oat Pancakes"]),  # a tag
        ("sides", ["Jalapeño Poppers"]),
        ("   ", ["Oat Pancakes", "Peach Chicken", "Jalapeño Poppers", "Iced Tea"]),
    ],
)
def test_search(client, book, search, found):
    assert names(client, search=search) == found


def test_course_filter_leaves_the_course_counts_whole(client, book):
    page = client.get("/api/recipes", params={"course": ["Sides", "mains"]}).json()
    assert [r["name"] for r in page["items"]] == ["Peach Chicken", "Jalapeño Poppers"]
    assert page["total"] == 2
    assert len(page["courses"]) == 4
    assert names(client, course="Drinks", search="chicken") == []
    assert names(client, course="Soups") == []


def test_paging_covers_the_book_once(client, book):
    first = client.get("/api/recipes", params={"limit": 3}).json()
    rest = client.get("/api/recipes", params={"limit": 3, "offset": 3}).json()
    assert (len(first["items"]), first["has_more"], first["total"]) == (3, True, 4)
    assert (len(rest["items"]), rest["has_more"], rest["total"]) == (1, False, 4)
    assert len({r["id"] for r in first["items"] + rest["items"]}) == 4
    assert client.get("/api/recipes", params={"limit": 201}).status_code == 422


# --- One recipe ------------------------------------------------------------------


def test_get_returns_the_whole_recipe_and_the_list_a_summary(client, make_recipe):
    recipe = make_recipe(
        "Chili",
        course="Mains",
        description="Warming.",
        yield_text="Serves 6",
        ingredients=[{"heading": "For the pot", "items": ["2 cans beans", "1 cup thawed corn"]}],
        steps=["Stir.", "Cook on LOW for 8 hours."],
        notes="Special equipment: slow cooker",
        tags=["easy"],
    )
    body = client.get(f"/api/recipes/{recipe.id}").json()
    del body["created_at"], body["updated_at"]
    summary = {
        "id": recipe.id,
        "slug": "chili",
        "name": "Chili",
        "course": "Mains",
        "description": "Warming.",
        "yield_text": "Serves 6",
        "tags": ["easy"],
        "ingredient_count": 2,
        "step_count": 2,
        "plan_ahead": [
            {"kind": "thaw", "text": "1 cup thawed corn", "step": None, "minutes": None},
            {"kind": "long", "text": "Cook on LOW for 8 hours.", "step": 2, "minutes": 480},
        ],
        # Checked only when a for_member is asked for.
        "allergen_warnings": None,
        "allergen_note": None,
        "status": "book",
        "saved_to_book_at": None,
        "origin_meal_plan_id": None,
        "last_meal_date": None,
    }
    assert body == summary | {
        "ingredients": [{"heading": "For the pot", "items": ["2 cans beans", "1 cup thawed corn"]}],
        "steps": ["Stir.", "Cook on LOW for 8 hours."],
        "notes": "Special equipment: slow cooker",
    }
    assert client.get("/api/recipes").json()["items"] == [summary]


def test_get_404(client):
    response = client.get("/api/recipes/9999")
    assert response.status_code == 404
    assert response.json()["detail"] == "Recipe not found"


def test_reads_are_audited(client, db_session, make_recipe):
    recipe = make_recipe("Chili")
    for path in ("/api/recipes", f"/api/recipes/{recipe.id}"):
        response = client.get(path)
        events = (
            db_session.query(AuditEvent)
            .filter(AuditEvent.request_id == response.headers["x-request-id"])
            .all()
        )
        [read] = [e for e in events if e.action == "recipe.read"]
        assert (read.entity_type, read.source) == ("recipes", "api")
        assert read.after["ids"] == [str(recipe.id)]


# --- Durations -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, minutes",
    [
        ("Bake for 12 minutes.", 12),
        ("Smoke for 90 minutes.", 90),
        ("Cook for 6 to 8 hours.", 480),
        ("Cook for 6-8 hrs.", 480),
        ("Cook for 6–8 hours.", 480),
        ("Simmer 45 minutes to 1 hour.", 60),
        ("Let sit for an hour.", 60),
        ("Rest for half an hour.", 30),
        ("Rest for 1/2 hour.", 30),
        ("Rest for ½ hour.", 30),
        ("Roast for 1 1/2 hours.", 90),
        ("Roast for 1½ hours.", 90),
        ("Roast for 1 1/2 to 2 1/2 hours.", 150),
        ("Roast for 1.5 hours.", 90),
        ("Bake for 1 hour 30 minutes.", 90),
        ("Bake for an hour and a half.", 90),
        ("Bake for an hour and fifteen minutes.", 75),
        ("Chill for two hours.", 120),
        ("Brine for 2 days.", 2880),
        ("Cook on LOW for 8 hours (or HIGH for 4 hours).", 480),
        ("Stir every 30 minutes.", None),
        ("Stir every 2 to 3 hours.", None),
        ("Turn twice a day.", None),
        ("Stir every 30 minutes for 3 hours.", 180),
        ("Use a 2-day-old loaf.", None),
        ("Bake at 350 degrees.", None),
    ],
)
def test_longest_minutes(text, minutes):
    assert longest_minutes(text) == minutes


# --- Plan ahead --------------------------------------------------------------------


def ahead(*steps, items=()):
    recipe = Recipe(steps=list(steps), ingredients=[{"heading": None, "items": list(items)}])
    return [(p["kind"], p["step"], p["minutes"], p["text"]) for p in plan_ahead(recipe)]


def test_short_steps_are_not_flagged():
    assert ahead("Simmer for 45 minutes.", "Stir every 2 hours.", "Serve.") == []


def test_only_the_sentence_that_matters_is_quoted():
    assert ahead("Stir.", "Brown the beef. Cover and bake for 4 hours. Shred it.") == [
        ("long", 2, 240, "Cover and bake for 4 hours.")
    ]
    assert ahead("Simmer for approx. 2 hours. Serve.") == [
        ("long", 1, 120, "Simmer for approx. 2 hours.")
    ]


def test_a_wrapped_line_keeps_its_duration():
    assert ahead("Cook on LOW for\n8 hours.") == [("long", 1, 480, "Cook on LOW for\n8 hours.")]


@pytest.mark.parametrize(
    "step",
    [
        "Marinate overnight.",
        "Chill for 8 hours or overnight.",
        "Can be made up to 1 day ahead.",
        "Can be made 2 days ahead.",
        "Soak the beans the night before.",
    ],
)
def test_overnight_says_when_and_not_how_long(step):
    assert ahead(step) == [("overnight", 1, None, step)]


def test_how_long_the_dish_keeps_is_not_planning_ahead():
    assert ahead("Leftovers will keep for 4 days.", "Keeps 3 days in the fridge.") == []
    assert ahead("Bake the store-bought crust for 1 hour.")[0][0] == "long"


@pytest.mark.parametrize(
    "line, flagged",
    [
        ("1 cup thawed spinach", True),
        ("1 pound shrimp (if frozen, thaw first)", True),
        ("1 cup frozen peas, defrosted", True),
        ("2 cups frozen corn (no need to thaw)", False),
        ("2 cups frozen corn, do not thaw", False),
        ("2 cups frozen corn, don’t thaw", False),
        ("2 cups frozen corn, not thawed", False),
        ("2 cups unthawed corn", False),
        ("2 cups frozen corn", False),
    ],
)
def test_thaw(line, flagged):
    assert ahead(items=[line]) == ([("thaw", None, None, line)] if flagged else [])


@pytest.mark.parametrize(
    "name, slug",
    [
        ("Jalapeño Poppers", "jalapeno-poppers"),
        ("Mom’s Mac & Cheese!", "moms-mac-cheese"),
        ("餃子", "餃子"),
    ],
)
def test_slugify(name, slug):
    assert slugify(name) == slug
