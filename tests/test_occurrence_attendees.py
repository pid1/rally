"""Each occurrence of a repeating event can have its own attendees (#360)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from rally.models import Calendar, EventAttendee, EventOverride
from rally.notifications import check_due_reminders

CHICAGO = ZoneInfo("America/Chicago")
AT_LEAST_ONE = "Events need at least one attendee."


@pytest.fixture(autouse=True)
def _tz(local_timezone):
    local_timezone("America/Chicago")


@pytest.fixture(autouse=True)
def _clock(frozen_now):
    frozen_now(datetime(2026, 8, 1, 12, tzinfo=UTC))


@pytest.fixture
def token(make_setting):
    make_setting("pushover_app_token", "app-token")
    return "app-token"


@pytest.fixture
def mom(make_member):
    return make_member("Mom", pushover_user_key="mom-key")


@pytest.fixture
def jake(make_member):
    return make_member("Jake", pushover_user_key="jake-key")


@pytest.fixture
def emma(make_member):
    return make_member("Emma", pushover_user_key="emma-key")


@pytest.fixture
def dads_calendar(db_session, make_member):
    dad = make_member("Dad", pushover_user_key="dad-key")
    calendar = Calendar(label="Dad's Calendar", url="", family_member_id=dad.id, cal_type="native")
    db_session.add(calendar)
    db_session.commit()
    return calendar


def _at(local_iso: str) -> datetime:
    return datetime.fromisoformat(local_iso).replace(tzinfo=CHICAGO).astimezone(UTC)


def _create(client, **overrides) -> dict:
    payload = {
        "title": "Scouts",
        "start": "2026-08-04T19:00",
        "end": "2026-08-04T20:00",
        "tzid": "America/Chicago",
        "rrule": "FREQ=WEEKLY;BYDAY=TU",
    }
    payload.update(overrides)
    response = client.post("/api/events", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _scouts(client, mom, jake) -> dict:
    return _create(client, attendee_ids=[mom.id, jake.id])


def _put(client, event_id, scope="all", occurrence_date=None, **body):
    params = {"scope": scope}
    if occurrence_date:
        params["occurrence_date"] = occurrence_date
    return client.put(f"/api/events/{event_id}", params=params, json=body)


def _occurrences(client, **params) -> dict[str, dict]:
    query = {"start": "2026-08-01", "end": "2026-09-30", **params}
    response = client.get("/api/events", params=query)
    assert response.status_code == 200, response.text
    return {o["occurrence_date"]: o for o in response.json()["occurrences"]}


def _users(mock_pushover) -> set[str]:
    return {push["user"] for push in mock_pushover.sent}


# --- Which list an occurrence reads ----------------------------------------------


def test_this_occurrence_keeps_a_list_of_its_own(client, db_session, mom, jake):
    event = _scouts(client, mom, jake)

    response = _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])

    assert response.status_code == 200, response.text
    # The series is untouched.
    assert response.json()["attendee_ids"] == [mom.id, jake.id]
    by_date = _occurrences(client)
    assert by_date["2026-08-11"]["attendees"] == ["Jake"]
    assert by_date["2026-08-11"]["attendee_ids"] == [jake.id]
    assert by_date["2026-08-11"]["attendees_own"] is True
    assert by_date["2026-08-18"]["attendees"] == ["Mom", "Jake"]
    assert by_date["2026-08-18"]["attendees_own"] is False
    override = db_session.query(EventOverride).filter_by(occurrence_date="2026-08-11").one()
    assert override.own_attendees is True


def test_an_occurrence_with_its_own_list_leaves_the_members_filter(client, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])

    moms = _occurrences(client, member="Mom")
    assert "2026-08-11" not in moms
    assert "2026-08-18" in moms
    assert "2026-08-11" in _occurrences(client, member="Jake")


def test_a_later_all_events_change_does_not_reach_an_own_list(client, mom, jake, emma):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])

    _put(client, event["id"], attendee_ids=[mom.id, jake.id, emma.id])

    by_date = _occurrences(client)
    assert by_date["2026-08-11"]["attendees"] == ["Jake"]
    assert by_date["2026-08-18"]["attendees"] == ["Mom", "Jake", "Emma"]


def test_an_edit_that_leaves_attendees_alone_gives_no_own_list(client, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", title="Scouts (campout prep)")
    assert _occurrences(client)["2026-08-11"]["attendees_own"] is False


def test_the_event_and_its_overrides_say_which_keep_their_own(client, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])
    overrides = client.get(f"/api/events/{event['id']}").json()["overrides"]
    assert [(o["occurrence_date"], o["own_attendees"]) for o in overrides] == [("2026-08-11", True)]


# --- This and following, and deleting --------------------------------------------


def test_a_following_split_carries_the_series_list_and_the_own_lists(client, db_session, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-25", attendee_ids=[jake.id])

    tail = _put(client, event["id"], "following", "2026-08-18", title="Scouts (new hall)").json()

    assert tail["attendee_ids"] == [mom.id, jake.id]
    own = db_session.query(EventAttendee).filter_by(occurrence_date="2026-08-25").one()
    assert own.event_id == tail["id"]
    assert _occurrences(client)["2026-08-25"]["attendees"] == ["Jake"]


def test_a_following_split_applies_the_edit_to_the_tail(client, mom, jake, emma):
    event = _scouts(client, mom, jake)
    tail = _put(
        client, event["id"], "following", "2026-08-18", attendee_ids=[jake.id, emma.id]
    ).json()
    assert tail["attendee_ids"] == [jake.id, emma.id]
    assert client.get(f"/api/events/{event['id']}").json()["attendee_ids"] == [mom.id, jake.id]


def test_deleting_an_event_deletes_every_attendee_row(client, db_session, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-25", attendee_ids=[jake.id])
    assert client.delete(f"/api/events/{event['id']}").status_code == 204
    assert db_session.query(EventAttendee).count() == 0


def test_deleting_the_following_drops_their_own_lists(client, db_session, mom, jake):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])
    _put(client, event["id"], "this", "2026-08-25", attendee_ids=[jake.id])

    client.delete(
        f"/api/events/{event['id']}",
        params={"scope": "following", "occurrence_date": "2026-08-18"},
    )

    own = db_session.query(EventAttendee).filter(EventAttendee.occurrence_date.isnot(None))
    assert [row.occurrence_date for row in own] == ["2026-08-11"]


# --- At least one attendee ---------------------------------------------------------


@pytest.mark.parametrize("scope, occurrence_date", [("all", None), ("this", "2026-08-11")])
def test_an_update_that_empties_the_list_is_refused(client, mom, jake, scope, occurrence_date):
    event = _scouts(client, mom, jake)
    response = _put(client, event["id"], scope, occurrence_date, title="X", attendee_ids=[])
    assert response.status_code == 422
    assert response.json()["detail"] == AT_LEAST_ONE
    assert client.get(f"/api/events/{event['id']}").json()["title"] == "Scouts"


def test_a_following_split_that_empties_the_list_writes_nothing(client, mom, jake):
    event = _scouts(client, mom, jake)
    response = _put(client, event["id"], "following", "2026-08-18", attendee_ids=[])
    assert response.status_code == 422
    assert response.json()["detail"] == AT_LEAST_ONE
    assert "2026-08-18" in _occurrences(client)


def test_a_list_of_nobody_who_exists_is_refused(client, mom, jake):
    event = _scouts(client, mom, jake)
    response = _put(client, event["id"], attendee_ids=[9999])
    assert response.status_code == 422
    assert response.json()["detail"] == AT_LEAST_ONE


def test_creating_with_nobody_puts_the_calendars_owner_on_it(client, dads_calendar):
    created = _create(client, calendar_id=dads_calendar.id, rrule=None)
    assert created["attendee_ids"] == [dads_calendar.family_member_id]


# --- Who hears about it ------------------------------------------------------------


def test_reminders_go_to_the_occurrences_own_list(
    client, db_session, token, mom, jake, mock_pushover
):
    event = _create(client, attendee_ids=[mom.id, jake.id], reminders=[{"minutes_before": 60}])
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    assert check_due_reminders(db_session, now=_at("2026-08-11T18:00")) == 1
    assert _users(mock_pushover) == {"jake-key"}

    mock_pushover.sent.clear()
    assert check_due_reminders(db_session, now=_at("2026-08-18T18:00")) == 2
    assert _users(mock_pushover) == {"mom-key", "jake-key"}


def test_a_reminder_reaches_somebody_only_on_an_own_list(
    client, db_session, token, mom, jake, mock_pushover
):
    event = _create(client, attendee_ids=[mom.id], reminders=[{"minutes_before": 60}])
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    check_due_reminders(db_session, now=_at("2026-08-11T18:00"))
    assert _users(mock_pushover) == {"jake-key"}


def test_notify_attendees_reaches_the_occurrences_own_list(client, token, mom, jake, mock_pushover):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    response = client.post(
        f"/api/events/{event['id']}/notify", json={"occurrence_date": "2026-08-11"}
    )

    assert response.json()["sent"] == ["Jake"]


def test_somebody_taken_off_one_occurrence_is_told(client, token, mom, jake, mock_pushover):
    event = _scouts(client, mom, jake)
    mock_pushover.sent.clear()

    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])

    assert _users(mock_pushover) == {"mom-key", "jake-key"}
    message = mock_pushover.sent[0]["message"]
    assert "Attendees: Jake\n" in message
    assert mock_pushover.sent[0]["title"] == "Calendar Modification: Scouts"


def test_somebody_taken_off_the_series_is_told_even_if_on_an_own_list(
    client, token, mom, jake, emma, mock_pushover
):
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[mom.id])
    mock_pushover.sent.clear()

    _put(client, event["id"], attendee_ids=[jake.id, emma.id])

    assert _users(mock_pushover) == {"mom-key", "jake-key", "emma-key"}
    assert "Attendees: Jake, Emma" in mock_pushover.sent[0]["message"]


def test_somebody_taken_off_by_a_following_split_is_told(client, token, mom, jake, mock_pushover):
    event = _scouts(client, mom, jake)
    mock_pushover.sent.clear()

    _put(client, event["id"], "following", "2026-08-18", attendee_ids=[jake.id])

    assert _users(mock_pushover) == {"mom-key", "jake-key"}


def test_a_removed_person_who_muted_changes_is_reported_muted(
    client, db_session, token, mom, jake, mock_pushover
):
    from rally.models import MemberNotificationPref
    from rally.notification_prefs import EVENT_CHANGE

    event = _scouts(client, mom, jake)
    db_session.add(
        MemberNotificationPref(family_member_id=mom.id, kind=EVENT_CHANGE, enabled=False)
    )
    db_session.commit()
    mock_pushover.sent.clear()

    _put(client, event["id"], "this", "2026-08-11", attendee_ids=[jake.id])

    assert _users(mock_pushover) == {"jake-key"}


def test_a_title_change_tells_nobody_extra(client, token, mom, jake, emma, mock_pushover):
    event = _scouts(client, mom, jake)
    mock_pushover.sent.clear()
    _put(client, event["id"], title="Scouts (uniforms)")
    assert _users(mock_pushover) == {"mom-key", "jake-key"}


def test_a_series_notice_passes_over_an_occurrence_with_its_own_list(
    client, token, mom, jake, emma, mock_pushover
):
    """`When` names an occurrence the `Attendees` line describes."""
    event = _scouts(client, mom, jake)
    _put(client, event["id"], "this", "2026-08-04", attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    _put(client, event["id"], attendee_ids=[mom.id, jake.id, emma.id])

    message = mock_pushover.sent[0]["message"]
    assert message.startswith("When: Tuesday, Aug 11, 2026")
    assert "Attendees: Mom, Jake, Emma" in message


def test_a_series_notice_names_an_own_list_date_when_every_one_has_one(
    client, token, mom, jake, mock_pushover
):
    event = _create(client, attendee_ids=[mom.id, jake.id], rrule="FREQ=WEEKLY;COUNT=1")
    _put(client, event["id"], "this", "2026-08-04", attendee_ids=[jake.id])
    mock_pushover.sent.clear()

    _put(client, event["id"], title="Scouts (uniforms)")

    assert mock_pushover.sent[0]["message"].startswith("When: Tuesday, Aug 4, 2026")
