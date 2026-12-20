"""The cookbook importer: what it reads, what it refuses, and how it proves
that nothing in the file was lost."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from rally import recipe_import
from rally.database import AuditedSession, Base
from rally.models import AuditEvent, Recipe
from rally.recipe_import import RecipeFormatError, lost_words, parse

BOOK = """\
# Breakfast

## Oat Pancakes

Good on a cold morning. Makes about 12 pancakes. Better with syrup.
Tags: quick, kids

Freezes well.

**Ingredients**

- 2 cups oats
- 2 eggs

**Instructions**

1. Mix.
2. Cook for 2 minutes per side.

# Mains

## Glazed Chicken

**Ingredients**

_For the glaze (makes 1 cup):_

- 3 peaches
- 1/2 cup honey

_For the chicken:_

- 2 pounds thighs

Special equipment: Dutch oven

**Instructions**

1. Make the glaze:
   - Chop the peaches.
   - Simmer with the honey.
2. Cook on LOW for 8 hours.
"""


def recipe_text(ingredients="- 1 onion", steps="1. Cook.", name="Soup", before=""):
    return (
        f"## {name}\n\n{before}\n\n**Ingredients**\n\n{ingredients}\n\n"
        f"**Instructions**\n\n{steps}\n"
    )


def parse_one(**kwargs):
    """One recipe, checked for lost words on the way: every parsing test is that test too."""
    [parsed] = parse(recipe_text(**kwargs))
    fields = {field: parsed[field] for field in recipe_import.FIELDS}
    assert not lost_words(parsed["source"], Recipe(**fields))
    return parsed


# --- Reading -----------------------------------------------------------------------


def test_parse_reads_every_part():
    pancakes, chicken = parse(BOOK)
    assert pancakes["slug"] == "oat-pancakes"
    assert (pancakes["name"], pancakes["course"], pancakes["position"]) == (
        "Oat Pancakes",
        "Breakfast",
        1,
    )
    # The yield is lifted out of its sentence; the words around it stay.
    assert pancakes["yield_text"] == "Makes about 12 pancakes"
    assert pancakes["description"] == (
        "Good on a cold morning. Better with syrup.\n\nFreezes well."
    )
    assert pancakes["tags"] == ["quick", "kids"]
    assert pancakes["ingredients"] == [{"heading": None, "items": ["2 cups oats", "2 eggs"]}]
    assert pancakes["steps"] == ["Mix.", "Cook for 2 minutes per side."]
    assert pancakes["notes"] is None

    assert (chicken["course"], chicken["position"]) == ("Mains", 2)
    assert (chicken["description"], chicken["yield_text"], chicken["tags"]) == (None, None, [])
    assert chicken["ingredients"] == [
        {"heading": "For the glaze (makes 1 cup)", "items": ["3 peaches", "1/2 cup honey"]},
        {"heading": "For the chicken", "items": ["2 pounds thighs"]},
    ]
    assert chicken["notes"] == "Special equipment: Dutch oven"
    assert chicken["steps"] == [
        "Make the glaze:\n- Chop the peaches.\n- Simmer with the honey.",
        "Cook on LOW for 8 hours.",
    ]


@pytest.mark.parametrize(
    "ingredients, instructions",
    [
        ("Ingredients", "Instructions"),
        ("Ingredients:", "INSTRUCTIONS:"),
        ("**Ingredients:**", "**Instructions**:"),
        ("### Ingredients", "### Instructions"),
        ("_Ingredients_", "__Instructions__"),
    ],
)
def test_section_headings_in_other_styles(ingredients, instructions):
    [parsed] = parse(f"## Soup\n{ingredients}\n- 1 onion\n{instructions}\n1. Cook.\n")
    assert parsed["ingredients"][0]["items"] == ["1 onion"]
    assert parsed["steps"] == ["Cook."]


@pytest.mark.parametrize(
    "before, yield_text, description",
    [
        ("Serves 4!", "Serves 4!", None),
        ("Yield: 8 tacos", "Yield: 8 tacos", None),
        ("Makes approx. 4 waffles.", "Makes approx. 4 waffles", None),
        ("Makes enough for a crowd.", "Makes enough for a crowd", None),
        # Not how much it makes, so it must not take the yield's place.
        ("Makes great leftovers. Makes 2 loaves.", "Makes 2 loaves", "Makes great leftovers."),
        ("Serves 4. Serves 8 as a side.", "Serves 4", "Serves 8 as a side."),
        ("Good with:\n- rice\n- beans", None, "Good with:\n\n- rice\n\n- beans"),
    ],
)
def test_yield_and_description(before, yield_text, description):
    parsed = parse_one(before=before)
    assert (parsed["yield_text"], parsed["description"]) == (yield_text, description)


@pytest.mark.parametrize(
    "ingredients, groups, notes",
    [
        # Other bullets, odd spacing, and a nested list, which is flattened.
        (
            "*   1 onion\n+ 2 eggs\n-3 cups\xa0flour\n• salt\n- Toppings:\n    - cheese",
            [(None, ["1 onion", "2 eggs", "3 cups\xa0flour", "salt", "Toppings:", "cheese"])],
            None,
        ),
        # A wrapped line belongs to its ingredient, not to the group after it.
        (
            "- 2 cups flour,\n  sifted twice\n- 1 egg",
            [(None, ["2 cups flour, sifted twice", "1 egg"])],
            None,
        ),
        (
            "- 1 egg\n\n### For the sauce\n- 1 onion\n**For the top**\n- **1** lime",
            [(None, ["1 egg"]), ("For the sauce", ["1 onion"]), ("For the top", ["**1** lime"])],
            None,
        ),
        # A remark above the list is a note, not its heading.
        (
            "Special equipment: a smoker\n\n- 1 brisket",
            [(None, ["1 brisket"])],
            "Special equipment: a smoker",
        ),
        (
            "- 1 egg\n\nUse large eggs.\nSpecial equipment: a whisk",
            [(None, ["1 egg"])],
            "Use large eggs.\nSpecial equipment: a whisk",
        ),
        ("- 1 egg\n\n---\n\n- 1 onion\n-", [(None, ["1 egg", "1 onion"])], "-"),
    ],
)
def test_ingredients(ingredients, groups, notes):
    parsed = parse_one(ingredients=ingredients)
    assert [(g["heading"], g["items"]) for g in parsed["ingredients"]] == groups
    assert parsed["notes"] == notes


@pytest.mark.parametrize(
    "steps, expected",
    [
        ("1) Mix.\n2) Bake.", ["Mix.", "Bake."]),
        ("1. Mix.\n1. Bake.\n1. Eat.", ["Mix.", "Bake.", "Eat."]),
        ("1.Mix.\n  2.  Bake.", ["Mix.", "Bake."]),
        ("1. Mix.\n\n   Let it rest.\n2. Bake.", ["Mix.\nLet it rest.", "Bake."]),
        # A nested list keeps its own numbers and stays in its step.
        (
            "1. Layer:\n   1. bread\n   2. cheese\n2. Bake.",
            ["Layer:\n1. bread\n2. cheese", "Bake."],
        ),
        # "1.5 cups" is an amount, not step 1.
        ("1. Add\n1.5 cups of water.\n2. Boil.", ["Add\n1.5 cups of water.", "Boil."]),
        # A heading goes with the steps it names, whose numbers may start again.
        (
            "**For the sauce:**\n1. Stir.\n2. Simmer.\n\n### Cake\n1. Bake.",
            ["**For the sauce:**\nStir.", "Simmer.", "### Cake\nBake."],
        ),
        (
            "1. Bake.\n\n_Don't open the oven!_\n2. Cool.",
            ["Bake.\n_Don't open the oven!_", "Cool."],
        ),
        ("1. Bake.\n\n### Enjoy", ["Bake.\n### Enjoy"]),
    ],
)
def test_steps(steps, expected):
    assert parse_one(steps=steps)["steps"] == expected


def test_a_notes_section_is_kept_as_notes():
    parsed = parse_one(
        ingredients="- 1 onion\n\nSpecial equipment: pot",
        steps="1. Cook.\n\n**Notes**\n\nKeeps for 3 days.\n- Halves well.",
    )
    assert parsed["steps"] == ["Cook."]
    assert parsed["notes"] == "Special equipment: pot\nKeeps for 3 days.\n- Halves well."


def test_ingredients_after_the_steps_keep_their_last_line():
    [parsed] = parse("## Soup\nInstructions\n1. Cook.\nIngredients\n- 1 onion\nUse a big pot.")
    assert parsed["notes"] == "Use a big pot."


# --- Refusing ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source, message",
    [
        (recipe_text(before="![Soup](soup.jpg)"), "Soup: has an image"),
        (recipe_text(steps='1. Cook.\n<IMG src="x">'), "Soup: has an image"),
        (recipe_text() + recipe_text(name="soup!"), "share a name: Soup and soup!"),
        (recipe_text(steps=""), "no ingredients or no instructions"),
        (recipe_text(ingredients=""), "no ingredients or no instructions"),
        ("My cookbook\n\n" + recipe_text(), "before the first recipe: 'My cookbook'"),
        # Under a course, but in no recipe: it used to disappear.
        (
            f"# Mains\n{recipe_text()}\n# Sides\nAll serve four.\n{recipe_text(name='Rice')}",
            "under 'Sides', before its first recipe: 'All serve four.'",
        ),
        (f"# Our Cookbook\n# Mains\n{recipe_text()}", "under the heading 'Our Cookbook'"),
        (f"# Mains\n{recipe_text()}\n# Drinks\n", "under the heading 'Drinks'"),
        (recipe_text() + "\n##\n", "a heading with no name"),
        (recipe_text(name="!!!"), "needs a letter or a number"),
        ("", "no recipes"),
        # A wrapped line that starts with a number would lose it.
        (recipe_text(steps="1. Bake at\n350. Then rest."), "step 350 comes after step 1"),
        (recipe_text(steps="1. Mix.\n3. Bake."), "step 3 comes after step 1"),
        (recipe_text(steps="1. Mix.\n2.\n3. Bake."), "step 2 is empty"),
        (recipe_text(steps="Cook it."), "can't place 'Cook it.'"),
        (recipe_text(steps="1. Cook.\n\nIngredients\n- 1 egg"), "two Ingredients sections"),
    ],
)
def test_what_cannot_be_kept_is_refused(source, message):
    with pytest.raises(RecipeFormatError) as error:
        parse(source)
    assert message in str(error.value)


# --- Importing -------------------------------------------------------------------------


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the command on some text, against its own database file."""
    path = tmp_path / "rally.db"
    engine = create_engine(f"sqlite:///{path}")
    sessions = sessionmaker(bind=engine, autoflush=False, class_=AuditedSession)
    monkeypatch.setattr(recipe_import, "DB_PATH", str(path))
    monkeypatch.setattr(recipe_import, "SessionLocal", sessions)
    monkeypatch.setattr(recipe_import, "init_db", lambda: Base.metadata.create_all(engine))
    book = tmp_path / "book.md"

    def _run(source, *flags):
        book.write_text(source, encoding="utf-8")
        return recipe_import.main([str(book), *flags])

    _run.sessions = sessions
    _run.path = path
    _run.book = book
    yield _run
    engine.dispose()


