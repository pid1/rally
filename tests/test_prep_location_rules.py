"""A location's guidance and its default refresh rules.

An item either follows its location's rule or has its own schedule, and changing
a rule may only ever move the first kind.
"""

import json
from datetime import date

import pytest

from rally import preparedness
from rally.models import AuditEvent
from rally.prep_review import build_inventory_text

LOCATIONS = "/api/preparedness/locations"
ITEMS = "/api/preparedness/items"
PREVIEW = "/api/preparedness/schedule/preview"
OCTOBER = {"category": "medicine", "mode": "annual", "months": [10]}
PRINTED = {"category": "sealed", "mode": "printed"}
NO_DATE = {"category": "gear", "mode": "none"}


@pytest.fixture(autouse=True)
def on(monkeypatch):
    def _set(iso: str) -> None:
        monkeypatch.setattr(preparedness, "today_for", lambda db: date.fromisoformat(iso))

    _set("2026-12-26")
    return _set


@pytest.fixture
def truck(client):
    body = {"name": "Truck", "guidance": "Hot.\nVery hot.", "rules": [OCTOBER, PRINTED, NO_DATE]}
    response = client.post(LOCATIONS, json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def add(client, truck):
    def _add(name="Antihistamine", category="medicine", **fields):
        body = {"name": name, "location_id": truck["id"], "category": category, **fields}
        response = client.post(ITEMS, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    return _add


def get(client, item):
    return client.get(f"{ITEMS}/{item['id']}").json()


def set_rules(client, truck, *rules):
    response = client.put(f"{LOCATIONS}/{truck['id']}", json={"rules": list(rules)})
    assert response.status_code == 200, response.text
    return response.json()


def preview_rules(client, truck, *rules):
    response = client.post(f"{LOCATIONS}/{truck['id']}/rules/preview", json={"rules": list(rules)})
    assert response.status_code == 200, response.text
    return response.json()


class TestALocation:
    def test_keeps_its_guidance_and_rules(self, client, truck):
        (listed,) = client.get(LOCATIONS).json()
        assert listed["guidance"] == "Hot.\nVery hot."
        assert {r["category"]: r["label"] for r in listed["rules"]} == {
            "medicine": "October",
            "sealed": "printed date",
            "gear": "no date",
        }

    def test_an_update_leaves_out_what_it_does_not_name(self, client, truck):
        url = f"{LOCATIONS}/{truck['id']}"
        assert client.put(url, json={"name": "Van"}).json()["guidance"] == "Hot.\nVery hot."
        assert len(client.get(LOCATIONS).json()[0]["rules"]) == 3
        assert client.put(url, json={"guidance": "  "}).json()["guidance"] is None

    @pytest.mark.parametrize(
        "rules",
        [
            [{"category": "medicine", "mode": "annual"}],
            [{"category": "medicine", "mode": "annual", "months": [13]}],
            [{"category": "sealed", "mode": "printed", "months": [10]}],
            [{"category": "snacks", "mode": "none"}],
            [OCTOBER, OCTOBER],
        ],
    )
    def test_incoherent_rules_are_refused(self, client, truck, rules):
        response = client.put(f"{LOCATIONS}/{truck['id']}", json={"rules": rules})
        assert response.status_code == 422

    def test_a_missing_location(self, client):
        url = f"{LOCATIONS}/99/rules/preview"
        assert client.post(url, json={"rules": []}).status_code == 404


class TestFollowingARule:
    def test_a_new_item_follows_it_unless_told_otherwise(self, add):
        item = add()
        assert item["refresh_mode"] == "inherit"
        assert item["next_refresh_date"] == "2027-10-01"
        assert item["refresh_reason"] == "Truck rule: October"
        assert item["location_guidance"] == "Hot.\nVery hot."

        own = add(refresh_mode="interval", refresh_interval_months=6)
        assert own["refresh_reason"] == "Every 6 months"
        assert own["location_rule"] == "October"

    @pytest.mark.parametrize(
        ("printed", "expected", "reason"),
        [
            ("2028-03", "2027-10-01", "Truck rule: October"),
            ("2027-06", "2027-06-30", "Printed date"),
        ],
    )
    def test_the_sooner_date_wins(self, add, printed, expected, reason):
        item = add(expires_on=printed)
        assert (item["next_refresh_date"], item["refresh_reason"]) == (expected, reason)

    def test_a_printed_date_rule_says_when_the_date_is_missing(self, client, add):
        item = add("Gauze", "sealed")
        assert item["next_refresh_date"] is None
        assert item["needs_printed_date"] is True
        assert item["refresh_reason"] == "Truck rule: printed date needed"
        item = client.put(f"{ITEMS}/{item['id']}", json={"expires_on": "2029-02"}).json()
        assert item["next_refresh_date"] == "2029-02-28"
        assert item["needs_printed_date"] is False

    def test_a_no_date_rule(self, add):
        item = add("Wrench", "gear")
        assert item["next_refresh_date"] is None
        assert item["needs_printed_date"] is False
        assert item["refresh_reason"] == "Truck rule: no date"

    def test_without_a_rule_there_is_nothing_to_follow(self, client, truck):
        body = {"name": "Aspirin", "category": "medicine"}
        assert client.post(ITEMS, json=body).json()["refresh_mode"] == "none"
        response = client.post(ITEMS, json={**body, "refresh_mode": "inherit"})
        assert response.status_code == 422
        assert "rule" in response.json()["detail"]

    def test_it_cannot_carry_a_date_of_its_own(self, client, add):
        url = f"{ITEMS}/{add()['id']}"
        assert client.put(url, json={"next_refresh_date": "2027-05-05"}).status_code == 422
        assert client.put(url, json={"refresh_interval_months": 3}).status_code == 422

    def test_refreshed_in_december_it_waits_for_october(self, client, on, add):
        item = add(expires_on="2027-06")
        on("2027-12-10")
        item = client.post(f"{ITEMS}/{item['id']}/refresh").json()
        assert item["refresh_mode"] == "inherit"
        assert item["next_refresh_date"] == "2028-10-01"

    def test_refreshed_sealed_supplies_need_the_new_date(self, client, add):
        item = add("Gauze", "sealed", expires_on="2027-06")
        item = client.post(f"{ITEMS}/{item['id']}/refresh").json()
        assert item["refresh_mode"] == "inherit"
        assert item["needs_printed_date"] is True

    def test_an_override_and_back(self, client, add):
        url = f"{ITEMS}/{add()['id']}"
        own = client.put(url, json={"refresh_mode": "date", "next_refresh_date": "2027-05-05"})
        assert own.json()["refresh_reason"] == "Chosen date"
        back = client.put(url, json={"refresh_mode": "inherit"}).json()
        assert back["next_refresh_date"] == "2027-10-01"
        assert back["refresh_reason"] == "Truck rule: October"

    def test_an_unrelated_edit_keeps_an_overdue_date(self, client, on, add):
        item = add()
        on("2027-10-20")
        whole = {k: item[k] for k in item if k not in ("id", "created_at", "updated_at")}
        item = client.put(f"{ITEMS}/{item['id']}", json={**whole, "notes": "Top shelf"}).json()
        assert item["next_refresh_date"] == "2027-10-01"
        assert item["status"] == "overdue"

    def test_moving_somewhere_without_the_rule_is_refused_whole(self, client, add):
        item = add()
        shelf = client.post(LOCATIONS, json={"name": "Shelf"}).json()
        response = client.put(f"{ITEMS}/{item['id']}", json={"location_id": shelf["id"]})
        assert response.status_code == 422
        assert get(client, item)["location_name"] == "Truck"

    def test_moving_somewhere_with_another_rule_follows_it(self, client, add):
        item = add()
        april = {**OCTOBER, "months": [4]}
        shelf = client.post(LOCATIONS, json={"name": "Shelf", "rules": [april]}).json()
        moved = client.put(f"{ITEMS}/{item['id']}", json={"location_id": shelf["id"]}).json()
        assert moved["refresh_reason"] == "Shelf rule: April"
        assert moved["next_refresh_date"] == "2027-04-01"

    def test_an_item_with_its_own_schedule_moves_freely(self, client, add):
        item = add(refresh_mode="date", next_refresh_date="2027-05-05")
        moved = client.put(f"{ITEMS}/{item['id']}", json={"location_id": None}).json()
        assert moved["next_refresh_date"] == "2027-05-05"

    def test_the_form_preview(self, client, truck):
        body = {"location_id": truck["id"], "category": "medicine", "refresh_mode": "inherit"}
        answer = client.post(PREVIEW, json=body).json()
        assert answer == {
            "next_refresh_date": "2027-10-01",
            "refresh_reason": "Truck rule: October",
            "needs_printed_date": False,
        }


class TestChangingARule:
    APRIL = {**OCTOBER, "months": [4]}

    def test_only_items_that_follow_it_move(self, client, truck, add):
        follows = add()
        own = add("Aspirin", refresh_mode="annual", refresh_months=[10])
        sealed = add("Gauze", "sealed", expires_on="2027-06")

        preview = preview_rules(client, truck, self.APRIL, PRINTED, NO_DATE)
        assert preview == {
            "changes": [
                {
                    "item_id": follows["id"],
                    "name": "Antihistamine",
                    "current_date": "2027-10-01",
                    "new_date": "2027-04-01",
                }
            ],
            "released": 0,
        }
        assert get(client, follows)["next_refresh_date"] == "2027-10-01", "a preview saves nothing"

        set_rules(client, truck, self.APRIL, PRINTED, NO_DATE)
        assert get(client, follows)["next_refresh_date"] == "2027-04-01"
        assert get(client, own) == {**own, "location_rule": "April"}
        assert get(client, sealed)["next_refresh_date"] == "2027-06-30"

    def test_saving_the_same_rules_moves_nothing(self, client, on, truck, add):
        item = add()
        on("2027-10-20")
        assert preview_rules(client, truck, OCTOBER, PRINTED, NO_DATE)["changes"] == []
        set_rules(client, truck, OCTOBER, PRINTED, NO_DATE)
        assert get(client, item)["next_refresh_date"] == "2027-10-01"

    def test_overdue_stock_stays_overdue(self, client, on, truck, add):
        item = add()
        on("2027-10-20")
        assert preview_rules(client, truck, self.APRIL)["changes"] == []
        set_rules(client, truck, self.APRIL)
        item = get(client, item)
        assert (item["next_refresh_date"], item["status"]) == ("2027-10-01", "overdue")
        item = client.post(f"{ITEMS}/{item['id']}/refresh").json()
        assert item["next_refresh_date"] == "2028-04-01"

    def test_a_rule_taken_away_leaves_the_dates(self, client, truck, add):
        medicine, wrench = add(), add("Wrench", "gear")
        gauze = add("Gauze", "sealed", expires_on="2027-06")
        assert preview_rules(client, truck) == {"changes": [], "released": 3}
        set_rules(client, truck)
        medicine = get(client, medicine)
        assert (medicine["refresh_mode"], medicine["refresh_months"]) == ("annual", [10])
        assert medicine["next_refresh_date"] == "2027-10-01"
        assert get(client, wrench)["refresh_mode"] == "none"
        assert get(client, gauze)["next_refresh_date"] == "2027-06-30"

    def test_deleting_the_location_leaves_the_dates(self, client, truck, add):
        item = add()
        assert client.delete(f"{LOCATIONS}/{truck['id']}").status_code == 204
        item = get(client, item)
        assert item["location_name"] == "Unassigned"
        assert item["refresh_reason"] == "Every October"
        assert item["next_refresh_date"] == "2027-10-01"

    def test_the_rule_and_the_items_it_moved_are_audited(self, client, db_session, truck, add):
        add()
        set_rules(client, truck, self.APRIL)

        def recorded(entity):
            rows = db_session.query(AuditEvent).filter(AuditEvent.entity_type == entity)
            return json.dumps([[row.before, row.after] for row in rows], default=str)

        assert '"months": [4]' in recorded("prep_location_rules")
        assert "2027-04-01" in recorded("prep_items")
        assert "Very hot." in recorded("prep_locations")


def test_the_review_reads_the_guidance_on_one_line(db_session, truck, add):
    add()
    text, _count = build_inventory_text(db_session)
    assert "Truck:\n  Household guidance: Hot. Very hot.\n  - Antihistamine" in text
