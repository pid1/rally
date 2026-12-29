"""Family context and food allergies, for any client that plans food.

- The allergen word list: each allergen, and the words that look like one but
  aren't ("peanut-free", "butternut squash", "almond milk" for a milk allergy).
- Allergies on family members: set, replaced, refused when unknown, deleted
  with the member, audited.
- ``get_family_context`` and ``list_family_allergies``: what they return, and
  who may see them (Full access yes, Read-only no, custom by its list, and
  allergies a permission of their own).
- Warnings on meals, recipes and shopping items: warn, never block, and always
  with the note that no warning is not a safety claim.
"""

import json

import pytest

from rally import allergens, connections
from rally.audit import mcp_policy
from rally.main import app
from rally.models import AuditEvent, Connection, MemberAllergy, Recipe, Setting

SERVICE_TOKEN = "test-service-token-0123456789"
JON = "jon@example.com"
CLAUDE_IP = "160.79.104.10"
CONTEXT = "Kit is allergic to milk, eggs, peanuts, walnuts and sesame."
KIT = [
    {"allergen": "milk", "criticality": "high", "verified": True},
    {"allergen": "egg", "criticality": "high", "verified": True},
    {"allergen": "peanut", "criticality": "high", "verified": True},
    {"allergen": "walnut", "criticality": "high", "verified": True},
    {"allergen": "sesame", "criticality": "high", "verified": True},
]


# --- The word list ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("allergen", "text", "word"),
    [
        ("milk", "Chicken Alfredo", "alfredo"),
        ("milk", "2 tbsp unsalted butter", "butter"),
        ("milk", "Mac and cheese", "cheese"),
        ("milk", "whey protein", "whey"),
        ("egg", "Two eggs, beaten", "egg"),
        ("egg", "Chipotle mayo", "mayo"),
        ("peanut", "Pad thai with crushed peanuts", "peanut"),
        ("peanut", "Chicken satay", "satay"),
        ("almond", "Toasted almonds", "almond"),
        ("almond", "Almond milk latte", "almond"),
        ("cashew", "Cashew chicken", "cashew"),
        ("walnut", "Walnut brownies", "walnut"),
        ("pecan", "Pecan pie", "pecan"),
        ("pistachio", "Pistachio gelato", "pistachio"),
        ("hazelnut", "Nutella toast", "nutella"),
        ("tree_nut", "Basil pesto", "pesto"),
        ("tree_nut", "Cashew chicken", "cashew"),
        ("wheat", "Plain spaghetti with marinara", "spaghetti"),
        ("soy", "Tofu stir fry", "tofu"),
        ("fish", "Caesar salad", "caesar"),
        ("shellfish", "Shrimp tacos", "shrimp"),
        ("sesame", "Hummus and pita", "hummus"),
        # Compounds and inflections.
        ("milk", "Mac-and-cheese", "cheese"),
        ("milk", "Half-and-half for the coffee", "half and half"),
        ("milk", "Buttered noodles", "butter"),
        ("milk", "Cheesy potatoes", "cheesy"),
        ("milk", "Creamy tomato soup", "creamy"),
        ("milk", "Cheeseburgers", "cheeseburger"),
        ("milk", "Milkshakes", "milkshake"),
        ("egg", "Deviled-eggs", "egg"),
        ("peanut", "Thai-peanut noodles", "peanut"),
        ("cashew", "Chicken-cashew stir fry", "cashew"),
        ("almond", "Chocolate-almond bark", "almond"),
        ("fish", "Anchovies on the side", "anchovies"),
        # Everyday meals that usually hold one.
        ("milk", "Pizza night", "pizza"),
        ("milk", "Chicken quesadillas", "quesadilla"),
        ("egg", "Pancakes", "pancake"),
        ("egg", "Brownies for dessert", "brownie"),
        ("egg", "Spaghetti and meatballs", "meatball"),
        # What one sentence leaves out, another can still put in.
        ("milk", "Check the gravy is milk-free. Toss the beans with butter.", "butter"),
        ("milk", "Dairy-free rolls\nMac and cheese", "cheese"),
        ("egg", "No eggs in the sauce; brush the rolls with egg", "egg"),
        ("milk", "Keep it away from the heat while the butter melts", "butter"),
        ("milk", "Keep the cheese away from the heat", "cheese"),
        ("milk", "1.5 cups milk", "milk"),
    ],
)
def test_each_allergen_is_found(allergen, text, word):
    assert allergens.find(text, allergen) == word


