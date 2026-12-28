"""Medications: which doses a day holds, answering for them, reminders, and who may see them.

The household is invented. Clock-dependent behavior is driven through
``rally.medications`` with a ``now`` of its own, or by moving ``now_utc``.
"""

import importlib.util
import pathlib
import re
import sqlite3
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import create_engine

from rally import medications, notifications
from rally.audit import mcp_policy
from rally.database import Base
from rally.main import app
from rally.models import (
    AuditEvent,
    FamilyMember,
    Medication,
    MedicationDose,
    MedicationRecipient,
    MedicationReminder,
    Setting,
)
from rally.routers import medications as router

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHICAGO = medications.ZoneInfo("America/Chicago")


def local(text: str) -> datetime:
    """A Chicago wall time as UTC: ``local("2026-03-02 08:00")``."""
    return datetime.fromisoformat(text).replace(tzinfo=CHICAGO).astimezone(UTC)


MONDAY = "2026-03-02"
TUESDAY = "2026-03-03"


@pytest.fixture
def clock(monkeypatch):
    """Set what the API thinks the time is."""

    def set_to(text: str) -> datetime:
        moment = local(text)
        monkeypatch.setattr(router, "now_utc", lambda: moment)
        monkeypatch.setattr(medications, "now_utc", lambda: moment)
        return moment

    set_to(f"{MONDAY} 07:00")
    return set_to


@pytest.fixture
def home(db_session, clock):
    """Robin takes things; Lee, with a Pushover key, is reminded."""
    lee = FamilyMember(name="Lee", color="#3b8c61", pushover_user_key="u-lee")
    robin = FamilyMember(name="Robin", color="#af2c3d")
    db_session.add_all(
        [
            lee,
            robin,
            Setting(key="timezone", value="America/Chicago"),
            Setting(key="local_timezone", value="America/Chicago"),
            Setting(key="pushover_app_token", value="app"),
        ]
    )
    db_session.commit()
    return {"lee": lee.id, "robin": robin.id}


@pytest.fixture
def pushes(monkeypatch):
    sent = []

    def send(token, user_key, message, *, title="Rally", device=None):
        sent.append((user_key, title, message))

    monkeypatch.setattr(notifications, "send_pushover", send)
    return sent


@pytest.fixture
def add(client, home):
    def _add(**fields):
        body = {
            "member_ids": [home["robin"]],
            "name": "Testamine",
            "dose_amount": "5",
            "dose_unit": "mL",
            "times": ["08:00", "20:00"],
            "recipient_ids": [home["lee"]],
            **fields,
        }
        response = client.post("/api/medications", json=body)
        assert response.status_code == 201, response.text
        return response.json()

    return _add


def today(client):
    return client.get("/api/medications/today").json()


def states(client):
    return [(dose["time"], dose["status"]) for dose in today(client)["doses"]]


def history(client, **params):
    page = client.get("/api/medications/doses", params=params).json()
    return [(dose["date"], dose["time"], dose["status"]) for dose in page["items"]]


def take(client, med, time="08:00", **fields):
    return client.post(f"/api/medications/{med['id']}/doses", json={"time": time, **fields})


# --- A day -----------------------------------------------------------------------


def test_a_dose_comes_due_then_reads_as_not_marked(client, add, clock):
    add()
    assert states(client) == [("08:00", "upcoming"), ("20:00", "upcoming")]
    clock(f"{MONDAY} 08:00")
    assert states(client)[0] == ("08:00", "due")
    clock(f"{MONDAY} 09:00")
    assert states(client)[0] == ("08:00", "late")