def stored(run):
    with run.sessions() as db:
        rows = db.execute(text("SELECT * FROM recipes ORDER BY id")).mappings().all()
    return [dict(row) for row in rows]


def edit(run, slug, **fields):
    with run.sessions() as db:
        recipe = db.query(Recipe).filter(Recipe.slug == slug).one()
        for field, value in fields.items():
            setattr(recipe, field, value)
        db.commit()


def test_import_adds_every_recipe_and_again_adds_nothing(run, capsys):
    assert run(BOOK) == 0
    out = capsys.readouterr().out
    assert "2 added, 0 updated, 0 unchanged, 0 different" in out
    assert "Recipes in the file: 2" in out
    assert "Of those, in Rally:  2" in out
    assert "no word of the file missing" in out
    first = stored(run)
    assert [r["slug"] for r in first] == ["oat-pancakes", "glazed-chicken"]

    assert run(BOOK) == 0
    assert "0 added, 0 updated, 2 unchanged, 0 different" in capsys.readouterr().out
    assert stored(run) == first


def test_a_recipe_edited_in_rally_is_left_alone_until_update(run, capsys):
    run(BOOK)
    edit(run, "oat-pancakes", description="Ours now")
    capsys.readouterr()

    assert run(BOOK) == 1
    out = capsys.readouterr().out
    assert "Left as they are in Rally: Oat Pancakes" in out
    assert "✗ Oat Pancakes: differs in description" in out
    assert stored(run)[0]["description"] == "Ours now"

    assert run(BOOK, "--update") == 0
    assert "1 updated, 1 unchanged" in capsys.readouterr().out
    assert stored(run)[0]["description"].startswith("Good on a cold morning.")


