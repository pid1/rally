"""Migration 046 lets an occurrence keep its own attendees (#360).

It adds `event_attendees.occurrence_date` and `event_overrides.own_attendees`,
rebuilds the unique index, and puts the calendar's owner on every event with
nobody on it — all in one transaction, safe to run again.
"""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate():
    spec = importlib.util.spec_from_file_location(
        "migrate_046_add_occurrence_attendees",
        MIGRATIONS / "migrate_046_add_occurrence_attendees.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """The event tables as migration 045 left them.

    Members: 1 Mom, 2 Dad (3 was deleted). Calendars: 10 Mom's, 20 Dad's,
    30 an ICS feed, 40 a native calendar whose owner is gone.
    """
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE family_members (id INTEGER PRIMARY KEY, name VARCHAR(100));
            CREATE TABLE calendars (id INTEGER PRIMARY KEY, label VARCHAR(100),
                family_member_id INTEGER, cal_type VARCHAR(20));
            CREATE TABLE events (id INTEGER PRIMARY KEY, title VARCHAR(200), calendar_id INTEGER);
            CREATE TABLE event_attendees (id INTEGER PRIMARY KEY, event_id INTEGER,
                family_member_id INTEGER, created_at DATETIME);
            CREATE UNIQUE INDEX ix_event_attendees_unique
                ON event_attendees (event_id, family_member_id);
            CREATE TABLE event_overrides (id INTEGER PRIMARY KEY, event_id INTEGER,
                occurrence_date VARCHAR(10), cancelled BOOLEAN, calendar_id INTEGER,
                own_reminders BOOLEAN NOT NULL DEFAULT 0);
            INSERT INTO family_members VALUES (1, 'Mom'), (2, 'Dad');
            INSERT INTO calendars VALUES (10, 'Mom', 1, 'native'), (20, 'Dad', 2, 'native'),
                (30, 'Feed', 1, 'ics'), (40, 'Gone', 3, 'native');
            INSERT INTO events VALUES
                (1, 'Scouts', 10),      -- Dad is on it: left alone
                (2, 'Dentist', 10),     -- nobody: Mom goes on it
                (3, 'Piano', 20),       -- only a deleted member: Dad goes on it
                (4, 'Orphan', 40),      -- nobody, and its owner is gone
                (5, 'Swim', 10);        -- nobody, one occurrence moved to Dad's
            INSERT INTO event_attendees VALUES (1, 1, 2, NULL), (2, 3, 3, NULL);
            INSERT INTO event_overrides VALUES
                (1, 5, '2026-08-11', 0, 20, 0),   -- moved to Dad's calendar
                (2, 5, '2026-08-18', 0, NULL, 0), -- not moved
                (3, 5, '2026-08-25', 0, 30, 0);   -- pointed at a feed: showed Mom
            """
        )
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    return path


def test_adds_the_columns_and_rebuilds_the_index(db_path):
    assert _migrate() is True
    attendee_columns = {row[1] for row in _rows(db_path, "PRAGMA table_info(event_attendees)")}
    override_columns = {row[1] for row in _rows(db_path, "PRAGMA table_info(event_overrides)")}
    assert "occurrence_date" in attendee_columns
    assert "own_attendees" in override_columns
    [(sql,)] = _rows(
        db_path, "SELECT sql FROM sqlite_master WHERE name = 'ix_event_attendees_unique'"
    )
    assert "IFNULL(occurrence_date, '')" in sql


def test_every_existing_row_stays_the_series_list(db_path):
    _migrate()
    assert _rows(db_path, "SELECT occurrence_date FROM event_attendees WHERE id IN (1, 2)") == [
        (None,),
        (None,),
    ]
    assert _rows(db_path, "SELECT own_attendees FROM event_overrides WHERE id = 2") == [(0,)]


def test_puts_the_calendars_owner_on_an_event_with_nobody_on_it(db_path, capsys):
    _migrate()
    series = _rows(
        db_path,
        "SELECT event_id, family_member_id FROM event_attendees"
        " WHERE occurrence_date IS NULL ORDER BY event_id, id",
    )
    assert series == [(1, 2), (2, 1), (3, 3), (3, 2), (5, 1)]
    assert "Event 4 ('Orphan')" in capsys.readouterr().out


def test_a_moved_occurrence_keeps_its_new_calendars_owner(db_path):
    _migrate()
    own = _rows(
        db_path,
        "SELECT event_id, occurrence_date, family_member_id FROM event_attendees"
        " WHERE occurrence_date IS NOT NULL",
    )
    assert own == [(5, "2026-08-11", 2)]
    flags = _rows(db_path, "SELECT occurrence_date, own_attendees FROM event_overrides ORDER BY id")
    assert flags == [("2026-08-11", 1), ("2026-08-18", 0), ("2026-08-25", 0)]


def test_is_idempotent(db_path):
    assert _migrate() is True
    before = _rows(db_path, "SELECT * FROM event_attendees ORDER BY id")
    assert _migrate() is True
    assert _rows(db_path, "SELECT * FROM event_attendees ORDER BY id") == before


def test_a_database_without_the_event_tables_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
