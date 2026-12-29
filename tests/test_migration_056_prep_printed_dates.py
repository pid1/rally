"""Migration 056 adds printed dates and yearly schedules to `prep_items`.

The table is rebuilt to widen a CHECK constraint, so what matters is that every
row comes out of it exactly as it went in, and that a failure changes nothing.
"""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"
KEPT = (
    "id, name, quantity, location_id, notes, refresh_mode, refresh_interval_months,"
    " next_refresh_date, remind_days_before, last_refreshed_on, created_at, updated_at"
)
OLD_TABLE = """
    CREATE TABLE prep_items (
        id INTEGER PRIMARY KEY,
        name VARCHAR(200) NOT NULL,
        quantity VARCHAR(50),
        location_id INTEGER,
        notes TEXT,
        refresh_mode VARCHAR(10) NOT NULL DEFAULT 'none',
        refresh_interval_months INTEGER,
        next_refresh_date VARCHAR(10),
        remind_days_before INTEGER,
        last_refreshed_on VARCHAR(10),
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        CONSTRAINT ck_prep_item_refresh_mode
            CHECK (refresh_mode IN ('none','date','interval'))
    );
    CREATE INDEX ix_prep_items_next_refresh_date ON prep_items(next_refresh_date);
    INSERT INTO prep_items VALUES
        (3, 'Water', '6 cases', 1, 'Two\nlines', 'interval', 6, '2027-01-01', 0,
         '2026-07-01', '2026-01-01', '2026-07-01'),
        (7, 'Soup', NULL, NULL, NULL, 'date', NULL, '2027-05-05', NULL, NULL,
         '2026-01-01', '2026-01-01'),
        (8, 'Radio', '1', 2, '', 'none', NULL, NULL, NULL, NULL, '2026-01-01', '2026-01-01');
"""


def _migrate():
    name = "migrate_056_prep_printed_dates"
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    return path


def test_every_item_is_unchanged_and_twice_is_once(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.executescript(OLD_TABLE)
    before = _rows(db_path, f"SELECT {KEPT} FROM prep_items ORDER BY id")

    assert _migrate() is True
    assert _rows(db_path, f"SELECT {KEPT} FROM prep_items ORDER BY id") == before
    assert _rows(
        db_path, "SELECT expires_on, refresh_months, schedule_date FROM prep_items ORDER BY id"
    ) == [(None, None, "2027-01-01"), (None, None, "2027-05-05"), (None, None, None)]

    assert _migrate() is True
    assert _rows(db_path, f"SELECT {KEPT} FROM prep_items ORDER BY id") == before


def test_the_new_modes_are_allowed_and_others_still_refused(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.executescript(OLD_TABLE)
    _migrate()
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE prep_items SET refresh_mode = 'annual' WHERE id = 3")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE prep_items SET refresh_mode = 'sometimes' WHERE id = 7")
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(prep_items)")}
    assert "ix_prep_items_next_refresh_date" in indexes


def test_an_unknown_column_stops_it_rather_than_being_lost(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.executescript(OLD_TABLE)
        conn.execute("ALTER TABLE prep_items ADD COLUMN shelf TEXT DEFAULT 'top'")
    assert _migrate() is False
    assert _rows(db_path, "SELECT DISTINCT shelf FROM prep_items") == [("top",)]


def test_no_database_and_no_table_are_fine(db_path):
    assert _migrate() is True
    sqlite3.connect(db_path).close()
    assert _migrate() is True
