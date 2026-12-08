#!/usr/bin/env python3
"""Migration 047: never reuse a deleted family member's id (#379).

`family_members.id` was a plain `INTEGER PRIMARY KEY`, so SQLite handed a new
member `max(id) + 1`: delete the newest member, add somebody, and the new
member took the old id, and with it every reference nobody cleaned up (a
browser's `This device belongs to`, the audit log's history of that id).

In **one transaction** (SQLite DDL is transactional, so a failure part-way
leaves the database as it was), this:

- rebuilds `family_members` with `id INTEGER PRIMARY KEY AUTOINCREMENT` and
  every other column the table has now, read with `PRAGMA table_info` so the
  columns earlier migrations added come along with their type, default and
  `NOT NULL`, copying every row with its id;
- sets the `sqlite_sequence` counter to the highest member id found anywhere
  in the database (`ID_COLUMNS`, the meal planner's `attendee_ids`, the
  `audit_alert_member_ids` setting and the audit log's `family_members`
  events), so no id something still points at is handed out again.

A missing table or setting is skipped, and a value that is not a whole number
is ignored. Ids already reused before this runs, and ids held only in a
browser, are out of its reach.

Nothing is deleted and no id changes. Safe to run multiple times: a table
whose SQL already says `AUTOINCREMENT` is left alone.
"""

import json
import os
import sqlite3
from pathlib import Path

# Every column that holds a family member's id, by table.
ID_COLUMNS = {
    "family_members": ("id",),
    "calendars": ("family_member_id",),
    "event_attendees": ("family_member_id",),
    "event_notifications": ("family_member_id",),
    "mcp_connections": ("family_member_id",),
    "member_notification_prefs": ("family_member_id",),
    "member_preferences": ("family_member_id",),
    "todos": ("assigned_to",),
    "recurring_todos": ("assigned_to",),
    "dinner_plans": ("cook_id",),
    "packing_list_bags": ("owner_id",),
    "packing_list_template_bags": ("owner_id",),
    "packing_list_day_bags": ("owner_id",),
    "packing_list_template_items": ("owner_id",),
    "packing_list_day_items": ("owner_id",),
    "packing_list_item_history": ("owner_id",),
    "connections": ("authorized_by",),
}


def _table_exists(cursor, table: str) -> bool:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cursor.fetchone() is not None


def _columns(cursor, table: str) -> set[str]:
    cursor.execute("SELECT name FROM pragma_table_info(?)", (table,))
    return {row[0] for row in cursor.fetchall()}


def _whole_number(value) -> int | None:
    """`value` as an int when it is a whole number, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("-").isdigit():
            return int(text)
    return None


def _ids_in_json(text) -> list[int]:
    """The whole numbers in a JSON list, ignoring anything else."""
    if not isinstance(text, str):
        return []
    try:
        values = json.loads(text)
    except ValueError:
        return []
    if not isinstance(values, list):
        return []
    return [n for n in map(_whole_number, values) if n is not None]


def _highest_member_id(cursor) -> int:
    """The highest family member id stored anywhere in the database, or 0."""
    found = [0]

    for table, columns in ID_COLUMNS.items():
        if not _table_exists(cursor, table):
            continue
        present = _columns(cursor, table)
        for column in columns:
            if column not in present:
                continue
            cursor.execute(f'SELECT DISTINCT "{column}" FROM "{table}"')
            found += [n for (value,) in cursor.fetchall() if (n := _whole_number(value))]

    if _table_exists(cursor, "dinner_plans") and "attendee_ids" in _columns(cursor, "dinner_plans"):
        cursor.execute("SELECT DISTINCT attendee_ids FROM dinner_plans")
        for (text,) in cursor.fetchall():
            found += _ids_in_json(text)

    if _table_exists(cursor, "settings"):
        cursor.execute("SELECT value FROM settings WHERE key = 'audit_alert_member_ids'")
        for (text,) in cursor.fetchall():
            found += _ids_in_json(text)

    if _table_exists(cursor, "audit_events"):
        cursor.execute(
            "SELECT DISTINCT entity_id FROM audit_events WHERE entity_type = 'family_members'"
        )
        found += [n for (value,) in cursor.fetchall() if (n := _whole_number(value))]

    return max(found)


def _column_sql(column) -> str:
    _cid, name, type_, notnull, default, pk = column
    if pk:
        return f'"{name}" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT'
    parts = [f'"{name}"']
    if type_:
        parts.append(type_)
    if notnull:
        parts.append("NOT NULL")
    if default is not None:
        parts.append(f"DEFAULT {default}")
    return " ".join(parts)


def migrate():
    """Run the migration. Return True on success, False on failure."""
    db_path = os.environ.get("RALLY_DB_PATH")

    if not db_path:
        prod_path = Path("/data/rally.db")
        dev_path = Path(__file__).parent.parent / "rally.db"
        db_path = str(prod_path) if prod_path.exists() else str(dev_path)

    db_path = Path(db_path)

    if not db_path.exists():
        print(f"✓ Database not found at {db_path}")
        print("  No migration needed - database will be created with correct schema.")
        return True

    print(f"Checking database at {db_path}...")

    conn = sqlite3.connect(db_path, isolation_level=None)
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='family_members'")
        row = cursor.fetchone()
        if row is None:
            print("✓ Migration: family_members does not exist yet (will be created on first run)")
            return True
        if "AUTOINCREMENT" in (row[0] or "").upper():
            print("✓ Migration: family_members ids already never reused (idempotent)")
            return True

        cursor.execute("BEGIN")

        cursor.execute("PRAGMA table_info(family_members)")
        columns = cursor.fetchall()
        names = ", ".join(f'"{column[1]}"' for column in columns)
        definitions = ",\n    ".join(_column_sql(column) for column in columns)

        cursor.execute("DROP TABLE IF EXISTS family_members_new")
        cursor.execute(f"CREATE TABLE family_members_new (\n    {definitions}\n)")
        cursor.execute(
            f"INSERT INTO family_members_new ({names}) SELECT {names} FROM family_members"
        )
        cursor.execute("DROP TABLE family_members")
        cursor.execute("ALTER TABLE family_members_new RENAME TO family_members")

        counter = _highest_member_id(cursor)
        cursor.execute("DELETE FROM sqlite_sequence WHERE name = 'family_members'")
        cursor.execute(
            "INSERT INTO sqlite_sequence (name, seq) VALUES ('family_members', ?)", (counter,)
        )

        cursor.execute("COMMIT")
        print(
            "✓ Migration complete: family_members ids are never reused;"
            f" the next member gets an id above {counter}"
        )
        return True

    except sqlite3.Error as e:
        if conn.in_transaction:
            cursor.execute("ROLLBACK")
        print(f"✗ Migration failed: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    success = migrate()
    sys.exit(0 if success else 1)
