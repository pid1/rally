"""What MCP may reach: every /api route except a reasoned denylist.

Pins the policy in ``rally.audit.mcp_policy`` from both ends: the routes the
middleware lets an MCP identity call, and the OpenAPI document rally-mcp
generates its tools from. They must agree, or Claude would see tools that
Rally then refuses (or, worse, Rally would accept calls no tool describes).
"""

import json

import pytest

from rally.audit import mcp_policy
from rally.main import app
from rally.models import Connection, Recipe, Setting
from rally.utils.settings import today_local_str

SERVICE_TOKEN = "test-service-token-0123456789"
JON = "jon@example.com"


@pytest.fixture
def mcp_on(db_session, make_member, monkeypatch):
    monkeypatch.setenv("RALLY_MCP_SERVICE_TOKEN", SERVICE_TOKEN)
    member = make_member("Jon", email=JON, pushover_user_key="u-secret-key")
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


def as_mcp(tool, **extra):
    return {
        "X-Rally-Service-Token": SERVICE_TOKEN,
        "X-Rally-Mcp-Email": JON,
        "X-Rally-Mcp-Connection-Id": "c-test",
        "X-Rally-Mcp-Grant-Id": "conn-test",
        "X-Rally-Mcp-Client-Ip": "160.79.104.10",
        "X-Rally-Mcp-Tool": tool,
        **extra,
    }


def service():
    return {"X-Rally-Service-Token": SERVICE_TOKEN}


def test_household_features_are_all_allowed():
    allowed = mcp_policy.allowed_routes(app)
    for route in [
        ("GET", "/api/shopping/items"),
        ("POST", "/api/shopping/items"),
        ("GET", "/api/preparedness/items"),
        ("PUT", "/api/preparedness/items/{item_id}"),
        ("GET", "/api/notes"),
        ("POST", "/api/notes"),
        ("GET", "/api/meal-planner"),
        ("GET", "/api/recipes"),
        ("GET", "/api/recipes/{recipe_id}"),
        ("GET", "/api/packing-list-days"),
        ("POST", "/api/recurring-todos"),
        ("PUT", "/api/events/{event_id}"),
        ("DELETE", "/api/events/{event_id}"),
        ("GET", "/api/family"),
    ]:
        assert route in allowed, route


@pytest.mark.parametrize(
    "route",
    [
        ("GET", "/api/settings"),
        ("PUT", "/api/settings"),
        ("GET", "/api/settings/llm/config"),
        ("POST", "/api/settings/test-pushover"),
        ("GET", "/api/calendars"),
        ("GET", "/api/calendars/{cal_id}"),
        ("PUT", "/api/family/{member_id}"),
        ("POST", "/api/family"),
        ("GET", "/api/devices"),
        ("GET", "/api/audit/events"),
        ("PUT", "/api/mcp/settings"),
    ],
)
def test_secrets_identity_and_controls_are_denied(route):
    assert route not in mcp_policy.allowed_routes(app)
    assert mcp_policy.denial(*route)


def test_every_allowed_route_is_a_tool_or_hand_written(client, mcp_on):
    spec = client.get("/api/mcp/openapi", headers=service()).json()
    generated = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    assert generated | mcp_policy.HAND_WRITTEN == mcp_policy.allowed_routes(app)
    assert not generated & mcp_policy.HAND_WRITTEN


def test_tool_names_are_unique_and_valid(client, mcp_on):
    spec = client.get("/api/mcp/openapi", headers=service()).json()
    names = [op["operationId"] for ops in spec["paths"].values() for op in ops.values()]
    assert len(names) == len(set(names))
    assert all(len(n) <= 64 and n.replace("_", "").isalnum() for n in names)
    assert "shopping_list_items" in names
    assert "prep_list_items" in names


def test_annotations_and_untrusted_flags(client, mcp_on):
    spec = client.get("/api/mcp/openapi", headers=service()).json()
    ops = spec["paths"]
    assert ops["/api/shopping/items"]["get"]["x-rally-mcp"]["annotations"]["readOnlyHint"] is True
    assert (
        ops["/api/notes/{note_id}"]["delete"]["x-rally-mcp"]["annotations"]["destructiveHint"]
        is True
    )
    reset = ops["/api/packing-list-days/{day_id}/reset"]["post"]["x-rally-mcp"]
    assert reset["annotations"]["destructiveHint"] is True
    assert ops["/api/preparedness/review"]["post"]["x-rally-mcp"]["untrusted"] is True
    assert ops["/api/notes"]["get"]["x-rally-mcp"]["untrusted"] is False
    notify = ops["/api/events/{event_id}/notify"]["post"]["x-rally-mcp"]["annotations"]
    assert notify["openWorldHint"] is True