@pytest.mark.parametrize(
    ("allergen", "text"),
    [
        ("peanut", "Peanut-free granola bars"),
        ("peanut", "Trail mix, no peanuts"),
        ("milk", "Roasted butternut squash"),
        ("milk", "Butterscotch candies"),
        ("milk", "Coconut milk curry"),
        ("milk", "Almond milk"),
        ("milk", "Cream of tartar"),
        ("egg", "Eggplant parmesan"),
        ("egg", "Pancakes without eggs"),
        ("milk", "Plain spaghetti with marinara"),
        ("tree_nut", "A pinch of nutmeg"),
        ("almond", None),
        ("milk", "Butter beans on toast"),
        ("milk", "Butter lettuce salad"),
        ("milk", "Dairy-free cheese"),
        ("milk", "Non-dairy creamer"),
        ("egg", "Egg-free mayo"),
        ("peanut", "Nut-free cookies"),
        ("almond", "Nut-free granola"),
        ("egg", "Cook a plain piece. Keep it away from the egg, flour, and cheese."),
        ("milk", "Cook a plain piece. Keep it away from the egg, flour, and cheese."),
    ],
)
def test_words_that_only_look_like_an_allergen(allergen, text):
    assert allergens.find(text, allergen) is None


@pytest.mark.parametrize(
    ("allergen", "text"),
    [
        ("milk", "Serve hot with some grated pecorino romano"),
        ("milk", "Crumbled cotija"),
        ("milk", "Swiss and ham sandwich"),
        ("milk", "Chicken parm"),
        ("milk", "Caesar salad"),
        ("milk", "Mashed potatoes"),
        ("milk", "Potatoes au gratin"),
        ("milk", "Crème fraîche"),
        ("milk", "Strawberry cheesecake"),
        ("milk", "Texas toast"),
        ("egg", "Caesar dressing"),
        ("egg", "Breaded pork chops"),
        ("egg", "Fish with tartar sauce"),
        ("peanut", "Pad Thai"),
        ("peanut", "Trail mix"),
        ("almond", "Granola"),
        ("cashew", "Chicken korma"),
        ("cashew", "Mixed nuts"),
    ],
)
def test_foods_that_usually_hold_one(allergen, text):
    assert allergens.find(text, allergen)


@pytest.mark.parametrize(
    ("allergen", "text"),
    [
        ("milk", "Blend until smooth and creamy."),
        ("milk", "Spread on a cookie sheet."),
        ("milk", "Pour into a greased cake pan"),
        ("egg", "Line a muffin tin"),
        ("milk", "Sauteed Swiss chard"),
        ("milk", "Cook until the onions are caramelized"),
    ],
)
def test_kitchen_words_in_steps_do_not_warn(allergen, text):
    assert allergens.find(text, allergen) is None


def test_every_allergen_has_words():
    assert set(allergens.KEYWORDS) == set(allergens.ALLERGENS)
    assert all(allergens.KEYWORDS[key] for key in allergens.ALLERGENS)


# --- The household -----------------------------------------------------------------


