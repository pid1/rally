"""The recipe pages' server side, and the allergy line beside food."""

import pytest

from rally import allergens
from rally.models import FamilyMember, MemberAllergy, Recipe

BODY = {
    "name": "Egg Noodles",
    "course": "Mains",
    "ingredients": [{"heading": None, "items": ["2 eggs", "Noodles"]}],
    "steps": ["Boil."],
    "status": "book",
}


@pytest.fixture
def emma(db_session):
    member = FamilyMember(name="Emma")
    member.allergies = [
        MemberAllergy(allergen="egg", criticality="high"),
        MemberAllergy(allergen="tree_nut", criticality="low"),
    ]
    db_session.add(member)
    db_session.commit()
    return member


def test_the_form_opens_empty_and_filled(client):
    assert "Add Recipe" in client.get("/recipes/new").text
    slug = client.post("/api/recipes", json=BODY).json()["slug"]
    page = client.get(f"/recipes/{slug}/edit").text
    assert "Edit Recipe" in page and "Your courses: Mains" in page
    assert client.get("/recipes/nothing/edit").status_code == 404


def test_a_recipe_called_new_never_takes_the_forms_address(client):
    first = client.post("/api/recipes", json={**BODY, "name": "New"}).json()
    second = client.post("/api/recipes", json={**BODY, "name": "new!"}).json()
    assert [first["slug"], second["slug"]] == ["new-2", "new-3"]
    assert "Add Recipe" in client.get("/recipes/new").text


def test_the_book_shows_drafts_only_when_there_are_some(client):
    assert "The recipe book is empty" in client.get("/recipes").text
    client.post("/api/recipes", json={**BODY, "status": "draft"})
    page = client.get("/recipes").text
    assert 'data-view="drafts"' in page and "The recipe book is empty. Click" not in page


def test_a_draft_offers_the_book_and_a_book_recipe_does_not(client):
    draft = client.post("/api/recipes", json={**BODY, "status": "draft"}).json()
    assert "btn-save-to-book" in client.get(f"/recipes/{draft['slug']}").text
    client.post(f"/api/recipes/{draft['id']}/save-to-book", json={"course": "Mains"})
    assert "btn-save-to-book" not in client.get(f"/recipes/{draft['slug']}").text


def test_text_in_a_recipe_cannot_break_out_of_the_form(client):
    name = "</script><script>alert(1)</script>"
    slug = client.post("/api/recipes", json={**BODY, "name": name}).json()["slug"]
    assert name not in client.get(f"/recipes/{slug}/edit").text


def test_a_recipe_page_names_who_is_allergic(client, emma):
    slug = client.post("/api/recipes", json=BODY).json()["slug"]
    assert "Allergies: Emma (egg)" in client.get(f"/recipes/{slug}").text


def test_the_note_groups_a_persons_foods(db_session, emma):
    warnings = allergens.check(["eggs and walnuts"], allergens.household(db_session))
    assert allergens.note_text(warnings) == "Allergies: Emma (egg, tree nut)"
    assert allergens.note_text([]) == ""


def test_upcoming_meals_are_checked_only_when_asked(client, db_session, emma, frozen_now):
    from datetime import UTC, datetime

    frozen_now(datetime(2026, 5, 10, 12, tzinfo=UTC))
    for day in ("2026-05-01", "2026-05-11"):
        client.post("/api/meal-planner", json={"date": day, "plan": "Omelet"})
    assert all(m["allergen_warnings"] is None for m in client.get("/api/meal-planner").json())
    past, coming = client.get("/api/meal-planner?check_allergies=true").json()
    assert past["allergen_warnings"] is None
    assert [w["member"] for w in coming["allergen_warnings"]] == ["Emma"]
    assert db_session.query(Recipe).count() == 0


# ── Start ahead ──────────────────────────────────────────────────────────────

CHILI = {
    **BODY,
    "ingredients": [{"heading": None, "items": ["1 cup thawed corn", "Beans"]}],
    "steps": ["Stir.", "Cook on LOW for 8 hours."],
}


def _ahead(recipe):
    return [(p["kind"], p["step"], p["text"]) for p in recipe["plan_ahead"]]


def test_a_recipe_written_without_saying_gets_what_rally_finds(client):
    assert _ahead(client.post("/api/recipes", json=CHILI).json()) == [
        ("thaw", None, "1 cup thawed corn"),
        ("long", 2, "Cook on LOW for 8 hours."),
    ]


def test_what_is_written_is_what_shows_and_empty_is_no_box(client):
    said = client.post(
        "/api/recipes", json={**CHILI, "start_ahead": [" Soften the butter. ", ""]}
    ).json()
    assert _ahead(said) == [("note", None, "Soften the butter.")]
    page = client.get(f"/recipes/{said['slug']}").text
    assert "Start ahead" in page and "Soften the butter." in page
    client.put(f"/api/recipes/{said['id']}", json={"start_ahead": []})
    assert "ahead-heading" not in client.get(f"/recipes/{said['slug']}").text


def test_new_text_updates_quoted_lines_and_keeps_your_own(client):
    recipe = client.post(
        "/api/recipes",
        json={**CHILI, "start_ahead": ["Soften the butter.", "Cook on LOW for 8 hours."]},
    ).json()
    changed = client.put(
        f"/api/recipes/{recipe['id']}", json={"steps": ["Cook on LOW for 6 hours."]}
    ).json()
    assert _ahead(changed) == [
        ("note", None, "Soften the butter."),
        ("long", 1, "Cook on LOW for 6 hours."),
    ]


def test_an_unrelated_edit_never_brings_a_removed_line_back(client):
    recipe = client.post("/api/recipes", json={**CHILI, "start_ahead": []}).json()
    for body in ({"notes": "Good."}, {"steps": ["Stir well.", "Cook on LOW for 8 hours."]}):
        assert client.put(f"/api/recipes/{recipe['id']}", json=body).json()["plan_ahead"] == []


def test_the_form_is_offered_what_rally_finds(client):
    body = {"ingredients": ["1 lb thawed shrimp"], "steps": ["Chill overnight.", "Serve."]}
    found = client.post("/api/recipes/start-ahead", json=body).json()
    assert found == ["1 lb thawed shrimp", "Chill overnight."]
