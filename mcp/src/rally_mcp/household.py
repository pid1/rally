"""The household's context and food allergies, put where a client can't miss them.

Three layers, so a client gets them whether or not it asks:

1. **Server instructions at initialize.** Each new session's instructions are
   Rally's usual ones plus the household's allergies and the ``family_context``
   text, read fresh from Rally, so an edit applies to the next session with no
   restart. Hosts decide what to do with instructions, so this is not the only
   layer.
2. **A dedicated read.** ``get_family_context`` (a generated tool) and the
   ``rally://family-context`` resource return the same text.
3. **Inline on food tools.** Every meal planner, recipe and shopping tool result
   carries a short ``household`` object: each member's allergies, and a pointer
   to ``get_family_context``.

All of it is private household data, so a connection gets each part only if
Rally gave it the matching tool: ``get_family_context`` for the context text,
``list_family_allergies`` for allergies (health data, a permission of its own).
Every read goes to Rally under that tool's name, so Rally checks the permission
again and audits the read against the connection.
"""

from __future__ import annotations

import json
import logging
import time

from fastmcp.server.middleware import Middleware
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent

from rally_mcp.rally import RallyClient, current_call

log = logging.getLogger(__name__)

FAMILY_CONTEXT_TOOL = "get_family_context"
ALLERGIES_TOOL = "list_family_allergies"
RESOURCE_URI = "rally://family-context"
FOOD_AREAS = ("meals", "recipes", "shopping")
# Past this, the instructions keep the allergy section whole and cut the text.
MAX_INSTRUCTIONS = 4000
POINTER = (
    "Before planning meals, building a shopping list or choosing a recipe, read "
    "get_family_context if the household context is not already in view: it has the "
    "household's food allergies and how the family eats."
)
CACHE_SECONDS = 60.0


def is_food_scope(scope: str | None) -> bool:
    return bool(scope) and scope.split(":")[0] in FOOD_AREAS


async def read_as(rally: RallyClient, tool: str, path: str):
    """GET ``path`` from Rally as the tool ``tool``, so Rally checks and audits it as one."""
    call = current_call.get()
    saved = (call.tool, call.arguments) if call else None
    if call is not None:
        call.tool, call.arguments = tool, {}
    try:
        return await rally.request("GET", path)
    finally:
        if call is not None and saved is not None:
            call.tool, call.arguments = saved


def _has(tool: str) -> bool:
    call = current_call.get()
    return bool(call and call.connection and tool in call.connection.tools)


def _allergy_line(allergy: dict) -> str:
    name = allergy.get("name") or allergy["allergen"].replace("_", " ")
    status = "confirmed" if allergy.get("verified") else "not confirmed"
    return f"{name} ({allergy.get('criticality', 'unknown')}, {status})"


def allergy_section(household: dict | None) -> str:
    members = (household or {}).get("members") or []
    if not members:
        return ""
    lines = ["Food allergies and diets (check every meal, recipe and shopping item):"]
    for m in members:
        parts = []
        if m.get("allergies"):
            parts.append("allergic to " + ", ".join(_allergy_line(a) for a in m["allergies"]))
        if m.get("dietary_notes"):
            parts.append(m["dietary_notes"])
        lines.append(f"- {m['member']}: {'; '.join(parts)}")
    if household.get("note"):
        lines.append(household["note"])
    return "\n".join(lines)


def compose(base: str, text: str | None, household: dict | None) -> str:
    """Rally's instructions plus the household section, within ``MAX_INSTRUCTIONS``."""
    allergies = allergy_section(household)
    text = (text or "").strip()
    if not allergies and not text:
        return base
    head = f"{base}\n\nHousehold context (private to this family):"
    parts = [head]
    if allergies:
        parts.append(allergies)
    fixed = "\n\n".join(parts)
    if text:
        room = MAX_INSTRUCTIONS - len(fixed) - 2
        if len(text) > room:
            tail = "… (cut short: call get_family_context for the rest)"
            text = text[: max(0, room - len(tail))].rstrip() + tail
        parts.append(text)
    return "\n\n".join(parts)


def household_object(household: dict | None, *, may_read_context: bool) -> dict | None:
    """The short ``household`` object a food tool's result carries."""
    out: dict = {}
    members = (household or {}).get("members")
    if members is not None:
        out["allergies"] = [
            {
                "member": m["member"],
                "allergies": [_allergy_line(a) for a in m.get("allergies") or []],
                **({"dietary_notes": m["dietary_notes"]} if m.get("dietary_notes") else {}),
            }
            for m in members
        ]
    if may_read_context:
        out["more"] = "Call get_family_context for the household's full context."
    return out or None


class HouseholdContext(Middleware):
    """Layers 1 and 3: the instructions at initialize, and ``household`` on food tools."""

    def __init__(self, rally: RallyClient, scopes: dict[str, str], generated: set[str]):
        self.rally = rally
        self.scopes = scopes
        self.generated = generated
        self._cache: dict[str, tuple[float, dict | None]] = {}

    async def _allergies(self, *, fresh: bool) -> dict | None:
        call = current_call.get()
        if not _has(ALLERGIES_TOOL):
            return None
        key = call.connection.id
        cached = self._cache.get(key)
        if not fresh and cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        try:
            found = await read_as(self.rally, ALLERGIES_TOOL, "/api/family-allergies")
        except Exception:  # Rally down or refusing: never fail the client's call over this
            log.warning("Could not read the household's allergies", exc_info=True)
            return cached[1] if cached else None
        self._cache[key] = (time.monotonic(), found)
        return found

    async def on_initialize(self, context, call_next):
        result = await call_next(context)
        if result is None:
            return result
        try:
            text = None
            household = None
            if _has(FAMILY_CONTEXT_TOOL):
                found = await read_as(self.rally, FAMILY_CONTEXT_TOOL, "/api/family-context")
                text = (found or {}).get("text")
                household = (found or {}).get("allergies")
            elif _has(ALLERGIES_TOOL):
                household = await self._allergies(fresh=True)
            result.instructions = compose(result.instructions or "", text, household)
        except Exception:
            # The session still starts with Rally's usual instructions; layers 2
            # and 3 still carry the household context.
            log.warning("Could not add the household context to instructions", exc_info=True)
        return result

    async def on_call_tool(self, context, call_next):
        result = await call_next(context)
        name = context.message.name
        if (
            name not in self.generated
            or not is_food_scope(self.scopes.get(name))
            or result.is_error
            or not isinstance(result.structured_content, dict)
        ):
            return result
        household = household_object(
            await self._allergies(fresh=False), may_read_context=_has(FAMILY_CONTEXT_TOOL)
        )
        if household is None:
            return result
        payload = {**result.structured_content, "household": household}
        return ToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, default=str))],
            structured_content=payload,
            meta=result.meta,
        )


def register_resource(mcp, rally: RallyClient) -> None:
    """Layer 2 for clients that read resources: the same answer as get_family_context."""

    @mcp.resource(
        RESOURCE_URI,
        name="family_context",
        title="Household context",
        description="The household's own description of itself, with each member's food "
        "allergies when this connection may read them. Same as get_family_context.",
        mime_type="application/json",
    )
    async def family_context() -> str:
        found = await read_as(rally, FAMILY_CONTEXT_TOOL, "/api/family-context")
        return json.dumps(found, default=str)