@pytest.fixture
def household(client, db_session, make_member, monkeypatch):
    """MCP on; Jon, Emma (egg, low, suspected) and Kit (five, confirmed by testing)."""
    monkeypatch.setenv("RALLY_MCP_SERVICE_TOKEN", SERVICE_TOKEN)
    jon = make_member("Jon", email=JON)
    emma = make_member("Emma")
    kit = make_member("Kit")
    db_session.add(Setting(key="mcp_enabled", value="true"))
    db_session.commit()
    assert client.put(f"/api/family/{kit.id}", json={"allergies": KIT}).status_code == 200
    assert (
        client.put(
            f"/api/family/{emma.id}",
            json={
                "allergies": [{"allergen": "egg", "criticality": "low"}],
                "dietary_notes": "Vegetarian",
            },
        ).status_code
        == 200
    )
    saved = client.put("/api/settings/ai/family_context", json={"value": CONTEXT}).json()

    class Household:
        pass

    h = Household()
    h.jon, h.emma, h.kit, h.context_id = jon, emma, kit, saved["history_id"]
    return h


def add_connection(db, **overrides) -> Connection:
    values = {
        "id": "c-claude",
        "name": "Claude",
        "auth_method": "oauth",
        "preset": "full",
        "ip_allowlist": ["160.79.104.0/21"],
        "status": "enabled",
    }
    values.update(overrides)
    conn = Connection(**values)
    db.add(conn)
    db.commit()
    return conn


def as_mcp(tool, connection="c-claude"):
    return {
        "X-Rally-Service-Token": SERVICE_TOKEN,
        "X-Rally-Mcp-Connection-Id": connection,
        "X-Rally-Mcp-Grant-Id": "grant-1",
        "X-Rally-Mcp-Email": JON,
        "X-Rally-Mcp-Client": "claude.ai",
        "X-Rally-Mcp-Client-Ip": CLAUDE_IP,
        "X-Rally-Mcp-Tool": tool,
    }


def keys(member_json):
    return [a["allergen"] for a in member_json["allergies"]]


def test_allergies_are_set_on_the_member(client, household):
    body = client.get(f"/api/family/{household.kit.id}").json()
    assert keys(body) == ["milk", "egg", "peanut", "walnut", "sesame"]
    assert body["allergies"][0] == {
        "allergen": "milk",
        "name": None,
        "criticality": "high",
        "verified": True,
        "notes": None,
    }
    emma = client.get(f"/api/family/{household.emma.id}").json()
    assert emma["dietary_notes"] == "Vegetarian"
    assert emma["allergies"][0]["verified"] is False


def test_the_list_sent_is_the_whole_list(client, household):
    response = client.put(
        f"/api/family/{household.kit.id}",
        json={"allergies": [{"allergen": "Milk", "criticality": "low", "verified": True}]},
    )
    assert keys(response.json()) == ["milk"]
    assert response.json()["allergies"][0]["criticality"] == "low"
    # Leaving allergies out leaves them be.
    response = client.put(f"/api/family/{household.kit.id}", json={"name": "Kit R"})
    assert keys(response.json()) == ["milk"]


@pytest.mark.parametrize(
    "allergies",
    [
        [{"allergen": "chocolate"}],
        [{"allergen": "milk"}, {"allergen": "milk"}],
        [{"allergen": "milk", "criticality": "severe"}],
    ],
)
def test_a_bad_list_is_refused(client, household, allergies):
    response = client.put(f"/api/family/{household.kit.id}", json={"allergies": allergies})
    assert response.status_code == 422
    assert len(client.get(f"/api/family/{household.kit.id}").json()["allergies"]) == 5


def test_allergies_go_with_the_member(client, db_session, household):
    assert client.delete(f"/api/family/{household.kit.id}").status_code in (200, 204)
    db_session.expire_all()
    assert db_session.query(MemberAllergy).filter_by(member_id=household.kit.id).count() == 0


def test_allergy_edits_are_audited(client, db_session, household):
    db_session.expire_all()
    created = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.entity_type == "member_allergies", AuditEvent.action.like("%.create"))
        .count()
    )
    assert created == 6  # Kit's five and Emma's one
    client.put(f"/api/family/{household.kit.id}", json={"allergies": KIT[:4]})
    db_session.expire_all()
    deleted = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.entity_type == "member_allergies", AuditEvent.action.like("%.delete"))
        .all()
    )
    assert len(deleted) == 1


