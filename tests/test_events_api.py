"""Tests for the events API: CRUD, the three-scope edit matrix, and filtering.

The scope matrix is the part that matters most. Editing one occurrence of a
series is the interaction calendars get wrong, and getting it wrong loses data
— so every cell of edit/delete × this/following/all has a test, plus the two
rules that are easy to assume and easy to break: "all" keeps overrides, and the
split point is a date rather than an index.
"""

from datetime import datetime

import pytest

pytestmark = pytest.mark.usefixtures("local_timezone")


@pytest.fixture(autouse=True)
def _tz(local_timezone):
    local_timezone("America/Chicago")


def _create(client, **overrides):
    payload = {"title": "Dentist", "start": "2026-08-11T09:00"}
    # Only supply the default end when the caller left the default start alone;
    # otherwise the two disagree and the API rightly rejects the pair.
    if "start" not in overrides and "end" not in overrides:
        payload["end"] = "2026-08-11T10:00"
    payload.update(overrides)
    response = client.post("/api/events", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _occurrences(client, start="2026-08-01", end="2026-09-01", **params):
    response = client.get("/api/events", params={"start": start, "end": end, **params})
    assert response.status_code == 200, response.text
    return response.json()["occurrences"]


# --- Create --------------------------------------------------------------------


def test_create_event_returns_local_times_and_creates_a_calendar(client):
    event = _create(client)
    assert event["start"] == "2026-08-11T09:00"
    assert event["end"] == "2026-08-11T10:00"
    assert event["start_date"] == "2026-08-11"
    assert event["tzid"] == "America/Chicago"
    assert event["uid"].startswith("rally-")
    # A fresh install has no native calendar; one is created on demand rather
    # than failing the first event the family tries to add.
    assert event["calendar_id"]


def test_create_all_day_event_keeps_the_inclusive_last_day(client):
    event = _create(
        client, all_day=True, start="2026-08-14", end="2026-08-16", title="Camping trip"
    )
    assert event["all_day"] is True
    assert event["start_date"] == "2026-08-14"
    assert event["end_date"] == "2026-08-16"

    occurrence = [o for o in _occurrences(client) if o["title"] == "Camping trip"][0]
    assert occurrence["dates"] == ["2026-08-14", "2026-08-15", "2026-08-16"]


def test_create_with_attendees(client, make_member):
    emma = make_member("Emma")
    jon = make_member("Jon")
    event = _create(client, attendee_ids=[emma.id, jon.id])
    assert sorted(event["attendee_ids"]) == sorted([emma.id, jon.id])


def test_create_ignores_attendee_ids_that_are_not_family_members(client, make_member):
    """SQLite does not enforce the reference, so a bad id would be invisible."""
    emma = make_member("Emma")
    event = _create(client, attendee_ids=[emma.id, 9999])
    assert event["attendee_ids"] == [emma.id]


def test_create_rejects_an_invalid_recurrence_rule(client):
    response = client.post(
        "/api/events",
        json={"title": "Bad", "start": "2026-08-11T09:00", "rrule": "FREQ=SOMETIMES"},
    )
    assert response.status_code == 422


def test_create_rejects_an_end_before_the_start(client):
    response = client.post(
        "/api/events",
        json={"title": "Backwards", "start": "2026-08-11T10:00", "end": "2026-08-11T09:00"},
    )
    assert response.status_code == 422


def test_create_rejects_an_unknown_calendar(client):
    response = client.post(
        "/api/events", json={"title": "X", "start": "2026-08-11T09:00", "calendar_id": 999}
    )
    assert response.status_code == 422


# --- Read ----------------------------------------------------------------------


def test_list_occurrences_expands_a_series(client):
    _create(client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3")
    dates = [o["start_date"] for o in _occurrences(client)]
    assert dates == ["2026-08-04", "2026-08-11", "2026-08-18"]


def test_list_occurrences_filters_by_member(client, make_member):
    emma = make_member("Emma")
    jon = make_member("Jon")
    _create(client, title="Piano", attendee_ids=[emma.id])
    _create(client, title="Standup", start="2026-08-12T09:00", attendee_ids=[jon.id])

    assert [o["title"] for o in _occurrences(client, member="Emma")] == ["Piano"]
    # No selection is the unfiltered state, matching the /todo assignee chips.
    assert len(_occurrences(client)) == 2


def test_list_occurrences_rejects_an_oversized_window(client):
    response = client.get("/api/events", params={"start": "2026-01-01", "end": "2030-01-01"})
    assert response.status_code == 422


def test_list_occurrences_rejects_malformed_dates(client):
    assert client.get("/api/events", params={"start": "last tuesday"}).status_code == 422


def test_get_event_returns_the_series_not_an_occurrence(client):
    created = _create(client, rrule="FREQ=WEEKLY;BYDAY=TU")
    event = client.get(f"/api/events/{created['id']}").json()
    assert event["rrule"] == "FREQ=WEEKLY;BYDAY=TU"
    assert event["overrides"] == []


def test_get_missing_event_is_404(client):
    assert client.get("/api/events/404").status_code == 404


def test_event_occurrences_endpoint_lists_one_series(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=2"
    )
    response = client.get(
        f"/api/events/{created['id']}/occurrences",
        params={"start": "2026-08-01", "end": "2026-09-01"},
    )
    assert [o["start_date"] for o in response.json()] == ["2026-08-04", "2026-08-11"]


def test_event_occurrences_carry_attendees_and_the_calendar(client, make_member):
    """#368: Calendar Search reads an event's own occurrences back after a save
    to tell whether a Who chip hides it, so each says who is on it, as the
    calendar's occurrences do. An occurrence's own list is its own."""
    emma = make_member("Emma")
    jake = make_member("Jake")
    created = _create(
        client,
        title="Scouts",
        start="2026-08-04T19:00",
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=2",
        attendee_ids=[emma.id],
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
        json={"attendee_ids": [jake.id]},
    )
    response = client.get(
        f"/api/events/{created['id']}/occurrences",
        params={"start": "2026-08-01", "end": "2026-09-01"},
    )
    occurrences = response.json()
    assert [o["attendees"] for o in occurrences] == [["Emma"], ["Jake"]]
    assert [o["attendees_own"] for o in occurrences] == [False, True]
    assert all(o["calendar_label"] for o in occurrences)


# --- Update: scope = all -------------------------------------------------------


def test_update_all_changes_the_series(client):
    created = _create(client, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3")
    response = client.put(f"/api/events/{created['id']}", json={"title": "Orthodontist"})
    assert response.status_code == 200
    assert {o["title"] for o in _occurrences(client)} == {"Orthodontist"}


def test_update_all_keeps_an_existing_override(client):
    """Correcting a title must not snap a moved occurrence back into line."""
    created = _create(
        client, title="Soccer", start="2026-08-04T09:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3"
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
        json={"start": "2026-08-13T09:00", "end": "2026-08-13T10:00"},
    )
    client.put(f"/api/events/{created['id']}", json={"title": "Soccer practice"})

    moved = [o for o in _occurrences(client) if o["occurrence_date"] == "2026-08-11"][0]
    assert moved["start_date"] == "2026-08-13"  # still moved
    assert moved["title"] == "Soccer practice"  # and renamed


def test_update_clears_a_field_with_null_but_leaves_omitted_fields_alone(client):
    created = _create(client, description="bring paperwork", location="Dr. Kim")
    client.put(f"/api/events/{created['id']}", json={"description": None})
    event = client.get(f"/api/events/{created['id']}").json()
    assert event["description"] is None
    assert event["location"] == "Dr. Kim"


def test_update_can_remove_a_recurrence(client):
    created = _create(client, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3")
    client.put(f"/api/events/{created['id']}", json={"rrule": None})
    assert len(_occurrences(client)) == 1


# --- Update: scope = this ------------------------------------------------------


def test_update_this_writes_an_override_and_leaves_the_series(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3"
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
        json={"title": "Scouts (camp planning)"},
    )
    titles = {o["occurrence_date"]: o["title"] for o in _occurrences(client)}
    assert titles == {
        "2026-08-04": "Scouts",
        "2026-08-11": "Scouts (camp planning)",
        "2026-08-18": "Scouts",
    }


def test_update_this_requires_an_occurrence_date(client):
    created = _create(client, rrule="FREQ=WEEKLY;BYDAY=TU")
    response = client.put(f"/api/events/{created['id']}", params={"scope": "this"}, json={})
    assert response.status_code == 422


def test_scoped_update_rejects_a_non_recurring_event(client):
    created = _create(client)
    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
        json={"title": "X"},
    )
    assert response.status_code == 422


# --- Update: scope = following -------------------------------------------------


def test_update_following_splits_the_series(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5"
    )
    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"title": "Scouts (new hall)"},
    )
    assert response.status_code == 200
    assert response.json()["id"] != created["id"]  # A new series carries the tail

    titles = {o["occurrence_date"]: o["title"] for o in _occurrences(client)}
    assert titles["2026-08-04"] == "Scouts"
    assert titles["2026-08-11"] == "Scouts"
    assert titles["2026-08-18"] == "Scouts (new hall)"
    assert titles["2026-08-25"] == "Scouts (new hall)"


def test_split_point_is_a_date_not_an_occurrence_index(client):
    """Cancelling an earlier occurrence must not shift where the split lands."""
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5"
    )
    client.delete(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"title": "Scouts (new hall)"},
    )
    titles = {o["occurrence_date"]: o["title"] for o in _occurrences(client)}
    assert "2026-08-11" not in titles  # still cancelled
    assert titles["2026-08-04"] == "Scouts"
    assert titles["2026-08-18"] == "Scouts (new hall)"


