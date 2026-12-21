#!/usr/bin/env python3
"""Migration 053: Add `member_allergies.name`, for allergies outside the vocabulary.

An allergy the family types under Other ("Kiwi") is stored with `allergen` set
to `other:` and its name folded, which keeps 051's one-row-per-member-and-
allergen constraint meaning what it says, and with the name as typed in
`name`. NULL `name` is an allergen of the vocabulary, which every existing row
is.

Purely additive and writes no rows. Safe to run multiple times (idempotent).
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
        cursor.execute("PRAGMA table_info(member_allergies)")
        columns = [col[1] for col in cursor.fetchall()]
        if not columns:
            print("✓ Migration: member_allergies does not exist yet (will be created on first run)")
            return True
        if "name" in columns:
            print("✓ Migration: member_allergies.name already exists (idempotent)")
            return True

        cursor.execute("ALTER TABLE member_allergies ADD COLUMN name VARCHAR(40)")
        conn.commit()
        print("✓ Migration complete: member_allergies.name added")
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
