"""Shared test fixtures.

Provides an isolated in-memory database and test client, seed factories for the
core models, a deterministic-time fixture, a timezone-setting fixture, and
fixtures that stub the external boundaries (HTTP, LLM clients, CalDAV) so no
test ever touches the network.

The app's real database (``rally.db``) is never touched. ``RALLY_DB_PATH`` is
set below, before ``rally.database`` is imported, so the app's own engine is an
empty in-memory database: code that opens ``SessionLocal()`` itself, as the
generator does, cannot reach a developer's data whatever a test forgets to
stub. The ``get_db`` override replaces that engine for request handling, and the
``TestClient`` is used without its lifespan context manager so the startup
``init_db()`` never runs.
"""

import importlib
import os
from datetime import UTC, datetime
from types import SimpleNamespace

os.environ["RALLY_DB_PATH"] = ":memory:"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from rally.database import Base, get_db
from rally.main import app
from rally.models import (
    Calendar,
    Event,
    EventAttendee,
    FamilyMember,
    MealPlan,
    PackingListDay,
    PackingListDayTemplate,
    PackingListTemplate,
    PrepItem,
    PrepLocation,
    PrepRefreshNotice,
    RecurringTodo,
    Setting,
    ShoppingItem,
    ShoppingItemHistory,
    ShoppingStore,
    Todo,
)

# --- Process-wide caches -------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_anthropic_model_max_cache():
    """The generator caches each Anthropic model's maximum output tokens for the
    life of the process; clear it so no test sees another test's lookup."""
    from rally.generator import generate

    generate._ANTHROPIC_MODEL_MAX_TOKENS.clear()
    yield
    generate._ANTHROPIC_MODEL_MAX_TOKENS.clear()


# --- Audit schema for migration tests -------------------------------------------