def test_split_carries_attendees_forward(client, make_member):
    emma = make_member("Emma")
    created = _create(
        client,
        title="Scouts",
        start="2026-08-04T19:00",
        rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        attendee_ids=[emma.id],
    )
    tail = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"title": "Scouts (new hall)"},
    ).json()
    assert tail["attendee_ids"] == [emma.id]


def test_split_moves_only_the_overrides_at_or_after_the_split(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5"
    )
    for occurrence_date in ("2026-08-11", "2026-08-25"):
        client.put(
            f"/api/events/{created['id']}",
            params={"scope": "this", "occurrence_date": occurrence_date},
            json={"title": f"Special {occurrence_date}"},
        )

    tail = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"title": "Scouts (new hall)"},
    ).json()

    head = client.get(f"/api/events/{created['id']}").json()
    assert [o["occurrence_date"] for o in head["overrides"]] == ["2026-08-11"]
    assert [o["occurrence_date"] for o in tail["overrides"]] == ["2026-08-25"]


# --- Recurrence is only rewritten when the caller says so ----------------------


def test_update_without_rrule_keeps_the_bound_a_split_created(client):
    """A `following` split writes `UNTIL`; a later unrelated edit must keep it.

    This is the API half of the round-trip defect: the client used to send a
    recompiled rule on every save, so changing a location un-ended a season and
    left both halves of a split series expanding over the same dates.
    """
    created = _create(
        client, title="Soccer", start="2026-09-05T09:00", rrule="FREQ=WEEKLY;BYDAY=SA"
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-11-21"},
        json={"location": "South field"},
    )
    truncated = client.get(f"/api/events/{created['id']}").json()
    assert "UNTIL=" in truncated["rrule"]
    assert truncated["series_end_date"] == "2026-11-20"

    # An edit that says nothing about recurrence must leave it alone.
    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "all"},
        json={"location": "West field"},
    )
    assert response.status_code == 200

    after = client.get(f"/api/events/{created['id']}").json()
    assert after["location"] == "West field"
    assert after["rrule"] == truncated["rrule"]
    assert after["series_end_date"] == "2026-11-20"