def test_recipes_not_in_the_file_are_never_touched(run, capsys):
    run(BOOK)
    edit(run, "glazed-chicken", notes="Our own note")
    before = stored(run)[1]
    pancakes = BOOK[: BOOK.index("# Mains")]
    for flags in ((), ("--update",), ("--check",)):
        assert run(pancakes, *flags) == 0
        assert stored(run)[1] == before
    assert "All recipes in Rally: 2" in capsys.readouterr().out


def test_adding_a_recipe_near_the_top_only_moves_the_rest(run, capsys):
    run(BOOK)
    edit(run, "glazed-chicken", notes="Our own note")
    capsys.readouterr()
    longer = BOOK.replace("## Oat", f"{recipe_text(name='Granola')}\n## Oat")

    assert run(longer) == 1  # only for the recipe edited in Rally
    out = capsys.readouterr().out
    assert "1 added, 0 updated, 1 unchanged, 1 different" in out
    assert "differs in notes" in out
    rows = stored(run)
    assert {r["slug"]: r["position"] for r in rows} == {
        "granola": 1,
        "oat-pancakes": 2,
        "glazed-chicken": 3,
    }
    assert rows[1]["notes"] == "Our own note"


def test_a_refused_file_writes_nothing(run, capsys):
    assert run(BOOK + "\n## Broken\n\nNo steps here.\n") == 1
    assert "Broken: no ingredients or no instructions" in capsys.readouterr().out
    assert not run.path.exists()


