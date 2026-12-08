"""Migration 049 adds who each connection acts for (#378).

It adds `connections.acts_for` and `connections.calendar_id` and copies
`authorized_by` into `acts_for` where that member still exists. The legacy
`/mcp` connection, an OAuth connection nobody has signed in to, and one whose
`authorized_by` matches no family member act for Everyone (NULL). It runs on
every start, so a second run must change nothing.
"""

import importlib.util
import pathlib
import sqlite3

import pytest

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, MIGRATIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migrate():
    return _load("migrate_049_add_connection_acts_for").migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Connections as migration 043 left them.

    Members: 1 Mom, 2 Dad (3 Jake was deleted before #380 cleared ids).
    """
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE family_members (id INTEGER PRIMARY KEY, name VARCHAR(100));
            INSERT INTO family_members VALUES (1, 'Mom'), (2, 'Dad');
            """
        )
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _load("migrate_041_add_audit_log").migrate() is True
    assert _load("migrate_043_add_connections").migrate() is True
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            INSERT INTO connections (id, name, auth_method, preset, ip_allowlist, status,
                authorized_by, legacy, created_at, updated_at) VALUES
                ('legacy', 'Claude (legacy)', 'oauth', 'full', '[]', 'enabled', NULL, 1,
                    '2026-10-01 00:00:00', '2026-10-01 00:00:00'),
                ('c-dentist', 'Dentist voice agent', 'token', 'busy', '[]', 'enabled', 2, 0,
                    '2026-10-02 00:00:00', '2026-10-02 00:00:00'),
                ('c-mom', 'Mom''s Claude', 'oauth', 'full', '[]', 'enabled', 1, 0,
                    '2026-10-03 00:00:00', '2026-10-03 00:00:00'),
                ('c-new', 'Not signed in yet', 'oauth', 'full', '[]', 'disabled', NULL, 0,
                    '2026-10-04 00:00:00', '2026-10-04 00:00:00'),
                ('c-jake', 'Jake''s helper', 'oauth', 'full', '[]', 'disabled', 3, 0,
                    '2026-10-05 00:00:00', '2026-10-05 00:00:00'),
                ('c-old', 'Old agent', 'token', 'busy', '[]', 'revoked', 1, 0,
                    '2026-10-06 00:00:00', '2026-10-06 00:00:00');
            """
        )
    return path


def _connections(path):
    return _rows(
        path, "SELECT id, authorized_by, acts_for, calendar_id FROM connections ORDER BY created_at"
    )


def test_acts_for_is_copied_from_a_living_creator_and_everyone_otherwise(db_path, capsys):
    assert _migrate() is True

    assert _connections(db_path) == [
        ("legacy", None, None, None),
        ("c-dentist", 2, 2, None),
        ("c-mom", 1, 1, None),
        ("c-new", None, None, None),
        # authorized_by names a deleted member: Everyone, never a stale id.
        ("c-jake", 3, None, None),
        ("c-old", 1, 1, None),
    ]
    assert "3 connection(s) now act for" in capsys.readouterr().out


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    # Someone changes one after the upgrade; a restart must not copy it back.
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE connections SET acts_for = 1, calendar_id = 7 WHERE id = 'c-dentist'")
    first = _rows(db_path, "SELECT * FROM connections ORDER BY id")
    capsys.readouterr()

    assert _migrate() is True

    assert _rows(db_path, "SELECT * FROM connections ORDER BY id") == first
    assert "already exists (idempotent)" in capsys.readouterr().out


def test_matches_the_model(db_path):
    from sqlalchemy import create_engine, inspect

    from rally.models import Connection

    assert _migrate() is True
    engine = create_engine(f"sqlite:///{db_path}")
    columns = {c["name"] for c in inspect(engine).get_columns("connections")}
    engine.dispose()
    assert columns == {c.name for c in Connection.__table__.columns}


def test_no_connections_table_is_a_noop(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    assert _migrate() is True


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("RALLY_DB_PATH", str(tmp_path / "does-not-exist.db"))
    assert _migrate() is True
