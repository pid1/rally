"""Who a connection acts for (#378): the setting, and the defaults it drives.

A connection names a household member, or ``Everyone``. When a request through
it names nobody, Rally puts a new event on that member's calendar (or the
connection's own ``calendar_id``), with them as its attendee, and assigns a
new task to them. Callers can still name anyone, and say ``Everyone``. A
request from the Rally UI, and one through an ``Everyone`` connection, behave
exactly as before. The busy-only tools' defaults are pinned in test_busy.py.
"""

import json

import pytest

from rally import connections, notifications
from rally.audit import context as audit_context
from rally.audit import mcp_policy
from rally.main import app
from rally.models import AuditEvent, Calendar, Connection, Event, EventAttendee, Setting, Todo

SERVICE_TOKEN = "test-service-token-0123456789"
JON = "jon@example.com"
CLAUDE_IP = "160.79.104.10"


@pytest.fixture
def pushes(monkeypatch):
    sent = []

    def fake_send(token, user_key, message, *, title="Rally", device=None):
        sent.append({"user": user_key, "title": title, "message": message})

    monkeypatch.setattr(notifications, "send_pushover", fake_send)
    return sent


@pytest.fixture
def household(db_session, make_member, make_native_calendar, monkeypatch, pushes):
    """MCP on, Jon (on the alert list) and Emma, each with a Rally calendar."""
    monkeypatch.setenv("RALLY_MCP_SERVICE_TOKEN", SERVICE_TOKEN)
    jon = make_member("Jon", email=JON, pushover_user_key="ujon")
    emma = make_member("Emma", pushover_user_key="uemma")
    db_session.add_all(
        [
            Setting(key="mcp_enabled", value="true"),
            Setting(key="pushover_app_token", value="app-token"),
            Setting(key="audit_alert_member_ids", value=json.dumps([jon.id])),
        ]
    )
    db_session.commit()
    jon_cal = make_native_calendar(owner=jon, label="Jon's Calendar")
    emma_cal = make_native_calendar(owner=emma, label="Emma's Calendar")

    class Household:
        pass

    h = Household()
    h.jon, h.emma, h.jon_cal, h.emma_cal = jon, emma, jon_cal, emma_cal
    return h


def add_connection(db, **overrides) -> Connection:
    values = {
        "id": "c-claude",
        "name": "Claude",
        "auth_method": "oauth",
        "preset": "full",
        "ip_allowlist": ["160.79.104.0/21"],
        "status": "enabled",
    }
    values.update(overrides)
    conn = Connection(**values)
    db.add(conn)
    db.commit()
    return conn


def as_mcp(tool, connection="c-claude"):
    """Jon signed in to an OAuth connection, calling ``tool``."""
    return {
        "X-Rally-Service-Token": SERVICE_TOKEN,
        "X-Rally-Mcp-Connection-Id": connection,
        "X-Rally-Mcp-Grant-Id": "grant-1",
        "X-Rally-Mcp-Email": JON,
        "X-Rally-Mcp-Client": "claude.ai",
        "X-Rally-Mcp-Client-Ip": CLAUDE_IP,
        "X-Rally-Mcp-Tool": tool,
    }


def events(db, action):
    db.expire_all()
    return db.query(AuditEvent).filter(AuditEvent.action == action).order_by(AuditEvent.id).all()


def create(client, **body):
    payload = {"name": "Study helper", "auth_method": "oauth", "preset": "full", **body}
    return client.post("/api/connections", json=payload)


# --- The setting -------------------------------------------------------------------


def test_a_create_must_say_who_it_acts_for(client, household):
    response = create(client)
    assert response.status_code == 422
    assert response.json()["detail"] == "Choose who this connection acts for."


def test_acts_for_an_unknown_member_is_refused(client, household):
    response = create(client, acts_for=9999)
    assert response.status_code == 422
    assert "acts for" in response.json()["detail"]


def test_the_calendar_must_be_a_rally_calendar(client, db_session, household):
    feed = Calendar(label="Work", url="https://x.invalid/a.ics", family_member_id=household.emma.id)
    db_session.add(feed)
    db_session.commit()
    response = create(client, acts_for=household.emma.id, calendar_id=feed.id)
    assert response.status_code == 422
    assert response.json()["detail"] == "Unknown native calendar"
    assert create(client, acts_for=household.emma.id, calendar_id=999).status_code == 422


