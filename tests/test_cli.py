"""Tests for the seed CLI: it populates sample data and is idempotent."""

from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from rally import cli
from rally.database import Base
from rally.models import (
    Calendar,
    DashboardSnapshot,
    Event,
    EventAttendee,
    FamilyMember,
    MealPlan,
    MemberAllergy,
    PackingListDay,
    PackingListDayCheck,
    PackingListDayEvent,
    PackingListTemplate,
    PackingListTemplateItem,
    PackingListTemplateSchedule,
    PrepItem,
    PrepLocation,
    Recipe,
    RecurringTodo,
    Setting,
    ShoppingItem,
    ShoppingItemHistory,
    ShoppingStore,
    Todo,
)
from rally.packing_lists import day_template_ids, pack_date
from rally.packing_lists import pack_days_before as packing_days_before
from rally.preparedness import status_of
from rally.recipes import plan_ahead, slugify
from rally.utils.timezone import today_local

SEED_TZ = "America/Chicago"

EXPECTED_COUNTS = {
    "family": 4,
    "allergies": 3,
    # One Rally-owned calendar per family member, and no external feeds: a
    # seeded feed URL cannot resolve, so it would only ever render an error.
    "calendars": 4,
    # The nine sample events, plus the swim at Nana's, which brings its
    # packing list (#270).
    "events": 10,
    "event_attendees": 19,
    "settings": 5,
    "todos": 8,
    "recurring_todos": 3,
    "dinner": 17,  # 7 upcoming + 10 past
    "recipes": 7,  # 6 in the book + 1 draft
    "snapshots": 1,
    "stores": 2,
    "shopping_items": 7,
    "item_history": 6,
    "prep_locations": 3,
    "prep_items": 10,
}


@pytest.fixture
def cli_db(monkeypatch):
    """Point cli.SessionLocal at an isolated in-memory DB and stub init_db."""
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    testing_session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(cli, "SessionLocal", testing_session_local)
    monkeypatch.setattr(cli, "init_db", lambda: None)
    session = testing_session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _counts(session):
    return {
        "family": session.query(FamilyMember).count(),
        "allergies": session.query(MemberAllergy).count(),
        "calendars": session.query(Calendar).count(),
        "events": session.query(Event).count(),
        "event_attendees": session.query(EventAttendee).count(),
        "settings": session.query(Setting).count(),
        "todos": session.query(Todo).count(),
        "recurring_todos": session.query(RecurringTodo).count(),
        "dinner": session.query(MealPlan).count(),
        "recipes": session.query(Recipe).count(),
        "snapshots": session.query(DashboardSnapshot).count(),
        "stores": session.query(ShoppingStore).count(),
        "shopping_items": session.query(ShoppingItem).count(),
        "item_history": session.query(ShoppingItemHistory).count(),
        "prep_locations": session.query(PrepLocation).count(),
        "prep_items": session.query(PrepItem).count(),
    }


def test_seed_populates_sample_data(cli_db):
    cli.seed()
    assert _counts(cli_db) == EXPECTED_COUNTS


def test_seed_has_events_for_each_shape_of_time_range(cli_db):
    """One across noon, one across midnight and one with no length, so `When` reads each."""
    cli.seed()

    book_fair = cli_db.query(Event).filter(Event.title == "Book fair").one()
    assert book_fair.end_utc - book_fair.start_utc == timedelta(hours=2)
    plumber = cli_db.query(Event).filter(Event.title == "Call the plumber").one()
    assert plumber.end_utc == plumber.start_utc
    sleepover = cli_db.query(Event).filter(Event.title == "Sleepover").one()
    assert sleepover.end_utc - sleepover.start_utc == timedelta(hours=14)
    conference = cli_db.query(Event).filter(Event.title == "Work conference").one()
    assert conference.end_utc - conference.start_utc == timedelta(hours=57)
    assert date.fromisoformat(sleepover.end_date) == date.fromisoformat(
        sleepover.start_date
    ) + timedelta(days=1)


def test_seed_creates_past_meals_for_history_filters(cli_db):
    """Seeded history must span all meal types and a range of ratings so the
    Previous Meals meal-type and rating filters have data to act on."""
    cli.seed()
    today = today_local(SEED_TZ).strftime("%Y-%m-%d")

    past = cli_db.query(MealPlan).filter(MealPlan.date < today).all()

    assert past, "expected seeded meals in the past for the Previous Meals page"
    # All four meal types are represented.
    assert {p.meal_type for p in past} == {"Breakfast", "Lunch", "Dinner", "Snacks"}
    # A spread of ratings, including at least one unrated meal.
    ratings = {p.rating for p in past}
    assert None in ratings
    assert len([r for r in ratings if r is not None]) >= 3