# --- Who may see them ---------------------------------------------------------------


def test_full_access_gets_the_context_and_the_allergies(client, db_session, household):
    add_connection(db_session)
    body = client.get("/api/family-context", headers=as_mcp("get_family_context")).json()
    settings = client.get("/api/settings/ai").json()["family_context"]
    assert body["text"] == settings["value"] == CONTEXT
    assert body["history_id"] == settings["history_id"] == household.context_id
    assert body["changed_at"]
    members = {m["member"]: m for m in body["allergies"]["members"]}
    assert set(members) == {"Emma", "Kit"}  # Jon has neither an allergy nor a note
    assert keys(members["Kit"]) == ["milk", "egg", "peanut", "walnut", "sesame"]
    assert "not mean a food is safe" in body["allergies"]["note"]

    family = client.get("/api/family", headers=as_mcp("list_family_members")).json()
    kit = next(m for m in family if m["name"] == "Kit")
    assert len(kit["allergies"]) == 5


def test_the_reads_are_audited_under_the_connection(client, db_session, household):
    add_connection(db_session)
    client.get("/api/family-allergies", headers=as_mcp("list_family_allergies"))
    db_session.expire_all()
    reads = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.mcp_tool == "list_family_allergies", AuditEvent.source == "mcp")
        .all()
    )
    assert any(e.entity_type == "member_allergies" and e.action.endswith(".read") for e in reads)


def test_read_only_gets_neither(client, db_session, household):
    add_connection(db_session, preset="read_only")
    for path, tool in (
        ("/api/family-context", "get_family_context"),
        ("/api/family-allergies", "list_family_allergies"),
    ):
        assert client.get(path, headers=as_mcp(tool)).status_code == 403
    family = client.get("/api/family", headers=as_mcp("list_family_members")).json()
    assert all(m["allergies"] == [] and m["dietary_notes"] is None for m in family)


def test_read_only_cannot_read_the_context_through_the_briefing_settings(
    client, db_session, household
):
    add_connection(db_session, preset="read_only")
    settings = client.get("/api/settings/ai", headers=as_mcp("get_ai_settings"))
    assert settings.status_code == 200
    assert "family_context" not in settings.json()
    assert "agent_voice" in settings.json()
    history = client.get(
        "/api/settings/ai/family_context/history", headers=as_mcp("get_ai_setting_history")
    )
    assert history.status_code == 403
    assert CONTEXT not in history.text
    # The Rally UI, and Full access, still read it.
    assert client.get("/api/settings/ai").json()["family_context"]["value"] == CONTEXT


def test_the_context_without_the_allergies_permission(client, db_session, household):
    add_connection(
        db_session,
        preset="custom",
        tools=["get_family_context", "create_meal_plan", "list_family_members"],
    )
    body = client.get("/api/family-context", headers=as_mcp("get_family_context")).json()
    assert body["text"] == CONTEXT
    assert body["allergies"] is None
    meal = client.post(
        "/api/meal-planner",
        json={
            "date": "2026-12-20",
            "plan": "Chicken Alfredo",
            "attendee_ids": [household.kit.id],
        },
        headers=as_mcp("create_meal_plan"),
    ).json()
    assert meal["allergen_warnings"] is None and meal["allergen_note"] is None
    family = client.get("/api/family", headers=as_mcp("list_family_members")).json()
    assert all(m["allergies"] == [] for m in family)


