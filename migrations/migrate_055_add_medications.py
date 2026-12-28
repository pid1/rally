#!/usr/bin/env python3
"""Migration 055: Add medications: what each member takes, who is reminded,
every recorded dose, and the reminders already sent.

Two of the unique indexes are guarantees, not tuning: the one on
`medication_doses` is what stops two people giving the same dose, and the one
on `medication_reminders` is what sends each reminder once.

Purely additive and writes no rows. Safe to run multiple times (idempotent).
"""

import os
import sqlite3
from pathlib import Path

STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS medications (
        id INTEGER NOT NULL PRIMARY KEY,
        member_ids JSON NOT NULL,
        name VARCHAR(200) NOT NULL,
        dose_amount VARCHAR(20),
        dose_unit VARCHAR(20),
        instructions TEXT,
        schedule VARCHAR(10) NOT NULL,
        times JSON NOT NULL,
        weekdays JSON,
        start_date VARCHAR(10),
        end_date VARCHAR(10),
        min_hours_between FLOAT,
        remind BOOLEAN NOT NULL,
        follow_up_minutes INTEGER,
        active BOOLEAN NOT NULL,
        settled_at DATETIME NOT NULL,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        CONSTRAINT ck_medication_schedule CHECK (schedule IN ('scheduled','as_needed'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS medication_recipients (
        id INTEGER NOT NULL PRIMARY KEY,
        medication_id INTEGER NOT NULL,
        member_id INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_medication_recipients_medication_id "
    "ON medication_recipients (medication_id)",
    "CREATE INDEX IF NOT EXISTS ix_medication_recipients_member_id "
    "ON medication_recipients (member_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_medication_recipients_unique "
    "ON medication_recipients (medication_id, member_id)",
    """
    CREATE TABLE IF NOT EXISTS medication_doses (
        id INTEGER NOT NULL PRIMARY KEY,
        medication_id INTEGER NOT NULL,
        member_id INTEGER,
        med_name VARCHAR(200),
        dose_amount VARCHAR(20),
        dose_unit VARCHAR(20),
        extra BOOLEAN NOT NULL DEFAULT 0,
        dose_date VARCHAR(10) NOT NULL,
        dose_time VARCHAR(5),
        status VARCHAR(10) NOT NULL,
        taken_at DATETIME,
        note VARCHAR(200),
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        CONSTRAINT ck_medication_dose_status CHECK (status IN ('taken','skipped','missed'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_medication_doses_medication_id "
    "ON medication_doses (medication_id)",
    "CREATE INDEX IF NOT EXISTS ix_medication_doses_dose_date ON medication_doses (dose_date)",
    "CREATE INDEX IF NOT EXISTS ix_medication_doses_member_id ON medication_doses (member_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_medication_doses_unique "
    "ON medication_doses (medication_id, dose_date, dose_time)",
    """
    CREATE TABLE IF NOT EXISTS medication_reminders (
        id INTEGER NOT NULL PRIMARY KEY,
        medication_id INTEGER NOT NULL,
        dose_date VARCHAR(10) NOT NULL,
        dose_time VARCHAR(5) NOT NULL,
        member_id INTEGER NOT NULL,
        kind VARCHAR(10) NOT NULL,
        status VARCHAR(10) NOT NULL,
        detail VARCHAR(200),
        created_at DATETIME NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_medication_reminders_medication_id "
    "ON medication_reminders (medication_id)",
    "CREATE INDEX IF NOT EXISTS ix_medication_reminders_dose_date "
    "ON medication_reminders (dose_date)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_medication_reminders_unique "
    "ON medication_reminders (medication_id, dose_date, dose_time, member_id, kind)",
)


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
        for statement in STATEMENTS:
            cursor.execute(statement)
        conn.commit()
        print("✓ Migration complete: medication tables are in place")
        return True

    except sqlite3.Error as e:
        print(f"✗ Migration failed: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    success = migrate()
    sys.exit(0 if success else 1)