def test_seed_gives_jake_and_emma_allergies_todays_breakfast_warns_about(cli_db):
    """Jake and Emma have allergies, so the Meal Planner's Allergies badge and the
    household allergy tools have something to show, and today's Brinner, with
    Emma eating, is a meal the check warns about."""
    from rally import allergens

    cli.seed()

    by_name = {m.name: m for m in cli_db.query(FamilyMember).all()}
    assert {a.allergen for a in by_name["Jake"].allergies} == {"peanut"}
    assert {a.allergen for a in by_name["Emma"].allergies} == {"egg", "cashew"}
    assert not by_name["Mom"].allergies and not by_name["Dad"].allergies
    assert all(a in allergens.ALLERGENS for a in ("peanut", "egg", "cashew"))

    today = today_local(SEED_TZ).strftime("%Y-%m-%d")
    brinner = cli_db.query(MealPlan).filter_by(date=today, plan="Brinner").one()
    assert {by_name["Jake"].id, by_name["Emma"].id} <= set(brinner.attendee_ids)
    found = [a for a in allergens.household(cli_db) if a.member_id in brinner.attendee_ids]
    warned = {(w["member"], w["allergen"]) for w in allergens.check([brinner.notes], found)}
    assert ("Emma", "egg") in warned


def test_seed_shows_every_kind_of_planning_ahead(cli_db):
    """The recipe book needs something overnight, something long, something to
    thaw, something quick and a recipe in groups, and one upcoming dinner that
    came from it. The rest stay free text. Seeding twice leaves one book."""
    cli.seed()
    cli.seed()
    recipes = cli_db.query(Recipe).order_by(Recipe.position).all()

    assert len({r.course for r in recipes}) >= 4
    kinds = {r.slug: {item["kind"] for item in plan_ahead(r)} for r in recipes}
    assert {"overnight", "long", "thaw"} == set().union(*kinds.values())
    assert any(not k for k in kinds.values()), "expected a quick recipe"
    assert any(len(r.ingredients) > 1 for r in recipes), "expected ingredient groups"
    assert all(slugify(r.name) == r.slug for r in recipes)

    today = today_local(SEED_TZ).isoformat()
    planned = cli_db.query(MealPlan).filter(MealPlan.recipe_id.is_not(None)).all()
    [linked] = [meal for meal in planned if meal.recipe.status == "book"]
    [drafted] = [meal for meal in planned if meal.recipe.status == "draft"]
    assert drafted.recipe.origin_meal_plan_id == drafted.id
    assert linked.date > today
    assert linked.plan == linked.recipe.name
    assert "on LOW for 8 hours" in " ".join(linked.recipe.steps)


def test_seed_shows_every_preparedness_state(cli_db):
    """A demo or a screenshot of one flat state teaches nothing.

    The seeded stock must span overdue, inside the reminder window, and merely
    scheduled, and include an item with no location so the "Unassigned" group
    and the end of the go list are real.
    """
    cli.seed()
    today = today_local(SEED_TZ)

    items = cli_db.query(PrepItem).all()
    statuses = {status_of(item, today, default_lead=14) for item in items}
    assert {"overdue", "due", "ok"} <= statuses, statuses

    assert any(item.location_id is None for item in items), "expected an unassigned item"
    assert any(item.refresh_mode == "none" for item in items), "expected unscheduled stock"
    # Locations are walked in physical order, so the seed must set it explicitly.
    assert sorted(loc.sort_order for loc in cli_db.query(PrepLocation)) == [1, 2, 3]


def test_seed_repeats_the_backpack_and_the_work_bag_on_weekdays(cli_db):
    """The demo shows two templates repeating on the same school days — one a
    custom weekly rule, one Daily with weekends skipped — so a weekday box holds
    two templated lists. Seeding twice leaves two schedules, not four."""
    cli.seed()
    cli.seed()
    schedules = {
        cli_db.get(PackingListTemplate, s.packing_list_template_id).name: s
        for s in cli_db.query(PackingListTemplateSchedule)
    }
    assert sorted(schedules) == ["Dad's work bag", "School backpacks"]
    assert schedules["School backpacks"].custom_rule["weekdays"] == [0, 1, 2, 3, 4]
    work_bag = schedules["Dad's work bag"]
    assert (work_bag.recurrence_type, work_bag.custom_rule) == ("daily", {"weekdays_only": True})


def test_seed_gives_the_archive_shared_days_and_an_unfinished_list(cli_db):
    """Previous Packing Lists needs past days with more than one packing list, and a
    list left partly packed, or a demo of it shows nothing worth looking at."""
    cli.seed()
    today = today_local(SEED_TZ).isoformat()
    past = cli_db.query(PackingListDay).filter(PackingListDay.date < today).all()

    per_date: dict[str, int] = {}
    for day in past:
        per_date[day.date] = per_date.get(day.date, 0) + 1
    assert sum(1 for n in per_date.values() if n > 1) >= 2

    def unchecked(day):
        items = sum(
            cli_db.query(PackingListTemplateItem)
            .filter_by(packing_list_template_id=template_id)
            .count()
            for template_id in day_template_ids(cli_db, day.id)
        )
        checks = cli_db.query(PackingListDayCheck).filter_by(day_id=day.id).count()
        return items - checks

    assert any(unchecked(day) > 0 for day in past)


