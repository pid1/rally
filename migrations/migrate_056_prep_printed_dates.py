#!/usr/bin/env python3
"""Migration 056: printed dates and yearly refresh schedules on preparedness stock.

Adds to `prep_items`:

- `expires_on`, the date printed on the stock itself;
- `refresh_months`, the months an `annual` item is replaced in, as JSON;
- `schedule_date`, what the schedule alone says. `next_refresh_date` becomes
  the earlier of it and `expires_on`, so for every existing item, none of
  which has a printed date, it is a copy of `next_refresh_date`.

`refresh_mode` also gains `annual`, and `inherit` for the location rules that
follow. The modes are a CHECK constraint, which SQLite cannot alter, so the
table is rebuilt, in **one transaction** (SQLite DDL is transactional, so a
failure part-way leaves the database as it was). Every row keeps its id, date,
mode and notes.

Safe to run multiple times: a table that already has `schedule_date` is left
alone. A table with a column this migration does not know is refused rather
than copied without it.
"""

import os
import sqlite3
from pathlib import Path

COLUMNS = {
    "id",
    "name",
    "quantity",
    "location_id",
    "notes",
    "refresh_mode",
    "refresh_interval_months",
    "next_refresh_date",
    "remind_days_before",
    "last_refreshed_on",
    "created_at",
    "updated_at",
}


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
        columns = {row[1] for row in cursor.execute("PRAGMA table_info(prep_items)")}
        if not columns:
            print("✓ Migration: prep_items does not exist yet (will be created on first run)")
            return True
        if "schedule_date" in columns:
            print("✓ Migration: prep_items already has printed dates (idempotent)")
            return True
        if columns != COLUMNS:
            print(f"✗ Migration failed: unexpected prep_items columns {columns ^ COLUMNS}")
            return False

        cursor.execute("BEGIN")
        cursor.execute("""
            CREATE TABLE prep_items_new (
                id INTEGER PRIMARY KEY,
                name VARCHAR(200) NOT NULL,
                quantity VARCHAR(50),
                location_id INTEGER,
                notes TEXT,
                refresh_mode VARCHAR(10) NOT NULL DEFAULT 'none',
                refresh_interval_months INTEGER,
                refresh_months JSON,
                expires_on VARCHAR(10),
                schedule_date VARCHAR(10),
                next_refresh_date VARCHAR(10),
                remind_days_before INTEGER,
                last_refreshed_on VARCHAR(10),
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ck_prep_item_refresh_mode
                    CHECK (refresh_mode IN ('none','date','interval','annual','inherit'))
            )
        """)
        cursor.execute("""
            INSERT INTO prep_items_new (
                id, name, quantity, location_id, notes, refresh_mode,
                refresh_interval_months, schedule_date, next_refresh_date,
                remind_days_before, last_refreshed_on, created_at, updated_at
            )
            SELECT
                id, name, quantity, location_id, notes, refresh_mode,
                refresh_interval_months, next_refresh_date, next_refresh_date,
                remind_days_before, last_refreshed_on, created_at, updated_at
            FROM prep_items
        """)
        copied = cursor.rowcount
        cursor.execute("DROP TABLE prep_items")
        cursor.execute("ALTER TABLE prep_items_new RENAME TO prep_items")
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS ix_prep_items_next_refresh_date
            ON prep_items(next_refresh_date)
        """)
        cursor.execute("COMMIT")
        print(f"✓ Migration complete: prep_items rebuilt with {copied} items unchanged")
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
