"""What Claude's tools do, not only that they can be called.

rally-mcp's own tests call every tool against a stand-in for Rally. Here each
tool's route is called as rally-mcp calls it, by the tool's name and with an MCP
identity, against the real API and database: the change is saved, what comes back
says what a person would see, and the audit log names the tool.
"""

import re

import pytest

from rally import allergens, dose
from rally.audit import mcp_policy
from rally.main import app
from rally.models import AuditEvent, Connection, MemberAllergy, Setting

TOKEN = "test-service-token-0123456789"
EMAIL = "alex@example.com"


@pytest.fixture
def alex(db_session, make_member, monkeypatch):
    monkeypatch.setenv("RALLY_MCP_SERVICE_TOKEN", TOKEN)
    member = make_member("Alex", email=EMAIL)
    db_session.add(Setting(key="mcp_enabled", value="true"))
    db_session.add(
        Connection(
            id="c-test",
            name="Claude",
            auth_method="oauth",
            preset="full",
            ip_allowlist=["160.79.104.0/21"],
            status="enabled",
        )
    )
    db_session.commit()
    return member


@pytest.fixture
def tool(client, alex):
    """Call a tool: path parameters are filled in, the rest is its body or query."""

    def _call(name: str, status: int = 200, /, **arguments):
        method, route = mcp_policy.tool_catalog(app)[name].route
        path = re.sub(r"\{(\w+)\}", lambda m: str(arguments.pop(m[1])), route)
        sent = {"params": arguments} if method in {"GET", "DELETE"} else {"json": arguments}
        response = client.request(
            method,
            path,
            headers={
                "X-Rally-Service-Token": TOKEN,
                "X-Rally-Mcp-Email": EMAIL,
                "X-Rally-Mcp-Connection-Id": "c-test",
                "X-Rally-Mcp-Grant-Id": "grant-test",
                "X-Rally-Mcp-Client-Ip": "160.79.104.10",
                "X-Rally-Mcp-Tool": name,
            },
            **sent,
        )
        assert response.status_code == status, f"{name}: {response.text}"
        return response.json() if response.content else None

    return _call


def test_medications_from_adding_one_to_its_history(tool, alex, make_member, db_session):
    sam = make_member("Sam")
    med = tool(
        "create_medication",
        201,
        name="Vitamin D",
        member_ids=[alex.id],
        dose_amount="1",
        dose_unit="tablet",
        times=["08:00"],
        remind=False,
    )
    assert med["dose"] == "1 tablet"
    tool("update_medication", medication_id=med["id"], dose_amount="2")
    assert tool("get_medication", medication_id=med["id"])["dose"] == "2 tablets"

    planned = tool("plan_medication_dose", medication_id=med["id"], time="08:00", note="With food")
    assert planned["status"] not in {"taken", "skipped"}
    taken = tool("log_medication_dose", 201, medication_id=med["id"], time="08:00")
    assert (taken["status"], taken["note"]) == ("taken", "With food")
    tool("log_medication_dose", 409, medication_id=med["id"], time="08:00")
    fixed = tool(
        "update_medication_dose", medication_id=med["id"], dose_id=taken["id"], dose_amount="1"
    )
    assert fixed["dose"] == "1 tablet"
    assert '"taken"' in str(tool("get_medications_today")).replace("'", '"')
    tool("delete_medication_dose", 204, medication_id=med["id"], dose_id=taken["id"])

    shared = tool(
        "create_medication",
        201,
        name="Pain reliever",
        member_ids=[alex.id, sam.id],
        dose_amount="1/2",
        dose_unit="tablet",
        schedule="as_needed",
        min_hours_between=6,
    )
    tool("log_medication_dose", 422, medication_id=shared["id"])  # must say who took it
    tool("log_medication_dose", 201, medication_id=shared["id"], member_id=sam.id)
    tool("log_medication_dose", 409, medication_id=shared["id"], member_id=sam.id)  # too soon
    tool("log_medication_dose", 201, medication_id=shared["id"], member_id=alex.id)

    assert "items" in tool("list_medication_doses")
    tool("delete_medication", 204, medication_id=med["id"])
    assert [m["name"] for m in tool("list_medications")] == ["Pain reliever"]

    named = {e.mcp_tool for e in db_session.query(AuditEvent) if e.mcp_tool}
    assert {"create_medication", "log_medication_dose", "delete_medication"} <= named


def test_preparedness_dates_and_rules(tool):
    rules = [{"category": "medicine", "mode": "annual", "months": [6]}]
    truck = tool(
        "prep_create_location", 201, name="Truck", guidance="Gets hot in summer", rules=rules
    )
    item = tool(
        "prep_create_item",
        201,
        name="Antihistamine",
        location_id=truck["id"],
        category="medicine",
        refresh_mode="inherit",
    )
    assert item["next_refresh_date"].endswith("-06-01")
    assert item["location_guidance"] == "Gets hot in summer"

    october = [{"category": "medicine", "mode": "annual", "months": [10]}]
    preview = tool("prep_preview_location_rules", location_id=truck["id"], rules=october)
    assert [c["name"] for c in preview["changes"]] == ["Antihistamine"]
    unchanged = tool("prep_get_item", item_id=item["id"])
    assert unchanged["next_refresh_date"] == item["next_refresh_date"]
    tool("prep_update_location", location_id=truck["id"], rules=october)
    moved = tool("prep_get_item", item_id=item["id"])
    assert moved["next_refresh_date"] == preview["changes"][0]["new_date"]

    dated = tool("prep_update_item", item_id=item["id"], expires_on="2027-02")
    assert (dated["expires_on"], dated["next_refresh_date"]) == ("2027-02-28", "2027-02-28")
    restocked = tool("prep_refresh_item", item_id=item["id"], expires_on="2027-03")
    assert restocked["expires_on"] == "2027-03-31"
    fresh = tool("prep_refresh_item", item_id=item["id"])
    assert fresh["expires_on"] is None  # the old date left with the old stock

    yearly = tool("prep_preview_schedule", refresh_mode="annual", refresh_months=[4])
    assert yearly["next_refresh_date"].endswith("-04-01")


def test_a_recipe_warns_about_an_allergen_only_its_steps_name(tool, alex, db_session):
    assert "milk" in allergens.ALLERGENS
    db_session.add(MemberAllergy(member_id=alex.id, allergen="milk", criticality="high"))
    db_session.commit()
    recipe = tool(
        "create_recipe",
        201,
        name="Tomato pasta",
        ingredients=[{"items": ["1 lb pasta", "2 cups tomatoes"]}],
        steps=["Boil the pasta.", "Serve with grated pecorino."],
    )
    found = tool("get_recipe", recipe_id=recipe["id"], for_member="everyone")
    assert [w["allergen"] for w in found["allergen_warnings"]] == ["milk"]


def test_claude_is_told_every_dose_unit():
    schemas = mcp_policy.openapi_for_mcp(app)["components"]["schemas"]
    for name in ("MedicationCreate", "MedicationUpdate"):
        said = schemas[name]["properties"]["dose_unit"]["description"]
        assert all(unit.key in said for unit in dose.UNITS), name
