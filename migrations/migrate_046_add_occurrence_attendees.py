#!/usr/bin/env python3
"""Migration 046: each occurrence of a repeating event can have its own attendees (#360).

An event's attendees belonged to the series alone, so `This occurrence` could
not take somebody off one Tuesday. They now work the way reminders do (#336).
In **one transaction** (SQLite DDL is transactional, so a failure part-way
leaves the database as it was), this:

- adds `event_attendees.occurrence_date` (NULL is the series' list, an
  original occurrence date is that occurrence's own);
- adds `event_overrides.own_attendees` (`NOT NULL DEFAULT 0`: every existing
  occurrence reads the series' list, so every event reads as it did);
- rebuilds `ix_event_attendees_unique` over
  `(event_id, IFNULL(occurrence_date, ''), family_member_id)`, since SQLite
  treats NULLs as distinct;
- puts the calendar's owner on every native event with no attendee who still
  exists. Such an event already showed and filtered under its calendar's
  owner, so nothing on screen moves; the owner now also gets its reminders and
  change notices. An occurrence of one that was moved to another native
  calendar showed that calendar's owner, so it gets a list of its own with
  that owner, which keeps it where it is. An event whose calendar's owner is
  gone gets nobody, and is printed.

Every event needs at least one attendee from now on. Safe to run multiple
times: the columns' presence says the schema part ran, and an event that
already has an attendee is skipped.
"""

import os
import sqlite3
from pathlib import Path

ATTENDEE_INDEX = (
    "CREATE UNIQUE INDEX ix_event_attendees_unique ON event_attendees"
    " (event_id, IFNULL(occurrence_date, ''), family_member_id)"
)


def _columns(cursor, table: str) -> set[str]:
    cursor.execute("SELECT name FROM pragma_table_info(?)", (table,))
    return {row[0] for row in cursor.fetchall()}


def _table_exists(cursor, table: str) -> bool:
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cursor.fetchone() is not None


def _index_sql(cursor, index: str) -> str:
    cursor.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (index,))
    row = cursor.fetchone()
    return (row[0] or "") if row else ""


def _add_owners(cursor) -> tuple[int, int]:
    """Put the calendar's owner on every native event with nobody on it.

    Returns how many events and how many moved occurrences got one.
    """
    cursor.execute("SELECT id FROM family_members")
    members = {row[0] for row in cursor.fetchall()}
    cursor.execute("SELECT id, family_member_id FROM calendars WHERE cal_type = 'native'")
    owners = dict(cursor.fetchall())

    cursor.execute(
        "SELECT event_id, family_member_id FROM event_attendees WHERE occurrence_date IS NULL"
    )
    attended = {event_id for event_id, member_id in cursor.fetchall() if member_id in members}

    cursor.execute("SELECT id, title, calendar_id FROM events ORDER BY id")
    events = [row for row in cursor.fetchall() if row[2] in owners and row[0] not in attended]

    has_override_calendar = "calendar_id" in _columns(cursor, "event_overrides")
    filled = moved = 0
    for event_id, title, calendar_id in events:
        owner = owners[calendar_id]
        if owner not in members:
            print(
                f"  Event {event_id} ({title!r}) has no attendees and its calendar's"
                " owner is gone, so nobody was put on it"
            )
            continue
        cursor.execute(
            "INSERT INTO event_attendees (event_id, occurrence_date, family_member_id, created_at)"
            " VALUES (?, NULL, ?, CURRENT_TIMESTAMP)",
            (event_id, owner),
        )
        filled += 1
        if not has_override_calendar:
            continue
        cursor.execute(
            "SELECT occurrence_date, calendar_id FROM event_overrides"
            " WHERE event_id = ? AND calendar_id IS NOT NULL AND calendar_id != ?"
            " AND own_attendees = 0",
            (event_id, calendar_id),
        )
        for occurrence_date, moved_to in cursor.fetchall():
            # A moved occurrence showed its new calendar's owner. One whose new
            # calendar is not a native one, or has no owner, showed the series'.
            moved_owner = owners.get(moved_to)
            if moved_owner not in members or moved_owner == owner:
                continue
            cursor.execute(
                "INSERT INTO event_attendees"
                " (event_id, occurrence_date, family_member_id, created_at)"
                " VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                (event_id, occurrence_date, moved_owner),
            )
            cursor.execute(
                "UPDATE event_overrides SET own_attendees = 1"
                " WHERE event_id = ? AND occurrence_date = ?",
                (event_id, occurrence_date),
            )
            moved += 1
    return filled, moved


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
        needed = ("events", "event_attendees", "event_overrides", "calendars", "family_members")
        if not all(_table_exists(cursor, table) for table in needed):
            print("✓ Migration: event tables do not exist yet (will be created on first run)")
            return True

        cursor.execute("BEGIN")
        changed = []

        if "occurrence_date" not in _columns(cursor, "event_attendees"):
            cursor.execute("ALTER TABLE event_attendees ADD COLUMN occurrence_date VARCHAR(10)")
            changed.append("event_attendees.occurrence_date added")
        if "own_attendees" not in _columns(cursor, "event_overrides"):
            cursor.execute(
                "ALTER TABLE event_overrides ADD COLUMN own_attendees BOOLEAN NOT NULL DEFAULT 0"
            )
            changed.append("event_overrides.own_attendees added")
        if "occurrence_date" not in _index_sql(cursor, "ix_event_attendees_unique"):
            cursor.execute("DROP INDEX IF EXISTS ix_event_attendees_unique")
            cursor.execute(ATTENDEE_INDEX)
            changed.append("ix_event_attendees_unique rebuilt")

        filled, moved = _add_owners(cursor)
        if filled:
            changed.append(f"calendar's owner put on {filled} event(s) with no attendees")
        if moved:
            changed.append(f"{moved} moved occurrence(s) kept on their calendar's owner")

        cursor.execute("COMMIT")
        if changed:
            print(f"✓ Migration complete: {'; '.join(changed)}")
        else:
            print("✓ Migration: occurrence attendees already in place (idempotent)")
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
