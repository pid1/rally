#!/usr/bin/env python3
"""Migration 049: say which household member each connection acts for (#378).

Adds two nullable columns to `connections`, without a foreign key (the
convention of `event_overrides.calendar_id`, migration 032):

- `acts_for`: the `family_members.id` the connection works for, or NULL for
  `Everyone`. When a request through the connection names nobody, Rally puts
  events on that member's calendar, assigns tasks to them and checks their
  free time;
- `calendar_id`: the Rally calendar its new events and bookings go on, or
  NULL for the default.

Then copies `authorized_by` into `acts_for` on every connection where it names
a member who still exists. Every other connection, meaning the legacy `/mcp`
connection, an OAuth connection nobody has signed in to yet, and one whose
`authorized_by` matches no family member, stays NULL (`Everyone`), which keeps
today's household-wide behavior. `calendar_id` stays NULL everywhere.

**This changes how live connections behave on upgrade:** a connection copied
from `authorized_by` starts applying the defaults at once (an unassigned task
made through Dad's Claude connection goes to Dad).

In **one transaction** with the `ALTER TABLE`s (SQLite DDL is transactional),
so a second run sees the columns and stops. Writes through `sqlite3`: no audit
event and no alert.
"""

import os
import sqlite3
from pathlib import Path


def _table_exists(cursor, table: str) -> bool:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cursor.fetchone() is not None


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
        if not _table_exists(cursor, "connections"):
            print("✓ No connections table yet; it will be created with acts_for")
            return True

        cursor.execute("PRAGMA table_info(connections)")
        columns = {col[1] for col in cursor.fetchall()}
        if "acts_for" in columns:
            print("✓ Migration: connections.acts_for already exists (idempotent)")
            return True

        print("  Applying migration...")
        cursor.execute("BEGIN")
        cursor.execute("ALTER TABLE connections ADD COLUMN acts_for INTEGER")
        if "calendar_id" not in columns:
            cursor.execute("ALTER TABLE connections ADD COLUMN calendar_id INTEGER")
        copied = 0
        if _table_exists(cursor, "family_members"):
            cursor.execute(
                "UPDATE connections SET acts_for = authorized_by"
                " WHERE authorized_by IS NOT NULL AND legacy = 0"
                " AND authorized_by IN (SELECT id FROM family_members)"
            )
            copied = cursor.rowcount
        cursor.execute("COMMIT")
        print(
            "✓ Migration complete: connections.acts_for and connections.calendar_id added; "
            f"{copied} connection(s) now act for the member who set them up, "
            "the rest for Everyone"
        )
        return True

    except sqlite3.Error as e:
        if conn.in_transaction:
            conn.rollback()
        print(f"✗ Migration failed: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    success = migrate()
    sys.exit(0 if success else 1)
