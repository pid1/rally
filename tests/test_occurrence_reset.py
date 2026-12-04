"""Putting one occurrence of a repeating event back the way its series has it (#362).

``changed`` on an occurrence says what it holds differently from its series,
and ``POST /api/events/{id}/occurrences/{date}/reset`` clears the parts it is
given: their override columns go back to NULL, an own attendee or reminder
list goes with its flag, own packing list rows are deleted, and an override
left with nothing in it is deleted.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rally.models import EventAttendee, EventOverride, EventPackingList, EventReminder

# Saturday, 1 August 2026, in Chicago. Scouts is every Tuesday from the 4th.
NOW = datetime(2026, 8, 1, 17, tzinfo=UTC)
FIRST = "2026-08-04"
TUESDAY = "2026-08-11"


@pytest.fixture(autouse=True)
def _clock(local_timezone, frozen_now):
    local_timezone("America/Chicago")
    frozen_now(NOW)


@pytest.fixture
def token(make_setting):
    make_setting("pushover_app_token", "app-token")


@pytest.fixture
def mom(make_member):
    return make_member("Mom", pushover_user_key="mom-key")


@pytest.fixture
def jake(make_member):
    return make_member("Jake", pushover_user_key="jake-key")


def _scouts(client, mom, jake, **overrides) -> dict:
    payload = {
        "title": "Scouts",
        "start": "2026-08-04T17:30",
        "end": "2026-08-04T19:00",
        "tzid": "America/Chicago",
        "rrule": "FREQ=WEEKLY;BYDAY=TU",
        "attendee_ids": [mom.id, jake.id],
        "reminders": [{"minutes_before": 60}],
    }
    payload.update(overrides)
    response = client.post("/api/events", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _this(client, event_id, occurrence_date=TUESDAY, query=None, **body):
    params = {"scope": "this", "occurrence_date": occurrence_date, **(query or {})}
    return client.put(f"/api/events/{event_id}", params=params, json=body)


def _reset(client, event_id, fields, occurrence_date=TUESDAY, **params):
    return client.post(
        f"/api/events/{event_id}/occurrences/{occurrence_date}/reset",
        params=params,
        json={"fields": fields},
    )


def _occurrences(client) -> dict[str, dict]:
    response = client.get("/api/events", params={"start": "2026-08-01", "end": "2026-09-01"})
    assert response.status_code == 200, response.text
    return {o["occurrence_date"]: o for o in response.json()["occurrences"]}


def _changed_everything(client, event, jake, calendar) -> None:
    response = _this(
        client,
        event["id"],
        title="Scouts (camp-out)",
        start="2026-08-11T17:00",
        end="2026-08-11T18:30",
        location="Lake Park",
        description="Bring a flashlight.",
        calendar_id=calendar.id,
        attendee_ids=[jake.id],
        reminders=[],
    )
    assert response.status_code == 200, response.text


# --- What an occurrence changed --------------------------------------------------


def test_an_ordinary_occurrence_changes_nothing(client, mom, jake):
    _scouts(client, mom, jake)

    assert _occurrences(client)[TUESDAY]["changed"] == []


def test_changed_names_every_part_in_the_detail_views_order(
    client, mom, jake, make_native_calendar
):
    event = _scouts(client, mom, jake)
    _changed_everything(client, event, jake, make_native_calendar(owner=mom))

    by_date = _occurrences(client)
    assert by_date[TUESDAY]["changed"] == [
        "title",
        "when",
        "where",
        "who",
        "calendar",
        "notes",
        "reminders",
    ]
    assert by_date["2026-08-18"]["changed"] == []


def test_a_value_put_back_by_hand_is_still_a_change(client, mom, jake):
    """The motivation: a time moved back to the series' is still the
    occurrence's own, and a later series change would not reach it."""
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-11T17:00", end="2026-08-11T18:30")
    _this(client, event["id"], start="2026-08-11T17:30", end="2026-08-11T19:00")

    assert _occurrences(client)[TUESDAY]["changed"] == ["when"]


def test_a_one_time_event_changes_nothing(client, mom, jake):
    _scouts(client, mom, jake, rrule=None)

    assert _occurrences(client)[FIRST]["changed"] == []


def test_the_search_results_carry_changed_too(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], location="Lake Park")

    found = client.get("/api/events/search", params={"search": "scouts"}).json()["items"]
    by_date = {o["occurrence_date"]: o["changed"] for o in found}
    assert by_date[TUESDAY] == ["where"]
    assert by_date[FIRST] == []


