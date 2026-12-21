"""Migration 054 gives every recipe a Start ahead list saying what its box said.

It runs on every container start, so a second run must change nothing, least
of all a list somebody has edited or emptied.
"""

import importlib.util
import json
import pathlib
import sqlite3
from types import SimpleNamespace

import pytest

from rally.recipes import plan_ahead

PATH = pathlib.Path(__file__).resolve().parents[1] / "migrations"

# (ingredients, steps) → the box as it was drawn before the field existed
RECIPES = {
    "chili": (
        [{"heading": "Pot", "items": ["1 cup thawed frozen corn", "Beans"]}],
        ["Put it in.\nStir.", "Cover and cook on LOW for 8 hours. Keep the lid on."],
        [
            ("thaw", None, None, "1 cup thawed frozen corn"),
            ("long", 2, 480, "Cover and cook on LOW for 8 hours."),
        ],
    ),
    "beans": (
        [{"heading": None, "items": ["Beans"]}],
        ["Simmer for 2 hours.", "Rest.", "Simmer for 2 hours.", "Make it 1 day ahead."],
        [
            ("long", 1, 120, "Simmer for 2 hours."),
            ("long", 3, 120, "Simmer for 2 hours."),
            ("overnight", 4, None, "Make it 1 day ahead."),
        ],
    ),
    "toast": ([{"heading": None, "items": ["Bread"]}], ["Toast 2 minutes."], []),
}


def _migrate():
    name = "migrate_054_add_recipe_start_ahead"
    spec = importlib.util.spec_from_file_location(name, PATH / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY, slug, ingredients, steps)")
        for slug, (ingredients, steps, _) in RECIPES.items():
            conn.execute(
                "INSERT INTO recipes (slug, ingredients, steps) VALUES (?, ?, ?)",
                (slug, json.dumps(ingredients), json.dumps(steps)),
            )
    return path


def _boxes(path):
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT slug, ingredients, steps, start_ahead FROM recipes").fetchall()
    return {
        slug: [
            (p["kind"], p["step"], p["minutes"], p["text"])
            for p in plan_ahead(
                SimpleNamespace(
                    ingredients=json.loads(ingredients),
                    steps=json.loads(steps),
                    start_ahead=json.loads(ahead),
                )
            )
        ]
        for slug, ingredients, steps, ahead in rows
    }


def test_every_box_reads_as_it_did(db_path):
    assert _migrate() is True
    assert _boxes(db_path) == {slug: box for slug, (_, _, box) in RECIPES.items()}


def test_a_second_run_leaves_edited_and_emptied_lists_alone(db_path, capsys):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE recipes SET start_ahead = '[]' WHERE slug = 'chili'")
        conn.execute("""UPDATE recipes SET start_ahead = '["Mine."]' WHERE slug = 'beans'""")
    capsys.readouterr()
    assert _migrate() is True
    assert "(idempotent)" in capsys.readouterr().out
    boxes = _boxes(db_path)
    assert boxes["chili"] == [] and boxes["beans"] == [("note", None, None, "Mine.")]


def test_a_missing_database_or_table_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "none.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True and not path.exists()
    sqlite3.connect(path).close()
    assert _migrate() is True
