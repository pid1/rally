"""Printed dates and yearly refresh schedules on preparedness stock.

Two dates can govern an item: what its schedule says and what its package says.
The earlier one counts, and most of these tests are about when each of the two
may move. A date that quietly slips to next year is stock nobody replaces.
"""

import json
from datetime import UTC, date, datetime

import pytest

from rally import preparedness
from rally.golist import render_markdown
from rally.models import AuditEvent, PrepItem
from rally.prep_review import build_inventory_text
from rally.preparedness import mark_refreshed, month_list, next_month_start, refresh_reason

ITEMS = "/api/preparedness/items"
PREVIEW = "/api/preparedness/schedule/preview"
OCTOBER = {"refresh_mode": "annual", "refresh_months": [10]}


@pytest.fixture
def on(monkeypatch):
    """Set the family's today, and the clock rows are stamped with."""

    def _set(iso: str) -> date:
        day = date.fromisoformat(iso)
        monkeypatch.setattr(preparedness, "today_for", lambda db: day)
        return day

    return _set


def add(client, **fields):
    response = client.post(ITEMS, json={"name": "Antihistamine", **fields})
    assert response.status_code == 201, response.text
    return response.json()


class TestAYearlySchedule:
    @pytest.mark.parametrize(
        ("added", "printed", "expected", "reason"),
        [
            pytest.param("2026-12-26", None, "2027-10-01", "Every October", id="no-printed-date"),
            pytest.param("2026-12-26", "2028-03", "2027-10-01", "Every October", id="later"),
            pytest.param("2026-12-26", "2027-06", "2027-06-30", "Printed date", id="sooner"),
            pytest.param("2027-09-20", None, "2028-10-01", "Every October", id="just-before"),
            pytest.param("2027-07-15", None, "2027-10-01", "Every October", id="midsummer"),
            pytest.param("2027-09-01", None, "2027-10-01", "Every October", id="30-days"),
            pytest.param("2027-09-02", None, "2028-10-01", "Every October", id="29-days"),
        ],
    )
    def test_the_first_date(self, client, on, added, printed, expected, reason):
        on(added)
        item = add(client, **OCTOBER, expires_on=printed)
        assert (item["next_refresh_date"], item["refresh_reason"]) == (expected, reason)

    def test_several_months(self, client, on):
        on("2026-12-26")
        item = add(client, refresh_mode="annual", refresh_months=[10, 4, 10])
        assert item["refresh_months"] == [4, 10]
        assert item["next_refresh_date"] == "2027-04-01"
        assert item["refresh_reason"] == "Every April and October"

    @pytest.mark.parametrize(
        "fields",
        [
            {"refresh_mode": "annual"},
            {"refresh_mode": "annual", "refresh_months": []},
            {"refresh_mode": "annual", "refresh_months": [13]},
            {"refresh_mode": "annual", "refresh_months": [0]},
            {**OCTOBER, "refresh_interval_months": 12},
            {**OCTOBER, "next_refresh_date": "2027-10-01"},
            {"refresh_mode": "interval", "refresh_interval_months": 6, "refresh_months": [10]},
            {"refresh_mode": "none", "refresh_months": [10]},
        ],
    )
    def test_incoherent_schedules_are_refused(self, client, fields):
        assert client.post(ITEMS, json={"name": "x", **fields}).status_code == 422

    def test_editing_an_overdue_item_does_not_send_it_to_next_year(self, client, on):
        on("2027-07-15")
        item = add(client, **OCTOBER)
        on("2027-10-08")
        # The form sends every field back, changed or not.
        edited = client.put(
            f"{ITEMS}/{item['id']}", json={"name": "Antihistamine", "notes": "Top tray", **OCTOBER}
        ).json()
        assert edited["next_refresh_date"] == "2027-10-01"
        assert edited["status"] == "overdue"

    def test_changing_the_months_works_the_date_out_again(self, client, on):
        on("2026-12-26")
        item = add(client, **OCTOBER)
        edited = client.put(f"{ITEMS}/{item['id']}", json={"refresh_months": [5]}).json()
        assert edited["next_refresh_date"] == "2027-05-01"

    def test_stock_already_on_the_shelf_gets_the_very_next_date(self, client, on, db_session):
        """The 30 days are for fresh stock. This has been there since spring."""
        on("2027-09-20")
        item = add(client)
        db_session.get(PrepItem, item["id"]).created_at = datetime(2027, 3, 1, tzinfo=UTC)
        db_session.commit()
        edited = client.put(f"{ITEMS}/{item['id']}", json=OCTOBER).json()
        assert edited["next_refresh_date"] == "2027-10-01"

    def test_leaving_it_takes_its_date_and_months_along(self, client, on):
        on("2026-12-26")
        item = add(client, **OCTOBER)
        edited = client.put(f"{ITEMS}/{item['id']}", json={"refresh_mode": "none"}).json()
        assert edited["next_refresh_date"] is None
        assert edited["refresh_months"] is None

    def test_an_item_sent_back_as_it_was_read_is_unchanged(self, client, on):
        on("2026-12-26")
        for fields in (
            {**OCTOBER, "expires_on": "2027-06"},
            {"refresh_mode": "none", "expires_on": "2027-06"},
            {"refresh_mode": "interval", "refresh_interval_months": 12, "expires_on": "2027-06"},
        ):
            item = add(client, **fields)
            again = client.put(f"{ITEMS}/{item['id']}", json=item).json()
            assert again["schedule_date"] == item["schedule_date"], fields
            assert again["next_refresh_date"] == "2027-06-30", fields