def test_taken_then_undone(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:04")
    dose = take(client, med).json()
    assert (dose["status"], dose["taken_label"]) == ("taken", "8:04 AM")
    assert states(client)[0] == ("08:00", "taken")
    assert client.delete(f"/api/medications/{med['id']}/doses/{dose['id']}").status_code == 204
    assert states(client)[0] == ("08:00", "due")


def test_a_dose_can_only_be_given_once(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:04")
    assert take(client, med).status_code == 201
    again = take(client, med)
    assert again.status_code == 409
    assert again.json()["detail"] == "Testamine is already marked taken, today at 8:04 AM."


def test_a_time_already_past_when_added_is_not_expected_today(client, add, clock):
    clock(f"{MONDAY} 12:00")
    add()
    assert states(client) == [("20:00", "upcoming")]


def test_weekdays_and_the_course_dates_bound_the_schedule(client, add, clock):
    add(times=["08:00"], weekdays=[1], start_date=TUESDAY, end_date=TUESDAY)
    assert states(client) == []
    clock(f"{TUESDAY} 07:00")
    assert states(client) == [("08:00", "upcoming")]
    clock("2026-03-10 07:00")
    assert states(client) == []
    assert client.get("/api/medications").json()[0]["ended"] is True


def test_a_time_the_clocks_skip_is_due_after_the_gap():
    # 2:30 AM does not exist on 8 March 2026 in Chicago.
    at = medications.instant(date(2026, 3, 8), "02:30", CHICAGO)
    assert at.astimezone(CHICAGO).strftime("%H:%M") == "03:30"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"time": "09:15"}, 422),  # not one of its times
        ({}, 422),  # which dose?
        ({"time": "08:00", "date": TUESDAY}, 422),  # tomorrow
        ({"time": "08:00", "taken_at": f"{TUESDAY}T08:00"}, 422),  # the future
    ],
)
def test_a_dose_that_does_not_exist_is_refused(client, add, body, status):
    med = add()
    response = client.post(f"/api/medications/{med['id']}/doses", json=body)
    assert response.status_code == status
    assert isinstance(response.json()["detail"], str)


# --- History ---------------------------------------------------------------------


