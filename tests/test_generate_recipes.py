"""Recipes linked to meals in the daily summary's prompt, and the judge's."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from rally.generator import generate
from rally.generator.generate import SummaryGenerator
from rally.models import AuditEvent, FamilyMember, MealPlan, Recipe

NOW = datetime(2026, 5, 10, 12, tzinfo=UTC)  # a Sunday, 7 AM in Chicago
REPLY = '{"greeting":"Hi","weather_summary":"","schedule":[],"briefing":""}'


@pytest.fixture
def gen(db_session, frozen_now, monkeypatch):
    """A generator on the test database whose model calls are recorded in ``calls``."""
    frozen_now(NOW)
    monkeypatch.setattr(generate, "SessionLocal", lambda: db_session)
    gen = SummaryGenerator.__new__(SummaryGenerator)
    gen.local_tz_name = "America/Chicago"
    gen.local_tz = ZoneInfo(gen.local_tz_name)
    gen.config = {}
    gen._db_settings = {"family_context": "ctx", "agent_voice": "voice"}
    gen.stem_concept_enabled = False
    gen.shopping_list_in_summary_enabled = False
    gen.prep_overdue_in_summary_enabled = False
    gen.packing_lists_in_summary_enabled = False
    gen.calls = []

    def call(user_prompt, system_prompt=None, label=""):
        gen.calls.append(SimpleNamespace(user=user_prompt, system=system_prompt))
        return REPLY

    gen._call_llm = call
    return gen


def add_recipe(db, name, steps, ingredients=("1 onion",), **fields):
    recipe = Recipe(
        slug=name.lower().replace(" ", "-"),
        name=name,
        ingredients=[{"heading": None, "items": list(ingredients)}],
        steps=steps,
        **fields,
    )
    db.add(recipe)
    db.commit()
    return recipe.id


def add_meal(db, day, plan, **fields):
    db.add(MealPlan(date=day, meal_type="Dinner", plan=plan, **fields))
    db.commit()


def stew(db):
    return add_recipe(
        db,
        "Test Stew",
        ["Brown the beef for 10 minutes.", "Cook on LOW for 8 hours.", "Stir and serve."],
        ["2 lb beef", "1 cup\n broth"],
        yield_text="Serves 6",
        notes="Needs a slow cooker.",
    )


def test_todays_meal_gets_the_whole_recipe(gen, db_session):
    cook = FamilyMember(name="Robin")
    db_session.add(cook)
    db_session.commit()
    cook_id = cook.id
    add_meal(db_session, "2026-05-10", "Beef night", recipe_id=stew(db_session), cook_id=cook_id)

    assert gen.load_meal_recipes().splitlines() == [
        "- Today (Dinner): Beef night [Recipe: Test Stew] [Cook: Robin]",
        "  Yield: Serves 6",
        "  Plan ahead:",
        "    - (long, step 2, 8 hours) Cook on LOW for 8 hours.",
        "  Ingredients:",
        "    - 2 lb beef; 1 cup broth",
        "  Steps:",
        "    1. Brown the beef for 10 minutes.",
        "    2. Cook on LOW for 8 hours.",
        "    3. Stir and serve.",
        "  Recipe notes: Needs a slow cooker.",
    ]


def test_ingredient_groups_keep_their_headings(gen, db_session):
    recipe_id = add_recipe(db_session, "Test Pie", ["Bake."])
    recipe = db_session.get(Recipe, recipe_id)
    recipe.ingredients = [{"heading": "Crust", "items": ["flour", "butter"]}]
    add_meal(db_session, "2026-05-10", "Test Pie", recipe_id=recipe_id)

    text = gen.load_meal_recipes()

    assert "    - Crust: flour; butter" in text
    assert "[Recipe:" not in text  # the meal has the recipe's own name


@pytest.mark.parametrize(
    ("day", "full"),
    [("2026-05-11", True), ("2026-05-12", True), ("2026-05-13", False), ("2026-05-16", False)],
)
def test_meals_past_the_day_after_tomorrow_get_only_the_plan_ahead_lines(
    gen, db_session, day, full
):
    add_meal(db_session, day, "Test Stew", recipe_id=stew(db_session))

    text = gen.load_meal_recipes()

    assert "(long, step 2, 8 hours) Cook on LOW for 8 hours." in text
    assert ("Ingredients:" in text) is full
    assert ("Brown the beef" in text) is full


def test_a_later_meal_with_nothing_to_plan_ahead_is_left_out(gen, db_session):
    quick = add_recipe(db_session, "Quick Eggs", ["Scramble for 5 minutes."])
    add_meal(db_session, "2026-05-14", "Eggs", recipe_id=quick)
    assert gen.load_meal_recipes() == ""


def test_meals_outside_the_week_are_left_out(gen, db_session):
    recipe_id = stew(db_session)
    add_meal(db_session, "2026-05-09", "Past", recipe_id=recipe_id)
    add_meal(db_session, "2026-05-17", "Too far", recipe_id=recipe_id)
    assert gen.load_meal_recipes() == ""


def test_a_recipe_planned_twice_is_written_out_once(gen, db_session):
    recipe_id = stew(db_session)
    add_meal(db_session, "2026-05-10", "Test Stew", recipe_id=recipe_id)
    add_meal(db_session, "2026-05-11", "Stew again", recipe_id=recipe_id)
    add_meal(db_session, "2026-05-15", "More stew", recipe_id=recipe_id)

    text = gen.load_meal_recipes()

    assert text.count("Brown the beef") == 1
    assert text.count("Plan ahead:") == 1
    assert text.count("  Same recipe as Today (Dinner) above.") == 2
    assert "- Friday (May 15) [Dinner]: More stew [Recipe: Test Stew]" in text


def test_a_meal_whose_recipe_is_gone_still_generates(gen, db_session):
    add_meal(db_session, "2026-05-10", "Mystery dinner", recipe_id=999)

    assert gen.generate_summary()["greeting"] == "Hi"

    prompt = gen.calls[0].user
    assert "Today (Dinner): Mystery dinner" in prompt
    assert "RECIPES" not in prompt


def test_the_section_follows_the_meal_plans_and_leaves_their_lines_alone(gen, db_session):
    add_meal(
        db_session, "2026-05-10", "Beef night", recipe_id=stew(db_session), notes="Eat around 6"
    )

    gen.generate_summary()

    call = gen.calls[0]
    assert (
        "MEAL PLANS (next 7 days):\nToday (Dinner): Beef night [Notes: Eat around 6]\n\n"
        "RECIPES (for the meals above that have one; see guideline 7):\n"
        "- Today (Dinner): Beef night [Recipe: Test Stew]\n"
    ) in call.user
    assert "Brown the beef" not in call.system


def test_free_text_meals_add_no_section_and_the_system_prompt_is_the_same(gen, db_session):
    add_meal(db_session, "2026-05-10", "Tacos")
    gen.generate_summary()
    add_meal(db_session, "2026-05-11", "Test Stew", recipe_id=stew(db_session))
    gen.generate_summary()

    without, with_recipe = gen.calls
    assert "RECIPES" not in without.user
    assert "RECIPES" in with_recipe.user
    assert without.system == with_recipe.system  # so the prompt cache holds


def test_the_guidelines_put_start_times_on_the_schedule(gen):
    gen.generate_summary()

    system = gen.calls[0].system
    for rule in (
        "2. Schedule shows TODAY only, in chronological order",
        "even when the meal itself is on a later day",
        "\n7. MEAL PREP:",
        "the notes on the meals in MEAL PLANS",
        "Never supply one from your own knowledge",
        "Subtract EVERY step, not just the longest",
        "move it EARLIER",
        "Never move it later than works",
        "only if the recipe itself gives it",
        "say so plainly in the briefing",
        "IF it is frozen",
    ):
        assert rule in system


def test_one_persons_portion_stays_on_the_meal_planner(gen):
    """Allergy steps filled the briefing: they belong with the meal, unless they
    change the day's plan. The judge must not mark a summary down for that."""
    gen.evaluate_summary(gen.generate_summary())

    system, judge = gen.calls[0].system, gen.calls[1].system
    for rule in (
        "ALLERGIES AND ONE PERSON'S PORTION",
        "leave it out of the greeting, the schedule and the briefing",
        "ONLY when it changes the day's plan",
        "never the steps",
    ):
        assert rule in system
    assert "stays on the meal planner" in judge
    assert "never lowers completeness" in judge