def test_the_recipe_tools_and_the_way_to_the_meal_planner(client, mcp_on):
    spec = client.get("/api/mcp/openapi", headers=service()).json()
    recipes = {p: ops for p, ops in spec["paths"].items() if p.startswith("/api/recipes")}
    tools = {
        op["operationId"]: op["x-rally-mcp"] for ops in recipes.values() for op in ops.values()
    }
    assert set(tools) == {
        "list_recipes",
        "get_recipe",
        "create_recipe",
        "update_recipe",
        "delete_recipe",
        "save_recipe_to_book",
    }
    for name, meta in tools.items():
        read = name in ("list_recipes", "get_recipe")
        assert meta["scope"] == ("recipes:read" if read else "recipes:write"), name
        assert meta["untrusted"] is False
        assert meta["annotations"]["readOnlyHint"] is read, name
        assert meta["annotations"]["destructiveHint"] is (name == "delete_recipe"), name
    assert "Confirm with the user" in recipes["/api/recipes/{recipe_id}"]["delete"]["description"]
    found = spec["paths"]["/api/recipes"]["get"]["description"]
    assert "create_meal_plan" in found and "recipe_id" in found

    create = spec["paths"]["/api/meal-planner"]["post"]
    assert create["operationId"] == "create_meal_plan"
    assert create["x-rally-mcp"]["scope"] == "meals:write"
    schemas = spec["components"]["schemas"]
    assert schemas["MealPlanCreate"]["required"] == ["date"]
    # Omitted and null mean different things on an update, and a schema can
    # only say so in words.
    link = schemas["MealPlanUpdate"]["properties"]["recipe_id"]
    assert {"type": "null"} in link["anyOf"]
    assert "Null unlinks" in link["description"] and "leave it out" in link["description"]


def test_mcp_plans_a_meal_from_a_recipe(client, db_session, mcp_on):
    db_session.add(Recipe(slug="chili", name="Chili", course="Mains", steps=["Cook."]))
    db_session.commit()
    [found] = client.get(
        "/api/recipes", params={"search": "chili"}, headers=as_mcp("list_recipes")
    ).json()["items"]
    created = client.post(
        "/api/meal-planner",
        json={"date": today_local_str(db_session), "recipe_id": found["id"]},
        headers=as_mcp("create_meal_plan"),
    )
    assert created.status_code == 201, created.text
    assert created.json()["plan"] == "Chili"
    # Each generated tool reaches its own route only.
    assert client.get("/api/recipes", headers=as_mcp("create_meal_plan")).status_code == 403


def test_the_spec_needs_the_service_credential(client, mcp_on):
    assert client.get("/api/mcp/openapi").status_code == 403


def test_mcp_can_use_a_household_route(client, db_session, mcp_on):
    # Today, not a fixed date: notes for past days are read-only.
    today = today_local_str(db_session)
    created = client.post(
        "/api/notes", json={"date": today, "body": "Pack swim bag"}, headers=as_mcp("create_note")
    )
    assert created.status_code in (200, 201), created.text


def test_mcp_is_refused_a_denied_route(client, mcp_on):
    response = client.get("/api/settings", headers=as_mcp("list_todos"))
    assert response.status_code == 403
    assert "not an MCP route" in response.json()["detail"]


def test_mcp_sees_no_pushover_keys(client, mcp_on):
    members = client.get("/api/family", headers=as_mcp("list_todos")).json()
    assert "u-secret-key" not in json.dumps(members)
    # Rally's own UI still sees them.
    assert "u-secret-key" in client.get("/api/family").text


def test_every_body_is_a_plain_object_so_no_argument_is_dropped():
    """An optional body published as "X or null" cost its tool every field:
    ``prep_refresh_item`` lost the new printed date and still said it worked."""
    spec = mcp_policy.openapi_for_mcp(app)
    bodies = {
        op["operationId"]: op["requestBody"]["content"]["application/json"]["schema"]
        for operations in spec["paths"].values()
        for op in operations.values()
        if "requestBody" in op
    }
    assert {name for name, schema in bodies.items() if "$ref" not in schema} == set()
    assert bodies["prep_refresh_item"]["$ref"].endswith("/PrepItemRefresh")
    assert bodies["notify_event"]["$ref"].endswith("/EventNotifyRequest")


def test_rally_mcp_fixture_is_current():
    """rally-mcp's tests use a snapshot of this document; it must match Rally."""
    import importlib.util
    import pathlib

    script = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "export_mcp_openapi.py"
    spec = importlib.util.spec_from_file_location("export_mcp_openapi", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.OUT.read_text() == module.render(), (
        "mcp/tests/fixtures/rally-mcp-openapi.json is stale: run "
        "`uv run python scripts/export_mcp_openapi.py`"
    )


def test_mcp_is_not_told_about_connections_when_asked_about_a_delete(client, db_session, mcp_on):
    """#380: the delete question names the connections a member set up and
    whether they are the last alert recipient. The Rally UI needs both; Claude
    gets neither, as it gets no Pushover keys."""
    db_session.get(Connection, "c-test").authorized_by = mcp_on.id
    db_session.add(Setting(key="audit_alert_member_ids", value=json.dumps([mcp_on.id])))
    db_session.commit()
    path = f"/api/family/{mcp_on.id}/delete-question"

    ui = client.get(path)
    assert ui.status_code == 200, ui.text
    assert ui.json()["connections"] == [
        {"id": "c-test", "name": "Claude", "auth_method": "oauth", "status": "enabled"}
    ]
    assert ui.json()["last_alert_recipient"] is True

    mcp = client.get(path, headers=as_mcp("family_delete_question"))
    assert mcp.status_code == 200, mcp.text
    assert mcp.json()["connections"] == []
    assert mcp.json()["last_alert_recipient"] is False
    assert "c-test" not in mcp.text
    # The rest of the question is the same.
    assert mcp.json()["calendars"] == ui.json()["calendars"]