def test_an_unanswered_dose_is_missed_once_its_day_is_over(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:04")
    take(client, med)
    clock(f"{TUESDAY} 07:00")
    assert history(client) == [(MONDAY, "20:00", "missed"), (MONDAY, "08:00", "taken")]
    assert history(client, status="missed") == [(MONDAY, "20:00", "missed")]
    assert history(client, search="nothing like it") == []


def test_history_cannot_be_changed(client, add, clock):
    med = add()
    dose = take(client, med, "08:00").json()
    clock(f"{TUESDAY} 07:00")
    assert take(client, med, "20:00", date=MONDAY).status_code == 403
    url = f"/api/medications/{med['id']}/doses/{dose['id']}"
    assert client.put(url, json={"note": "x"}).status_code == 403
    assert client.delete(url).status_code == 403
    assert history(client)[:2] == [(MONDAY, "20:00", "missed"), (MONDAY, "08:00", "taken")]


def test_changing_the_times_leaves_earlier_days_alone(client, add, clock):
    med = add()
    clock(f"{TUESDAY} 12:00")
    client.put(f"/api/medications/{med['id']}", json={"times": ["06:00", "21:00"]})
    clock("2026-03-04 05:00")
    assert history(client) == [
        (TUESDAY, "21:00", "missed"),
        (TUESDAY, "08:00", "missed"),
        (MONDAY, "20:00", "missed"),
        (MONDAY, "08:00", "missed"),
    ]


def test_a_dose_moved_earlier_than_now_is_still_owed_today(client, add, clock):
    med = add(times=["08:00"])
    clock(f"{MONDAY} 07:30")
    client.put(f"/api/medications/{med['id']}", json={"times": ["07:00"]})
    assert states(client) == [("07:00", "due")]


def test_an_edit_that_keeps_the_schedule_keeps_todays_doses(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:10")
    client.put(f"/api/medications/{med['id']}", json={"dose": "10 mL"})
    assert states(client) == [("08:00", "due"), ("20:00", "upcoming")]


def test_nothing_is_missed_while_paused(client, add, clock):
    med = add(times=["08:00"])
    client.put(f"/api/medications/{med['id']}", json={"active": False})
    assert states(client) == []
    clock("2026-03-05 12:00")
    client.put(f"/api/medications/{med['id']}", json={"active": True})
    clock("2026-03-06 07:00")
    assert history(client) == []
    assert states(client) == [("08:00", "upcoming")]


# --- As needed -------------------------------------------------------------------


def test_an_as_needed_dose_inside_the_gap_is_asked_about(client, add, clock):
    med = add(name="Sample syrup", schedule="as_needed", times=[], min_hours_between=6)
    url = f"/api/medications/{med['id']}/doses"
    clock(f"{MONDAY} 14:10")
    assert client.post(url, json={}).status_code == 201

    clock(f"{MONDAY} 16:00")
    shown = today(client)["as_needed"][0]
    assert shown["last_taken_label"] == "today at 2:10 PM"
    assert shown["next_ok_label"] == "8:10 PM"
    refused = client.post(url, json={})
    assert refused.status_code == 409
    assert refused.json()["detail"] == (
        "Sample syrup was taken today at 2:10 PM, and is set to at least 6 hours between doses."
    )
    # Logged late, a dose is held to the same gap from the other side.
    assert client.post(url, json={"taken_at": f"{MONDAY}T10:00"}).status_code == 409
    assert client.post(url, json={"early": True}).status_code == 201

    clock(f"{TUESDAY} 01:00")
    assert today(client)["as_needed"][0]["next_ok_label"] is None


# --- Reminders -------------------------------------------------------------------


def run(db_session, text):
    return medications.send_due_reminders(db_session, local(text))


def test_a_due_dose_is_pushed_once_then_followed_up_once(db_session, add, pushes):
    add(follow_up_minutes=30)
    assert run(db_session, f"{MONDAY} 07:59") == 0
    assert run(db_session, f"{MONDAY} 08:00") == 1
    assert run(db_session, f"{MONDAY} 08:01") == 0
    assert run(db_session, f"{MONDAY} 08:30") == 1
    assert run(db_session, f"{MONDAY} 08:31") == 0
    assert pushes == [
        ("u-lee", "Medication reminder", "Time for Robin's 8:00 AM medication."),
        ("u-lee", "Medication not marked yet", "Robin's 8:00 AM dose isn't marked taken."),
    ]


def test_an_answered_dose_reminds_nobody(client, db_session, add, clock, pushes):
    med = add(follow_up_minutes=30)
    clock(f"{MONDAY} 07:50")
    take(client, med)
    run(db_session, f"{MONDAY} 08:00")
    take(client, med, "20:00", status="skipped")
    run(db_session, f"{MONDAY} 20:30")
    assert pushes == []


def test_the_name_and_dose_leave_the_house_only_when_asked_to(db_session, add, pushes):
    add()
    add(name="Placebin", dose_amount="1 1/2", dose_unit="tablet")
    run(db_session, f"{MONDAY} 08:00")
    assert pushes[-1][2] == "Time for Robin's 2 medications at 8:00 AM."
    db_session.add(Setting(key="medication_notify_names", value="true"))
    db_session.commit()
    run(db_session, f"{MONDAY} 20:00")
    assert pushes[-1][2] == (
        "Time for Robin's 2 medications at 8:00 PM:\n• Placebin, 1½ tablets\n• Testamine, 5 mL"
    )


def test_a_failed_push_is_tried_again(db_session, add, pushes, monkeypatch):
    add()

    def fail(*args, **kwargs):
        raise notifications.PushoverError("down")

    with monkeypatch.context() as patch:
        patch.setattr(notifications, "send_pushover", fail)
        assert run(db_session, f"{MONDAY} 08:00") == 0
    assert db_session.query(MedicationReminder).one().status == "failed"
    assert run(db_session, f"{MONDAY} 08:01") == 1


def test_a_reminder_being_sent_elsewhere_is_left_alone(db_session, add, pushes):
    med = add()
    db_session.add(
        MedicationReminder(
            medication_id=med["id"],
            dose_date=MONDAY,
            dose_time="08:00",
            member_id=db_session.query(MedicationRecipient).one().member_id,
            kind="reminder",
            status="sending",
            created_at=local(f"{MONDAY} 08:00"),
        )
    )
    db_session.commit()
    assert run(db_session, f"{MONDAY} 08:01") == 0
    assert run(db_session, f"{MONDAY} 08:10") == 1  # that process died


def test_after_an_outage_only_what_is_still_useful_goes_out(db_session, add, pushes):
    add(follow_up_minutes=30)
    assert run(db_session, f"{MONDAY} 08:45") == 1
    assert pushes[-1][1] == "Medication not marked yet"
    assert run(db_session, f"{MONDAY} 23:00") == 0


def test_a_dose_before_midnight_is_followed_up_after_it(db_session, add, pushes):
    add(times=["23:45"], follow_up_minutes=30)
    assert run(db_session, f"{MONDAY} 23:45") == 1
    assert run(db_session, f"{TUESDAY} 00:15") == 1


@pytest.mark.parametrize("how", ["paused", "reminders off", "switch off", "muted", "no key"])
def test_who_is_not_reminded(client, db_session, add, home, pushes, how):
    med = add()
    if how == "paused":
        client.put(f"/api/medications/{med['id']}", json={"active": False})
    elif how == "reminders off":
        client.put(f"/api/medications/{med['id']}", json={"remind": False})
    elif how == "switch off":
        db_session.add(Setting(key="medication_notify_enabled", value="false"))
        db_session.commit()
    elif how == "muted":
        client.put(
            f"/api/family/{home['lee']}", json={"notifications": {"medication_reminder": False}}
        )
    else:
        client.put(f"/api/medications/{med['id']}", json={"recipient_ids": [home["robin"]]})
    run(db_session, f"{MONDAY} 08:00")
    assert pushes == []


def test_the_page_says_who_a_reminder_cannot_reach(add, home):
    med = add(recipient_ids=[home["lee"], home["robin"]])
    assert (med["reminds"], med["not_reached"]) == (["Lee"], ["Robin"])


def test_the_person_taking_it_is_reminded_unless_told_otherwise(client, home):
    body = {
        "member_ids": [home["robin"]],
        "name": "Testamine",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "times": ["08:00"],
    }
    assert client.post("/api/medications", json=body).json()["recipient_ids"] == [home["robin"]]


# --- What is refused, and what words it uses ---------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"name": "  "},
        {"times": []},
        {"times": ["8am"]},
        {"weekdays": []},
        {"weekdays": [7]},
        {"start_date": TUESDAY, "end_date": MONDAY},
        {"follow_up_minutes": 1},
        {"member_ids": [999]},
        {"recipient_ids": [999]},
        {"dose_amount": "1-2"},
        {"dose_amount": "0"},
        {"dose_unit": "tsp"},
        {"member_ids": []},
    ],
)
def test_a_bad_medication_is_refused_on_create_and_update(client, add, home, change):
    base = {
        "member_ids": [home["robin"]],
        "name": "Testamine",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "times": ["08:00"],
    }
    assert client.post("/api/medications", json={**base, **change}).status_code == 422
    med = add()
    response = client.put(f"/api/medications/{med['id']}", json=change)
    assert response.status_code == 422
    assert client.get(f"/api/medications/{med['id']}").json()["times"] == med["times"]