def test_the_judge_sees_the_recipes_as_ground_truth(gen, db_session):
    add_meal(db_session, "2026-05-10", "Test Stew", recipe_id=stew(db_session))
    gen.evaluate_summary(gen.generate_summary())

    judge = gen.calls[1]
    assert "\n\nRECIPES:\n- Today (Dinner): Test Stew\n" in judge.user
    assert "Cook on LOW for 8 hours." in judge.user
    assert "A start time worked backward from them is legitimate" in judge.system
    assert "start time missing from both scores 2 or lower" in judge.system
    assert "One that clashes with an event" in judge.system


def test_the_judge_gets_no_recipes_section_when_there_were_none(gen, db_session):
    add_meal(db_session, "2026-05-10", "Tacos")
    gen.evaluate_summary(json.loads(REPLY) | gen.generate_summary())
    assert "RECIPES:" not in gen.calls[1].user


def test_reading_the_recipes_is_audited(gen, db_session):
    recipe_id = stew(db_session)
    add_recipe(db_session, "Not planned", ["Stir."])
    add_meal(db_session, "2026-05-10", "Test Stew", recipe_id=recipe_id)

    def recipe_reads():
        rows = db_session.query(AuditEvent).filter_by(entity_type="recipes", action="recipe.read")
        return [event.after["ids"] for event in rows.order_by(AuditEvent.id)]

    seeding = len(recipe_reads())
    gen.load_meal_recipes()
    db_session.commit()  # a real job session writes its reads as it closes

    assert recipe_reads()[seeding:] == [[str(recipe_id)]]