def test_allergies_can_be_set_over_mcp(client, db_session, household):
    """Member writes are closed to MCP (Pushover keys, sign-in emails); allergies have their own."""
    add_connection(db_session)
    response = client.put(
        f"/api/family-allergies/{household.jon.id}",
        json={"allergies": [{"allergen": "shellfish", "criticality": "high", "verified": True}]},
        headers=as_mcp("set_family_allergies"),
    )
    assert response.status_code == 200
    assert [a["allergen"] for a in response.json()["allergies"]] == ["shellfish"]
    assert response.json()["dietary_notes"] is None
    notes = client.put(
        f"/api/family-allergies/{household.jon.id}",
        json={"dietary_notes": "No spicy food"},
        headers=as_mcp("set_family_allergies"),
    ).json()
    assert [a["allergen"] for a in notes["allergies"]] == ["shellfish"]  # left as it was
    db_session.expire_all()
    written = (
        db_session.query(AuditEvent)
        .filter(
            AuditEvent.mcp_tool == "set_family_allergies",
            AuditEvent.entity_type == "member_allergies",
            AuditEvent.action.like("%.create"),
        )
        .count()
    )
    assert written == 1
    # The family member route itself stays closed to MCP.
    blocked = client.put(
        f"/api/family/{household.jon.id}",
        json={"allergies": []},
        headers=as_mcp("set_family_allergies"),
    )
    assert blocked.status_code == 403
    assert client.put("/api/family-allergies/9999", json={"allergies": []}).status_code == 404


def test_read_only_cannot_set_allergies(client, db_session, household):
    add_connection(db_session, preset="read_only")
    response = client.put(
        f"/api/family-allergies/{household.jon.id}",
        json={"allergies": []},
        headers=as_mcp("set_family_allergies"),
    )
    assert response.status_code == 403


def test_presets(client, household):
    catalog = mcp_policy.tool_catalog(app)
    assert catalog["get_family_context"].scope == "family_context:read"
    assert catalog["list_family_allergies"].scope == "family_allergies:read"
    full = connections.preset_tools("full", catalog)
    read_only = connections.preset_tools("read_only", catalog)
    busy = connections.preset_tools("busy", catalog)
    assert catalog["set_family_allergies"].scope == "family_allergies:write"
    for tool in ("get_family_context", "list_family_allergies", "set_family_allergies"):
        assert tool in full
        assert tool not in read_only
        assert tool not in busy
    assert "list_recipes" in read_only


@pytest.fixture
def make_recipe(db_session):
    def _make(name, *, ingredients):
        recipe = Recipe(
            slug=name.lower().replace(" ", "-"), name=name, ingredients=ingredients, steps=[]
        )
        db_session.add(recipe)
        db_session.commit()
        return recipe

    return _make


# --- Warnings -----------------------------------------------------------------------


def meal(client, plan, attendees=None, **extra):
    body = {"date": "2026-12-20", "plan": plan, "attendee_ids": attendees, **extra}
    response = client.post("/api/meal-planner", json=body)
    assert response.status_code == 201  # a warning never blocks the write
    return response.json()


def test_chicken_alfredo_for_kit_warns_about_milk(client, household):
    body = meal(client, "Chicken Alfredo", [household.kit.id])
    assert body["allergen_warnings"] == [
        {
            "member_id": household.kit.id,
            "member": "Kit",
            "allergen": "milk",
            "label": "Milk",
            "criticality": "high",
            "verified": True,
            "matched": "alfredo",
        }
    ]
    assert body["allergen_note"] == allergens.NOTE


def test_plain_spaghetti_with_marinara_warns_about_nothing(client, household):
    body = meal(client, "Plain spaghetti with marinara", [household.kit.id])
    assert body["allergen_warnings"] == []
    assert body["allergen_note"] == allergens.NOTE  # still says no warning is not a guarantee


def test_a_meal_with_no_attendees_is_checked_against_everyone(client, household):
    body = meal(client, "Veggie omelet")
    assert {w["member"] for w in body["allergen_warnings"]} == {"Emma", "Kit"}


def test_only_the_attendees_are_checked(client, household):
    body = meal(client, "Veggie omelet", [household.jon.id])
    assert body["allergen_warnings"] == []