def test_null_clears_what_can_be_empty_and_nothing_else(client, add):
    med = add(instructions="With food", follow_up_minutes=30)
    changed = client.put(
        f"/api/medications/{med['id']}",
        json={"instructions": None, "follow_up_minutes": None, "name": None, "times": None},
    ).json()
    assert (changed["instructions"], changed["follow_up_minutes"]) == (None, None)
    assert (changed["name"], changed["times"]) == ("Testamine", ["08:00", "20:00"])


@pytest.mark.parametrize(
    ("fields", "label"),
    [
        ({}, "Every day at 8:00 AM and 8:00 PM"),
        ({"weekdays": [0, 1, 2, 3, 4]}, "Weekdays at 8:00 AM and 8:00 PM"),
        ({"weekdays": [0, 2, 4], "times": ["12:00"]}, "Mon, Wed, and Fri at 12:00 PM"),
        ({"end_date": "2026-03-09"}, "Every day at 8:00 AM and 8:00 PM, until Mar 9"),
        ({"schedule": "as_needed", "min_hours_between": 6}, "As needed, at least 6 hours apart"),
    ],
)
def test_the_schedule_in_words(add, fields, label):
    assert add(**fields)["schedule_label"] == label


# --- Deleting --------------------------------------------------------------------


def test_deleting_one_takes_everything_recorded_for_it(client, db_session, add, clock, pushes):
    med = add()
    run(db_session, f"{MONDAY} 08:00")
    clock(f"{MONDAY} 08:04")
    take(client, med)
    assert client.delete(f"/api/medications/{med['id']}").status_code == 204
    for model in (Medication, MedicationDose, MedicationRecipient, MedicationReminder):
        assert db_session.query(model).count() == 0


