#!/usr/bin/env python3
"""Migration 057: guidance and default refresh rules on preparedness locations.

Adds `prep_locations.guidance`, `prep_items.category` and the table
`prep_location_rules`, all empty. No existing item changes: one follows a rule
only once somebody gives it a category and sets it to.

Purely additive, and safe to run multiple times.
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
        tables = {row[0] for row in cursor.execute("SELECT name FROM sqlite_master")}
        if "prep_items" not in tables:
            print("✓ Migration: prep_items does not exist yet (will be created on first run)")
            return True

        for table, column, kind in (
            ("prep_locations", "guidance", "TEXT"),
            ("prep_items", "category", "VARCHAR(10)"),
        ):
            columns = {row[1] for row in cursor.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS prep_location_rules (
                id INTEGER PRIMARY KEY,
                location_id INTEGER NOT NULL,
                category VARCHAR(10) NOT NULL,
                mode VARCHAR(10) NOT NULL,
                months JSON,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                CONSTRAINT ck_prep_location_rule_mode
                    CHECK (mode IN ('annual','printed','none'))
            )
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ix_prep_location_rules_pair
            ON prep_location_rules(location_id, category)
        """)
        conn.commit()
        print("✓ Migration complete: preparedness locations have guidance and rules")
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