def test_the_calendar_must_be_the_members_own(client, household):
    response = create(client, acts_for=household.emma.id, calendar_id=household.jon_cal.id)
    assert response.status_code == 422
    assert response.json()["detail"] == "Choose one of Emma's Rally calendars"


def test_everyone_may_name_any_rally_calendar(client, household):
    response = create(client, acts_for=None, calendar_id=household.emma_cal.id)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["acts_for"] == "Everyone" and body["acts_for_id"] is None
    assert (body["calendar_id"], body["calendar"]) == (household.emma_cal.id, "Emma's Calendar")


def test_create_records_and_alerts_who_it_acts_for(client, db_session, household, pushes):
    response = create(client, acts_for=household.emma.id, calendar_id=household.emma_cal.id)
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["acts_for"], body["acts_for_id"]) == ("Emma", household.emma.id)
    assert body["calendar"] == "Emma's Calendar"
    [created] = events(db_session, "connection.created")
    assert created.after["acts_for"] == "Emma"
    assert created.after["calendar_id"] == household.emma_cal.id
    assert "Acts for Emma." in pushes[-1]["message"]


def test_an_oauth_connection_may_act_for_someone_other_than_who_signs_in(
    client, db_session, household
):
    """authorize() binds the signer through authorized_by and ignores acts_for."""
    add_connection(db_session, acts_for=household.emma.id)
    response = client.get("/api/todos", headers=as_mcp("list_todos"))
    assert response.status_code == 200, response.text
    db_session.expire_all()
    conn = db_session.get(Connection, "c-claude")
    assert (conn.authorized_by, conn.acts_for) == (household.jon.id, household.emma.id)


def test_changing_acts_for_clears_the_calendar_and_is_audited_and_alerted(
    client, db_session, household, pushes
):
    add_connection(db_session, acts_for=household.jon.id, calendar_id=household.jon_cal.id)
    response = client.put("/api/connections/c-claude", json={"acts_for": household.emma.id})
    assert response.status_code == 200, response.text
    assert response.json()["calendar_id"] is None
    db_session.expire_all()
    conn = db_session.get(Connection, "c-claude")
    assert (conn.acts_for, conn.calendar_id) == (household.emma.id, None)
    [updated] = events(db_session, "connection.updated")
    assert updated.before == {"acts_for": "Jon", "calendar_id": household.jon_cal.id}
    assert updated.after == {"acts_for": "Emma", "calendar_id": None}
    assert pushes[-1]["title"] == "Rally: MCP connection changed"
    assert pushes[-1]["message"].split("\n")[0] == (
        "Connection 'Claude': Acts for: Jon -> Emma. Calendar: \"Jon's Calendar\" -> the default."
    )


def test_changing_acts_for_with_a_calendar_keeps_that_calendar(client, db_session, household):
    add_connection(db_session, acts_for=None)
    response = client.put(
        "/api/connections/c-claude",
        json={"acts_for": household.emma.id, "calendar_id": household.emma_cal.id},
    )
    assert response.status_code == 200, response.text
    assert response.json()["calendar_id"] == household.emma_cal.id


def test_an_update_checks_the_calendar_against_who_it_acts_for(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id)
    response = client.put("/api/connections/c-claude", json={"calendar_id": household.jon_cal.id})
    assert response.status_code == 422
    response = client.put("/api/connections/c-claude", json={"acts_for": 9999})
    assert response.status_code == 422


def test_setting_everyone_and_leaving_it_alone(client, db_session, household, pushes):
    add_connection(db_session, acts_for=household.jon.id)
    # A change that doesn't send acts_for leaves it as it is.
    client.put("/api/connections/c-claude", json={"name": "Claude 2"})
    db_session.expire_all()
    assert db_session.get(Connection, "c-claude").acts_for == household.jon.id
    response = client.put("/api/connections/c-claude", json={"acts_for": None})
    assert response.json()["acts_for"] == "Everyone"
    assert (
        pushes[-1]["message"].split("\n")[0] == "Connection 'Claude 2': Acts for: Jon -> Everyone."
    )


