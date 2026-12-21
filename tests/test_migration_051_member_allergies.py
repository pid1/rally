"""Migration 051 adds `member_allergies` and `family_members.dietary_notes`.

It runs on every container start, so a second run must change nothing, and
every member already there must keep everything they had.
"""

import importlib.util
import pathlib
import sqlite3

import pytest
from sqlalchemy import create_engine, inspect

from rally.database import Base
from rally.models import MemberAllergy

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate(name="migrate_051_add_member_allergies"):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """A database as migrations up through 050 left it, with one member."""
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE family_members (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name VARCHAR(100), color VARCHAR(7),
                calendar_key VARCHAR(100), pushover_user_key VARCHAR(64),
                pushover_device VARCHAR(64), email VARCHAR(200),
                created_at DATETIME, updated_at DATETIME
            );
            INSERT INTO family_members (name, color, created_at, updated_at)
            VALUES ('Kit', '#315277', 0, 0);
            """
        )
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    return path


def test_adds_an_empty_table_and_leaves_members_as_they_were(db_path):
    assert _migrate() is True
    assert _rows(db_path, "SELECT * FROM member_allergies") == []
    assert _rows(db_path, "SELECT name, color, dietary_notes FROM family_members") == [
        ("Kit", "#315277", None)
    ]


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO member_allergies (member_id, allergen, criticality, verified,"
            " created_at, updated_at) VALUES (1, 'milk', 'high', 1, 0, 0)"
        )
        conn.execute("UPDATE family_members SET dietary_notes = 'No spicy food'")
    capsys.readouterr()
    assert _migrate() is True
    assert "already exists (idempotent)" in capsys.readouterr().out
    assert _rows(db_path, "SELECT allergen FROM member_allergies") == [("milk",)]
    assert _rows(db_path, "SELECT dietary_notes FROM family_members") == [("No spicy food",)]


def test_one_row_per_member_and_allergen(db_path):
    assert _migrate() is True
    insert = (
        "INSERT INTO member_allergies (member_id, allergen, criticality, verified,"
        " created_at, updated_at) VALUES (1, 'egg', 'high', 1, 0, 0)"
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(insert)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert)


def test_the_schema_is_the_one_the_models_create(db_path):
    assert _migrate() is True
    # Migration 053 adds member_allergies.name, which the models now have.
    assert _migrate("migrate_053_add_other_allergies") is True

    def schema(engine):
        found = inspect(engine)
        notes = {c["name"]: c for c in found.get_columns("family_members")}["dietary_notes"]
        return {
            "columns": [
                (c["name"], str(c["type"]), c["nullable"], c["primary_key"])
                for c in found.get_columns("member_allergies")
            ],
            "unique": [u["column_names"] for u in found.get_unique_constraints("member_allergies")],
            "indexes": [i["column_names"] for i in found.get_indexes("member_allergies")],
            "dietary_notes": (str(notes["type"]), notes["nullable"]),
        }

    migrated = create_engine(f"sqlite:///{db_path}")
    fresh = create_engine("sqlite://")
    Base.metadata.create_all(fresh)
    try:
        assert schema(migrated) == schema(fresh)
    finally:
        migrated.dispose()
        fresh.dispose()
    assert [r[1] for r in _rows(db_path, "PRAGMA table_info(member_allergies)")] == [
        c.name for c in MemberAllergy.__table__.columns
    ]


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "does-not-exist.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    assert not path.exists()


def test_missing_members_table_still_adds_the_allergies(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    tables = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    assert _rows(path, tables) == [("member_allergies",)]
