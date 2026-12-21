"""Every write Claude can make, a person can make in the web app.

A feature with an API and MCP tools and no page is half a feature (recipes
could once be added only by Claude). This fails when a write route offered to
MCP is called by no template or script. It proves a page calls the route, not
that the page is good: AGENTS.md, "A User-Facing Feature Ships With Its UI",
has the rest.
"""

import re
from pathlib import Path

from rally.audit import mcp_policy
from rally.main import app

ROOT = Path(__file__).resolve().parent.parent
WRITES = ("post", "put", "patch", "delete")

# Writes a person has no use for, with the reason. Not for a UI still to be built.
NO_UI: dict[str, str] = {}

# Routes a page does call, whose address it builds in pieces or whose work it
# does through another route: the text in the front end that proves it.
CALLED_AS = {
    "/api/events/{event_id}/occurrences/{occurrence_date}/reset": "/reset${query}`",
    # The family member form saves allergies with the rest of the member.
    "/api/family-allergies/{member_id}": 'id="member-allergies"',
    "/api/packing-list-days/{day_id}/bags/{bag_id}/reading": "${bagsListUrl(bag.id)}/reading`",
    "/api/packing-list-days/{day_id}/bags/{bag_id}/remove": "${bagsListUrl(bag.id)}/remove`",
    "/api/packing-list-templates/{template_id}/bags/{bag_id}/reading": "${bagsListUrl(bag.id)}/reading`",
    "/api/packing-list-templates/{template_id}/bags/{bag_id}/remove": "${bagsListUrl(bag.id)}/remove`",
    "/api/settings/ai/{field_name}": "fetch('/api/settings/ai/' + field",
    "/api/settings/ai/{field_name}/rollback": "meta.baseUrl + '/rollback'",
}


def _front_end() -> str:
    files = [*(ROOT / "templates").glob("*.html"), *(ROOT / "static").glob("*.js")]
    return "\n".join(f.read_text() for f in files)


def _called(path: str, front_end: str) -> bool:
    """Whether the path is written out, with `${...}` or `{{ ... }}` for its parameters."""
    if path in CALLED_AS:
        return CALLED_AS[path] in front_end
    pattern = "".join(
        r"(?:\$\{[^`]*?\}|\{\{.*?\}\})" if part.startswith("{") else re.escape(part)
        for part in re.split(r"(\{[^}]+\})", path)
    )
    return re.search(pattern + r"(?=[`'\"?])", front_end) is not None


def _writes() -> set[str]:
    paths = mcp_policy.openapi_for_mcp(app)["paths"]
    return {path for path, methods in paths.items() if any(m in methods for m in WRITES)}


def test_every_write_offered_to_claude_is_in_the_web_app():
    front_end = _front_end()
    missing = {p for p in _writes() if not _called(p, front_end)} - NO_UI.keys()
    assert not missing, f"No page calls these; build the UI in this PR: {sorted(missing)}"


def test_the_exceptions_are_real_and_explained():
    front_end = _front_end()
    for path, reason in NO_UI.items():
        assert path in _writes(), f"{path} is gone: drop it from NO_UI"
        assert not _called(path, front_end), f"{path} has a UI now: drop it from NO_UI"
        assert len(reason) > 20, path
