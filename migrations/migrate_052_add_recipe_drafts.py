#!/usr/bin/env python3
"""Migration 052: Add recipe drafts: `recipes.status`, `saved_to_book_at`, `origin_meal_plan_id`.

A draft is a recipe written for a meal and not saved to the recipe book yet.
`status` is `book` or `draft`; every recipe already there is in the book, so
the column is added with the database default `book` and the existing rows
read back as they were. `saved_to_book_at` is when a draft was saved;
`origin_meal_plan_id` the meal it was written for (no foreign key, the
convention of `recipe_id`).

Writes no rows beyond the backfill. Safe to run multiple times (idempotent).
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
        cursor.execute("PRAGMA table_info(recipes)")
        columns = [col[1] for col in cursor.fetchall()]
        if not columns:
            print("✓ Migration: recipes does not exist yet (will be created on first run)")
            return True
        added = []
        if "status" not in columns:
            cursor.execute(
                "ALTER TABLE recipes ADD COLUMN status VARCHAR(10) NOT NULL DEFAULT 'book'"
            )
            added.append("status")
        if "saved_to_book_at" not in columns:
            cursor.execute("ALTER TABLE recipes ADD COLUMN saved_to_book_at DATETIME")
            added.append("saved_to_book_at")
        if "origin_meal_plan_id" not in columns:
            cursor.execute("ALTER TABLE recipes ADD COLUMN origin_meal_plan_id INTEGER")
            added.append("origin_meal_plan_id")
        if added:
            print(f"✓ Migration complete: recipes.{', '.join(added)} added")
        else:
            print("✓ Migration: recipe draft columns already exist (idempotent)")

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