@pytest.fixture
def apply_audit_migration():
    """Run migration 041 against ``RALLY_DB_PATH``.

    A migration test that builds a database from one old migration and then
    writes through the ORM needs the audit table too: every ORM write is
    audited, and in a real install 041 always runs after the older ones.
    """
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).parent.parent / "migrations" / "migrate_041_add_audit_log.py"
    spec = importlib.util.spec_from_file_location("migrate_041_add_audit_log", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.migrate


@pytest.fixture(autouse=True)
def config_toml(monkeypatch, tmp_path):
    """Point Rally's ``config.toml`` lookup at a file no test has written.

    The timezone falls back to ``config.toml`` when Settings has no row, and a
    developer's checkout usually has one, so without this a test's "today"
    would depend on whose machine runs it. A test that wants the fallback
    writes the returned path.
    """
    from rally.utils import settings

    path = tmp_path / "config.toml"
    monkeypatch.setattr(settings, "config_toml_path", lambda: path)
    return path


# --- Database + client ---------------------------------------------------------


@pytest.fixture
def db_session():
    """A fresh in-memory database for a single test.

    ``StaticPool`` keeps every connection pointed at the same in-memory
    database, so rows a test seeds are visible to the request handlers (which
    each open their own session on the same engine).
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    testing_session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = testing_session_local()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture
def client(db_session: Session):
    """A ``TestClient`` whose ``get_db`` dependency uses the test database."""

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


# --- Seed factories ------------------------------------------------------------
#
# Each returns a callable so a test can seed several rows with per-call overrides,
# e.g. `make_todo("Buy milk", completed_at=PAST)`. All commit and refresh so the
# returned instance has its primary key populated.


@pytest.fixture
def make_member(db_session: Session):
    def _make(name: str = "Alex", **kwargs) -> FamilyMember:
        member = FamilyMember(name=name, **kwargs)
        db_session.add(member)
        db_session.commit()
        db_session.refresh(member)
        return member

    return _make


@pytest.fixture
def make_todo(db_session: Session):
    def _make(
        title: str = "A task",
        *,
        description: str | None = None,
        completed: bool = True,
        completed_at: datetime | None = datetime(2020, 1, 1, 12, 0, 0),
        assigned_to: int | None = None,
        due_date: str | None = None,
        created_at: datetime | None = None,
        **kwargs,
    ) -> Todo:
        todo = Todo(
            title=title,
            description=description,
            completed=completed,
            completed_at=completed_at,
            assigned_to=assigned_to,
            due_date=due_date,
            **kwargs,
        )
        if created_at is not None:
            todo.created_at = created_at
        db_session.add(todo)
        db_session.commit()
        db_session.refresh(todo)
        return todo

    return _make


@pytest.fixture
def make_recurring_todo(db_session: Session):
    def _make(
        title: str = "Recurring task",
        *,
        recurrence_type: str = "daily",
        recurrence_day: int | None = None,
        custom_rule: dict | None = None,
        active: bool = True,
        **kwargs,
    ) -> RecurringTodo:
        rt = RecurringTodo(
            title=title,
            recurrence_type=recurrence_type,
            recurrence_day=recurrence_day,
            custom_rule=custom_rule,
            active=active,
            **kwargs,
        )
        db_session.add(rt)
        db_session.commit()
        db_session.refresh(rt)
        return rt

    return _make


@pytest.fixture
def make_meal_plan(db_session: Session):
    def _make(
        date: str = "2026-01-01",
        *,
        plan: str = "Pasta",
        meal_type: str = "Dinner",
        rating: int | None = None,
        **kwargs,
    ) -> MealPlan:
        dp = MealPlan(date=date, plan=plan, meal_type=meal_type, rating=rating, **kwargs)
        db_session.add(dp)
        db_session.commit()
        db_session.refresh(dp)
        return dp

    return _make


@pytest.fixture
def make_store(db_session: Session):
    def _make(name: str = "Costco", **kwargs) -> ShoppingStore:
        store = ShoppingStore(name=name, **kwargs)
        db_session.add(store)
        db_session.commit()
        db_session.refresh(store)
        return store

    return _make


@pytest.fixture
def make_shopping_item(db_session: Session):
    def _make(
        name: str = "Milk",
        *,
        note: str | None = None,
        store_id: int | None = None,
        completed: bool = False,
        completed_at: datetime | None = None,
        created_at: datetime | None = None,
        **kwargs,
    ) -> ShoppingItem:
        item = ShoppingItem(
            name=name,
            note=note,
            store_id=store_id,
            completed=completed,
            completed_at=completed_at,
            **kwargs,
        )
        if created_at is not None:
            item.created_at = created_at
        db_session.add(item)
        db_session.commit()
        db_session.refresh(item)
        return item

    return _make


@pytest.fixture
def make_item_history(db_session: Session):
    def _make(
        name: str = "Milk",
        *,
        store_id: int | None = None,
        times_added: int = 1,
        last_added_at: datetime | None = None,
        **kwargs,
    ) -> ShoppingItemHistory:
        row = ShoppingItemHistory(
            name_key=name.strip().casefold(),
            name=name,
            store_id=store_id,
            times_added=times_added,
            **kwargs,
        )
        if last_added_at is not None:
            row.last_added_at = last_added_at
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        return row

    return _make


@pytest.fixture
def make_packing_day(db_session: Session):
    """A packing list on a date, written straight to the database — the way a
    test puts one on a past day, which the API refuses (#281's model).

    ``template_ids`` are the templates it includes, in order; ``name``
    defaults to the first one's. Does not commit unless ``commit``.
    """

    def _make(
        date: str,
        template_ids=(),
        *,
        name: str | None = None,
        commit: bool = False,
        **kwargs,
    ) -> PackingListDay:
        template_ids = list(template_ids)
        if name is None and template_ids:
            name = db_session.get(PackingListTemplate, template_ids[0]).name
        if not template_ids and "pack_days_before" not in kwargs:
            kwargs["pack_days_before"] = 0
        day = PackingListDay(name=name or "Packing list", date=date, **kwargs)
        db_session.add(day)
        db_session.flush()
        for position, template_id in enumerate(template_ids):
            db_session.add(
                PackingListDayTemplate(
                    day_id=day.id, packing_list_template_id=template_id, position=position
                )
            )
        db_session.flush()
        if commit:
            db_session.commit()
        return day

    return _make


@pytest.fixture
def make_native_calendar(db_session: Session, make_member):
    """A Rally-owned calendar, plus the member who owns it if none is given."""

    def _make(owner=None, label: str | None = None) -> Calendar:
        owner = owner or make_member("Alex")
        calendar = Calendar(
            label=label or f"{owner.name}'s Calendar",
            url="",
            family_member_id=owner.id,
            cal_type="native",
        )
        db_session.add(calendar)
        db_session.commit()
        db_session.refresh(calendar)
        return calendar

    return _make


@pytest.fixture
def make_event(db_session: Session, make_native_calendar):
    """A native event, with times given as local wall clock in ``tzid``.

    Times go through the same ``resolve_event_times`` the API uses, so a test
    never hand-computes a UTC instant — hand-computed instants are how a test
    ends up asserting the bug rather than the behavior.
    """
    from rally.calendars.inputs import resolve_event_times

    def _make(
        title: str = "An event",
        *,
        start: str = "2026-08-11T09:00",
        end: str | None = None,
        all_day: bool = False,
        tzid: str = "America/Chicago",
        rrule: str | None = None,
        notify_minutes_before: int | None = None,
        reminders: list | None = None,
        attendees: list | None = None,
        calendar=None,
        location: str | None = None,
        description: str | None = None,
    ) -> Event:
        calendar = calendar or make_native_calendar()
        times = resolve_event_times(start=start, end=end, all_day=all_day, tzid=tzid)
        event = Event(
            calendar_id=calendar.id,
            uid=f"rally-test-{title.lower().replace(' ', '-')}-{start}@rally.local",
            title=title,
            location=location,
            description=description,
            rrule=rrule,
            **times,
        )
        db_session.add(event)
        db_session.commit()
        db_session.refresh(event)

        # ``notify_minutes_before`` is shorthand for one timed reminder, the
        # shape every event had before #336; ``reminders`` takes the list.
        from rally.calendars.reminders import Reminder, set_reminders

        wanted = list(reminders or [])
        if notify_minutes_before is not None:
            wanted.append(Reminder(minutes_before=notify_minutes_before))
        if wanted:
            set_reminders(db_session, event.id, None, wanted)
            db_session.commit()

        for member in attendees or []:
            db_session.add(EventAttendee(event_id=event.id, family_member_id=member.id))
        if attendees:
            db_session.commit()
        return event

    return _make


@pytest.fixture
def mock_pushover(monkeypatch):
    """Stub the Pushover transport. No test may reach the real API.

    Records every delivery in ``.sent``; ``.fail_with(message)`` makes the next
    and subsequent sends raise until ``.succeed()``.
    """
    import rally.notifications as notifications

    class Recorder:
        def __init__(self):
            self.sent: list[dict] = []
            self._error: str | None = None

        def fail_with(self, message: str) -> None:
            self._error = message

        def succeed(self) -> None:
            self._error = None

        def __call__(self, token, user_key, message, *, title="Rally", device=None):
            if self._error:
                raise notifications.PushoverError(self._error)
            self.sent.append(
                {
                    "token": token,
                    "user": user_key,
                    "message": message,
                    "title": title,
                    "device": device,
                }
            )

    recorder = Recorder()
    monkeypatch.setattr(notifications, "send_pushover", recorder)
    return recorder


@pytest.fixture
def make_setting(db_session: Session):
    def _make(key: str, value: str) -> Setting:
        row = db_session.get(Setting, key)
        if row is None:
            row = Setting(key=key, value=value)
            db_session.add(row)
        else:
            row.value = value
        db_session.commit()
        return row

    return _make


# --- Deterministic time --------------------------------------------------------
#
# `today_utc()`/`today_local()` resolve `now_utc` from the timezone module at call
# time, so patching the canonical function covers them transitively. Modules that
# did `from rally.utils.timezone import now_utc` and *call it directly* each hold
# their own binding, so those must be patched individually. (Module-level column
# defaults like `default=now_utc` capture the function at class-definition time
# and are not affected — seed timestamps explicitly when they matter.)
_NOW_UTC_IMPORTERS = (
    "rally.routers.recurring_todos",
    "rally.routers.todos",
    "rally.routers.shopping",
    "rally.routers.dashboard",
    "rally.routers.events",
    "rally.routers.busy",
    "rally.routers.settings",
    "rally.routers.widget",
    "rally.widget",
    "rally.generator.generate",
    "rally.notifications",
    # The cache's staleness check: unfrozen, a cache written at the frozen
    # "now" goes stale by the wall clock and a read fetches the feed.
    "rally.calendars.cache",
    "rally.calendars.sources",
)


@pytest.fixture
def frozen_now(monkeypatch):
    """Freeze `now_utc` to a chosen instant for the duration of a test.

    Returns a callable: ``frozen_now(datetime(2026, 7, 22, 12, tzinfo=UTC))``.
    A naive datetime is assumed to be UTC.
    """
    import rally.utils.timezone as tz

    def freeze(instant: datetime) -> datetime:
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)

        def fake_now_utc() -> datetime:
            return instant

        monkeypatch.setattr(tz, "now_utc", fake_now_utc)
        for name in _NOW_UTC_IMPORTERS:
            module = importlib.import_module(name)
            if getattr(module, "now_utc", None) is not None:
                monkeypatch.setattr(module, "now_utc", fake_now_utc)
        return instant

    return freeze


@pytest.fixture
def local_timezone(make_setting):
    """Set the ``local_timezone`` setting; returns a setter.

    Defaults to a non-UTC zone so timezone-dependent code paths are actually
    exercised rather than collapsing to the UTC no-op.
    """

    def set_tz(tz_name: str = "America/Chicago") -> str:
        make_setting("local_timezone", tz_name)
        return tz_name

    return set_tz


# --- External boundary stubs ---------------------------------------------------
#
# All LLM/HTTP/CalDAV calls are reached via lazy in-function imports, so patching
# the module attribute (requests.get, anthropic.Anthropic, openai.OpenAI,
# caldav.DAVClient) intercepts them regardless of how the caller imported them.


class FakeResponse:
    """Minimal stand-in for a ``requests`` response."""

    def __init__(
        self, *, text: str = "", status_code: int = 200, json_data=None, headers: dict | None = None
    ):
        self.text = text
        self.status_code = status_code
        self._json = json_data
        # A real response always has headers; code that reads ETag or
        # Last-Modified for conditional requests needs them to exist.
        self.headers = headers or {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")


@pytest.fixture
def mock_requests(monkeypatch):
    """Stub ``requests.get``. Configure via ``.set_response(...)`` or
    ``.set_handler(fn)``; inspect ``.calls``."""
    import requests

    calls: list[dict] = []
    holder = {"response": FakeResponse()}

    def fake_get(url, *args, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        resp = holder["response"]
        return resp(url, *args, **kwargs) if callable(resp) else resp

    monkeypatch.setattr(requests, "get", fake_get)

    class MockRequests:
        def __init__(self):
            self.calls = calls

        def set_response(self, **kwargs):
            holder["response"] = FakeResponse(**kwargs)

        def set_handler(self, fn):
            holder["response"] = fn

    return MockRequests()


@pytest.fixture
def mock_llm(monkeypatch):
    """Stub the ``anthropic`` and ``openai`` client classes so no LLM is called.

    Both fakes record their ``create`` kwargs in ``.calls`` and return a canned
    completion shaped like the real client responses.
    """
    import anthropic
    import openai

    calls: list[tuple] = []

    class FakeMessages:
        def create(self, **kwargs):
            calls.append(("anthropic", kwargs))
            return SimpleNamespace(content=[SimpleNamespace(text="ok")])

    class FakeModels:
        def retrieve(self, model_id):
            calls.append(("models.retrieve", model_id))
            return SimpleNamespace(id=model_id, max_tokens=200000)

    class FakeAnthropic:
        def __init__(self, **kwargs):
            self.init_kwargs = kwargs
            self.messages = FakeMessages()
            self.models = FakeModels()

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(("openai", kwargs))
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.init_kwargs = kwargs
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
    return SimpleNamespace(calls=calls)


@pytest.fixture
def mock_caldav(monkeypatch):
    """Stub ``caldav.DAVClient`` so CalDAV connections are never opened.

    Records interactions in ``.calls`` and returns configurable events from
    ``.search()`` (set via ``.set_events([...])``).
    """
    import caldav

    calls: list[tuple] = []
    holder = {"events": []}

    class FakeCalendar:
        def search(self, **kwargs):
            calls.append(("search", kwargs))
            return list(holder["events"])

    class FakePrincipal:
        def calendars(self):
            calls.append(("calendars", {}))
            return [FakeCalendar()]

    class FakeDAVClient:
        def __init__(self, **kwargs):
            calls.append(("client", kwargs))

        def principal(self):
            return FakePrincipal()

    monkeypatch.setattr(caldav, "DAVClient", FakeDAVClient)

    controller = SimpleNamespace(calls=calls)
    controller.set_events = lambda events: holder.__setitem__("events", events)
    return controller


# --- Preparedness --------------------------------------------------------------


@pytest.fixture
def make_prep_location(db_session: Session):
    def _make(name: str = "Garage", *, sort_order: int = 0, **kwargs) -> PrepLocation:
        loc = PrepLocation(name=name, sort_order=sort_order, **kwargs)
        db_session.add(loc)
        db_session.commit()
        db_session.refresh(loc)
        return loc

    return _make


@pytest.fixture
def make_prep_item(db_session: Session):
    def _make(
        name: str = "Canned chili",
        *,
        quantity: str | None = None,
        location_id: int | None = None,
        notes: str | None = None,
        refresh_mode: str = "none",
        refresh_interval_months: int | None = None,
        next_refresh_date: str | None = None,
        remind_days_before: int | None = None,
        **kwargs,
    ) -> PrepItem:
        item = PrepItem(
            name=name,
            quantity=quantity,
            location_id=location_id,
            notes=notes,
            refresh_mode=refresh_mode,
            refresh_interval_months=refresh_interval_months,
            next_refresh_date=next_refresh_date,
            remind_days_before=remind_days_before,
            **{"schedule_date": next_refresh_date, **kwargs},
        )
        db_session.add(item)
        db_session.commit()
        db_session.refresh(item)
        return item

    return _make


@pytest.fixture
def make_prep_notice(db_session: Session):
    def _make(item_id: int, refresh_date: str, *, sent_on: str = "2026-08-15") -> PrepRefreshNotice:
        row = PrepRefreshNotice(
            notice_key=f"{item_id}:{refresh_date}",
            item_id=item_id,
            refresh_date=refresh_date,
            sent_on=sent_on,
        )
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        return row

    return _make


@pytest.fixture
def prep_pushover(make_setting, db_session: Session):
    """An install token plus one family member who can actually be reached."""
    make_setting("pushover_app_token", "test-app-token")
    member = FamilyMember(name="Jon", pushover_user_key="test-user-key")
    db_session.add(member)
    db_session.commit()
    db_session.refresh(member)
    return member