class TestAPrintedDate:
    def test_a_month_is_good_until_its_last_day(self, client):
        assert add(client, expires_on="2028-02")["expires_on"] == "2028-02-29"
        assert add(client, expires_on="2027-04-09")["expires_on"] == "2027-04-09"

    @pytest.mark.parametrize("bad", ["2027-13", "2027-02-30", "Jun 2027", "2027"])
    def test_anything_else_is_refused(self, client, bad):
        assert client.post(ITEMS, json={"name": "x", "expires_on": bad}).status_code == 422

    def test_it_counts_without_a_schedule(self, client):
        """Stock that expires in silence is the failure this feature cannot have."""
        item = add(client, expires_on="2020-06")
        assert item["refresh_mode"] == "none"
        assert item["status"] == "overdue"
        assert item["refresh_reason"] == "Printed date"

    def test_clearing_it_brings_the_schedule_back(self, client, on):
        on("2026-12-26")
        item = add(
            client, refresh_mode="date", next_refresh_date="2027-12-01", expires_on="2027-06"
        )
        assert item["next_refresh_date"] == "2027-06-30"
        edited = client.put(f"{ITEMS}/{item['id']}", json={"expires_on": None}).json()
        assert edited["next_refresh_date"] == "2027-12-01"
        assert edited["refresh_reason"] == "Chosen date"

    def test_an_interval_edited_without_a_date_is_still_scheduled(self, client, on):
        on("2026-12-26")
        item = add(client, refresh_mode="interval", refresh_interval_months=6)
        edited = client.put(f"{ITEMS}/{item['id']}", json={"next_refresh_date": None}).json()
        assert edited["next_refresh_date"] == "2027-06-26"