def test_seed_shows_a_one_off_beside_a_templates_day(cli_db):
    """Coming Up should show both kinds: a one-off has no template behind it."""
    cli.seed()
    today = today_local(SEED_TZ).isoformat()
    one_offs = [
        day
        for day in cli_db.query(PackingListDay).filter(PackingListDay.date >= today)
        if not day_template_ids(cli_db, day.id)
    ]
    assert [(d.name, d.pack_days_before) for d in one_offs] == [("Fall concert", 1)]
    same_day = cli_db.query(PackingListDay).filter_by(date=one_offs[0].date).count()
    assert same_day >= 2


@pytest.mark.parametrize("day_of_month", range(5, 12))  # Monday 5 through Sunday 11 October 2026
def test_seed_splits_tomorrows_box_across_due_now_and_coming_up(cli_db, monkeypatch, day_of_month):
    """A developer has to be able to see one date's box in both sections on
    whatever day the seed runs: a packing list on tomorrow that is due now,
    and one that is still coming up."""
    today = date(2026, 10, day_of_month)
    monkeypatch.setattr(cli, "today_local", lambda _zone: today)
    cli.seed()
    tomorrow = (today + timedelta(days=1)).isoformat()

    pack_dates = []
    for day in cli_db.query(PackingListDay).filter_by(date=tomorrow):
        templates = [cli_db.get(PackingListTemplate, t) for t in day_template_ids(cli_db, day.id)]
        pack_dates.append(pack_date(day.date, packing_days_before(day, templates)))
    assert any(p <= today.isoformat() for p in pack_dates)
    assert any(p > today.isoformat() for p in pack_dates)


@pytest.mark.parametrize(
    "today",
    [
        date(2026, 10, 31),  # a month end, on a Saturday
        date(2026, 11, 1),  # the Sunday a week starts, and clocks change
        date(2026, 11, 2),  # a Monday
        date(2026, 11, 3),  # a Tuesday, when Scouts meets
        date(2026, 12, 31),  # a year end
        date(2028, 2, 29),  # a leap day
    ],
)
def test_seed_keeps_events_ahead_of_today_whatever_day_it_runs(cli_db, monkeypatch, today):
    """The events used to hang off this week's Monday, so a seed on a Sunday
    left nothing ahead of it but the swim."""
    monkeypatch.setattr(cli, "today_local", lambda _zone: today)
    cli.seed()

    iso = today.isoformat()
    events = cli_db.query(Event).all()
    one_offs = [e for e in events if not e.rrule]
    assert {e.title for e in one_offs if e.start_date <= iso} == {"Dentist — Emma", "Piano lesson"}
    week = (today + timedelta(days=7)).isoformat()
    assert all(e.start_date <= week for e in one_offs)

    # Scouts has history, on a Tuesday, and so meets again within the week.
    scouts = next(e for e in events if e.rrule)
    first = date.fromisoformat(scouts.start_date)
    assert first.weekday() == 1
    assert (today - first).days >= 14

    # The event that brings a packing list, and the day it put it on.
    swim = next(e for e in events if e.title == "Swim at Nana's")
    assert swim.start_date > iso
    link = cli_db.query(PackingListDayEvent).filter_by(event_id=swim.id).one()
    assert cli_db.get(PackingListDay, link.day_id).date == swim.start_date


def test_seed_is_idempotent(cli_db):
    cli.seed()
    cli.seed()
    # seed() clears before inserting, so a second run yields the same counts.
    assert _counts(cli_db) == EXPECTED_COUNTS


def test_seed_handles_error_and_rolls_back(cli_db, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cli, "FamilyMember", boom)

    cli.seed()  # the error is caught, not raised

    assert "Error seeding" in capsys.readouterr().out
    # The aborted insert rolled back, so nothing was seeded.
    assert _counts(cli_db)["family"] == 0


def test_seed_links_the_swim_to_its_packing_list(cli_db):
    """The swim event adopts the seeded Saturday swim day, so the demo shows ⚭
    and "For: Swim at Nana's", and a sync changes nothing about it."""
    from zoneinfo import ZoneInfo

    from rally import packing_lists
    from rally.models import EventPackingList, PackingListDay, PackingListDayEvent

    cli.seed()
    swim = cli_db.query(Event).filter(Event.title == "Swim at Nana's").one()
    link = cli_db.query(PackingListDayEvent).filter_by(event_id=swim.id).one()
    day = cli_db.get(PackingListDay, link.day_id)
    assert day.date == swim.start_date == link.date
    assert day.label == "Cousins are coming too"
    assert cli_db.query(EventPackingList).filter_by(event_id=swim.id).count() == 1

    days = cli_db.query(PackingListDay).count()
    packing_lists.sync_event_packing_lists(cli_db, swim, today_local(SEED_TZ), tz=ZoneInfo("UTC"))
    assert cli_db.query(PackingListDay).count() == days
    assert cli_db.query(PackingListDayEvent).filter_by(event_id=swim.id).one().day_id == day.id
