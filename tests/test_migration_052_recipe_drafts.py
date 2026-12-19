"""Migration 052 adds recipe drafts: `status`, `saved_to_book_at`, `origin_meal_plan_id`.

Every recipe already there is in the book, so it must read back as `book`,
unchanged; a second run must change nothing.
"""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate(name="migrate_052_add_recipe_drafts"):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """A database as 050 left it, with a book of two recipes."""
    path = tmp_path / "rally.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE dinner_plans (id INTEGER PRIMARY KEY, date VARCHAR(10))")
    assert _migrate("migrate_050_add_recipes") is True
    with sqlite3.connect(path) as conn:
        for slug, position in (("tacos", 1), ("chili", 2)):
            conn.execute(
                "INSERT INTO recipes (slug, name, course, ingredients, steps, tags, position,"
                " created_at, updated_at) VALUES (?, ?, 'Mains', '[]', '[]', '[]', ?, 0, 0)",
                (slug, slug.title(), position),
            )
    return path


def test_the_book_backfills_to_book(db_path):
    assert _migrate() is True
    assert _rows(
        db_path,
        "SELECT slug, status, saved_to_book_at, origin_meal_plan_id, position FROM recipes",
    ) == [("tacos", "book", None, None, 1), ("chili", "book", None, None, 2)]


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE recipes SET status = 'draft', origin_meal_plan_id = 7 WHERE id = 2")
    capsys.readouterr()
    assert _migrate() is True
    assert "already exist (idempotent)" in capsys.readouterr().out
    assert _rows(db_path, "SELECT status, origin_meal_plan_id FROM recipes WHERE id = 2") == [
        ("draft", 7)
    ]


def test_status_is_required(db_path):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE recipes SET status = NULL")


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "does-not-exist.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    assert not path.exists()


def test_missing_recipes_table_is_left_to_init_db(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