class TestRefreshing:
    def refresh(self, client, item, **body):
        response = client.post(f"{ITEMS}/{item['id']}/refresh", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def test_december_goes_to_the_following_october(self, client, on):
        on("2026-12-26")
        item = self.refresh(client, add(client, **OCTOBER), on="2027-12-10")
        assert item["next_refresh_date"] == "2028-10-01"

    def test_the_old_printed_date_goes_with_the_old_stock(self, client, on):
        on("2026-12-26")
        item = self.refresh(client, add(client, **OCTOBER, expires_on="2027-06"), on="2027-06-28")
        assert item["expires_on"] is None
        assert item["next_refresh_date"] == "2027-10-01"

    def test_the_new_printed_date_counts(self, client, on):
        on("2026-12-26")
        item = add(client, **OCTOBER, expires_on="2027-06")
        item = self.refresh(client, item, on="2027-06-28", expires_on="2027-08")
        assert item["next_refresh_date"] == "2027-08-31"
        assert item["schedule_date"] == "2027-10-01"

    def test_an_early_swap_is_not_due_again_days_later(self, client, on):
        on("2026-12-26")
        item = self.refresh(client, add(client, **OCTOBER), on="2027-09-20")
        assert item["next_refresh_date"] == "2028-10-01"

    def test_a_swap_made_when_a_long_reminder_arrives_answers_it(self, client, on):
        """45 days out is past the 30-day rule, but it is what the reminder asked for."""
        on("2026-12-26")
        item = add(client, **OCTOBER, remind_days_before=60)
        assert self.refresh(client, item, on="2027-08-17")["next_refresh_date"] == "2028-10-01"

    def test_a_swap_nobody_was_reminded_of_keeps_the_next_date(self, client, on):
        on("2026-12-26")
        item = self.refresh(client, add(client, **OCTOBER), on="2027-07-04")
        assert item["next_refresh_date"] == "2027-10-01"

    def test_stock_with_only_a_printed_date_stays_scheduled_by_it(self, db_session, make_prep_item):
        item = make_prep_item(expires_on="2027-06-30", next_refresh_date="2027-06-30")
        mark_refreshed(db_session, item, date(2027, 6, 1), "2029-06-30")
        assert item.next_refresh_date == "2029-06-30"
        mark_refreshed(db_session, item, date(2029, 6, 1))
        assert item.next_refresh_date is None


class TestPreview:
    def test_it_answers_and_saves_nothing(self, client, on, db_session):
        on("2026-12-26")
        answer = client.post(PREVIEW, json={**OCTOBER, "expires_on": "2027-06"})
        assert answer.json() == {
            "next_refresh_date": "2027-06-30",
            "refresh_reason": "Printed date",
            "needs_printed_date": False,
        }
        assert db_session.query(PrepItem).count() == 0

    def test_a_saved_item_is_the_starting_point_and_is_not_touched(self, client, on):
        on("2027-07-15")
        item = add(client, **OCTOBER)
        on("2027-10-08")
        same = client.post(PREVIEW, json={"item_id": item["id"], **OCTOBER}).json()
        assert same["next_refresh_date"] == "2027-10-01"
        moved = client.post(PREVIEW, json={"item_id": item["id"], "refresh_months": [12]}).json()
        assert moved["next_refresh_date"] == "2027-12-01"
        assert client.get(f"{ITEMS}/{item['id']}").json()["next_refresh_date"] == "2027-10-01"

    def test_it_refuses_what_a_save_would(self, client):
        assert client.post(PREVIEW, json={"refresh_mode": "annual"}).status_code == 422
        assert client.post(PREVIEW, json={"item_id": 999}).status_code == 404


class TestNotes:
    NOTES = "Lid: gauze, tape\n\nTray: burn gel"

    def test_line_breaks_survive_and_empty_is_fine(self, client):
        assert add(client, notes=self.NOTES)["notes"] == self.NOTES
        assert add(client, notes=None)["notes"] is None
        assert add(client, notes="")["notes"] == ""

    def test_the_markdown_go_list_keeps_every_line_with_its_item(self, make_prep_item):
        text = render_markdown([(None, "Truck", [make_prep_item(notes=self.NOTES)])], date.today())
        assert "      Lid: gauze, tape\n\n      Tray: burn gel\n" in text

    def test_the_review_reads_one_line_per_item(self, db_session, make_prep_item):
        make_prep_item(notes=self.NOTES)
        text, _count = build_inventory_text(db_session)
        assert "[Lid: gauze, tape Tray: burn gel]" in text


def test_writes_are_audited(client, on, db_session):
    on("2026-12-26")
    item = add(client, **OCTOBER, expires_on="2027-06")
    client.post(f"{ITEMS}/{item['id']}/refresh", json={"expires_on": "2029-01"})
    events = (
        db_session.query(AuditEvent)
        .filter(AuditEvent.entity_type == "prep_items", AuditEvent.entity_id == str(item["id"]))
        .order_by(AuditEvent.id)
        .all()
    )
    recorded = json.dumps([[e.before, e.after] for e in events], default=str)
    assert "2027-06-30" in recorded and "2029-01-31" in recorded
    assert "refresh_months" in recorded


def test_the_words():
    assert month_list([10]) == "October"
    assert month_list([1, 5, 9]) == "January, May and September"
    assert next_month_start([10], date(2027, 10, 1)) == date(2027, 10, 1)
    assert next_month_start([10], date(2027, 10, 2)) == date(2028, 10, 1)
    assert refresh_reason(PrepItem(refresh_mode="none")) is None
    monthly = PrepItem(
        refresh_mode="interval", refresh_interval_months=1, next_refresh_date="2027-01-01"
    )
    assert refresh_reason(monthly) == "Every month"
