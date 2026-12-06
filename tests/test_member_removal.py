"""Deleting a family member settles what they leave on the calendar (#361),
and deleting a Rally calendar goes through the event delete itself."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from rally.models import (
    Calendar,
    CalendarCache,
    Event,
    EventAttendee,
    EventOverride,
    EventPackingList,
    EventReminder,
    FamilyMember,
    PackingListDay,
    PackingListDayEvent,
)

# Thursday, 8 October 2026, mid-morning in Chicago.
NOW = datetime(2026, 10, 8, 15, 0, tzinfo=UTC)
SATURDAY = "2026-10-10"


@pytest.fixture(autouse=True)
def _frozen(frozen_now, local_timezone):
    local_timezone("America/Chicago")
    frozen_now(NOW)


def _member(client, name):
    member = client.post("/api/family", json={"name": name}).json()
    member["calendar_id"] = next(
        cal["id"]
        for cal in client.get("/api/calendars").json()
        if cal["family_member_id"] == member["id"]
    )
    return member


@pytest.fixture
def mom(client):
    return _member(client, "Mom")


@pytest.fixture
def dad(client):
    return _member(client, "Dad")


@pytest.fixture
def jake(client):
    return _member(client, "Jake")


def _event(client, calendar_id, attendee_ids, **payload):
    body = {
        "title": "Yoga",
        "all_day": True,
        "start": SATURDAY,
        "end": SATURDAY,
        "calendar_id": calendar_id,
        "attendee_ids": attendee_ids,
    }
    body.update(payload)
    response = client.post("/api/events", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _template(client, name):
    response = client.post("/api/packing-list-templates", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()


def _question(client, member, *answers, solo=False):
    params = {"calendar": list(answers)}
    if solo:
        params["solo"] = "delete"
    response = client.get(f"/api/family/{member['id']}/delete-question", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _delete(client, member, *answers, solo=False, release=None):
    params = {"calendar": list(answers)}
    if solo:
        params["solo"] = "delete"
    if release:
        params["release"] = release
    return client.delete(f"/api/family/{member['id']}", params=params)


def _attendees(db_session, event_id, occurrence_date=None):
    query = db_session.query(EventAttendee).filter(EventAttendee.event_id == event_id)
    if occurrence_date is None:
        query = query.filter(EventAttendee.occurrence_date.is_(None))
    else:
        query = query.filter(EventAttendee.occurrence_date == occurrence_date)
    return sorted(row.family_member_id for row in query.all())


# --- The question --------------------------------------------------------------


def test_the_question_lists_their_calendars_with_their_upcoming_events(
    client, db_session, mom, dad
):
    _event(client, mom["calendar_id"], [mom["id"]])
    _event(client, mom["calendar_id"], [mom["id"]], rrule="FREQ=WEEKLY", title="Run")
    # Over before today: not counted.
    _event(client, mom["calendar_id"], [mom["id"]], start="2026-10-01", end="2026-10-01")
    feed = Calendar(label="Mom's iCloud", url="", family_member_id=mom["id"], cal_type="ics")
    db_session.add(feed)
    db_session.commit()
    db_session.add(
        CalendarCache(
            calendar_id=feed.id,
            occurrences=[
                {"uid": "a", "end_local_date": "2026-10-09"},
                {"uid": "a", "end_local_date": "2026-10-16"},
                {"uid": "b", "end_local_date": "2026-10-20"},
                {"uid": "c", "end_local_date": "2026-10-01"},
            ],
            window_start="2024-10-08",
            window_end="2027-10-08",
        )
    )
    db_session.commit()

    question = _question(client, mom)

    assert question["calendars"] == [
        {
            "id": mom["calendar_id"],
            "label": "Mom's Calendar",
            "cal_type": "native",
            "event_count": 2,
        },
        {"id": feed.id, "label": "Mom's iCloud", "cal_type": "ics", "event_count": 2},
    ]
    assert question["solo_count"] == 2
    assert question["packing_lists"]["count"] == 0


def test_events_only_they_are_on_are_counted_by_series(client, mom, dad, jake):
    _event(client, dad["calendar_id"], [mom["id"]], rrule="FREQ=WEEKLY", title="Yoga")
    _event(client, dad["calendar_id"], [mom["id"], jake["id"]], title="Scouts")
    _event(client, dad["calendar_id"], [dad["id"]], title="Dentist")

    assert _question(client, mom)["solo_count"] == 1


def test_an_occurrence_with_somebody_else_on_it_makes_the_event_shared(
    client, db_session, mom, dad
):
    yoga = _event(client, dad["calendar_id"], [mom["id"]], rrule="FREQ=WEEKLY")
    response = client.put(
        f"/api/events/{yoga['id']}",
        params={"scope": "this", "occurrence_date": "2026-10-17"},
        json={"attendee_ids": [dad["id"]]},
    )
    assert response.status_code == 200, response.text

    assert _question(client, mom)["solo_count"] == 0


def test_events_on_a_calendar_being_deleted_are_not_counted_as_theirs_alone(client, mom, dad):
    _event(client, mom["calendar_id"], [mom["id"]])
    _event(client, dad["calendar_id"], [mom["id"]])

    assert _question(client, mom)["solo_count"] == 2
    assert _question(client, mom, f"{mom['calendar_id']}:delete")["solo_count"] == 1
    moved = f"{mom['calendar_id']}:move:{dad['calendar_id']}"
    assert _question(client, mom, moved)["solo_count"] == 2


# --- Refusals ------------------------------------------------------------------


def test_every_calendar_needs_an_answer(client, db_session, mom):
    response = _delete(client, mom)
    assert response.status_code == 422
    assert response.json()["detail"] == 'Choose what happens to "Mom\'s Calendar".'
    assert db_session.get(FamilyMember, mom["id"]) is not None


@pytest.mark.parametrize(
    "answer",
    ["nonsense", "{cal}:move", "{cal}:give:abc", "{cal}:destroy"],
)
def test_a_malformed_answer_is_refused(client, mom, answer):
    response = _delete(client, mom, answer.format(cal=mom["calendar_id"]))
    assert response.status_code == 422


def test_an_answer_for_somebody_elses_calendar_is_refused(client, mom, dad):
    response = _delete(client, mom, f"{mom['calendar_id']}:delete", f"{dad['calendar_id']}:delete")
    assert response.status_code == 422


def test_events_move_only_to_another_members_rally_calendar(client, db_session, mom, dad):
    feed = Calendar(label="Dad's feed", url="", family_member_id=dad["id"], cal_type="ics")
    db_session.add(feed)
    db_session.commit()
    for target in (mom["calendar_id"], feed.id, 9999):
        response = _delete(client, mom, f"{mom['calendar_id']}:move:{target}")
        assert response.status_code == 422, target


def test_a_feeds_events_cannot_be_moved(client, db_session, mom, dad):
    feed = Calendar(label="Mom's feed", url="", family_member_id=mom["id"], cal_type="ics")
    db_session.add(feed)
    db_session.commit()
    response = _delete(
        client, mom, f"{mom['calendar_id']}:delete", f"{feed.id}:move:{dad['calendar_id']}"
    )
    assert response.status_code == 422
    assert "can't be moved" in response.json()["detail"]


def test_a_calendar_is_given_only_to_another_member(client, mom):
    for target in (mom["id"], 9999):
        response = _delete(client, mom, f"{mom['calendar_id']}:give:{target}")
        assert response.status_code == 422


# --- Carrying it out -----------------------------------------------------------


def test_deleting_a_calendar_deletes_its_events_and_what_they_keep(client, db_session, mom):
    event = _event(
        client, mom["calendar_id"], [mom["id"]], reminders=[{"days_before": 1, "at_time": "09:00"}]
    )

    assert _delete(client, mom, f"{mom['calendar_id']}:delete").status_code == 204

    assert db_session.get(FamilyMember, mom["id"]) is None
    assert db_session.get(Calendar, mom["calendar_id"]) is None
    assert db_session.get(Event, event["id"]) is None
    assert db_session.query(EventReminder).count() == 0
    assert db_session.query(EventAttendee).count() == 0


def test_moving_a_calendar_moves_its_events_and_gives_lone_ones_the_new_owner(
    client, db_session, mom, dad, jake
):
    yoga = _event(client, mom["calendar_id"], [mom["id"]], title="Yoga")
    scouts = _event(client, mom["calendar_id"], [mom["id"], jake["id"]], title="Scouts")

    response = _delete(client, mom, f"{mom['calendar_id']}:move:{dad['calendar_id']}")
    assert response.status_code == 204, response.text

    db_session.expire_all()
    assert db_session.get(Calendar, mom["calendar_id"]) is None
    assert db_session.get(Event, yoga["id"]).calendar_id == dad["calendar_id"]
    assert db_session.get(Event, scouts["id"]).calendar_id == dad["calendar_id"]
    # Mom comes off both; Yoga had nobody else, so its new calendar's owner.
    assert _attendees(db_session, yoga["id"]) == [dad["id"]]
    assert _attendees(db_session, scouts["id"]) == [jake["id"]]


def test_moving_repoints_occurrences_moved_onto_the_calendar(client, db_session, mom, dad, jake):
    swim = _event(client, jake["calendar_id"], [jake["id"]], rrule="FREQ=WEEKLY", title="Swim")
    response = client.put(
        f"/api/events/{swim['id']}",
        params={"scope": "this", "occurrence_date": "2026-10-17"},
        json={"calendar_id": mom["calendar_id"]},
    )
    assert response.status_code == 200, response.text

    _delete(client, mom, f"{mom['calendar_id']}:move:{dad['calendar_id']}")

    override = db_session.query(EventOverride).filter(EventOverride.event_id == swim["id"]).one()
    assert override.calendar_id == dad["calendar_id"]


def test_deleting_a_calendar_lets_occurrences_moved_onto_it_go_home(client, db_session, mom, jake):
    swim = _event(client, jake["calendar_id"], [jake["id"]], rrule="FREQ=WEEKLY", title="Swim")
    client.put(
        f"/api/events/{swim['id']}",
        params={"scope": "this", "occurrence_date": "2026-10-17"},
        json={"calendar_id": mom["calendar_id"]},
    )

    _delete(client, mom, f"{mom['calendar_id']}:delete")

    db_session.expire_all()
    assert db_session.get(Event, swim["id"]) is not None
    override = db_session.query(EventOverride).filter(EventOverride.event_id == swim["id"]).one()
    assert override.calendar_id is None


def test_giving_a_calendar_away_keeps_its_name_and_events(client, db_session, mom, dad):
    yoga = _event(client, mom["calendar_id"], [mom["id"]])

    assert _delete(client, mom, f"{mom['calendar_id']}:give:{dad['id']}").status_code == 204

    db_session.expire_all()
    calendar = db_session.get(Calendar, mom["calendar_id"])
    assert calendar.family_member_id == dad["id"]
    assert calendar.label == "Mom's Calendar"
    assert _attendees(db_session, yoga["id"]) == [dad["id"]]


def test_they_come_off_every_event_past_dates_included(client, db_session, mom, dad, jake):
    shared = _event(client, dad["calendar_id"], [mom["id"], jake["id"]])
    past = _event(
        client, dad["calendar_id"], [mom["id"], dad["id"]], start="2026-09-01", end="2026-09-01"
    )
    alone = _event(client, dad["calendar_id"], [mom["id"]])

    assert _delete(client, mom, f"{mom['calendar_id']}:delete").status_code == 204

    assert _attendees(db_session, shared["id"]) == [jake["id"]]
    assert _attendees(db_session, past["id"]) == [dad["id"]]
    # Not deleted (solo was not asked for), so the calendar's owner in her place.
    assert _attendees(db_session, alone["id"]) == [dad["id"]]
    assert db_session.query(EventAttendee).filter_by(family_member_id=mom["id"]).count() == 0


def test_an_occurrences_own_list_left_empty_gets_the_owner(client, db_session, mom, dad, jake):
    scouts = _event(client, dad["calendar_id"], [jake["id"]], rrule="FREQ=WEEKLY", title="Scouts")
    client.put(
        f"/api/events/{scouts['id']}",
        params={"scope": "this", "occurrence_date": "2026-10-17"},
        json={"attendee_ids": [mom["id"]]},
    )

    _delete(client, mom, f"{mom['calendar_id']}:delete")

    assert _attendees(db_session, scouts["id"], "2026-10-17") == [dad["id"]]
    assert _attendees(db_session, scouts["id"]) == [jake["id"]]


def test_solo_deletes_only_the_events_only_they_are_on(client, db_session, mom, dad, jake):
    yoga = _event(client, dad["calendar_id"], [mom["id"]], rrule="FREQ=WEEKLY")
    scouts = _event(client, dad["calendar_id"], [mom["id"], jake["id"]])

    response = _delete(client, mom, f"{mom['calendar_id']}:give:{dad['id']}", solo=True)
    assert response.status_code == 204, response.text

    assert db_session.get(Event, yoga["id"]) is None
    assert db_session.get(Event, scouts["id"]) is not None


def test_nothing_is_written_when_it_is_refused(client, db_session, mom, dad):
    yoga = _event(client, mom["calendar_id"], [mom["id"]])
    response = _delete(client, mom, f"{mom['calendar_id']}:give:9999")
    assert response.status_code == 422

    db_session.expire_all()
    assert db_session.get(Event, yoga["id"]) is not None
    assert _attendees(db_session, yoga["id"]) == [mom["id"]]


def test_no_notices_are_sent(client, db_session, mom, dad, jake, monkeypatch):
    sent = []
    monkeypatch.setattr("rally.notifications.send_pushover", lambda *a, **k: sent.append(a))
    _event(client, mom["calendar_id"], [mom["id"], jake["id"]])
    _event(client, dad["calendar_id"], [mom["id"], dad["id"]])
    sent.clear()

    _delete(client, mom, f"{mom['calendar_id']}:delete")

    assert sent == []


# --- Packing lists -------------------------------------------------------------


def test_deleting_events_with_packing_lists_asks_once_about_them_all(client, db_session, mom, dad):
    beach = _template(client, "Beach day")
    nana = _template(client, "Nana overnight")
    _event(client, mom["calendar_id"], [mom["id"]], packing_list_template_ids=[beach["id"]])
    _event(client, dad["calendar_id"], [mom["id"]], packing_list_template_ids=[nana["id"]])

    answer = f"{mom['calendar_id']}:delete"
    assert _question(client, mom, answer)["packing_lists"] == {
        "count": 1,
        "message": "This takes 1 packing list off its day.",
        "keep_label": "Keep 1 packing list",
        "remove_label": "Remove 1 packing list",
    }
    both = _question(client, mom, answer, solo=True)["packing_lists"]
    assert both["count"] == 2
    assert both["keep_label"] == "Keep all 2 packing lists"
    assert both["remove_label"] == "Remove all 2 packing lists"

    response = _delete(client, mom, answer, solo=True)
    assert response.status_code == 409
    assert response.json()["detail"]["count"] == 2
    assert db_session.get(FamilyMember, mom["id"]) is not None


def test_keep_leaves_the_lists_on_their_days(client, db_session, mom):
    beach = _template(client, "Beach day")
    _event(client, mom["calendar_id"], [mom["id"]], packing_list_template_ids=[beach["id"]])

    response = _delete(client, mom, f"{mom['calendar_id']}:delete", release="keep")
    assert response.status_code == 204, response.text

    assert [day.name for day in db_session.query(PackingListDay).all()] == ["Beach day"]
    assert db_session.query(PackingListDayEvent).count() == 0
    assert db_session.query(EventPackingList).count() == 0


def test_remove_takes_a_day_two_deleted_events_share(client, db_session, mom, dad):
    beach = _template(client, "Beach day")
    _event(client, mom["calendar_id"], [mom["id"]], packing_list_template_ids=[beach["id"]])
    # A second event on the same day adopts the list already there (#291).
    response = client.post(
        "/api/events?adopt=true",
        json={
            "title": "Swim",
            "all_day": True,
            "start": SATURDAY,
            "end": SATURDAY,
            "calendar_id": dad["calendar_id"],
            "attendee_ids": [mom["id"]],
            "packing_list_template_ids": [beach["id"]],
        },
    )
    assert response.status_code == 201, response.text
    assert db_session.query(PackingListDay).count() == 1

    # Deleting one of them alone asks nothing: the other keeps the day.
    assert _question(client, mom, f"{mom['calendar_id']}:delete")["packing_lists"]["count"] == 0
    # Both together take it off, and count it once.
    assert (
        _question(client, mom, f"{mom['calendar_id']}:delete", solo=True)["packing_lists"]["count"]
        == 1
    )

    response = _delete(client, mom, f"{mom['calendar_id']}:delete", solo=True, release="remove")
    assert response.status_code == 204, response.text
    assert db_session.query(PackingListDay).count() == 0


# --- Deleting a calendar in Settings -----------------------------------------


def test_deleting_a_rally_calendar_takes_its_events_reminders_and_lists(client, db_session, dad):
    beach = _template(client, "Beach day")
    event = _event(
        client,
        dad["calendar_id"],
        [dad["id"]],
        reminders=[{"days_before": 1, "at_time": "09:00"}],
        packing_list_template_ids=[beach["id"]],
    )
    url = f"/api/calendars/{dad['calendar_id']}"

    assert client.get(f"{url}/delete-question").json() == {
        "count": 1,
        "message": "This takes 1 packing list off its day.",
        "keep_label": "Keep 1 packing list",
        "remove_label": "Remove 1 packing list",
    }
    refused = client.delete(url)
    assert refused.status_code == 409
    assert refused.json()["detail"]["count"] == 1
    assert db_session.get(Event, event["id"]) is not None

    assert client.delete(url, params={"release": "remove"}).status_code == 204

    db_session.expire_all()
    assert db_session.get(Calendar, dad["calendar_id"]) is None
    assert db_session.get(Event, event["id"]) is None
    assert db_session.query(EventReminder).count() == 0
    assert db_session.query(EventPackingList).count() == 0
    assert db_session.query(PackingListDayEvent).count() == 0
    assert db_session.query(PackingListDay).count() == 0


def test_a_calendar_with_no_lists_asks_nothing(client, dad):
    _event(client, dad["calendar_id"], [dad["id"]])
    url = f"/api/calendars/{dad['calendar_id']}"
    assert client.get(f"{url}/delete-question").json()["count"] == 0
    assert client.delete(url).status_code == 204
