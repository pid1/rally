"""Recipe drafts, and recipes written through the API.

A draft is a recipe written for a meal, stored like any recipe but hidden from
the recipe book until saved. Saving changes its status and nothing else, so its
meals stay linked. Deleting a meal keeps its draft; deleting a recipe keeps its
meals. A meal and its inline recipe are made together or not at all.
"""

import pytest

from rally.models import AuditEvent, MealPlan, Recipe
from rally.routers import meal_planner

CHILI = {
    "name": "White Bean Chili",
    "ingredients": [{"heading": None, "items": ["2 cans white beans", "1 lb chicken"]}],
    "steps": ["Brown the chicken.", "Cook on LOW for 8 hours."],
}


@pytest.fixture
def book(db_session):
    """Two book recipes, in book order: Mains then Sides."""
    db_session.add_all(
        [
            Recipe(slug="tacos", name="Tacos", course="Mains", position=1, steps=["Cook."]),
            Recipe(slug="slaw", name="Slaw", course="Sides", position=2, steps=["Mix."]),
        ]
    )
    db_session.commit()


def names(client, **params):
    return [r["name"] for r in client.get("/api/recipes", params=params).json()["items"]]


def test_a_new_recipe_is_a_draft_and_out_of_the_book(client, book):
    body = client.post("/api/recipes", json=CHILI)
    assert body.status_code == 201
    draft = body.json()
    assert draft["status"] == "draft"
    assert draft["slug"] == "white-bean-chili"
    assert [p["kind"] for p in draft["plan_ahead"]] == ["long"]  # computed for drafts too
    assert names(client) == ["Tacos", "Slaw"]
    assert names(client, status="draft") == ["White Bean Chili"]
    assert names(client, status="all") == ["Tacos", "Slaw", "White Bean Chili"]
    page = client.get(f"/recipes/{draft['slug']}")
    assert page.status_code == 200 and "not in the recipe book yet" in page.text


def test_an_empty_book_with_drafts_is_still_empty(client):
    client.post("/api/recipes", json=CHILI)
    assert "The recipe book is empty." in client.get("/recipes").text


def test_a_recipe_can_go_straight_into_the_book_with_a_course(client, book):
    refused = client.post("/api/recipes", json=CHILI | {"status": "book"})
    assert refused.status_code == 422
    body = client.post("/api/recipes", json=CHILI | {"status": "book", "course": "mains"}).json()
    # The book's own spelling of the course, and the end of that course.
    assert (body["status"], body["course"]) == ("book", "Mains")
    assert body["saved_to_book_at"]
    assert names(client) == ["Tacos", "White Bean Chili", "Slaw"]


def test_a_taken_address_gets_a_number(client, book):
    first = client.post("/api/recipes", json=CHILI | {"name": "Tacos"}).json()
    second = client.post("/api/recipes", json=CHILI | {"name": "Tacos"}).json()
    assert (first["slug"], second["slug"]) == ("tacos-2", "tacos-3")


@pytest.mark.parametrize(
    "change",
    [{"steps": []}, {"ingredients": [{"heading": None, "items": [" "]}]}, {"name": " "}],
)
def test_an_empty_recipe_is_refused(client, change):
    assert client.post("/api/recipes", json=CHILI | change).status_code == 422


def test_update_changes_only_what_is_sent(client, book):
    recipe = client.post("/api/recipes", json=CHILI | {"notes": "Freezes well."}).json()
    body = client.put(
        f"/api/recipes/{recipe['id']}",
        json={"name": "Chicken Chili", "steps": ["Simmer 20 minutes."], "notes": None},
    ).json()
    assert body["name"] == "Chicken Chili"
    assert body["slug"] == "white-bean-chili"  # the address stays
    assert body["steps"] == ["Simmer 20 minutes."]
    assert body["ingredients"] == CHILI["ingredients"]
    assert body["notes"] is None
    assert body["plan_ahead"] == []  # worked out again


def test_a_book_recipe_keeps_its_course(client, db_session, book):
    tacos = db_session.query(Recipe).filter_by(slug="tacos").one()
    assert client.put(f"/api/recipes/{tacos.id}", json={"course": None}).status_code == 422
    moved = client.put(f"/api/recipes/{tacos.id}", json={"course": "Sides"}).json()
    assert moved["course"] == "Sides"
    assert names(client) == ["Slaw", "Tacos"]


def test_saving_to_the_book_keeps_the_id_so_meals_stay_linked(client, book):
    meal = client.post(
        "/api/meal-planner", json={"date": "2026-12-20", "recipe": CHILI, "notes": "Thaw Sat"}
    ).json()
    draft_id = meal["recipe"]["id"]
    assert meal["recipe"]["status"] == "draft"
    saved = client.post(
        f"/api/recipes/{draft_id}/save-to-book", json={"course": "Mains", "tags": ["easy"]}
    )
    assert saved.status_code == 200
    body = saved.json()
    assert (body["id"], body["status"], body["tags"]) == (draft_id, "book", ["easy"])
    assert body["saved_to_book_at"]
    after = client.get(f"/api/meal-planner/{meal['id']}").json()
    assert after["recipe"] == {
        "id": draft_id,
        "slug": "white-bean-chili",
        "name": "White Bean Chili",
        "status": "book",
    }
    assert names(client) == ["Tacos", "White Bean Chili", "Slaw"]
    again = client.post(f"/api/recipes/{draft_id}/save-to-book", json={"course": "Mains"})
    assert again.status_code == 409