def test_a_bounded_series_stops_and_does_not_double_up_with_its_split(client):
    """The consequence the bound protects: no date is produced by both halves."""
    created = _create(
        client, title="Soccer", start="2026-09-05T09:00", rrule="FREQ=WEEKLY;BYDAY=SA"
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-11-21"},
        json={"location": "South field"},
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "all"},
        json={"location": "West field"},
    )

    dates = [o["occurrence_date"] for o in _occurrences(client, "2026-11-01", "2026-12-31")]
    assert len(dates) == len(set(dates)), f"an occurrence is generated twice: {sorted(dates)}"
    assert "2026-11-21" in dates


def test_update_with_an_explicit_rrule_still_replaces_the_rule(client):
    """Omitting the key means "leave alone"; sending one must still take effect."""
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU"
    )
    client.put(
        f"/api/events/{created['id']}",
        json={"rrule": "FREQ=MONTHLY;BYMONTHDAY=4"},
    )
    assert client.get(f"/api/events/{created['id']}").json()["rrule"] == "FREQ=MONTHLY;BYMONTHDAY=4"


def test_update_with_a_null_rrule_clears_the_recurrence(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU"
    )
    client.put(f"/api/events/{created['id']}", json={"rrule": None})

    after = client.get(f"/api/events/{created['id']}").json()
    assert after["rrule"] is None
    assert after["series_end_date"] is None