def test_notes_and_the_recipe_are_checked_and_updates_and_reads_too(client, household, make_recipe):
    recipe = make_recipe(
        "Weeknight curry", ingredients=[{"heading": None, "items": ["1 cup walnuts"]}]
    )
    body = meal(client, "Curry", [household.kit.id], notes="Serve with naan")
    assert body["allergen_warnings"] == []
    updated = client.put(f"/api/meal-planner/{body['id']}", json={"recipe_id": recipe.id}).json()
    assert [w["allergen"] for w in updated["allergen_warnings"]] == ["walnut"]
    got = client.get(f"/api/meal-planner/{body['id']}").json()
    assert got["allergen_warnings"] == updated["allergen_warnings"]
    updated = client.put(
        f"/api/meal-planner/{body['id']}", json={"recipe_id": None, "notes": "Butter on top"}
    ).json()
    assert [w["allergen"] for w in updated["allergen_warnings"]] == ["milk"]


def test_recipes_are_checked_for_a_member(client, household, make_recipe):
    recipe = make_recipe(
        "Pad thai", ingredients=[{"heading": None, "items": ["1/2 cup peanuts", "2 eggs"]}]
    )
    plain = client.get(f"/api/recipes/{recipe.id}").json()
    assert plain["allergen_warnings"] is None
    kit = client.get(f"/api/recipes/{recipe.id}", params={"for_member": "kit"}).json()
    assert [w["allergen"] for w in kit["allergen_warnings"]] == ["egg", "peanut"]
    jon = client.get(f"/api/recipes/{recipe.id}", params={"for_member": household.jon.id}).json()
    assert jon["allergen_warnings"] == []
    everyone = client.get("/api/recipes", params={"for_member": "everyone"}).json()
    assert {w["member"] for w in everyone["items"][0]["allergen_warnings"]} == {"Emma", "Kit"}
    missing = client.get(f"/api/recipes/{recipe.id}", params={"for_member": "Nobody"})
    assert missing.status_code == 422


def test_a_recipes_steps_and_notes_are_checked(client, db_session, household, make_recipe):
    recipe = make_recipe("Garden pasta", ingredients=[{"heading": None, "items": ["1 lb penne"]}])
    recipe.steps = ["Boil the pasta.", "Top with grated pecorino."]
    recipe.notes = "Good with a fried egg."
    db_session.commit()
    found = client.get(f"/api/recipes/{recipe.id}", params={"for_member": "Kit"}).json()
    assert [w["allergen"] for w in found["allergen_warnings"]] == ["milk", "egg"]
    planned = meal(client, "Pasta night", [household.kit.id], recipe_id=recipe.id)
    assert [w["allergen"] for w in planned["allergen_warnings"]] == ["milk", "egg"]


def test_a_new_shopping_item_is_checked_against_everyone(client, household):
    body = client.post("/api/shopping/items", json={"name": "Tahini"}).json()
    assert [w["allergen"] for w in body["allergen_warnings"]] == ["sesame"]
    body = client.post("/api/shopping/items", json={"name": "Bananas"}).json()
    assert body["allergen_warnings"] == []
    # The list itself carries no check: only an add does.
    items = client.get("/api/shopping/items").json()
    assert all(i["allergen_warnings"] is None for i in items)


def test_the_settings_page_lists_the_vocabulary(client):
    page = client.get("/settings").text
    assert json.dumps("tree_nut") in page or "tree_nut" in page


# --- Other allergies: outside the vocabulary, typed by name -----------------------


def test_an_other_allergy_is_saved_by_name(client, db_session, household):
    response = client.put(
        f"/api/family/{household.emma.id}",
        json={
            "allergies": [
                {"allergen": "other", "name": "  Kiwi ", "criticality": "high", "verified": True},
                {"allergen": "other", "name": "Red food dye", "criticality": "low"},
            ]
        },
    )
    assert response.status_code == 200
    assert response.json()["allergies"] == [
        {
            "allergen": "other",
            "name": "Kiwi",
            "criticality": "high",
            "verified": True,
            "notes": None,
        },
        {
            "allergen": "other",
            "name": "Red food dye",
            "criticality": "low",
            "verified": False,
            "notes": None,
        },
    ]
    stored = db_session.query(MemberAllergy).filter_by(member_id=household.emma.id).all()
    assert sorted(a.allergen for a in stored) == ["other:kiwi", "other:red food dye"]


