"""Migration 053 adds `member_allergies.name`, for allergies outside the vocabulary.

It runs on every container start, so a second run must change nothing, and
every allergy already there must read as it did.
"""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate(name="migrate_053_add_other_allergies"):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """A database as migration 051 left it, with one allergy."""
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate("migrate_051_add_member_allergies") is True
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO member_allergies (member_id, allergen, criticality, verified,"
            " created_at, updated_at) VALUES (1, 'peanut', 'high', 1, 0, 0)"
        )
    return path


def test_adds_name_and_leaves_allergies_as_they_were(db_path):
    assert _migrate() is True
    assert _rows(db_path, "SELECT allergen, name, criticality FROM member_allergies") == [
        ("peanut", None, "high")
    ]


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO member_allergies (member_id, allergen, name, criticality, verified,"
            " created_at, updated_at) VALUES (1, 'other:kiwi', 'Kiwi', 'low', 0, 0, 0)"
        )
    capsys.readouterr()
    assert _migrate() is True
    assert "already exists (idempotent)" in capsys.readouterr().out
    assert _rows(db_path, "SELECT allergen, name FROM member_allergies ORDER BY id") == [
        ("peanut", None),
        ("other:kiwi", "Kiwi"),
    ]


def test_two_other_allergies_are_two_rows(db_path):
    assert _migrate() is True
    insert = (
        "INSERT INTO member_allergies (member_id, allergen, name, criticality, verified,"
        " created_at, updated_at) VALUES (1, ?, ?, 'high', 0, 0, 0)"
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(insert, ("other:kiwi", "Kiwi"))
        conn.execute(insert, ("other:mustard", "Mustard"))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("other:kiwi", "KIWI"))


def test_missing_table_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "does-not-exist.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    assert not path.exists()
