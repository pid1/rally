#!/usr/bin/env python3
"""Migration 054: Add `recipes.start_ahead` and fill it with what each recipe shows today.

The Start ahead box used to be worked out from a recipe's text on every read.
It is now a field somebody can edit, a JSON list of lines, so each existing
recipe is given exactly the lines its box showed before. The lines come from
`rally.recipes.find_ahead`, the code that used to draw the box. An empty list
is a recipe with nothing to start early.

Only a recipe with no list yet (NULL) is filled, so running it again never
touches a list somebody has edited, an emptied one included.
"""

import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rally.recipes import find_ahead  # noqa: E402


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
        if "start_ahead" not in columns:
            cursor.execute("ALTER TABLE recipes ADD COLUMN start_ahead JSON")

        rows = cursor.execute(
            "SELECT id, ingredients, steps FROM recipes WHERE start_ahead IS NULL"
        ).fetchall()
        for recipe_id, ingredients, steps in rows:
            lines = find_ahead(json.loads(ingredients or "[]"), json.loads(steps or "[]"))
            cursor.execute(
                "UPDATE recipes SET start_ahead = ? WHERE id = ?", (json.dumps(lines), recipe_id)
            )
        conn.commit()
        if rows:
            print(f"✓ Migration complete: recipes.start_ahead filled on {len(rows)} recipes")
        else:
            print("✓ Migration: recipes.start_ahead already filled (idempotent)")
        return True

    except sqlite3.Error as e:
        print(f"✗ Migration failed: {e}")
        return False
    finally:
        conn.close()


if __name__ == "__main__":
    success = migrate()
    sys.exit(0 if success else 1)
