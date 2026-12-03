"""Calendar Search (#358): `GET /api/events/search`.

The clock is frozen at noon on Thursday, 2026-12-03 in Chicago, so "today" and
the cache window (two years back, one year ahead) are fixed.
"""

from datetime import UTC, datetime

import pytest

from rally.calendars import cache as calendar_cache
from rally.calendars.occurrence import Occurrence
from rally.models import AuditEvent, Calendar, CalendarCache

NOW = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)  # noon in Chicago


@pytest.fixture(autouse=True)
def _clock(frozen_now, local_timezone):
    local_timezone("America/Chicago")
    frozen_now(NOW)


@pytest.fixture
def family(make_member):
    return {name: make_member(name) for name in ("Mom", "Dad", "Emma", "Jake")}


@pytest.fixture
def calendars(family, make_native_calendar):
    return {name: make_native_calendar(owner=member) for name, member in family.items()}


def _search(client, search, **params):
    response = client.get("/api/events/search", params={"search": search, **params})
    assert response.status_code == 200, response.text
    return response.json()


def _titles(page):
    return [item["title"] for item in page["items"]]


def _dates(page):
    return [item["start_date"] for item in page["items"]]


# --- Matching -------------------------------------------------------------------


def test_matches_title_location_and_notes_ignoring_case(client, make_event, calendars):
    cal = calendars["Emma"]
    make_event("Dentist — Emma", start="2026-12-10T09:00", calendar=cal)
    make_event("Checkup", start="2026-12-11T09:00", location="Dr. Kim, DENTIST", calendar=cal)
    make_event(
        "Errand", start="2026-12-12T09:00", description="Pick up the dentist form", calendar=cal
    )
    make_event("Piano lesson", start="2026-12-13T16:00", calendar=cal)

    page = _search(client, "dentist")

    assert _titles(page) == ["Dentist — Emma", "Checkup", "Errand"]
    assert page["total"] == 3


def test_matches_the_exact_phrase_only(client, make_event, calendars):
    make_event("Swim meet at the Y", start="2026-12-10T09:00", calendar=calendars["Emma"])
    make_event("Meet for a swim", start="2026-12-11T09:00", calendar=calendars["Emma"])

    assert _titles(_search(client, "swim meet")) == ["Swim meet at the Y"]


def test_a_blank_search_finds_nothing(client, make_event, calendars):
    make_event("Soccer practice", start="2026-12-10T17:30", calendar=calendars["Jake"])

    for term in ("", "   "):
        page = _search(client, term)
        assert page["items"] == []
        assert page["total"] == 0
        assert page["has_more"] is False


# --- Reach ----------------------------------------------------------------------


def test_past_and_upcoming_are_listed_oldest_first(client, make_event, calendars):
    cal = calendars["Dad"]
    make_event("Dentist — Dad", start="2027-02-01T09:00", calendar=cal)
    make_event("Dentist — Dad", start="2026-03-01T09:00", calendar=cal)
    make_event("Dentist — Dad", start="2026-12-03T08:00", calendar=cal)

    assert _dates(_search(client, "dentist")) == ["2026-03-01", "2026-12-03", "2027-02-01"]


def test_a_one_time_rally_event_is_found_however_far_away(client, make_event, calendars):
    cal = calendars["Mom"]
    make_event("Book fair", start="2021-05-04T11:30", calendar=cal)
    make_event("Book fair", start="2030-05-04T11:30", calendar=cal)
    make_event("Book fair", start="2026-12-10T11:30", calendar=cal)

    page = _search(client, "book fair")

    assert _dates(page) == ["2021-05-04", "2026-12-10", "2030-05-04"]


def test_a_repeating_event_lists_each_occurrence_within_the_window(client, make_event, calendars):
    make_event(
        "Scouts",
        start="2026-12-01T19:00",
        rrule="FREQ=WEEKLY;BYDAY=TU",
        calendar=calendars["Mom"],
    )
    start_day, end_day = calendar_cache.cache_window(calendar_cache.ZoneInfo("America/Chicago"))

    dates = _dates(_search(client, "scouts", limit=200))

    assert dates[0] == "2026-12-01"
    assert dates[1] == "2026-12-08"
    # An endless series stops at the window's far edge, a year ahead.
    assert all(day < end_day.isoformat() for day in dates)
    assert dates[-1] >= "2027-11-23"


def test_a_repeating_series_older_than_the_window_is_not_found(client, make_event, calendars):
    make_event(
        "Piano lesson",
        start="2022-01-04T16:00",
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        calendar=calendars["Emma"],
    )

    assert _search(client, "piano")["total"] == 0


def _cache(db_session, calendar, occurrences, *, last_error=None):
    start_day, end_day = calendar_cache.cache_window(calendar_cache.ZoneInfo("America/Chicago"))
    db_session.add(
        CalendarCache(
            calendar_id=calendar.id,
            occurrences=[calendar_cache.occurrence_to_dict(o) for o in occurrences],
            window_start=start_day.isoformat(),
            window_end=end_day.isoformat(),
            fetched_at=NOW,
            last_error=last_error,
        )
    )
    db_session.commit()


@pytest.fixture
def school_calendar(db_session, family):
    calendar = Calendar(
        label="School",
        url="https://example.invalid/school.ics",
        family_member_id=family["Jake"].id,
        cal_type="ics",
    )
    db_session.add(calendar)
    db_session.commit()
    db_session.refresh(calendar)
    return calendar


def _external(calendar, uid, title, start, *, description=""):
    return Occurrence(
        uid=uid,
        source="ics",
        title=title,
        start=start,
        end=start.replace(hour=start.hour + 1),
        start_local_date=start.date().isoformat(),
        end_local_date=start.date().isoformat(),
        all_day=False,
        description=description,
        calendar_id=calendar.id,
        calendar_label="School",
        member="Jake",
        attendees=("Jake",),
    )