# --- Resetting --------------------------------------------------------------------


def test_resetting_one_part_leaves_the_others(client, db_session, mom, jake):
    """The issue's example: Who goes back, the time stays moved."""
    event = _scouts(client, mom, jake)
    _this(
        client,
        event["id"],
        start="2026-08-11T17:00",
        end="2026-08-11T18:30",
        attendee_ids=[jake.id],
    )

    response = _reset(client, event["id"], ["who"])

    assert response.status_code == 200, response.text
    occurrence = _occurrences(client)[TUESDAY]
    assert occurrence["attendees"] == ["Mom", "Jake"]
    assert occurrence["attendees_own"] is False
    assert occurrence["changed"] == ["when"]
    assert occurrence["start_form"] == "2026-08-11T17:00"
    assert db_session.query(EventAttendee).filter_by(occurrence_date=TUESDAY).count() == 0
    override = db_session.query(EventOverride).filter_by(occurrence_date=TUESDAY).one()
    assert override.own_attendees is False


def test_resetting_everything_deletes_the_override(
    client, db_session, mom, jake, make_native_calendar
):
    event = _scouts(client, mom, jake)
    _changed_everything(client, event, jake, make_native_calendar(owner=mom))

    response = _reset(
        client,
        event["id"],
        ["title", "when", "where", "who", "calendar", "notes", "reminders"],
    )

    assert response.status_code == 200, response.text
    assert db_session.query(EventOverride).count() == 0
    assert db_session.query(EventAttendee).filter_by(occurrence_date=TUESDAY).count() == 0
    assert db_session.query(EventReminder).filter_by(occurrence_date=TUESDAY).count() == 0
    occurrence = _occurrences(client)[TUESDAY]
    assert occurrence["changed"] == []
    assert occurrence["title"] == "Scouts"
    assert occurrence["start_form"] == "2026-08-11T17:30"
    assert occurrence["location"] == ""
    assert occurrence["calendar_id"] == event["calendar_id"]
    assert occurrence["reminders_display"] == ["1 hour before"]


def test_a_reset_occurrence_follows_the_next_series_change(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-11T17:00", end="2026-08-11T18:30")
    _reset(client, event["id"], ["when"])

    client.put(
        f"/api/events/{event['id']}",
        params={"scope": "all"},
        json={"start": "2026-08-04T18:00", "end": "2026-08-04T19:30"},
    )

    assert _occurrences(client)[TUESDAY]["start_form"] == "2026-08-11T18:00"


def test_resetting_reminders_puts_the_series_list_back(client, db_session, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], reminders=[])
    assert _occurrences(client)[TUESDAY]["reminders"] == []

    response = _reset(client, event["id"], ["reminders"])

    assert response.status_code == 200, response.text
    occurrence = _occurrences(client)[TUESDAY]
    assert occurrence["reminders_display"] == ["1 hour before"]
    assert occurrence["reminders_own"] is False
    assert db_session.query(EventOverride).count() == 0


def test_putting_back_a_timed_series_clears_an_all_day_occurrences_own_reminders(
    client, db_session, mom, jake
):
    """Reminders of the other kind cannot stay: a change between timed and
    all-day clears them, as an edit does."""
    event = _scouts(client, mom, jake)
    _this(
        client,
        event["id"],
        all_day=True,
        start=TUESDAY,
        end=TUESDAY,
        reminders=[{"days_before": 1, "at_time": "09:00"}],
    )

    response = _reset(client, event["id"], ["when"])

    assert response.status_code == 200, response.text
    occurrence = _occurrences(client)[TUESDAY]
    assert occurrence["all_day"] is False
    assert occurrence["reminders"] == []
    assert occurrence["changed"] == ["reminders"]


def test_a_part_the_occurrence_does_not_change_is_left_alone(
    client, db_session, token, mom, jake, mock_pushover
):
    event = _scouts(client, mom, jake)
    mock_pushover.sent.clear()

    response = _reset(client, event["id"], ["title", "who"])

    assert response.status_code == 200, response.text
    assert db_session.query(EventOverride).count() == 0
    assert mock_pushover.sent == []


# --- Telling people ----------------------------------------------------------------