# --- A recurrence that can never fire -----------------------------------------


def test_an_end_date_before_the_start_is_rejected(client, frozen_now):
    """The reachable contradiction: the form offers both fields independently."""
    frozen_now(datetime(2026, 7, 22, 12, 0))
    response = client.post(
        "/api/events",
        json={
            "title": "Soccer",
            "start": "2026-09-05T09:00",
            "end": "2026-09-05T10:30",
            "rrule": "FREQ=WEEKLY;BYDAY=SA;UNTIL=20260801T235959Z",
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "This repeat ends on Saturday, Aug 1, before the event starts on Saturday, Sep 5."
    )


def test_a_zero_count_is_rejected(client):
    response = client.post(
        "/api/events",
        json={
            "title": "Soccer",
            "start": "2026-09-05T09:00",
            "end": "2026-09-05T10:30",
            "rrule": "FREQ=WEEKLY;BYDAY=SA;COUNT=0",
        },
    )
    assert response.status_code == 422


def test_a_bound_that_excludes_every_matching_day_is_still_accepted(client):
    """`BYMONTHDAY=31` bounded inside a 30-day month is odd, but not rejected.

    It is tempting to call this "produces no events" and refuse it. Two reasons
    not to. The expander always emits ``DTSTART`` whatever the rule says, so the
    series does produce an occurrence — the event itself. And the user may well
    mean it. Guessing at intent is how a validator starts refusing valid work.
    """
    response = client.post(
        "/api/events",
        json={
            "title": "Rent",
            "start": "2026-09-01T09:00",
            "end": "2026-09-01T10:00",
            "rrule": "FREQ=MONTHLY;BYMONTHDAY=31;UNTIL=20260930T235959Z",
        },
    )
    assert response.status_code == 201


def test_the_same_rule_bounded_past_a_long_month_is_accepted(client):
    """The counterpart: identical rule, a bound that reaches a 31st, so it fires."""
    response = client.post(
        "/api/events",
        json={
            "title": "Rent",
            "start": "2026-09-01T09:00",
            "end": "2026-09-01T10:00",
            "rrule": "FREQ=MONTHLY;BYMONTHDAY=31;UNTIL=20261031T235959Z",
        },
    )
    assert response.status_code == 201


def test_a_rejected_update_leaves_the_stored_rule_untouched(client):
    created = _create(
        client, title="Soccer", start="2026-09-05T09:00", rrule="FREQ=WEEKLY;BYDAY=SA"
    )
    response = client.put(
        f"/api/events/{created['id']}",
        json={"rrule": "FREQ=WEEKLY;BYDAY=SA;UNTIL=20260801T235959Z"},
    )
    assert response.status_code == 422

    after = client.get(f"/api/events/{created['id']}").json()
    assert after["rrule"] == "FREQ=WEEKLY;BYDAY=SA"
    assert after["series_end_date"] is None


@pytest.mark.parametrize(
    "rrule",
    [
        "FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR",
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU,TH",
        "FREQ=MONTHLY;BYMONTHDAY=-1",
        "FREQ=MONTHLY;BYDAY=1SU",
        "FREQ=YEARLY;INTERVAL=2",
        "FREQ=WEEKLY;BYDAY=SA;COUNT=8",
        "FREQ=WEEKLY;BYDAY=SA;UNTIL=20271120T235959Z",
        # Unbounded and infrequent: one occurrence inside the horizon is enough.
        "FREQ=YEARLY;INTERVAL=5",
    ],
)
def test_every_rule_the_form_can_build_is_accepted(client, rrule):
    """The check must not reject anything the custom controls can produce."""
    response = client.post(
        "/api/events",
        json={
            "title": "Anything",
            "start": "2026-09-01T09:00",
            "end": "2026-09-01T10:00",
            "rrule": rrule,
        },
    )
    assert response.status_code == 201, response.text


# --- Delete --------------------------------------------------------------------


def test_delete_this_cancels_one_occurrence(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3"
    )
    response = client.delete(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-11"},
    )
    assert response.status_code == 204
    assert [o["occurrence_date"] for o in _occurrences(client)] == ["2026-08-04", "2026-08-18"]


def test_delete_following_truncates_the_series(client):
    created = _create(
        client, title="Scouts", start="2026-08-04T19:00", rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=5"
    )
    client.delete(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
    )
    assert [o["occurrence_date"] for o in _occurrences(client)] == ["2026-08-04", "2026-08-11"]


def test_delete_all_removes_the_event_and_its_rows(client, db_session, make_member):
    from rally.models import EventAttendee, EventOverride

    emma = make_member("Emma")
    created = _create(client, rrule="FREQ=WEEKLY;BYDAY=TU;COUNT=3", attendee_ids=[emma.id])
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-18"},
        json={"title": "One-off"},
    )

    assert client.delete(f"/api/events/{created['id']}").status_code == 204
    assert _occurrences(client) == []
    # The cascade is explicit because SQLite does not enforce the references.
    assert db_session.query(EventAttendee).filter_by(event_id=created["id"]).count() == 0
    assert db_session.query(EventOverride).filter_by(event_id=created["id"]).count() == 0