def test_external_events_come_from_the_cache(client, db_session, school_calendar, mock_requests):
    _cache(
        db_session,
        school_calendar,
        [
            _external(school_calendar, "a", "Swim meet", datetime(2025, 4, 12, 14, tzinfo=UTC)),
            _external(school_calendar, "b", "Picture day", datetime(2026, 12, 8, 14, tzinfo=UTC)),
        ],
    )

    page = _search(client, "swim")

    assert _titles(page) == ["Swim meet"]
    assert page["items"][0]["source"] == "ics"
    assert not mock_requests.calls, "a search must never reach the network"


def test_html_notes_match_their_words_not_their_markup(client, db_session, school_calendar):
    notes = '<p>Bring <strong>goggles</strong>. <a href="https://example.invalid">Map</a></p>'
    _cache(
        db_session,
        school_calendar,
        [
            _external(
                school_calendar,
                "a",
                "Swim meet",
                datetime(2026, 12, 12, 14, tzinfo=UTC),
                description=notes,
            )
        ],
    )

    assert _titles(_search(client, "bring goggles")) == ["Swim meet"]
    assert _search(client, "strong")["total"] == 0
    assert _search(client, "href")["total"] == 0


def test_a_tag_typed_into_a_rally_event_is_searchable_as_typed(client, make_event, calendars):
    make_event(
        "Book fair",
        start="2026-12-10T11:30",
        description="Bring <b>cash</b>",
        calendar=calendars["Mom"],
    )

    assert _search(client, "<b>cash")["total"] == 1


def test_failing_feeds_are_named(client, db_session, school_calendar):
    _cache(db_session, school_calendar, [], last_error="boom")

    assert _search(client, "anything")["failures"] == ["School"]


# --- Filters and paging -----------------------------------------------------------


def test_member_filter_is_or_over_attendees(client, make_event, calendars, family):
    make_event(
        "Soccer practice",
        start="2026-12-10T17:30",
        calendar=calendars["Jake"],
        attendees=[family["Jake"]],
    )
    make_event(
        "Soccer game",
        start="2026-12-12T10:00",
        calendar=calendars["Emma"],
        attendees=[family["Emma"]],
    )
    make_event(
        "Soccer party",
        start="2026-12-13T10:00",
        calendar=calendars["Mom"],
        attendees=[family["Mom"]],
    )

    assert _titles(_search(client, "soccer", member=["Jake", "Emma"])) == [
        "Soccer practice",
        "Soccer game",
    ]


def test_past_and_upcoming_split_by_date(client, make_event, calendars):
    cal = calendars["Dad"]
    make_event("Call the plumber", start="2026-12-02T10:00", calendar=cal)
    # Earlier today and already over: still Upcoming, the archives' boundary.
    make_event("Call the plumber", start="2026-12-03T08:00", end="2026-12-03T08:30", calendar=cal)
    make_event("Call the plumber", start="2026-12-04T10:00", calendar=cal)

    assert _dates(_search(client, "plumber", when="past")) == ["2026-12-02"]
    assert _dates(_search(client, "plumber", when="upcoming")) == ["2026-12-03", "2026-12-04"]


def test_an_event_still_going_today_is_upcoming(client, make_event, calendars):
    """Past means over before today: an event that started earlier and runs
    through today is Upcoming, though its row sits under the day it started."""
    cal = calendars["Dad"]
    make_event("Camping trip", start="2026-12-01", end="2026-12-03", all_day=True, calendar=cal)
    make_event("Camping trip", start="2026-11-28", end="2026-12-02", all_day=True, calendar=cal)

    assert _dates(_search(client, "camping", when="upcoming")) == ["2026-12-01"]
    assert _dates(_search(client, "camping", when="past")) == ["2026-11-28"]


def test_an_unknown_when_is_refused(client):
    response = client.get("/api/events/search", params={"search": "x", "when": "soon"})
    assert response.status_code == 422


def test_pages_by_limit_and_offset_and_counts_what_the_filters_leave(client, make_event, calendars):
    cal = calendars["Emma"]
    for day in range(1, 6):
        make_event("Piano lesson", start=f"2026-12-{day:02d}T16:00", calendar=cal)

    first = _search(client, "piano", limit=2)
    rest = _search(client, "piano", limit=2, offset=4)
    upcoming = _search(client, "piano", when="upcoming", limit=2)

    assert _dates(first) == ["2026-12-01", "2026-12-02"]
    assert first["has_more"] is True
    assert first["total"] == 5
    assert _dates(rest) == ["2026-12-05"]
    assert rest["has_more"] is False
    assert upcoming["total"] == 3


def test_a_result_carries_what_the_detail_view_reads(client, make_event, calendars, family):
    make_event(
        "Camping trip",
        start="2026-12-09",
        end="2026-12-11",
        all_day=True,
        location="Beavers Bend",
        calendar=calendars["Dad"],
        attendees=[family["Dad"], family["Jake"]],
    )

    [item] = _search(client, "camping")["items"]

    assert item["when_display"]
    assert item["editable"] is True
    assert item["attendees"] == ["Dad", "Jake"]
    assert "packing_lists" in item
    assert "reminders_display" in item


# --- Audit ----------------------------------------------------------------------


def test_a_search_is_audited(client, db_session, make_event, calendars):
    make_event("Book fair", start="2026-12-10T11:30", calendar=calendars["Mom"])

    response = client.get("/api/events/search", params={"search": "book"})

    db_session.expire_all()
    rows = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.request_id == response.headers["x-request-id"])
        .all()
    )
    assert rows, "a search must leave an audit event"
    assert any(row.action.endswith(".read") for row in rows)
