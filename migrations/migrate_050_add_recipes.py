#!/usr/bin/env python3
"""Migration 050: Add `recipes` and `dinner_plans.recipe_id`.

`recipes` is the recipe book: each recipe as it was written, with its
ingredient groups, steps and tags as JSON. It starts empty; recipes are loaded
with `python -m rally.recipe_import`.

`dinner_plans.recipe_id` links a meal to the recipe it came from. Nullable with
no foreign key, the convention of `cook_id`.

Purely additive and writes no rows: every existing meal gets `recipe_id = NULL`,
which is a free-text meal, as it was.

Safe to run multiple times (idempotent).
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
            CREATE TABLE IF NOT EXISTS recipes (
                id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
                slug VARCHAR(200) NOT NULL,
                name VARCHAR(200) NOT NULL,
                course VARCHAR(100),
                description TEXT,
                yield_text VARCHAR(200),
                ingredients JSON NOT NULL,
                steps JSON NOT NULL,
                notes TEXT,
                tags JSON NOT NULL,
                position INTEGER,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                UNIQUE (slug)
            )
        """)

        cursor.execute("PRAGMA table_info(dinner_plans)")
        columns = [col[1] for col in cursor.fetchall()]
        if not columns:
            print("✓ Migration: dinner_plans does not exist yet (will be created on first run)")
        elif "recipe_id" in columns:
            print("✓ Migration: dinner_plans.recipe_id already exists (idempotent)")
        else:
            cursor.execute("ALTER TABLE dinner_plans ADD COLUMN recipe_id INTEGER")
            print("✓ Migration complete: recipes and dinner_plans.recipe_id added")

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