def test_the_page_lists_rally_calendars_and_each_connections_setting(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id, calendar_id=household.emma_cal.id)
    feed = Calendar(label="Work", url="https://x.invalid/a.ics", family_member_id=household.jon.id)
    db_session.add(feed)
    db_session.commit()
    body = client.get("/api/connections").json()
    assert body["calendars"] == [
        {
            "id": household.jon_cal.id,
            "label": "Jon's Calendar",
            "family_member_id": household.jon.id,
        },
        {
            "id": household.emma_cal.id,
            "label": "Emma's Calendar",
            "family_member_id": household.emma.id,
        },
    ]
    [view] = body["connections"]
    assert {k: view[k] for k in ("acts_for", "acts_for_id", "calendar_id", "calendar")} == {
        "acts_for": "Emma",
        "acts_for_id": household.emma.id,
        "calendar_id": household.emma_cal.id,
        "calendar": "Emma's Calendar",
    }


def test_describe_tells_rally_mcp_who_it_acts_for(db_session, household):
    conn = add_connection(db_session, acts_for=household.emma.id, calendar_id=household.emma_cal.id)
    described = connections.describe(db_session, conn, mcp_policy.tool_catalog(app))
    assert described["acts_for"] == "Emma"
    assert described["acts_for_id"] == household.emma.id
    assert (described["calendar_id"], described["calendar"]) == (
        household.emma_cal.id,
        "Emma's Calendar",
    )
    legacy = add_connection(db_session, id="legacy", name="Legacy", legacy=True)
    described = connections.describe(db_session, legacy, mcp_policy.tool_catalog(app))
    assert (described["acts_for"], described["calendar"]) == ("Everyone", None)


def test_a_deleted_calendar_reads_as_the_default(client, db_session, household):
    spare = Calendar(label="Spare", url="", family_member_id=household.emma.id, cal_type="native")
    db_session.add(spare)
    db_session.commit()
    add_connection(db_session, acts_for=household.emma.id, calendar_id=spare.id)
    db_session.delete(spare)
    db_session.commit()
    [view] = client.get("/api/connections").json()["connections"]
    assert (view["calendar_id"], view["calendar"]) == (None, None)


# --- Outside MCP -------------------------------------------------------------------


def test_acting_member_and_calendar_are_none_outside_mcp(db_session, household):
    add_connection(db_session, acts_for=household.emma.id)
    assert audit_context.current().source != audit_context.SOURCE_MCP
    assert connections.acting_member(db_session) is None
    assert connections.acting_calendar(db_session) is None


def test_the_ui_keeps_todays_defaults(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id, calendar_id=household.emma_cal.id)
    todo = client.post("/api/todos", json={"title": "Rake leaves"}).json()
    assert todo["assigned_to"] is None
    event = client.post("/api/events", json={"title": "Dinner", "start": "2026-11-02T18:00"})
    assert event.status_code == 201, event.text
    # The lowest-id Rally calendar, as before.
    assert event.json()["calendar_id"] == household.jon_cal.id


# --- Event calendar and attendee ----------------------------------------------------


def mcp_event(client, **body):
    payload = {"title": "Dentist", "start": "2026-11-02T09:00", **body}
    response = client.post("/api/events", json=payload, headers=as_mcp("create_event"))
    assert response.status_code == 201, response.text
    return response.json()


def attendee_ids(db, event_id):
    return sorted(
        a.family_member_id for a in db.query(EventAttendee).filter_by(event_id=event_id).all()
    )


def test_an_event_goes_on_the_connections_calendar(client, db_session, household):
    second = Calendar(
        label="Emma's Work", url="", family_member_id=household.emma.id, cal_type="native"
    )
    db_session.add(second)
    db_session.commit()
    add_connection(db_session, acts_for=household.emma.id, calendar_id=second.id)
    event = mcp_event(client)
    assert event["calendar_id"] == second.id
    assert attendee_ids(db_session, event["id"]) == [household.emma.id]


def test_with_no_calendar_chosen_it_goes_on_the_members_first(client, db_session, household):
    later = Calendar(
        label="Emma's Work", url="", family_member_id=household.emma.id, cal_type="native"
    )
    db_session.add(later)
    db_session.commit()
    add_connection(db_session, acts_for=household.emma.id)
    event = mcp_event(client)
    assert event["calendar_id"] == household.emma_cal.id
    assert attendee_ids(db_session, event["id"]) == [household.emma.id]


def test_a_deleted_calendar_falls_back_to_the_members_first(client, db_session, household):
    spare = Calendar(label="Spare", url="", family_member_id=household.emma.id, cal_type="native")
    db_session.add(spare)
    db_session.commit()
    add_connection(db_session, acts_for=household.emma.id, calendar_id=spare.id)
    assert client.delete(f"/api/calendars/{spare.id}").status_code in (200, 204)
    assert mcp_event(client)["calendar_id"] == household.emma_cal.id


