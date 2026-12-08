"""Tests for static_version, timezone helpers, and the UNSET schema sentinel."""

import hashlib
import os
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

import rally.utils.timezone as tz
from rally.schemas import UNSET, TodoUpdate
from rally.utils import static_version

# --- static_version ------------------------------------------------------------


def test_static_url_changes_only_for_the_file_that_changed(tmp_path, monkeypatch):
    """Each file is versioned by its own content (#366), not by styles.css."""
    monkeypatch.setattr(static_version, "STATIC_DIR", tmp_path)
    script = tmp_path / "dialogs.js"
    stylesheet = tmp_path / "styles.css"
    script.write_bytes(b"function confirmModal() {}")
    stylesheet.write_bytes(b"body{color:red}")

    script_before = static_version.static_url("dialogs.js")
    stylesheet_before = static_version.static_url("styles.css")
    expected = hashlib.md5(b"function confirmModal() {}").hexdigest()[:12]
    assert script_before == f"/static/dialogs.js?v={expected}"

    script.write_bytes(b"function confirmModal(options) {}")
    # Move the mtime on explicitly so the test does not depend on the
    # filesystem's timestamp resolution.
    stat = script.stat()
    os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

    assert static_version.static_url("dialogs.js") != script_before
    assert static_version.static_url("styles.css") == stylesheet_before


@pytest.mark.parametrize("path", ["missing.js", "sub", "../outside.js", "/etc/hosts"])
def test_static_url_refuses_a_path_that_is_not_a_static_file(tmp_path, monkeypatch, path):
    static_dir = tmp_path / "static"
    (static_dir / "sub").mkdir(parents=True)
    (tmp_path / "outside.js").write_bytes(b"")
    monkeypatch.setattr(static_version, "STATIC_DIR", static_dir)

    with pytest.raises(FileNotFoundError):
        static_version.static_url(path)


# --- timezone ------------------------------------------------------------------


def test_ensure_utc_treats_naive_as_utc():
    assert tz.ensure_utc(datetime(2026, 1, 1, 12, 0)) == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_ensure_utc_converts_aware_to_utc():
    aware = datetime(2026, 1, 1, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata"))  # +05:30
    assert tz.ensure_utc(aware) == datetime(2026, 1, 1, 6, 30, tzinfo=UTC)


def test_now_utc_and_today_utc_follow_frozen_clock(frozen_now):
    instant = frozen_now(datetime(2026, 3, 15, 9, 30, tzinfo=UTC))
    assert tz.now_utc() == instant
    assert tz.today_utc() == date(2026, 3, 15)


def test_today_local_uses_configured_timezone(frozen_now):
    frozen_now(datetime(2026, 3, 15, 2, 0, tzinfo=UTC))
    # 02:00Z is next-day-morning in Kolkata but still the previous evening on the US west coast.
    assert tz.today_local("Asia/Kolkata") == date(2026, 3, 15)
    assert tz.today_local("America/Los_Angeles") == date(2026, 3, 14)


# --- UNSET sentinel ------------------------------------------------------------


def test_unset_distinguishes_omitted_from_explicit_null():
    assert TodoUpdate().due_date is UNSET
    assert TodoUpdate(due_date=None).due_date is None
    assert TodoUpdate(due_date="2026-01-01").due_date == "2026-01-01"
