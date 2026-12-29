"""Migration 057 adds guidance, categories and location rules, and changes no item."""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture
def migrate(monkeypatch, tmp_path):
    path = MIGRATIONS / "migrate_057_prep_location_rules.py"
    spec = importlib.util.spec_from_file_location("migrate_057", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("RALLY_DB_PATH", str(tmp_path / "rally.db"))
    return module.migrate


def test_existing_rows_are_unchanged_and_twice_is_once(migrate, tmp_path):
    conn = sqlite3.connect(tmp_path / "rally.db")
    conn.executescript("""
        CREATE TABLE prep_locations (id INTEGER PRIMARY KEY, name VARCHAR(100));
        CREATE TABLE prep_items (id INTEGER PRIMARY KEY, refresh_mode VARCHAR(10), notes TEXT);
        INSERT INTO prep_locations VALUES (1, 'Truck');
        INSERT INTO prep_items VALUES (1, 'date', 'Lid');
    """)
    assert migrate() is True
    assert migrate() is True
    assert conn.execute("SELECT * FROM prep_items").fetchall() == [(1, "date", "Lid", None)]
    assert conn.execute("SELECT * FROM prep_locations").fetchall() == [(1, "Truck", None)]
    insert = "INSERT INTO prep_location_rules VALUES (NULL, 1, 'medicine', ?, NULL, '', '')"
    conn.execute(insert, ("none",))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("none",))  # one rule for each category
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert.replace("medicine", "gear"), ("sometimes",))
    conn.close()


def test_no_database_and_no_table_are_fine(migrate, tmp_path):
    assert migrate() is True
    sqlite3.connect(tmp_path / "rally.db").close()
    assert migrate() is True