def test_deleting_a_member_says_so_and_takes_their_medications(client, db_session, add, home):
    add()
    question = client.get(f"/api/family/{home['robin']}/delete-question").json()
    assert question["medication_count"] == 1
    assert client.delete(f"/api/family/{home['robin']}").status_code == 204
    assert db_session.query(Medication).count() == 0


def test_a_deleted_member_is_no_longer_reminded(client, db_session, add, home):
    med = add()
    assert client.delete(f"/api/family/{home['lee']}").status_code == 204
    assert client.get(f"/api/medications/{med['id']}").json()["recipient_ids"] == []


# --- Several people, or Anyone -------------------------------------------------


def shared(client, home, member_ids=None, **fields):
    body = {
        "member_ids": [home["lee"], home["robin"]] if member_ids is None else member_ids,
        "name": "Acetaminophen",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "schedule": "as_needed",
        "min_hours_between": 6,
        **fields,
    }
    response = client.post("/api/medications", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_only_a_medication_for_one_person_can_be_at_set_times(client, home):
    body = {"name": "Acetaminophen", "dose_amount": "2", "dose_unit": "tablet", "times": ["08:00"]}
    for member_ids in ([home["lee"], home["robin"]], []):
        response = client.post("/api/medications", json={**body, "member_ids": member_ids})
        assert response.status_code == 422
        assert "Only a medication for one person can be at set times." in response.text
    assert shared(client, home)["member_name"] == "Lee and Robin"
    anyone = shared(client, home, member_ids=[])
    assert (anyone["member_name"], anyone["recipient_ids"]) == ("Anyone", [])


def test_a_shared_dose_says_who_took_it_and_counts_its_own_gap(client, home):
    med = shared(client, home)
    log = lambda **fields: client.post(f"/api/medications/{med['id']}/doses", json=fields)  # noqa: E731
    assert log().status_code == 422  # who took it?
    assert log(member_id=home["lee"]).json()["member_id"] == home["lee"]
    # Lee's dose doesn't hold Robin back; Lee's next one is too soon.
    assert log(member_id=home["robin"]).status_code == 201
    assert log(member_id=home["lee"]).status_code == 409
    assert log(member_id=home["lee"], early=True).status_code == 201
    takers = client.get(f"/api/medications/{med['id']}").json()["takers"]
    assert [taker["member_name"] for taker in takers] == ["Lee", "Robin"]
    assert all(taker["next_ok_label"] for taker in takers)


def test_a_shared_dose_is_only_for_the_people_it_names(client, db_session, home):
    sam = FamilyMember(name="Sam", color="#1f5fa8")
    db_session.add(sam)
    db_session.commit()
    med = shared(client, home)
    response = client.post(f"/api/medications/{med['id']}/doses", json={"member_id": sam.id})
    assert response.status_code == 422
    anyone = shared(client, home, member_ids=[])
    response = client.post(f"/api/medications/{anyone['id']}/doses", json={"member_id": sam.id})
    assert response.status_code == 201


def test_a_deleted_member_leaves_a_shared_medication_and_their_doses(client, db_session, home):
    med = shared(client, home)
    client.post(f"/api/medications/{med['id']}/doses", json={"member_id": home["robin"]})
    assert client.delete(f"/api/family/{home['robin']}").status_code == 204
    left = db_session.get(Medication, med["id"])
    assert left.member_ids == [home["lee"]]  # Lee's now, never Anyone's
    assert db_session.query(MedicationDose).count() == 0


# --- Extra doses, editing and planning ------------------------------------------


def test_a_scheduled_medication_can_take_an_extra_dose(client, add):
    med = add()
    url = f"/api/medications/{med['id']}/doses"
    assert client.post(url, json={}).status_code == 422  # which time, or extra?
    assert client.post(url, json={"extra": True, "time": "08:00"}).status_code == 422
    dose = client.post(url, json={"extra": True}).json()
    assert (dose["extra"], dose["time"], dose["status"]) == (True, None, "taken")
    # Kept on the dose: still extra once the medication is as needed.
    client.put(f"/api/medications/{med['id']}", json={"schedule": "as_needed"})
    extra = [d for d in today(client)["doses"] if d["time"] is None]
    assert [d["extra"] for d in extra] == [True]
    assert client.delete(f"{url}/{dose['id']}").status_code == 204
    assert not [d for d in today(client)["doses"] if d["time"] is None]


def test_a_dose_answered_today_can_be_corrected(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:05")
    dose = take(client, med).json()
    url = f"/api/medications/{med['id']}/doses/{dose['id']}"
    fixed = client.put(url, json={"dose_amount": "7.5", "note": "Spat some out"}).json()
    assert (fixed["dose"], fixed["note"]) == ("7.5 mL", "Spat some out")
    moved = client.put(url, json={"taken_at": f"{MONDAY}T07:50"}).json()
    assert moved["taken_time"] == "07:50"
    assert client.put(url, json={"taken_at": f"{MONDAY}T09:00"}).status_code == 422  # future
    skipped = take(client, med, "20:00", status="skipped").json()
    url = f"/api/medications/{med['id']}/doses/{skipped['id']}"
    assert client.put(url, json={"dose_amount": "2.5"}).json()["dose"] == "2.5 mL"
    assert client.put(url, json={"taken_at": f"{MONDAY}T07:00"}).status_code == 422


def test_an_unmarked_dose_can_be_planned_and_keeps_it_when_marked(client, add):
    med = add()
    plan = lambda **fields: client.put(f"/api/medications/{med['id']}/doses/plan", json=fields)  # noqa: E731
    planned = plan(time="08:00", dose_amount="10", note="Bad allergy day").json()
    assert (planned["status"], planned["dose"], planned["note"]) == (
        "upcoming",
        "10 mL",
        "Bad allergy day",
    )
    assert plan(time="09:00", note="x").status_code == 422  # no dose then
    dose = take(client, med).json()
    assert (dose["status"], dose["dose"], dose["note"]) == ("taken", "10 mL", "Bad allergy day")
    assert plan(time="08:00", note="x").status_code == 409  # answered: correct it instead


def test_a_planned_dose_nobody_marks_is_missed_as_planned(client, add, clock):
    med = add()
    client.put(
        f"/api/medications/{med['id']}/doses/plan", json={"time": "20:00", "dose_amount": "10"}
    )
    clock(f"{TUESDAY} 07:00")
    page = client.get("/api/medications/doses").json()["items"]
    assert [(d["time"], d["status"], d["dose"]) for d in page] == [
        ("20:00", "missed", "10 mL"),
        ("08:00", "missed", "5 mL"),
    ]


# --- History keeps the medication as it was -------------------------------------


def test_a_dose_keeps_the_name_and_amount_it_was_taken_at(client, add, clock):
    med = add()
    clock(f"{MONDAY} 08:05")
    take(client, med)
    clock(f"{TUESDAY} 12:00")  # Monday's 20:00 and Tuesday's 08:00 were never marked
    client.put(f"/api/medications/{med['id']}", json={"name": "Testamine XR", "dose_amount": "10"})
    clock("2026-03-04 05:00")
    page = client.get("/api/medications/doses").json()["items"]
    assert [(d["date"], d["time"], d["name"], d["dose"]) for d in page] == [
        (TUESDAY, "20:00", "Testamine XR", "10 mL"),
        (TUESDAY, "08:00", "Testamine", "5 mL"),
        (MONDAY, "20:00", "Testamine", "5 mL"),
        (MONDAY, "08:00", "Testamine", "5 mL"),
    ]
    found = client.get("/api/medications/doses", params={"search": "Testamine"}).json()
    assert found["total"] == 4  # the old name is found as well as the new


# --- The pages -------------------------------------------------------------------


def test_medications_are_managed_on_their_own_page(client, home):
    main = client.get("/medications").text
    manage = client.get("/medications/manage").text
    assert 'href="/medications/manage"' in main
    assert 'id="btn-add-dose"' in main and 'id="medication-modal-overlay"' not in main
    assert 'id="btn-add-medication"' in manage
    assert 'id="medication-modal-overlay"' in manage and 'id="log-modal-overlay"' in manage
    assert '<option value="tablet">tablet(s)</option>' in manage


# --- Privacy ---------------------------------------------------------------------


def test_claude_gets_medications_only_by_full_access_or_by_name():
    catalog = mcp_policy.tool_catalog(app)
    tools = {name: tool.scope for name, tool in catalog.items() if "medication" in tool.scope}
    assert len(tools) == 11
    assert set(tools.values()) == {"medications:read", "medications:write"}
    assert set(tools.values()) <= mcp_policy.OPT_IN_SCOPES

    from rally import connections

    assert not set(tools) & connections.preset_tools("read_only", catalog)
    assert set(tools) <= connections.preset_tools("full", catalog)


def test_the_briefing_never_sees_a_medication():
    """Nothing the generator or the widget runs reads one, so none reaches an LLM."""
    sources = [*(ROOT / "src/rally/generator").glob("*.py"), ROOT / "src/rally/widget.py"]
    assert len(sources) > 1
    reads = re.compile(r"\bMedication|rally\.medications|import medications")
    assert not [path.name for path in sources if reads.search(path.read_text())]


def test_a_dose_is_audited(client, db_session, add):
    med = add()
    take(client, med)
    kinds = {
        (event.entity_type, event.action)
        for event in db_session.query(AuditEvent).all()
        if (event.entity_type or "").startswith("medication")
    }
    assert ("medications", "medication.create") in kinds
    assert ("medication_doses", "medication_dose.create") in kinds


def test_planning_and_correcting_a_dose_are_audited(client, db_session, add, clock):
    med = add()
    client.put(f"/api/medications/{med['id']}/doses/plan", json={"time": "08:00", "note": "x"})
    clock(f"{MONDAY} 08:05")
    dose = take(client, med).json()
    client.put(f"/api/medications/{med['id']}/doses/{dose['id']}", json={"note": "y"})
    actions = [
        event.action
        for event in db_session.query(AuditEvent).all()
        if event.entity_type == "medication_doses"
    ]
    assert actions.count("medication_dose.create") == 1
    assert actions.count("medication_dose.update") >= 2


# --- The migration ---------------------------------------------------------------


def test_the_migration_builds_what_the_models_say(tmp_path, monkeypatch):
    path = tmp_path / "rally.db"
    sqlite3.connect(path).close()
    monkeypatch.setenv("RALLY_DB_PATH", str(path))
    name = "migrate_055_add_medications"
    spec = importlib.util.spec_from_file_location(name, ROOT / "migrations" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.migrate() is True
    assert module.migrate() is True

    fresh = tmp_path / "fresh.db"
    tables = [t for name, t in Base.metadata.tables.items() if name.startswith("medication")]
    Base.metadata.create_all(create_engine(f"sqlite:///{fresh}"), tables=tables)

    def shape(db):
        with sqlite3.connect(db) as conn:
            columns = {
                table.name: [row[1:4] for row in conn.execute(f"PRAGMA table_info({table.name})")]
                for table in tables
            }
            indexes = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY 1"
            ).fetchall()
        return columns, indexes

    assert len(tables) == 4
    assert shape(path) == shape(fresh)