def test_one_call_makes_a_meal_and_its_draft(client):
    meal = client.post(
        "/api/meal-planner",
        json={"date": "2026-12-20", "recipe": CHILI, "notes": "Save some for lunch."},
    )
    assert meal.status_code == 201
    body = meal.json()
    assert body["plan"] == "White Bean Chili"  # the recipe's name
    assert body["notes"] == "Save some for lunch."
    draft = client.get(f"/api/recipes/{body['recipe']['id']}").json()
    assert draft["origin_meal_plan_id"] == body["id"]
    assert draft["last_meal_date"] == "2026-12-20"
    listed = client.get("/api/recipes", params={"status": "draft"}).json()["items"][0]
    assert (listed["origin_meal_plan_id"], listed["last_meal_date"]) == (body["id"], "2026-12-20")


def test_recipe_and_recipe_id_together_are_refused(client, db_session, book):
    tacos = db_session.query(Recipe).filter_by(slug="tacos").one()
    response = client.post(
        "/api/meal-planner", json={"date": "2026-12-20", "recipe": CHILI, "recipe_id": tacos.id}
    )
    assert response.status_code == 422
    meal = client.post("/api/meal-planner", json={"date": "2026-12-20", "plan": "Pizza"}).json()
    response = client.put(
        f"/api/meal-planner/{meal['id']}", json={"recipe": CHILI, "recipe_id": tacos.id}
    )
    assert response.status_code == 422


def test_a_failure_makes_neither(client, db_session, monkeypatch):
    def boom(notes):
        raise RuntimeError("the meal insert failed")

    monkeypatch.setattr(meal_planner, "_clean_notes", boom)
    with pytest.raises(RuntimeError):
        client.post("/api/meal-planner", json={"date": "2026-12-20", "recipe": CHILI})
    db_session.expire_all()
    assert db_session.query(Recipe).count() == 0
    assert db_session.query(MealPlan).count() == 0


def test_update_meal_plan_writes_a_new_draft_in_place(client, book):
    meal = client.post("/api/meal-planner", json={"date": "2026-12-20", "plan": "Chili"}).json()
    body = client.put(f"/api/meal-planner/{meal['id']}", json={"recipe": CHILI}).json()
    assert body["recipe"]["status"] == "draft"
    assert body["plan"] == "Chili"  # linking renames nothing
    draft = client.get(f"/api/recipes/{body['recipe']['id']}").json()
    assert draft["origin_meal_plan_id"] == meal["id"]


def test_deleting_a_meal_keeps_its_draft(client, db_session):
    meal = client.post("/api/meal-planner", json={"date": "2026-12-20", "recipe": CHILI}).json()
    assert client.delete(f"/api/meal-planner/{meal['id']}").status_code == 204
    draft = client.get(f"/api/recipes/{meal['recipe']['id']}").json()
    assert draft["status"] == "draft"
    assert draft["origin_meal_plan_id"] is None


def test_deleting_a_recipe_keeps_its_meals(client, db_session, book):
    tacos = db_session.query(Recipe).filter_by(slug="tacos").one()
    meal = client.post(
        "/api/meal-planner", json={"date": "2026-12-20", "recipe_id": tacos.id}
    ).json()
    assert client.delete(f"/api/recipes/{tacos.id}").status_code == 204
    after = client.get(f"/api/meal-planner/{meal['id']}").json()
    assert (after["plan"], after["recipe_id"], after["recipe"]) == ("Tacos", None, None)
    assert client.get(f"/api/recipes/{tacos.id}").status_code == 404
    assert client.delete(f"/api/recipes/{tacos.id}").status_code == 404


def test_every_write_is_audited(client, db_session):
    recipe = client.post("/api/recipes", json=CHILI).json()
    client.put(f"/api/recipes/{recipe['id']}", json={"name": "Chili"})
    client.post(f"/api/recipes/{recipe['id']}/save-to-book", json={"course": "Mains"})
    client.delete(f"/api/recipes/{recipe['id']}")
    db_session.expire_all()
    actions = [
        e.action
        for e in db_session.query(AuditEvent)
        .filter(AuditEvent.entity_type == "recipes")
        .order_by(AuditEvent.occurred_at, AuditEvent.id)
        .all()
        if not e.action.endswith(".read")
    ]
    assert actions == ["recipe.create", "recipe.update", "recipe.update", "recipe.delete"]