def test_delete_missing_event_is_404(client):
    assert client.delete("/api/events/404").status_code == 404


# --- Native calendars in the Settings CRUD -------------------------------------


def test_deleting_a_native_calendar_takes_its_events_with_it(client, db_session):
    from rally.models import Event

    created = _create(client)
    calendar_id = created["calendar_id"]

    assert client.delete(f"/api/calendars/{calendar_id}").status_code == 204
    assert db_session.query(Event).count() == 0


def test_native_calendar_connection_test_reports_an_event_count(client):
    created = _create(client)
    response = client.post(f"/api/calendars/{created['calendar_id']}/test")
    assert response.json() == {"success": True, "message": "Rally calendar with 1 event(s)"}


def test_adding_a_family_member_gives_them_a_calendar(client, db_session):
    from rally.models import Calendar

    client.post("/api/family", json={"name": "Theo"})
    calendars = db_session.query(Calendar).filter(Calendar.cal_type == "native").all()
    assert [c.label for c in calendars] == ["Theo's Calendar"]


# --- Choosing whose calendar an event goes on ----------------------------------
#
# The API always accepted `calendar_id`; nothing asked for it, so every event
# landed on the lowest-id native calendar. These cover the field now that the
# modal sends it, and the validation that stops a bad id from filing an event
# somewhere no view will ever look.
#
# Every test here builds **two** calendars and names the series' one explicitly.
# Letting the series fall back to the default makes the source and the target
# the same calendar, and a move that goes nowhere passes every assertion about
# where it arrived.


@pytest.fixture
def two_calendars(make_member, make_native_calendar):
    """A calendar to move an event off, and one to move it onto."""
    dad = make_member("Dad", color="#315277")
    maya = make_member("Maya", color="#3b8c61")
    return {
        "dad": dad,
        "maya": maya,
        "from": make_native_calendar(owner=dad, label="Dad's Calendar"),
        "to": make_native_calendar(owner=maya, label="Maya's Calendar"),
    }


def test_create_honors_the_chosen_calendar(client, two_calendars):
    event = _create(client, calendar_id=two_calendars["to"].id, title="Soccer practice")

    assert event["calendar_id"] == two_calendars["to"].id
    occurrence = _occurrences(client)[0]
    assert occurrence["member"] == "Maya"
    assert occurrence["calendar_label"] == "Maya's Calendar"


def test_create_without_a_calendar_still_falls_back(client, two_calendars):
    """Omitting the field is not an error — only sending a bad one is."""
    event = _create(client)
    assert event["calendar_id"] == two_calendars["from"].id


