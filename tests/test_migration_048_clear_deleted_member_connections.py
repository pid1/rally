"""Migration 048 takes deleted family members off connections, sign-ins and alerts (#380).

An install that deleted a member before the delete cleared these has the id
left behind, naming nobody (or, before #379, whoever took the id next). The migration disables
and clears each connection whose creator is gone, clears the sign-ins, and
drops the id from the alert list. It runs on every start, so a second run must
change nothing.
"""

import importlib.util
import json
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
    return _load("migrate_048_clear_deleted_member_connections").migrate()


def _rows(path, sql):
    with sqlite3.connect(path) as conn:
        return conn.execute(sql).fetchall()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    """Connections as migration 043 left them.

    Members: 1 Mom, 2 Dad (3 Jake was deleted). Jake authorized an enabled
    OAuth connection, an enabled token one, a disabled one and a revoked one;
    Mom has her own, and there is the legacy connection.
    """
    path = tmp_path / "rally.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE family_members (id INTEGER PRIMARY KEY, name VARCHAR(100));
            CREATE TABLE settings (key VARCHAR(100) PRIMARY KEY, value TEXT);
            INSERT INTO family_members VALUES (1, 'Mom'), (2, 'Dad');
            INSERT INTO settings VALUES ('audit_alert_member_ids', '[1, 3]');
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
                ('c-helper', 'Jake''s study helper', 'oauth', 'full', '[]', 'enabled', 3, 0,
                    '2026-10-02 00:00:00', '2026-10-02 00:00:00'),
                ('c-timer', 'Homework timer', 'token', 'busy', '[]', 'enabled', 3, 0,
                    '2026-10-03 00:00:00', '2026-10-03 00:00:00'),
                ('c-tablet', 'Jake''s old tablet', 'oauth', 'full', '[]', 'disabled', 3, 0,
                    '2026-10-04 00:00:00', '2026-10-04 00:00:00'),
                ('c-chore', 'Chore bot', 'token', 'busy', '[]', 'revoked', 3, 0,
                    '2026-10-05 00:00:00', '2026-10-05 00:00:00'),
                ('c-mom', 'Mom''s Claude', 'oauth', 'full', '[]', 'enabled', 1, 0,
                    '2026-10-06 00:00:00', '2026-10-06 00:00:00');
            INSERT INTO mcp_connections (id, family_member_id, email, first_seen_at,
                last_seen_at, connection_id) VALUES
                ('g-jake', 3, 'jake@example.com', '2026-10-02', '2026-10-02', 'c-helper'),
                ('g-mom', 1, 'mom@example.com', '2026-10-06', '2026-10-06', 'c-mom'),
                ('g-none', NULL, 'old@example.com', '2026-10-01', '2026-10-01', 'legacy');
            """
        )
    return path


def _connections(path):
    return _rows(path, "SELECT id, status, authorized_by FROM connections ORDER BY created_at")


def test_connections_whose_creator_is_gone_are_disabled_and_cleared(db_path, capsys):
    assert _migrate() is True

    assert _connections(db_path) == [
        ("legacy", "enabled", None),
        ("c-helper", "disabled", None),
        ("c-timer", "disabled", None),
        ("c-tablet", "disabled", None),
        ("c-chore", "revoked", None),
        ("c-mom", "enabled", 1),
    ]
    out = capsys.readouterr().out
    assert '✓ Disabled connection "Jake\'s study helper": its creator was deleted' in out
    assert '✓ Disabled connection "Homework timer": its creator was deleted' in out
    assert "Jake's old tablet" not in out


def test_sign_ins_keep_their_email_and_lose_the_id(db_path):
    assert _migrate() is True

    assert _rows(
        db_path, "SELECT id, family_member_id, email FROM mcp_connections ORDER BY id"
    ) == [
        ("g-jake", None, "jake@example.com"),
        ("g-mom", 1, "mom@example.com"),
        ("g-none", None, "old@example.com"),
    ]


def test_a_deleted_member_leaves_the_alert_list(db_path):
    assert _migrate() is True

    [(value,)] = _rows(db_path, "SELECT value FROM settings WHERE key = 'audit_alert_member_ids'")
    assert json.loads(value) == [1]


def test_a_second_run_changes_nothing(db_path, capsys):
    assert _migrate() is True
    first = (
        _connections(db_path),
        _rows(db_path, "SELECT * FROM mcp_connections ORDER BY id"),
        _rows(db_path, "SELECT * FROM settings ORDER BY key"),
    )
    capsys.readouterr()

    assert _migrate() is True

    assert (
        _connections(db_path),
        _rows(db_path, "SELECT * FROM mcp_connections ORDER BY id"),
        _rows(db_path, "SELECT * FROM settings ORDER BY key"),
    ) == first
    out = capsys.readouterr().out
    assert "Disabled connection" not in out
    assert "No deleted member is left" in out


def test_an_unreadable_alert_list_is_left_alone(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE settings SET value = 'not json' WHERE key = 'audit_alert_member_ids'")
    assert _migrate() is True
    assert _rows(db_path, "SELECT value FROM settings WHERE key = 'audit_alert_member_ids'") == [
        ("not json",)
    ]


def test_missing_database_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("RALLY_DB_PATH", str(tmp_path / "does-not-exist.db"))
    assert _migrate() is True
