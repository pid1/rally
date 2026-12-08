"""Migration 047 makes family member ids never reused (#379).

It rebuilds `family_members` as an AUTOINCREMENT table, keeping every row and
column, and starts the counter above the highest member id stored anywhere,
all in one transaction, safe to run again.
"""

import importlib.util
import json
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _migrate():
    spec = importlib.util.spec_from_file_location(
        "migrate_047_family_members_autoincrement",
        MIGRATIONS / "migrate_047_family_members_autoincrement.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


def _counter(path):
    return _rows(path, "SELECT seq FROM sqlite_sequence WHERE name = 'family_members'")


def _add_member(path, name):
    with sqlite3.connect(path) as conn:
        return conn.execute("INSERT INTO family_members (name) VALUES (?)", (name,)).lastrowid


MEMBERS = """
    CREATE TABLE family_members (
        id INTEGER NOT NULL,
        name VARCHAR(100) NOT NULL,
        color VARCHAR(7) NOT NULL DEFAULT '#1f2937',
        calendar_key VARCHAR(100),
        created_at DATETIME,
        updated_at DATETIME,
        pushover_user_key VARCHAR(64),
        pushover_device VARCHAR(64),
        email VARCHAR(200),
        PRIMARY KEY (id)
    );
    INSERT INTO family_members VALUES
        (1, 'Mom', '#111111', NULL, '2026-01-01', '2026-01-02', 'umom', 'phone', 'mom@x'),
        (2, 'Dad', '#222222', 'dad', '2026-01-01', NULL, NULL, NULL, NULL),
        (3, 'Emma', '#333333', NULL, NULL, NULL, 'uemma', NULL, 'emma@x');
"""


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Mom (1), Dad (2) and Emma (3); nothing else refers to a member."""
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(MEMBERS)
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    return path


def test_rebuilds_the_table_as_autoincrement(db_path):
    assert _migrate() is True
    [(sql,)] = _rows(db_path, "SELECT sql FROM sqlite_master WHERE name = 'family_members'")
    assert "AUTOINCREMENT" in sql
    assert _rows(db_path, "SELECT name FROM sqlite_master WHERE name = 'family_members_new'") == []


def test_keeps_every_row_and_column(db_path):
    before_columns = _rows(db_path, "PRAGMA table_info(family_members)")
    before = _rows(db_path, "SELECT * FROM family_members ORDER BY id")
    _migrate()
    after_columns = _rows(db_path, "PRAGMA table_info(family_members)")
    # Same names, types and defaults; the id is NOT NULL either way.
    assert [c[1:3] + c[4:] for c in after_columns] == [c[1:3] + c[4:] for c in before_columns]
    assert [c[3] for c in after_columns[1:]] == [c[3] for c in before_columns[1:]]
    assert _rows(db_path, "SELECT * FROM family_members ORDER BY id") == before


def test_a_default_still_applies(db_path):
    _migrate()
    new_id = _add_member(db_path, "Jake")
    assert _rows(db_path, f"SELECT color FROM family_members WHERE id = {new_id}") == [("#1f2937",)]


def test_the_counter_starts_at_the_highest_member(db_path):
    _migrate()
    assert _counter(db_path) == [(3,)]
    assert _add_member(db_path, "Jake") == 4


def test_a_deleted_newest_member_is_not_reused(db_path):
    _migrate()
    jake = _add_member(db_path, "Jake")
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM family_members WHERE id = ?", (jake,))
    assert _add_member(db_path, "Grandma") == jake + 1


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("calendars", "family_member_id"),
        ("event_attendees", "family_member_id"),
        ("event_notifications", "family_member_id"),
        ("mcp_connections", "family_member_id"),
        ("member_notification_prefs", "family_member_id"),
        ("member_preferences", "family_member_id"),
        ("todos", "assigned_to"),
        ("recurring_todos", "assigned_to"),
        ("dinner_plans", "cook_id"),
        ("packing_list_bags", "owner_id"),
        ("packing_list_template_bags", "owner_id"),
        ("packing_list_day_bags", "owner_id"),
        ("packing_list_template_items", "owner_id"),
        ("packing_list_day_items", "owner_id"),
        ("packing_list_item_history", "owner_id"),
        ("connections", "authorized_by"),
    ],
)
def test_the_counter_starts_above_a_stale_reference(db_path, table, column):
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, {column} INTEGER)")
        conn.execute(f"INSERT INTO {table} ({column}) VALUES (7), (NULL)")
    _migrate()
    assert _counter(db_path) == [(7,)]
    assert _add_member(db_path, "Grandma") == 8


def test_the_counter_reads_meal_attendees(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE dinner_plans (id INTEGER PRIMARY KEY, attendee_ids TEXT)")
        conn.executemany(
            "INSERT INTO dinner_plans (attendee_ids) VALUES (?)",
            [(json.dumps([1, 9]),), ("not json",), (json.dumps({"a": 50}),), (None,)],
        )
    _migrate()
    assert _counter(db_path) == [(9,)]


def test_the_counter_reads_the_alert_recipients(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE settings (key VARCHAR(100) PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO settings VALUES ('audit_alert_member_ids', '[2, 11]')")
        conn.execute("INSERT INTO settings VALUES ('other', '[99]')")
    _migrate()
    assert _counter(db_path) == [(11,)]


def test_the_counter_reads_the_audit_log(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE audit_events (id INTEGER PRIMARY KEY,"
            " entity_type VARCHAR(100), entity_id VARCHAR(100))"
        )
        conn.executemany(
            "INSERT INTO audit_events (entity_type, entity_id) VALUES (?, ?)",
            [
                ("family_members", "6"),
                ("family_members", "not-a-number"),
                ("family_members", None),
                ("todos", "40"),
            ],
        )
    _migrate()
    assert _counter(db_path) == [(6,)]


def test_a_value_that_is_not_a_whole_number_is_ignored(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE todos (id INTEGER PRIMARY KEY, assigned_to)")
        conn.executemany(
            "INSERT INTO todos (assigned_to) VALUES (?)", [("Dad",), (12.5,), ("",), (5.0,)]
        )
    assert _migrate() is True
    assert _counter(db_path) == [(5,)]


def test_a_table_without_the_column_is_skipped(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE todos (id INTEGER PRIMARY KEY, title TEXT)")
    assert _migrate() is True
    assert _counter(db_path) == [(3,)]


def test_is_idempotent(db_path):
    assert _migrate() is True
    _add_member(db_path, "Jake")
    before = (
        _rows(db_path, "SELECT sql FROM sqlite_master ORDER BY name"),
        _rows(db_path, "SELECT * FROM family_members ORDER BY id"),
        _rows(db_path, "SELECT * FROM sqlite_sequence ORDER BY name"),
    )
    assert _migrate() is True
    after = (
        _rows(db_path, "SELECT sql FROM sqlite_master ORDER BY name"),
        _rows(db_path, "SELECT * FROM family_members ORDER BY id"),
        _rows(db_path, "SELECT * FROM sqlite_sequence ORDER BY name"),
    )
    assert after == before


def test_a_database_without_family_members_is_left_alone(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True
    assert _rows(path, "SELECT name FROM sqlite_master") == []
