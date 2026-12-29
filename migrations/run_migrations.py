#!/usr/bin/env python3
"""Run all database migrations in order.

This script runs all migration files in sequence. Each migration should be idempotent.
Add new migrations by importing them here and adding to the MIGRATIONS list.

A successful run stamps the highest migration number into the database's
``PRAGMA user_version``. A database stamped higher than this code's own highest
migration has been through migrations this code has never heard of, so its
schema is unknown here: the run stops before touching it rather than crashing
part-way through a migration, or quietly reshaping a table that has moved on.
"""

import os
import sqlite3
import sys
from pathlib import Path


def _database_path():
    """Where the database is, by the rule every migration follows."""
    db_path = os.environ.get("RALLY_DB_PATH")
    if db_path:
        return Path(db_path)
    prod_path = Path("/data/rally.db")
    return prod_path if prod_path.exists() else Path(__file__).parent.parent / "rally.db"


def _schema_version():
    """The migration number the database was stamped with; None with no database."""
    db_path = _database_path()
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def _record_schema_version(version):
    """Stamp the database, if there is one yet: a first run may precede init_db."""
    db_path = _database_path()
    if not db_path.exists():
        return
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(f"PRAGMA user_version = {int(version)}")
        conn.commit()
    finally:
        conn.close()


def run_migrations():
    """Run all migrations in order."""
    # Import migrations
    try:
        from migrate_011_add_meal_reviews import migrate as migrate_011_add_meal_reviews
        from migrate_012_add_ai_settings_history import (
            migrate as migrate_012_add_ai_settings_history,
        )
        from migrate_014_configurable_nws_weather import (
            migrate as migrate_014_configurable_nws_weather,
        )
        from migrate_015_add_llm_settings_history import (
            migrate as migrate_015_add_llm_settings_history,
        )
        from migrate_016_add_stem_concept_history import (
            migrate as migrate_016_add_stem_concept_history,
        )
        from migrate_017_add_shopping_lists import (
            migrate as migrate_017_add_shopping_lists,
        )
        from migrate_018_add_sports_watchlist import (
            migrate as migrate_018_add_sports_watchlist,
        )
        from migrate_019_add_llm_max_tokens import (
            migrate as migrate_019_add_llm_max_tokens,
        )
        from migrate_020_add_native_calendaring import (
            migrate as migrate_020_add_native_calendaring,
        )
        from migrate_021_add_preparedness import (
            migrate as migrate_021_add_preparedness,
        )
        from migrate_022_add_home_location import (
            migrate as migrate_022_add_home_location,
        )
        from migrate_023_add_prep_reviews import (
            migrate as migrate_023_add_prep_reviews,
        )
        from migrate_024_add_calendar_cache import (
            migrate as migrate_024_add_calendar_cache,
        )
        from migrate_025_add_caldav_sync_tokens import (
            migrate as migrate_025_add_caldav_sync_tokens,
        )
        from migrate_026_add_shopping_sort_order import (
            migrate as migrate_026_add_shopping_sort_order,
        )
        from migrate_027_add_member_notification_prefs import (
            migrate as migrate_027_add_member_notification_prefs,
        )
        from migrate_028_add_recurring_todo_start_date import (
            migrate as migrate_028_add_recurring_todo_start_date,
        )
        from migrate_029_member_color_palette import (
            migrate as migrate_029_member_color_palette,
        )
        from migrate_030_calendar_sync_backoff import (
            migrate as migrate_030_calendar_sync_backoff,
        )
        from migrate_031_add_device_preferences import (
            migrate as migrate_031_add_device_preferences,
        )
        from migrate_032_add_event_override_calendar import (
            migrate as migrate_032_add_event_override_calendar,
        )
        from migrate_033_add_notes import migrate as migrate_033_add_notes
        from migrate_034_add_packing_lists import migrate as migrate_034_add_packing_lists
        from migrate_035_packing_list_templates import (
            migrate as migrate_035_packing_list_templates,
        )
        from migrate_036_add_bag_owners_and_nesting import (
            migrate as migrate_036_add_bag_owners_and_nesting,
        )
        from migrate_037_add_day_bag_removed_from import (
            migrate as migrate_037_add_day_bag_removed_from,
        )
        from migrate_038_remove_llm_max_tokens import (
            migrate as migrate_038_remove_llm_max_tokens,
        )
        from migrate_039_add_event_packing_lists import (
            migrate as migrate_039_add_event_packing_lists,
        )
        from migrate_040_add_meal_notes import migrate as migrate_040_add_meal_notes
        from migrate_041_add_audit_log import migrate as migrate_041_add_audit_log
        from migrate_042_named_packing_lists import (
            migrate as migrate_042_named_packing_lists,
        )
        from migrate_043_add_connections import migrate as migrate_043_add_connections
        from migrate_044_add_connection_bookings import (
            migrate as migrate_044_add_connection_bookings,
        )
        from migrate_045_add_event_reminders import migrate as migrate_045_add_event_reminders
        from migrate_046_add_occurrence_attendees import (
            migrate as migrate_046_add_occurrence_attendees,
        )
        from migrate_047_family_members_autoincrement import (
            migrate as migrate_047_family_members_autoincrement,
        )
        from migrate_048_clear_deleted_member_connections import (
            migrate as migrate_048_clear_deleted_member_connections,
        )
        from migrate_049_add_connection_acts_for import (
            migrate as migrate_049_add_connection_acts_for,
        )
        from migrate_050_add_recipes import migrate as migrate_050_add_recipes
        from migrate_051_add_member_allergies import (
            migrate as migrate_051_add_member_allergies,
        )
        from migrate_052_add_recipe_drafts import migrate as migrate_052_add_recipe_drafts
        from migrate_053_add_other_allergies import (
            migrate as migrate_053_add_other_allergies,
        )
        from migrate_054_add_recipe_start_ahead import (
            migrate as migrate_054_add_recipe_start_ahead,
        )
        from migrate_055_add_medications import migrate as migrate_055_add_medications
        from migrate_056_prep_printed_dates import (
            migrate as migrate_056_prep_printed_dates,
        )
        from migrate_057_prep_location_rules import (
            migrate as migrate_057_prep_location_rules,
        )
        from migrate_add_caldav_support import migrate as migrate_008_add_caldav_support
        from migrate_add_completed_at import migrate as migrate_013_add_completed_at
        from migrate_add_custom_recurrence import migrate as migrate_009_add_custom_recurrence
        from migrate_add_dinner_plan_assignees import (
            migrate as migrate_005_add_dinner_plan_assignees,
        )
        from migrate_add_due_date import migrate as migrate_001_add_due_date
        from migrate_add_family_members import migrate as migrate_002_add_family_members
        from migrate_add_last_generated_date import (
            migrate as migrate_007_add_last_generated_date,
        )
        from migrate_add_meal_type import migrate as migrate_010_add_meal_type
        from migrate_add_recurring_todos import migrate as migrate_004_add_recurring_todos
        from migrate_add_reminder_window import migrate as migrate_006_add_reminder_window
        from migrate_add_settings import migrate as migrate_003_add_settings
    except ImportError as e:
        print(f"✗ Failed to import migrations: {e}")
        return False

    # List of migrations to run (in order)
    migrations = [
        ("001_add_due_date", migrate_001_add_due_date),
        ("002_add_family_members", migrate_002_add_family_members),
        ("003_add_settings", migrate_003_add_settings),
        ("004_add_recurring_todos", migrate_004_add_recurring_todos),
        ("005_add_dinner_plan_assignees", migrate_005_add_dinner_plan_assignees),
        ("006_add_reminder_window", migrate_006_add_reminder_window),
        ("007_add_last_generated_date", migrate_007_add_last_generated_date),
        ("008_add_caldav_support", migrate_008_add_caldav_support),
        ("009_add_custom_recurrence", migrate_009_add_custom_recurrence),
        ("010_add_meal_type", migrate_010_add_meal_type),
        ("011_add_meal_reviews", migrate_011_add_meal_reviews),
        ("012_add_ai_settings_history", migrate_012_add_ai_settings_history),
        ("013_add_completed_at", migrate_013_add_completed_at),
        ("014_configurable_nws_weather", migrate_014_configurable_nws_weather),
        ("015_add_llm_settings_history", migrate_015_add_llm_settings_history),
        ("016_add_stem_concept_history", migrate_016_add_stem_concept_history),
        ("017_add_shopping_lists", migrate_017_add_shopping_lists),
        ("018_add_sports_watchlist", migrate_018_add_sports_watchlist),
        ("019_add_llm_max_tokens", migrate_019_add_llm_max_tokens),
        ("020_add_native_calendaring", migrate_020_add_native_calendaring),
        ("021_add_preparedness", migrate_021_add_preparedness),
        ("022_add_home_location", migrate_022_add_home_location),
        ("023_add_prep_reviews", migrate_023_add_prep_reviews),
        ("024_add_calendar_cache", migrate_024_add_calendar_cache),
        ("025_add_caldav_sync_tokens", migrate_025_add_caldav_sync_tokens),
        ("026_add_shopping_sort_order", migrate_026_add_shopping_sort_order),
        ("027_add_member_notification_prefs", migrate_027_add_member_notification_prefs),
        ("028_add_recurring_todo_start_date", migrate_028_add_recurring_todo_start_date),
        ("029_member_color_palette", migrate_029_member_color_palette),
        ("030_calendar_sync_backoff", migrate_030_calendar_sync_backoff),
        ("031_add_device_preferences", migrate_031_add_device_preferences),
        ("032_add_event_override_calendar", migrate_032_add_event_override_calendar),
        ("033_add_notes", migrate_033_add_notes),
        ("034_add_packing_lists", migrate_034_add_packing_lists),
        ("035_packing_list_templates", migrate_035_packing_list_templates),
        ("036_add_bag_owners_and_nesting", migrate_036_add_bag_owners_and_nesting),
        ("037_add_day_bag_removed_from", migrate_037_add_day_bag_removed_from),
        ("038_remove_llm_max_tokens", migrate_038_remove_llm_max_tokens),
        ("039_add_event_packing_lists", migrate_039_add_event_packing_lists),
        ("040_add_meal_notes", migrate_040_add_meal_notes),
        ("041_add_audit_log", migrate_041_add_audit_log),
        ("042_named_packing_lists", migrate_042_named_packing_lists),
        ("043_add_connections", migrate_043_add_connections),
        ("044_add_connection_bookings", migrate_044_add_connection_bookings),
        ("045_add_event_reminders", migrate_045_add_event_reminders),
        ("046_add_occurrence_attendees", migrate_046_add_occurrence_attendees),
        ("047_family_members_autoincrement", migrate_047_family_members_autoincrement),
        ("048_clear_deleted_member_connections", migrate_048_clear_deleted_member_connections),
        ("049_add_connection_acts_for", migrate_049_add_connection_acts_for),
        ("050_add_recipes", migrate_050_add_recipes),
        ("051_add_member_allergies", migrate_051_add_member_allergies),
        ("052_add_recipe_drafts", migrate_052_add_recipe_drafts),
        ("053_add_other_allergies", migrate_053_add_other_allergies),
        ("054_add_recipe_start_ahead", migrate_054_add_recipe_start_ahead),
        ("055_add_medications", migrate_055_add_medications),
        ("056_prep_printed_dates", migrate_056_prep_printed_dates),
        ("057_prep_location_rules", migrate_057_prep_location_rules),
    ]

    print("=" * 60)
    print("Running Rally database migrations...")
    print("=" * 60)

    # Not simply the last entry: the list is not in number order.
    latest = max(int(name.split("_", 1)[0]) for name, _ in migrations)
    version = _schema_version()
    if version is not None and version > latest:
        print(
            f"\n✗ This database has been through migration {version:03d}, but this "
            f"code stops at {latest:03d}."
        )
        print("  It was migrated by a newer version of Rally, so nothing was changed.")
        print("  Run the newer code, or restore a backup from before that upgrade.")
        print("\n" + "=" * 60)
        print("✗ Migrations failed")
        print("=" * 60)
        return False

    success = True
    for name, migration_func in migrations:
        print(f"\n[{name}]")
        try:
            result = migration_func()
            if result is False:
                print(f"✗ Migration {name} failed")
                success = False
                break
        except Exception as e:
            print(f"✗ Migration {name} raised exception: {e}")
            success = False
            break

    if success:
        _record_schema_version(latest)

    print("\n" + "=" * 60)
    if success:
        print("✓ All migrations completed successfully")
    else:
        print("✗ Migrations failed")
    print("=" * 60)

    return success


if __name__ == "__main__":
    success = run_migrations()
    sys.exit(0 if success else 1)