def test_create_rejects_a_calendar_that_is_not_native(client, db_session, make_member):
    from rally.models import Calendar

    feed = Calendar(
        label="Work ICS", url="https://example.com/f.ics", family_member_id=make_member("Dad").id
    )
    db_session.add(feed)
    db_session.commit()

    response = client.post(
        "/api/events",
        json={"title": "Standup", "start": "2026-08-11T09:00", "calendar_id": feed.id},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Unknown native calendar"


def test_update_rejects_a_calendar_that_is_not_native(client, db_session, two_calendars):
    """The gap this closes: an event on an external calendar renders nowhere.

    ``collect_native`` expands only calendars with ``cal_type='native'``, so
    the row survives, still loads in the edit form, and appears on no grid and
    under no filter — behind a successful save.
    """
    from rally.models import Calendar

    created = _create(client, calendar_id=two_calendars["from"].id)
    feed = Calendar(
        label="Work ICS", url="https://example.com/f.ics", family_member_id=two_calendars["dad"].id
    )
    db_session.add(feed)
    db_session.commit()

    response = client.put(f"/api/events/{created['id']}", json={"calendar_id": feed.id})
    assert response.status_code == 422
    assert _occurrences(client)[0]["calendar_id"] == two_calendars["from"].id


def test_update_rejects_an_unknown_calendar(client, two_calendars):
    created = _create(client, calendar_id=two_calendars["from"].id)
    assert client.put(f"/api/events/{created['id']}", json={"calendar_id": 9999}).status_code == 422


def test_moving_a_series_recolors_every_occurrence(client, two_calendars):
    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        rrule="FREQ=WEEKLY;BYDAY=TU",
        title="Soccer practice",
    )
    assert {o["member"] for o in _occurrences(client)} == {"Dad"}

    response = client.put(
        f"/api/events/{created['id']}", json={"calendar_id": two_calendars["to"].id}
    )
    assert response.status_code == 200

    occurrences = _occurrences(client)
    assert len(occurrences) > 1
    assert {o["member"] for o in occurrences} == {"Maya"}
    assert {o["member_color"] for o in occurrences} == {"#3b8c61"}


def test_following_scope_moves_only_the_tail(client, two_calendars):
    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        start="2026-08-04T17:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
        title="Soccer practice",
    )

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"calendar_id": two_calendars["to"].id},
    )
    assert response.status_code == 200

    by_date = {o["start_date"]: o for o in _occurrences(client)}
    assert by_date["2026-08-11"]["calendar_id"] == two_calendars["from"].id
    assert by_date["2026-08-11"]["member"] == "Dad"
    assert by_date["2026-08-18"]["calendar_id"] == two_calendars["to"].id
    assert by_date["2026-08-18"]["member"] == "Maya"


def test_following_scope_rejects_a_bad_calendar_before_splitting(client, db_session, two_calendars):
    from rally.models import Event

    created = _create(client, calendar_id=two_calendars["from"].id, rrule="FREQ=WEEKLY;BYDAY=TU")

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
        json={"calendar_id": 9999},
    )
    assert response.status_code == 422
    # The split must not have happened: a refused edit leaves one series, not two.
    assert db_session.query(Event).count() == 1


def test_this_scope_moves_one_occurrence_only(client, two_calendars):
    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        start="2026-08-04T17:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
        title="Soccer practice",
    )

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-18"},
        json={"calendar_id": two_calendars["to"].id},
    )
    assert response.status_code == 200

    by_date = {o["start_date"]: o for o in _occurrences(client)}
    assert by_date["2026-08-18"]["calendar_id"] == two_calendars["to"].id
    assert by_date["2026-08-18"]["member"] == "Maya"
    assert by_date["2026-08-18"]["member_color"] == "#3b8c61"
    assert by_date["2026-08-18"]["calendar_label"] == "Maya's Calendar"
    # Every other Tuesday is untouched.
    for other in ("2026-08-11", "2026-08-25"):
        assert by_date[other]["calendar_id"] == two_calendars["from"].id
        assert by_date[other]["member"] == "Dad"