def test_an_other_allergy_keeps_its_row_when_its_answers_change(client, db_session, household):
    url = f"/api/family/{household.emma.id}"
    client.put(url, json={"allergies": [{"allergen": "other", "name": "Kiwi"}]})
    [before] = db_session.query(MemberAllergy).filter_by(member_id=household.emma.id).all()
    client.put(
        url, json={"allergies": [{"allergen": "other", "name": "KIWI", "criticality": "high"}]}
    )
    db_session.expire_all()
    [after] = db_session.query(MemberAllergy).filter_by(member_id=household.emma.id).all()
    assert after.id == before.id
    assert (after.name, after.criticality) == ("KIWI", "high")


def test_an_other_name_from_the_vocabulary_is_that_allergen(client, household):
    response = client.put(
        f"/api/family/{household.jon.id}",
        json={"allergies": [{"allergen": "other", "name": "Peanuts", "criticality": "high"}]},
    )
    assert response.json()["allergies"][0]["allergen"] == "peanut"
    assert response.json()["allergies"][0]["name"] is None


@pytest.mark.parametrize(
    "allergies",
    [
        [{"allergen": "other"}],
        [{"allergen": "other", "name": "   "}],
        [{"allergen": "other", "name": "Kiwi, mango"}],
        [{"allergen": "other", "name": "x" * 41}],
        [{"allergen": "other", "name": "Kiwi"}, {"allergen": "other", "name": "kiwi"}],
        [{"allergen": "peanut"}, {"allergen": "other", "name": "Peanut"}],
    ],
)
def test_a_bad_other_allergy_is_refused(client, household, allergies):
    response = client.put(f"/api/family/{household.jon.id}", json={"allergies": allergies})
    assert response.status_code == 422


def test_meals_recipes_and_shopping_warn_about_an_other_allergy(client, household, make_recipe):
    client.put(
        f"/api/family/{household.jon.id}",
        json={"allergies": [{"allergen": "other", "name": "Kiwi", "criticality": "high"}]},
    )
    body = meal(client, "Fruit salad", [household.jon.id], notes="Kiwis and strawberries")
    assert body["allergen_warnings"] == [
        {
            "member_id": household.jon.id,
            "member": household.jon.name,
            "allergen": "other",
            "label": "Kiwi",
            "criticality": "high",
            "verified": False,
            "matched": "kiwi",
        }
    ]
    assert meal(client, "Kiwi-free smoothie", [household.jon.id])["allergen_warnings"] == []

    recipe = make_recipe("Pavlova", ingredients=[{"heading": None, "items": ["2 kiwis, sliced"]}])
    got = client.get(f"/api/recipes/{recipe.id}", params={"for_member": household.jon.id}).json()
    assert [w["label"] for w in got["allergen_warnings"]] == ["Kiwi"]

    item = client.post("/api/shopping/items", json={"name": "Kiwi"}).json()
    assert [w["label"] for w in item["allergen_warnings"] if w["allergen"] == "other"] == ["Kiwi"]


def test_list_family_allergies_names_an_other_allergy(client, household):
    client.put(
        f"/api/family/{household.jon.id}",
        json={"allergies": [{"allergen": "other", "name": "Mustard"}]},
    )
    members = client.get("/api/family-allergies").json()["members"]
    jon = next(m for m in members if m["member_id"] == household.jon.id)
    assert jon["allergies"] == [
        {
            "allergen": "other",
            "name": "Mustard",
            "criticality": "unknown",
            "verified": False,
            "notes": None,
        }
    ]


def test_the_settings_page_can_add_an_allergy_to_the_list(client):
    page = client.get("/settings").text
    assert 'id="allergy-other-rows"' in page
    assert 'id="allergy-other-input"' in page
    assert 'id="btn-add-allergy"' in page
    assert 'id="allergy-other-message"' in page