# --- Checking ----------------------------------------------------------------------------


def test_check_finds_a_lost_word_and_a_missing_recipe_and_changes_nothing(run, capsys):
    run(BOOK)
    assert run(BOOK, "--check") == 0
    edit(run, "oat-pancakes", steps=["Mix.", "Cook for minutes per side."])
    before = stored(run)
    capsys.readouterr()

    assert run(BOOK + recipe_text(name="Granola"), "--check") == 1

    out = capsys.readouterr().out
    assert "✗ Oat Pancakes: differs in steps" in out
    assert "✗ Oat Pancakes: missing words: 2" in out
    assert "✗ Granola: not in Rally" in out
    assert "Recipes in the file: 3" in out
    assert "Of those, in Rally:  2" in out
    assert stored(run) == before


def test_check_does_not_create_a_database(run, capsys):
    assert run(BOOK, "--check") == 1
    assert "no database there" in capsys.readouterr().out
    assert not run.path.exists()


def test_check_on_a_database_from_an_older_rally_says_so(run, capsys):
    run.path.touch()
    assert run(BOOK, "--check") == 1
    assert "no such table" in capsys.readouterr().out


def test_lost_words_counts_repeats_tags_and_nested_numbers():
    [parsed] = parse(
        recipe_text(before="Tags: quick", steps="1. Salt it, then salt it.\n   2. again")
    )
    fields = {field: parsed[field] for field in recipe_import.FIELDS}
    assert not lost_words(parsed["source"], Recipe(**fields))
    lost = lost_words(
        parsed["source"], Recipe(**fields | {"tags": [], "steps": ["Salt it, then it. again"]})
    )
    assert lost == {"quick": 1, "salt": 1, "2": 1}


# --- The command -----------------------------------------------------------------------------


def test_files_it_cannot_read(run, capsys, tmp_path):
    assert recipe_import.main([str(tmp_path / "missing.md")]) == 1
    run.book.write_bytes("## Crème".encode("latin-1"))
    assert recipe_import.main([str(run.book)]) == 1
    assert "not UTF-8 text" in capsys.readouterr().out
    # A byte order mark and Windows line endings are fine.
    assert run("﻿" + BOOK.replace("\n", "\r\n")) == 0


def test_update_and_check_are_not_allowed_together(run):
    with pytest.raises(SystemExit) as stop:
        run(BOOK, "--update", "--check")
    assert stop.value.code == 2


def test_the_import_is_audited_as_its_own_job(run):
    run(BOOK)
    edit(run, "oat-pancakes", course="Brunch")
    run(BOOK, "--update")
    run(BOOK, "--check")
    with run.sessions() as db:
        events = db.query(AuditEvent).filter(AuditEvent.actor_id == "recipe_import").all()
        db.expunge_all()
    assert {(e.source, e.actor_type) for e in events} == {("job", "job")}
    actions = [e.action for e in events]
    assert actions.count("recipe.create") == 2
    assert "recipe.read" in actions
    [update] = [e for e in events if e.action == "recipe.update"]
    assert (update.before["course"], update.after["course"]) == ("Brunch", "Breakfast")