def test_this_scope_moving_back_to_the_series_calendar_clears_the_override(
    client, db_session, two_calendars
):
    """NULL has to keep meaning "inherit", or a later series move leaves it behind."""
    from rally.models import EventOverride

    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        start="2026-08-04T17:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
    )

    for calendar_id in (two_calendars["to"].id, two_calendars["from"].id):
        client.put(
            f"/api/events/{created['id']}",
            params={"scope": "this", "occurrence_date": "2026-08-18"},
            json={"calendar_id": calendar_id},
        )

    override = db_session.query(EventOverride).filter_by(occurrence_date="2026-08-18").one()
    assert override.calendar_id is None
    assert _occurrences(client)[0]["member"] == "Dad"


def test_a_moved_occurrence_answers_to_its_new_owners_filter(client, db_session, two_calendars):
    """The filter matches on attendees, and an unattended event's attendee is its owner."""
    from rally.models import EventAttendee

    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        start="2026-08-04T17:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
        title="Soccer practice",
    )
    # An event is created with its owner on it (#360); only deleting a member
    # can leave one with nobody (#361), which is when the owner is the fallback.
    db_session.query(EventAttendee).filter_by(event_id=created["id"]).delete()
    db_session.commit()

    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-18"},
        json={"calendar_id": two_calendars["to"].id},
    )

    assert [o["start_date"] for o in _occurrences(client, member="Maya")] == ["2026-08-18"]
    dads = [o["start_date"] for o in _occurrences(client, member="Dad")]
    assert "2026-08-18" not in dads
    assert "2026-08-11" in dads


def test_explicit_attendees_survive_a_move(client, two_calendars):
    """Owner is the attendee *fallback*, never an override of a real list."""
    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        attendee_ids=[two_calendars["dad"].id],
        title="Soccer practice",
    )

    client.put(f"/api/events/{created['id']}", json={"calendar_id": two_calendars["to"].id})

    occurrence = _occurrences(client)[0]
    assert occurrence["member"] == "Maya"
    assert occurrence["attendees"] == ["Dad"]


def test_an_override_pointing_at_a_deleted_calendar_falls_back_to_the_series(
    client, db_session, two_calendars
):
    """A dangling id degrades to the series' calendar, not to a colorless orphan."""
    created = _create(
        client,
        calendar_id=two_calendars["from"].id,
        start="2026-08-04T17:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
    )
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-08-18"},
        json={"calendar_id": two_calendars["to"].id},
    )

    db_session.delete(db_session.get(type(two_calendars["to"]), two_calendars["to"].id))
    db_session.commit()

    moved = {o["start_date"]: o for o in _occurrences(client)}["2026-08-18"]
    assert moved["member"] == "Dad"
    assert moved["calendar_id"] == two_calendars["from"].id


# --- A single-occurrence edit keeps its own date -------------------------------
#
# The modal used to fill its time fields from the *series* and send them on
# every save, so an edit that only renamed something still carried a date — the
# wrong one. `Only this event` wrote it onto the override and the occurrence
# vanished; `This and future` started the tail series there instead of at the
# split, overlapping the head for as many occurrences as lay between.
#
# These cover the contract the page now relies on. They do **not** catch the
# defect itself, which lived in the browser: hand the endpoint a payload with
# no `start` and all three scopes were already correct. The guard for that is
# `tests/visual/test_occurrence_edit_keeps_its_date.py`.


def _weekly(client):
    """Tuesdays from 2026-09-01, so 2026-09-15 is mid-series."""
    return _create(
        client,
        title="Soccer practice",
        start="2026-09-01T17:30",
        end="2026-09-01T18:30",
        rrule="FREQ=WEEKLY;BYDAY=TU",
    )


def _sept(client):
    """The series lives in September; the module default window is August."""
    return _occurrences(client, start="2026-09-01", end="2026-10-05")


def _dates(client):
    return [o["start_date"] for o in _sept(client)]


def test_renaming_one_occurrence_leaves_every_date_alone(client):
    created = _weekly(client)
    before = _dates(client)

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-09-15"},
        json={"title": "Soccer (indoor)"},
    )
    assert response.status_code == 200

    assert _dates(client) == before
    renamed = [o for o in _sept(client) if o["start_date"] == "2026-09-15"]
    assert [o["title"] for o in renamed] == ["Soccer (indoor)"]


