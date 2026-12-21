"""Migration 050 adds the recipe book: `recipes` and `dinner_plans.recipe_id`.

It runs on every container start, so a second run must change nothing, and
every meal already there must stay a free-text meal.
"""

import importlib.util
import pathlib
import sqlite3

import pytest
from sqlalchemy import create_engine, inspect

from rally.database import Base
from rally.models import Recipe

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate(name="migrate_050_add_recipes"):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """A database as migrations up through 049 left it, with one existing meal."""
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE dinner_plans (
                id INTEGER PRIMARY KEY, date VARCHAR(10), meal_type VARCHAR(20),
                plan TEXT, notes TEXT, attendee_ids TEXT, cook_id INTEGER, rating INTEGER,
                review TEXT, created_at DATETIME, updated_at DATETIME
            );
            INSERT INTO dinner_plans (date, meal_type, plan, notes, rating, created_at, updated_at)
            VALUES ('2026-05-01', 'Dinner', 'Tacos', 'Corn tortillas', 5, 0, 0);
            """
        )
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    return path


def test_adds_the_book_empty_and_leaves_meals_as_they_were(db_path):
    assert _migrate() is True
    assert _rows(db_path, "SELECT * FROM recipes") == []
    assert _rows(db_path, "SELECT plan, notes, rating, recipe_id FROM dinner_plans") == [
        ("Tacos", "Corn tortillas", 5, None)
    ]


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO recipes (slug, name, ingredients, steps, tags, created_at, updated_at)"
            " VALUES ('tacos', 'Tacos', '[]', '[]', '[]', 0, 0)"
        )
        conn.execute("UPDATE dinner_plans SET recipe_id = 1")
    capsys.readouterr()

    assert _migrate() is True

    assert "already exists (idempotent)" in capsys.readouterr().out
    assert _rows(db_path, "SELECT slug FROM recipes") == [("tacos",)]
    assert _rows(db_path, "SELECT recipe_id FROM dinner_plans") == [(1,)]


def test_the_schema_is_the_one_the_models_create(db_path):
    """An upgraded database and a new one must accept and refuse the same rows.

    Upgraded through 052 and 054 too, whose columns the model has now.
    """
    assert _migrate() is True
    assert _migrate("migrate_052_add_recipe_drafts") is True
    assert _migrate("migrate_054_add_recipe_start_ahead") is True

    def schema(engine):
        found = inspect(engine)
        link = {c["name"]: c for c in found.get_columns("dinner_plans")}["recipe_id"]
        return {
            "columns": [
                (c["name"], str(c["type"]), c["nullable"], c["default"], c["primary_key"])
                for c in found.get_columns("recipes")
            ],
            "unique": [u["column_names"] for u in found.get_unique_constraints("recipes")],
            "indexes": found.get_indexes("recipes"),
            "recipe_id": (str(link["type"]), link["nullable"]),
            "links": found.get_foreign_keys("dinner_plans"),
        }

    migrated = create_engine(f"sqlite:///{db_path}")
    fresh = create_engine("sqlite://")
    Base.metadata.create_all(fresh)
    try:
        assert schema(migrated) == schema(fresh)
        assert schema(migrated)["unique"] == [["slug"]]
    finally:
        migrated.dispose()
        fresh.dispose()
    assert [r[1] for r in _rows(db_path, "PRAGMA table_info(recipes)")] == [
        c.name for c in Recipe.__table__.columns
    ]


def test_two_recipes_cannot_share_an_address(db_path):
    assert _migrate() is True
    insert = (
        "INSERT INTO recipes (slug, name, ingredients, steps, tags, created_at, updated_at)"
        " VALUES ('tacos', 'Tacos', '[]', '[]', '[]', 0, 0)"
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(insert)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert)


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "does-not-exist.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    assert not path.exists()


def test_missing_meals_table_still_adds_the_book(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    tables = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    assert _rows(path, tables) == [("recipes",)]


def test_a_deleted_recipes_id_is_never_handed_out_again(db_path):
    """A meal may still point at it, and must not turn into a link to another."""
    assert _migrate() is True
    add = (
        "INSERT INTO recipes (slug, name, ingredients, steps, tags, created_at, updated_at)"
        " VALUES (?, ?, '[]', '[]', '[]', 0, 0)"
    )
    with sqlite3.connect(db_path) as conn:
        first = conn.execute(add, ("soup", "Soup")).lastrowid
        conn.execute("DELETE FROM recipes")
        assert conn.execute(add, ("stew", "Stew")).lastrowid > first