def test_a_reset_tells_the_people_on_the_occurrence_afterward(
    client, token, mom, jake, mock_pushover
):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    _reset(client, event["id"], ["who"])

    assert {push["user"] for push in mock_pushover.sent} == {"mom-key", "jake-key"}
    assert {push["title"] for push in mock_pushover.sent} == {"Calendar Modification: Scouts"}


def test_a_reset_tells_somebody_it_takes_off(client, token, mom, jake, make_member, mock_pushover):
    emma = make_member("Emma", pushover_user_key="emma-key")
    event = _scouts(client, mom, jake)
    _this(client, event["id"], attendee_ids=[mom.id, jake.id, emma.id])
    mock_pushover.sent.clear()

    _reset(client, event["id"], ["who"])

    assert {push["user"] for push in mock_pushover.sent} == {"mom-key", "jake-key", "emma-key"}


# --- Refusals ----------------------------------------------------------------------


def test_a_one_time_event_has_no_series_to_match(client, mom, jake):
    event = _scouts(client, mom, jake, rrule=None)

    response = _reset(client, event["id"], ["title"], occurrence_date=FIRST)

    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Only an occurrence of a repeating event has a series to match."
    )


@pytest.mark.parametrize("fields", [[], ["colour"]])
def test_the_parts_must_be_named(client, mom, jake, fields):
    event = _scouts(client, mom, jake)

    assert _reset(client, event["id"], fields).status_code == 422


def test_a_deleted_occurrence_cannot_be_reset(client, mom, jake):
    event = _scouts(client, mom, jake)
    client.delete(
        f"/api/events/{event['id']}", params={"scope": "this", "occurrence_date": TUESDAY}
    )

    assert _reset(client, event["id"], ["title"]).status_code == 404


def test_an_unknown_event_is_a_404(client):
    assert _reset(client, 999, ["title"]).status_code == 404


# --- Packing lists -----------------------------------------------------------------