def test_renaming_this_and_future_splits_once_without_duplicating(client):
    created = _weekly(client)
    before = _dates(client)

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "following", "occurrence_date": "2026-09-15"},
        json={"title": "Soccer (indoor)"},
    )
    assert response.status_code == 200

    # Same dates, each exactly once: the tail must start at the split, not at
    # the series' start, or 09-01 and 09-08 come back a second time.
    assert _dates(client) == before
    titles = {o["start_date"]: o["title"] for o in _sept(client)}
    assert titles["2026-09-08"] == "Soccer practice"
    assert titles["2026-09-15"] == "Soccer (indoor)"
    assert titles["2026-09-29"] == "Soccer (indoor)"


def test_renaming_all_events_does_not_truncate_the_series(client):
    """The trap in the other direction: sending the occurrence's own date here
    would move the series start onto it and drop everything before."""
    created = _weekly(client)
    before = _dates(client)

    response = client.put(
        f"/api/events/{created['id']}", params={"scope": "all"}, json={"title": "Soccer (indoor)"}
    )
    assert response.status_code == 200

    assert _dates(client) == before
    assert {o["title"] for o in _sept(client)} == {"Soccer (indoor)"}


def test_a_deliberate_time_change_still_moves_that_occurrence_only(client):
    created = _weekly(client)

    response = client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-09-15"},
        json={"start": "2026-09-17T19:00", "end": "2026-09-17T20:00"},
    )
    assert response.status_code == 200

    dates = _dates(client)
    assert "2026-09-17" in dates
    assert "2026-09-15" not in dates
    # The rest of the series is untouched.
    assert [d for d in dates if d != "2026-09-17"] == [
        "2026-09-01",
        "2026-09-08",
        "2026-09-22",
        "2026-09-29",
    ]


def test_occurrence_carries_the_values_the_edit_form_opens_on(client):
    """`start_form` is per-occurrence; the event's own `start` names the series."""
    created = _weekly(client)
    event = client.get(f"/api/events/{created['id']}").json()
    assert event["start"] == "2026-09-01T17:30"

    by_date = {o["start_date"]: o for o in _sept(client)}
    assert by_date["2026-09-15"]["start_form"] == "2026-09-15T17:30"
    assert by_date["2026-09-15"]["end_form"] == "2026-09-15T18:30"
    assert by_date["2026-09-01"]["start_form"] == "2026-09-01T17:30"


def test_form_values_follow_an_override_that_moved_one_occurrence(client):
    """Reopening a moved occurrence shows where it is now, not the series' time."""
    created = _weekly(client)
    client.put(
        f"/api/events/{created['id']}",
        params={"scope": "this", "occurrence_date": "2026-09-15"},
        json={"start": "2026-09-15T19:00", "end": "2026-09-15T20:30"},
    )

    moved = {o["start_date"]: o for o in _sept(client)}["2026-09-15"]
    assert moved["start_form"] == "2026-09-15T19:00"
    assert moved["end_form"] == "2026-09-15T20:30"


def test_all_day_form_values_are_the_inclusive_local_dates(client):
    created = _create(
        client, all_day=True, start="2026-08-14", end="2026-08-16", title="Camping trip"
    )
    assert created["all_day"] is True

    occurrence = _occurrences(client)[0]
    assert occurrence["start_form"] == "2026-08-14"
    assert occurrence["end_form"] == "2026-08-16"


# --- a title of only spaces (#272) ---------------------------------------------


def test_create_refuses_a_title_of_only_spaces(client):
    response = client.post(
        "/api/events", json={"title": "   ", "start": "2026-08-11T09:00", "end": "2026-08-11T10:00"}
    )
    assert response.status_code == 422
    assert "A title can't be empty." in response.text
    assert _occurrences(client) == []


@pytest.mark.parametrize("scope", ["all", "following", "this"])
def test_an_edit_refuses_a_title_of_only_spaces_at_every_scope(client, scope):
    created = _weekly(client)
    params = {"scope": scope}
    if scope != "all":
        params["occurrence_date"] = "2026-09-15"
    response = client.put(f"/api/events/{created['id']}", params=params, json={"title": " \t "})
    assert response.status_code == 422
    assert {o["title"] for o in _sept(client)} == {"Soccer practice"}
