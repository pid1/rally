"""Home Screen widget support: GET /api/widget/today, the list additions, deep links.

Covers ``rally.widget`` (lateness, glance order, the next-event rule, deep
links, change checks), the widget endpoint, the to-do and shopping list
parameters a widget uses, the recurring "next" returned on completion, and the
deep-link pages.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from rally import widget
from rally.models import AuditEvent, Setting, Todo
from rally.utils.timezone import now_utc

CHICAGO = "America/Chicago"
# 2026-08-11 09:30 in Chicago (CDT, UTC-5).
MORNING = datetime(2026, 8, 11, 14, 30, tzinfo=UTC)
TODAY = date(2026, 8, 11)
BASE = "https://rally.example.ts.net"


@pytest.fixture
def chicago(db_session):
    db_session.add(Setting(key="local_timezone", value=CHICAGO))
    db_session.commit()


@pytest.fixture
def public_url(monkeypatch):
    monkeypatch.setenv(widget.PUBLIC_URL_ENV, BASE + "/")


def open_todo(make_todo, title, **kwargs):
    return make_todo(title, completed=False, completed_at=None, **kwargs)


# --- rally.widget ------------------------------------------------------------------


def test_days_late_counts_whole_local_days():
    assert widget.days_late("2026-08-04", TODAY) == 7
    assert widget.days_late("2026-08-11", TODAY) == 0
    assert widget.days_late("2026-08-20", TODAY) == 0
    assert widget.days_late(None, TODAY) is None
    assert widget.days_late("soon", TODAY) is None


def test_glance_order():
    created = datetime(2026, 8, 1, tzinfo=UTC)
    rows = {
        "stale": "2026-07-01",  # 41 days late
        "late_3": "2026-08-08",
        "late_10": "2026-08-01",
        "today": "2026-08-11",
        "next_week": "2026-08-18",
        "tomorrow": "2026-08-12",
        "undated": None,
    }
    ordered = sorted(rows, key=lambda k: widget.glance_rank(rows[k], created, TODAY))
    assert ordered == ["late_10", "late_3", "today", "tomorrow", "next_week", "undated", "stale"]


def test_undated_todos_read_newest_first():
    older = datetime(2026, 8, 1, tzinfo=UTC)
    newer = datetime(2026, 8, 5, tzinfo=UTC)
    assert widget.glance_rank(None, newer, TODAY) < widget.glance_rank(None, older, TODAY)


def _event(name, start_min, end_min, all_day=False):
    start = MORNING + timedelta(minutes=start_min)
    return {
        "id": name,
        "start": start,
        "end": MORNING + timedelta(minutes=end_min),
        "all_day": all_day,
    }


@pytest.mark.parametrize(
    ("events", "expected"),
    [
        # Nothing under way: the first one ahead.
        ([_event("a", 30, 60), _event("b", 90, 120)], "a"),
        # Under way, next one far off: stays on the current one.
        ([_event("now", -30, 30), _event("later", 60, 90)], "now"),
        # Under way 30 min, next one in 5: hands over.
        ([_event("now", -30, 30), _event("soon", 5, 60)], "soon"),
        # Next in 5, but the current one began 5 min ago: it stays.
        ([_event("now", -5, 30), _event("soon", 5, 60)], "now"),
        # Ended events never count; all-day only when nothing timed is left.
        ([_event("over", -60, -1), _event("allday", -600, 840, all_day=True)], "allday"),
        ([_event("allday", -600, 840, all_day=True), _event("a", 30, 60)], "a"),
        # A timed event of a day or more never hides a shorter one, however far off.
        ([_event("away", -1500, 15000), _event("later", 400, 460)], "later"),
        ([_event("away", -1500, 15000), _event("now", -30, 30)], "now"),
        ([_event("now", -30, 30), _event("away", 5, 1445)], "now"),
        # Just under a day still counts as an ordinary event.
        ([_event("shift", -60, 1379), _event("later", 400, 460)], "shift"),
        # It gives way to an all-day event too, and leads only when alone.
        ([_event("away", -1500, 15000), _event("allday", -600, 840, all_day=True)], "allday"),
        ([_event("away", -1500, 15000)], "away"),
        ([], None),
    ],
)
def test_next_event_rule(events, expected):
    chosen = widget.pick_next_event(events, MORNING)
    assert (chosen["id"] if chosen else None) == expected


def test_links_need_an_https_public_url(monkeypatch):
    monkeypatch.delenv(widget.PUBLIC_URL_ENV, raising=False)
    assert widget.todo_url(3) is None
    monkeypatch.setenv(widget.PUBLIC_URL_ENV, "http://rally.local:8000")
    assert widget.todo_url(3) is None
    monkeypatch.setenv(widget.PUBLIC_URL_ENV, BASE + "/")
    assert widget.todo_url(3) == f"{BASE}/todos/3"
    assert widget.shopping_item_url(4) == f"{BASE}/shopping/items/4"
    assert widget.event_url(5, "2026-08-11") == f"{BASE}/calendar/events/5?date=2026-08-11"
    assert widget.event_url(None, "2026-08-11") == f"{BASE}/calendar?date=2026-08-11"


# --- GET /api/widget/today -----------------------------------------------------------


def test_widget_today_empty_household_has_every_key(client, chicago, frozen_now):
    frozen_now(MORNING)
    body = client.get("/api/widget/today").json()
    assert body["timezone"] == CHICAGO
    assert body["generated_at"].startswith("2026-08-11T09:30:00-05:00")
    assert body["next_event"] is None
    assert body["events"] == []
    assert body["todos"] == {"open": 0, "late": 0, "due_today": 0, "items": []}
    assert body["shopping"] == {"open": 0, "items": []}


def test_widget_today_todos(client, chicago, frozen_now, make_todo, make_member, public_url):
    frozen_now(MORNING)
    jon = make_member("Jon")
    open_todo(make_todo, "Late", due_date="2026-08-04", assigned_to=jon.id, description="x" * 500)
    open_todo(make_todo, "Today", due_date="2026-08-11")
    open_todo(make_todo, "Undated")
    open_todo(make_todo, "Stale", due_date="2026-06-01")
    make_todo("Done")  # completed: never shown
    body = client.get("/api/widget/today").json()["todos"]
    assert (body["open"], body["late"], body["due_today"]) == (4, 2, 1)
    assert [t["title"] for t in body["items"]] == ["Late", "Today", "Undated", "Stale"]
    late = body["items"][0]
    assert late["days_late"] == 7
    assert late["assigned_to"] == "Jon"
    assert late["url"] == f"{BASE}/todos/{late['id']}"
    assert "description" not in late


def test_widget_today_shopping_reads_in_list_order(
    client, chicago, frozen_now, make_store, make_shopping_item
):
    frozen_now(MORNING)
    costco = make_store("Costco")
    aldi = make_store("Aldi")
    make_shopping_item("Bread")  # Anywhere: last
    make_shopping_item("Milk", store_id=costco.id, sort_order=1)
    make_shopping_item("Eggs", store_id=costco.id, sort_order=0)
    make_shopping_item("Kale", store_id=aldi.id)
    make_shopping_item("Bought", store_id=aldi.id, completed=True, completed_at=MORNING)
    body = client.get("/api/widget/today").json()["shopping"]
    assert body["open"] == 4
    assert [(i["name"], i["store_name"]) for i in body["items"]] == [
        ("Kale", "Aldi"),
        ("Eggs", "Costco"),
        ("Milk", "Costco"),
        ("Bread", None),
    ]


def test_widget_today_events_and_next(client, chicago, frozen_now, make_event):
    frozen_now(MORNING)
    make_event("Breakfast", start="2026-08-11T07:00", end="2026-08-11T08:00")  # over
    make_event("Standup", start="2026-08-11T09:00", end="2026-08-11T10:00", description="z" * 900)
    make_event("Lunch", start="2026-08-11T12:00", end="2026-08-11T13:00")
    make_event("Tomorrow", start="2026-08-12T09:00", end="2026-08-12T10:00")
    make_event("Day after", start="2026-08-13T09:00", end="2026-08-13T10:00")
    body = client.get("/api/widget/today").json()
    assert [e["title"] for e in body["events"]] == ["Standup", "Lunch", "Tomorrow"]
    assert body["next_event"]["title"] == "Standup"
    standup = body["events"][0]
    assert standup["external"] is False
    assert standup["start_ms"] == int(datetime(2026, 8, 11, 14, 0, tzinfo=UTC).timestamp() * 1000)
    assert "description" not in standup and "start" not in standup
    assert "member_color" in standup  # the owner's palette color, or None
    assert standup["key"] == f"{standup['id']}@2026-08-11"  # unique per occurrence


def test_widget_today_never_fetches_a_feed(
    client, db_session, chicago, frozen_now, make_member, monkeypatch
):
    """A feed with no cache yet is named as unavailable, never fetched live."""
    from rally.calendars import sources
    from rally.models import Calendar

    frozen_now(MORNING)
    member = make_member("Jon")
    db_session.add(
        Calendar(label="Work", url="https://example.invalid/work.ics", family_member_id=member.id)
    )
    db_session.commit()

    fetched = []
    monkeypatch.setattr(sources, "_fetch_ics", lambda *a, **k: fetched.append(a) or [])
    body = client.get("/api/widget/today").json()
    assert fetched == []
    assert any("Work" in name for name in body["unavailable_calendars"])


def test_widget_today_stays_small(client, chicago, frozen_now, make_todo, make_shopping_item):
    frozen_now(MORNING)
    for n in range(200):
        open_todo(make_todo, f"Task {n} " + "t" * 300, description="d" * 2000)
        make_shopping_item(f"Item {n} " + "i" * 300, note="n" * 2000)
    response = client.get("/api/widget/today")
    body = response.json()
    assert len(body["todos"]["items"]) == 20 and body["todos"]["open"] == 200
    assert len(body["shopping"]["items"]) == 40 and body["shopping"]["open"] == 200
    assert len(response.content) < 20_000


def test_widget_today_is_recorded_in_the_audit_log(client, db_session, chicago, make_todo):
    open_todo(make_todo, "Read me")
    response = client.get("/api/widget/today")
    assert response.status_code == 200
    db_session.expire_all()
    reads = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.request_id == response.headers["x-request-id"])
        .all()
    )
    assert "todo.read" in {e.action for e in reads}


# --- GET /api/todos additions --------------------------------------------------------


def test_list_todos_widget_parameters(client, chicago, frozen_now, make_todo):
    frozen_now(MORNING)
    open_todo(make_todo, "Next week", due_date="2026-08-18")
    open_todo(make_todo, "Late", due_date="2026-08-01")
    open_todo(make_todo, "Undated")
    make_todo("Done today", completed_at=MORNING.replace(tzinfo=None))

    default = client.get("/api/todos").json()
    assert len(default) == 4  # unchanged: open plus completed today

    rows = client.get("/api/todos", params={"open_only": True, "sort": "due"}).json()
    assert [r["title"] for r in rows] == ["Late", "Next week", "Undated"]
    assert [r["days_late"] for r in rows] == [10, 0, None]

    before = client.get("/api/todos", params={"due_before": "2026-08-11"}).json()
    assert [r["title"] for r in before] == ["Late"]


def test_todo_urls_follow_the_public_url(client, make_todo, public_url):
    todo = open_todo(make_todo, "Linked")
    [row] = client.get("/api/todos").json()
    assert row["url"] == f"{BASE}/todos/{todo.id}"


def test_todo_changes(client, chicago):
    since = now_utc().isoformat()
    assert client.get("/api/todos/changes", params={"since": since}).json()["changed"] is False
    created = client.post("/api/todos", json={"title": "New"}).json()
    assert client.get("/api/todos/changes", params={"since": since}).json()["changed"] is True

    after_create = now_utc().isoformat()
    assert (
        client.get("/api/todos/changes", params={"since": after_create}).json()["changed"] is False
    )
    client.delete(f"/api/todos/{created['id']}")
    assert (
        client.get("/api/todos/changes", params={"since": after_create}).json()["changed"] is True
    )


def test_todo_changes_counts_a_new_day(client, chicago):
    yesterday = (now_utc() - timedelta(days=1)).isoformat()
    assert client.get("/api/todos/changes", params={"since": yesterday}).json()["changed"] is True


def test_todo_changes_ignores_reads(client, chicago, make_todo):
    open_todo(make_todo, "Seen")
    since = now_utc().isoformat()
    client.get("/api/todos")
    assert client.get("/api/todos/changes", params={"since": since}).json()["changed"] is False


# --- Completing a recurring to-do ----------------------------------------------------


def test_completing_a_recurring_todo_returns_the_next_one(
    client, db_session, frozen_now, make_recurring_todo
):
    frozen_now(datetime(2026, 8, 11, 12, tzinfo=UTC))
    make_recurring_todo("Water plants", recurrence_type="daily", has_due_date=True)
    [first] = client.get("/api/todos").json()
    body = client.put(f"/api/todos/{first['id']}", json={"completed": True}).json()
    assert body["completed"] is True
    following = body["next_occurrence"]
    assert following["id"] != first["id"]
    assert following["due_date"] == "2026-08-12"
    assert db_session.get(Todo, following["id"]).completed is False


def test_next_is_the_one_after_not_an_older_one_left_open(
    client, db_session, frozen_now, make_recurring_todo
):
    frozen_now(datetime(2026, 8, 11, 12, tzinfo=UTC))
    series = make_recurring_todo("Water plants", recurrence_type="daily", has_due_date=True)
    [current] = client.get("/api/todos").json()
    db_session.add(Todo(title="Water plants", due_date="2026-08-05", recurring_todo_id=series.id))
    db_session.commit()
    body = client.put(f"/api/todos/{current['id']}", json={"completed": True}).json()
    assert body["next_occurrence"]["due_date"] == "2026-08-12"


def test_completing_a_plain_todo_has_no_next(client, make_todo):
    todo = open_todo(make_todo, "Once")
    body = client.put(f"/api/todos/{todo.id}", json={"completed": True}).json()
    assert body["next_occurrence"] is None


# --- GET /api/shopping/items additions -----------------------------------------------


def test_shopping_items_filters_and_store_names(
    client, frozen_now, make_store, make_shopping_item, public_url
):
    frozen_now(MORNING)
    costco = make_store("Costco")
    milk = make_shopping_item("Milk", store_id=costco.id)
    make_shopping_item("Bread")
    make_shopping_item("Eggs", store_id=costco.id, completed=True, completed_at=MORNING)

    rows = client.get("/api/shopping/items").json()
    assert {r["name"]: r["store_name"] for r in rows} == {
        "Milk": "Costco",
        "Bread": None,
        "Eggs": "Costco",
    }
    assert rows[0]["url"].startswith(f"{BASE}/shopping/items/")

    open_rows = client.get("/api/shopping/items", params={"open_only": True}).json()
    assert {r["name"] for r in open_rows} == {"Milk", "Bread"}
    at_costco = client.get(
        "/api/shopping/items", params={"open_only": True, "store_id": costco.id}
    ).json()
    assert [r["id"] for r in at_costco] == [milk.id]
    anywhere = client.get("/api/shopping/items", params={"store_id": 0}).json()
    assert [r["name"] for r in anywhere] == ["Bread"]


def test_shopping_writes_return_the_store_name(client, make_store):
    store = make_store("Aldi")
    created = client.post("/api/shopping/items", json={"name": "Kale", "store_id": store.id}).json()
    assert created["store_name"] == "Aldi"
    updated = client.put(f"/api/shopping/items/{created['id']}", json={"completed": True}).json()
    assert updated["store_name"] == "Aldi"


def test_shopping_changes(client, chicago):
    since = now_utc().isoformat()
    assert client.get("/api/shopping/changes", params={"since": since}).json()["changed"] is False
    client.post("/api/shopping/items", json={"name": "Milk"})
    assert client.get("/api/shopping/changes", params={"since": since}).json()["changed"] is True


# --- Occurrences --------------------------------------------------------------------


def test_occurrences_carry_epoch_ms_and_links(client, chicago, make_event, public_url):
    event = make_event("Dentist", start="2026-08-11T09:00", end="2026-08-11T10:00")
    [row] = client.get("/api/events", params={"start": "2026-08-11", "end": "2026-08-12"}).json()[
        "occurrences"
    ]
    assert row["start_ms"] == int(datetime(2026, 8, 11, 14, 0, tzinfo=UTC).timestamp() * 1000)
    assert row["end_ms"] - row["start_ms"] == 3_600_000
    assert row["url"] == f"{BASE}/calendar/events/{event.id}?date=2026-08-11"


# --- Deep-link pages ----------------------------------------------------------------


def test_deep_link_pages(client):
    todo = client.get("/todos/392")
    assert todo.status_code == 200
    assert "const LINKED_TODO_ID = 392;" in todo.text
    item = client.get("/shopping/items/7")
    assert item.status_code == 200
    assert "const LINKED_ITEM_ID = 7;" in item.text
    event = client.get("/calendar/events/5", params={"date": "2026-08-11"})
    assert event.status_code == 200
    assert "const LINKED_EVENT_ID = 5;" in event.text
    assert 'const LINKED_DATE = "2026-08-11";' in event.text
    day = client.get("/calendar", params={"date": "2026-08-11"})
    assert 'const LINKED_DATE = "2026-08-11";' in day.text


def test_deep_link_pages_never_echo_a_bad_date(client):
    page = client.get("/calendar/events/5", params={"date": "</script><script>alert(1)"})
    assert page.status_code == 200
    assert "alert(1)" not in page.text
    assert "const LINKED_DATE = null;" in page.text


def test_plain_pages_have_no_link(client):
    assert "const LINKED_TODO_ID = null;" in client.get("/todo").text
    assert "const LINKED_ITEM_ID = null;" in client.get("/shopping").text
    assert "const LINKED_EVENT_ID = null;" in client.get("/calendar").text


# --- MCP policy ---------------------------------------------------------------------


def _generated(name):
    from rally.audit import mcp_policy
    from rally.main import app

    spec = mcp_policy.openapi_for_mcp(app)
    for ops in spec["paths"].values():
        for op in ops.values():
            if op["operationId"] == name:
                return op["x-rally-mcp"]
    raise AssertionError(f"{name} is not generated")


@pytest.mark.parametrize(
    "name", ["preview_recurrence", "event_describe_rule", "event_describe_reminder"]
)
def test_pure_posts_are_read_only_but_keep_their_scope(name):
    meta = _generated(name)
    assert meta["annotations"]["readOnlyHint"] is True
    assert meta["annotations"]["idempotentHint"] is True
    assert meta["scope"].endswith(":write")  # no connection's permissions move


def test_check_all_is_an_idempotent_write():
    hints = _generated("packing_check_all")["annotations"]
    assert hints == {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }


def test_change_checks_are_generated_read_tools():
    assert _generated("todo_changes")["scope"] == "todos:read"
    assert _generated("shopping_changes")["scope"] == "shopping:read"


def test_widget_today_is_a_read_only_hand_written_tool():
    from rally import connections
    from rally.audit import mcp_policy
    from rally.main import app

    catalog = mcp_policy.tool_catalog(app)
    assert catalog["widget_today"].scope == "widget:read"
    assert "widget_today" in connections.preset_tools("read_only", catalog)
    assert mcp_policy.call_denial(catalog, "widget_today", "GET", "/api/widget/today") is None
    assert mcp_policy.call_denial(catalog, "widget_today", "GET", "/api/todos") is not None
