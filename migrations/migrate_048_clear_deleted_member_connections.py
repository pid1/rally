#!/usr/bin/env python3
"""Migration 048: take deleted family members off connections, sign-ins and alerts (#380).

Deleting a family member used to leave their id on `connections.authorized_by`,
`mcp_connections.family_member_id` and the `audit_alert_member_ids` setting.
Before migration 047 (#379) a member added later could take the id and inherit
them: their OAuth sign-in accepted on the deleted person's connection, a
token's calls named as theirs, and access alerts they never chose. Ids are no
longer reused, but a stale one still names nobody: a token that keeps working
for no one, and an OAuth connection that refuses everyone. Deleting a member
now clears all three; this fixes the installs that already have stale ids:

- every `connections` row whose `authorized_by` matches no family member:
  `enabled` becomes `disabled`, and `authorized_by` becomes NULL (`disabled`
  and `revoked` rows keep their status);
- every `mcp_connections` row whose `family_member_id` matches no family
  member: `family_member_id` becomes NULL (the row keeps its email);
- every id in `audit_alert_member_ids` that matches no family member is
  removed from it.

It cannot tell an id that has already been reused: that row matches a living
member and is left alone. No row is deleted. It writes through `sqlite3`, so it
records no audit event and sends no alert; it prints each connection it
disables. Safe to run multiple times: a second run finds no unmatched ids.
"""

import json
import os
import sqlite3
from pathlib import Path

RECIPIENTS_KEY = "audit_alert_member_ids"


def _table_exists(cursor, table: str) -> bool:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cursor.fetchone() is not None


def _clear_connections(cursor) -> int:
    """Disable and clear connections whose creator is gone. Returns how many changed."""
    cursor.execute(
        "SELECT id, name, status FROM connections WHERE authorized_by IS NOT NULL"
        " AND authorized_by NOT IN (SELECT id FROM family_members) ORDER BY created_at, id"
    )
    rows = cursor.fetchall()
    for conn_id, name, status in rows:
        if status == "enabled":
            cursor.execute("UPDATE connections SET status = 'disabled' WHERE id = ?", (conn_id,))
            print(f'✓ Disabled connection "{name}": its creator was deleted')
        cursor.execute("UPDATE connections SET authorized_by = NULL WHERE id = ?", (conn_id,))
    return len(rows)


def _clear_sign_ins(cursor) -> int:
    cursor.execute(
        "UPDATE mcp_connections SET family_member_id = NULL WHERE family_member_id IS NOT NULL"
        " AND family_member_id NOT IN (SELECT id FROM family_members)"
    )
    return cursor.rowcount


def _clear_recipients(cursor) -> int:
    """Drop ids of deleted members from the alert list. Anything else in it stays."""
    if not _table_exists(cursor, "settings"):
        return 0
    cursor.execute("SELECT value FROM settings WHERE key = ?", (RECIPIENTS_KEY,))
    row = cursor.fetchone()
    if row is None:
        return 0
    try:
        ids = json.loads(row[0] or "[]")
    except ValueError:
        return 0
    if not isinstance(ids, list):
        return 0
    cursor.execute("SELECT id FROM family_members")
    living = {member_id for (member_id,) in cursor.fetchall()}
    kept = [i for i in ids if not str(i).isdigit() or int(i) in living]
    if len(kept) == len(ids):
        return 0
    cursor.execute(
        "UPDATE settings SET value = ? WHERE key = ?", (json.dumps(kept), RECIPIENTS_KEY)
    )
    return len(ids) - len(kept)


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

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    try:
        if not _table_exists(cursor, "family_members"):
            print("✓ No family_members table yet; nothing to clear")
            return True
        connections = _clear_connections(cursor) if _table_exists(cursor, "connections") else 0
        sign_ins = _clear_sign_ins(cursor) if _table_exists(cursor, "mcp_connections") else 0
        recipients = _clear_recipients(cursor)
        conn.commit()
        if connections or sign_ins or recipients:
            print(
                f"✓ Cleared deleted members from {connections} connection(s), "
                f"{sign_ins} sign-in(s) and {recipients} alert recipient(s)"
            )
        else:
            print("✓ No deleted member is left on a connection, sign-in or alert (idempotent)")
        return True

    except sqlite3.Error as e:
        conn.rollback()
        print(f"✗ Migration failed: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    success = migrate()
    sys.exit(0 if success else 1)