def test_a_member_with_no_rally_calendar_gets_one(client, db_session, household, make_member):
    sam = make_member("Sam")
    add_connection(db_session, acts_for=sam.id)
    event = mcp_event(client)
    calendar = db_session.get(Calendar, event["calendar_id"])
    assert (calendar.label, calendar.family_member_id, calendar.cal_type) == (
        "Sam's Calendar",
        sam.id,
        "native",
    )
    assert attendee_ids(db_session, event["id"]) == [sam.id]
    # The next one uses it rather than making another.
    assert mcp_event(client, title="Again")["calendar_id"] == calendar.id


def test_named_calendar_and_attendees_override_the_defaults(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id)
    event = mcp_event(client, calendar_id=household.jon_cal.id, attendee_ids=[household.jon.id])
    assert event["calendar_id"] == household.jon_cal.id
    assert attendee_ids(db_session, event["id"]) == [household.jon.id]


def test_an_everyone_connection_uses_its_calendar_or_todays_default(client, db_session, household):
    add_connection(db_session, acts_for=None, calendar_id=household.emma_cal.id)
    event = mcp_event(client)
    assert event["calendar_id"] == household.emma_cal.id
    assert attendee_ids(db_session, event["id"]) == [household.emma.id]
    db_session.get(Connection, "c-claude").calendar_id = None
    db_session.commit()
    assert mcp_event(client, title="Again")["calendar_id"] == household.jon_cal.id


def test_the_legacy_connection_keeps_todays_default(client, db_session, household):
    add_connection(db_session, id="legacy", name="Claude (legacy)", legacy=True)
    response = client.post(
        "/api/events",
        json={"title": "Dentist", "start": "2026-11-02T09:00"},
        headers=as_mcp("create_event", connection="legacy"),
    )
    assert response.status_code == 201, response.text
    assert response.json()["calendar_id"] == household.jon_cal.id


# --- Task assignee -------------------------------------------------------------------


def mcp_todo(client, **body):
    response = client.post(
        "/api/todos", json={"title": "Finish the worksheet", **body}, headers=as_mcp("create_todo")
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_a_task_naming_nobody_goes_to_the_member_and_they_are_told(
    client, db_session, household, pushes
):
    add_connection(db_session, acts_for=household.emma.id)
    todo = mcp_todo(client)
    assert todo["assigned_to"] == household.emma.id
    assert [(p["user"], p["title"]) for p in pushes if p["user"] == "uemma"] == [
        ("uemma", "New Task: Finish the worksheet")
    ]


def test_assigned_to_null_is_everyone(client, db_session, household, pushes):
    add_connection(db_session, acts_for=household.emma.id)
    todo = mcp_todo(client, assigned_to=None)
    assert todo["assigned_to"] is None
    assert not [p for p in pushes if p["user"] == "uemma"]


def test_a_named_assignee_overrides_the_default(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id)
    assert mcp_todo(client, assigned_to=household.jon.id)["assigned_to"] == household.jon.id


def test_an_everyone_connection_leaves_a_task_unassigned(client, db_session, household):
    add_connection(db_session, acts_for=None)
    assert mcp_todo(client)["assigned_to"] is None


def test_updates_never_apply_the_default(client, db_session, household):
    add_connection(db_session, acts_for=household.emma.id)
    todo = mcp_todo(client, assigned_to=None)
    response = client.put(
        f"/api/todos/{todo['id']}", json={"title": "Renamed"}, headers=as_mcp("update_todo")
    )
    assert response.status_code == 200, response.text
    db_session.expire_all()
    assert db_session.get(Todo, todo["id"]).assigned_to is None


def test_nothing_is_created_on_a_refused_event(client, db_session, household, make_member):
    """A member's new calendar is kept with the event that needed it, not alone."""
    sam = make_member("Sam")
    add_connection(db_session, acts_for=sam.id)
    response = client.post(
        "/api/events",
        json={"title": "Bad", "start": "2026-11-02T09:00", "rrule": "FREQ=NONSENSE"},
        headers=as_mcp("create_event"),
    )
    assert response.status_code == 422
    db_session.expire_all()
    assert db_session.query(Calendar).filter_by(family_member_id=sam.id).count() == 0
    assert db_session.query(Event).count() == 0
