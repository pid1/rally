#!/usr/bin/env python3
"""Migration 051: Add `member_allergies` and `family_members.dietary_notes`.

`member_allergies` holds each member's food allergies, one row per member and
allergen (`rally.allergens.ALLERGENS`), with criticality (high, low, unknown),
whether testing confirmed it, and notes. `dietary_notes` is free text on how a
member eats.

Purely additive and writes no rows: allergies are entered on the Settings
page. Safe to run multiple times (idempotent).
"""

import os
import sqlite3
from pathlib import Path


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
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS member_allergies (
                id INTEGER NOT NULL PRIMARY KEY,
                member_id INTEGER NOT NULL,
                allergen VARCHAR(30) NOT NULL,
                criticality VARCHAR(10) NOT NULL,
                verified BOOLEAN NOT NULL,
                notes TEXT,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT uq_member_allergen UNIQUE (member_id, allergen)
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS ix_member_allergies_member_id "
            "ON member_allergies (member_id)"
        )

        cursor.execute("PRAGMA table_info(family_members)")
        columns = [col[1] for col in cursor.fetchall()]
        if not columns:
            print("✓ Migration: family_members does not exist yet (will be created on first run)")
        elif "dietary_notes" in columns:
            print("✓ Migration: family_members.dietary_notes already exists (idempotent)")
        else:
            cursor.execute("ALTER TABLE family_members ADD COLUMN dietary_notes TEXT")
            print("✓ Migration complete: member_allergies and family_members.dietary_notes added")

        conn.commit()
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