def _template(client, name) -> dict:
    response = client.post("/api/packing-list-templates", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def _lists_on(client, date: str) -> list[str]:
    return sorted(
        d["name"] for d in client.get("/api/packing-list-days").json() if d["date"] == date
    )


def test_resetting_packing_lists_asks_before_taking_one_off_a_day(client, db_session, mom, jake):
    camp = _template(client, "Camp-out")
    event = _scouts(client, mom, jake)
    response = _this(
        client,
        event["id"],
        occurrence_date=FIRST,
        packing_lists=[{"packing_list_template_ids": [camp["id"]]}],
    )
    assert response.status_code == 200, response.text
    assert _lists_on(client, FIRST) == ["Camp-out"]
    assert _occurrences(client)[FIRST]["changed"] == ["packing_lists"]

    asked = _reset(client, event["id"], ["packing_lists"], occurrence_date=FIRST)

    assert asked.status_code == 409
    assert asked.json()["detail"]["releases"]
    # Nothing was written.
    assert db_session.query(EventPackingList).filter_by(occurrence_date=FIRST).count() == 1

    answered = _reset(
        client, event["id"], ["packing_lists"], occurrence_date=FIRST, release="remove"
    )

    assert answered.status_code == 200, answered.text
    assert _lists_on(client, FIRST) == []
    assert db_session.query(EventPackingList).filter_by(occurrence_date=FIRST).count() == 0
    assert _occurrences(client)[FIRST]["changed"] == []


def test_resetting_packing_lists_puts_a_series_list_back(client, mom, jake):
    camp = _template(client, "Camp-out")
    event = _scouts(client, mom, jake, packing_lists=[{"packing_list_template_ids": [camp["id"]]}])
    _this(client, event["id"], occurrence_date=FIRST, query={"release": "remove"}, packing_lists=[])
    assert _lists_on(client, FIRST) == []

    response = _reset(client, event["id"], ["packing_lists"], occurrence_date=FIRST)

    assert response.status_code == 200, response.text
    assert _lists_on(client, FIRST) == ["Camp-out"]


def test_putting_the_time_back_asks_to_adopt_a_list_already_there(client, mom, jake):
    """Putting When back is a move, with the move's questions."""
    camp = _template(client, "Camp-out")
    event = _scouts(client, mom, jake, packing_lists=[{"packing_list_template_ids": [camp["id"]]}])
    moved = _this(
        client,
        event["id"],
        occurrence_date=FIRST,
        start="2026-08-05T17:30",
        end="2026-08-05T19:00",
    )
    assert moved.status_code == 200, moved.text
    added = client.post(
        "/api/packing-list-days", json={"packing_list_template_id": camp["id"], "date": FIRST}
    )
    assert added.status_code == 201, added.text

    asked = _reset(client, event["id"], ["when"], occurrence_date=FIRST)

    assert asked.status_code == 409
    assert asked.json()["detail"]["adopts"]
    assert _occurrences(client)[FIRST]["changed"] == ["when"]

    answered = _reset(client, event["id"], ["when"], occurrence_date=FIRST, adopt="true")

    assert answered.status_code == 200, answered.text
    assert _occurrences(client)[FIRST]["changed"] == []
    assert _lists_on(client, FIRST) == ["Camp-out"]
    assert _lists_on(client, "2026-08-05") == []


# --- Series edits from a changed occurrence --------------------------------------

OWN_CHANGES = (
    "This occurrence differs from its series, so an edit can only apply to it. "
    "Reset it to change every event."
)


@pytest.mark.parametrize("scope", ["following", "all"])
def test_a_series_edit_from_a_changed_occurrence_is_refused(client, db_session, mom, jake, scope):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-11T17:00", end="2026-08-11T18:30")

    response = client.put(
        f"/api/events/{event['id']}",
        params={"scope": scope, "occurrence_date": TUESDAY},
        json={"start": "2026-08-11T17:15", "end": "2026-08-11T18:30"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == OWN_CHANGES
    # Nothing moved: the series still starts on the 4th.
    stored = client.get(f"/api/events/{event['id']}").json()
    assert stored["start"] == "2026-08-04T17:30"
    assert "UNTIL" not in stored["rrule"]


def test_own_packing_lists_count_as_a_change(client, mom, jake):
    camp = _template(client, "Camp-out")
    event = _scouts(client, mom, jake)
    _this(
        client,
        event["id"],
        occurrence_date=FIRST,
        packing_lists=[{"packing_list_template_ids": [camp["id"]]}],
    )

    response = client.put(
        f"/api/events/{event['id']}",
        params={"scope": "following", "occurrence_date": FIRST},
        json={"title": "Scouts troop 12"},
    )

    assert response.status_code == 422


@pytest.mark.parametrize("scope", ["following", "all"])
def test_a_series_edit_from_an_ordinary_or_reset_occurrence_goes_ahead(client, mom, jake, scope):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], location="Lake Park")
    _reset(client, event["id"], ["where"])

    response = client.put(
        f"/api/events/{event['id']}",
        params={"scope": scope, "occurrence_date": TUESDAY},
        json={"title": "Scouts troop 12"},
    )

    assert response.status_code == 200, response.text


def test_all_with_no_occurrence_named_still_edits_the_series(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], location="Lake Park")

    response = client.put(
        f"/api/events/{event['id']}", params={"scope": "all"}, json={"title": "Scouts troop 12"}
    )

    assert response.status_code == 200, response.text
    by_date = _occurrences(client)
    assert by_date[TUESDAY]["title"] == "Scouts troop 12"
    assert by_date[TUESDAY]["location"] == "Lake Park"


def test_deleting_from_a_changed_occurrence_still_offers_every_scope(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], location="Lake Park")

    response = client.delete(
        f"/api/events/{event['id']}", params={"scope": "following", "occurrence_date": TUESDAY}
    )

    assert response.status_code == 204
    assert sorted(_occurrences(client)) == [FIRST]


# --- Where a moved occurrence came from ------------------------------------------


def test_a_moved_occurrence_names_the_day_it_belongs_on(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-12T17:30", end="2026-08-12T19:00")

    by_date = _occurrences(client)
    assert by_date[TUESDAY]["start_date"] == "2026-08-12"
    assert by_date[TUESDAY]["moved_from_display"] == "Tuesday, Aug 11, 2026"
    assert by_date[FIRST]["moved_from_display"] == ""


def test_a_time_moved_within_its_day_is_not_a_move(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-11T17:00", end="2026-08-11T18:30")

    assert _occurrences(client)[TUESDAY]["moved_from_display"] == ""


def test_a_reset_occurrence_is_no_longer_moved(client, mom, jake):
    event = _scouts(client, mom, jake)
    _this(client, event["id"], start="2026-08-12T17:30", end="2026-08-12T19:00")
    _reset(client, event["id"], ["when"])

    assert _occurrences(client)[TUESDAY]["moved_from_display"] == ""
