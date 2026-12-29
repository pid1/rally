#!/usr/bin/env python3
"""Regenerate `docs/screenshots/` against a freshly seeded throwaway database.

These images were hand-cropped before this script existed, which is why they
drifted: the family in them predates the current seed and the calendar toolbar
still said `Period`. Capturing them from one place makes the framing a property
of the repo rather than of whoever last held the mouse.

Nothing here touches `rally.db`. The database is seeded into a temporary file,
served on its own port, and deleted afterwards — the same discipline as the
`demo` script, for the same reason.

Usage:

    screenshots           # devenv script
    uv run python scripts/capture_screenshots.py [--only NAME ...]

`demo-poster.png` is deliberately never captured: it is the click-through
thumbnail for the walkthrough video hosted on a GitHub release, so refreshing it
would advertise a UI the video does not show.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"
PORT = 8123
BASE = f"http://127.0.0.1:{PORT}"

# The service secret rally-mcp would hold, for the throwaway server only, and
# the seeded member its calls act for.
MCP_SERVICE_TOKEN = "screenshots-only"
MCP_MEMBER_EMAIL = "mom@example.com"

# Retina for the README's hero shots, 1x for the inline reference ones — which
# is the split the existing files already had.
RETINA = 2


def _python() -> str:
    """The interpreter that has Rally's dependencies.

    `devenv shell` puts one at `.devenv/state/venv`; a plain `uv sync` puts one
    at `.venv`. Preferring whichever exists means this script runs the same
    from inside the devenv shell and from a checkout that only ever saw `uv`,
    rather than failing with a path that looks like a typo.
    """
    for candidate in (
        ROOT / ".devenv" / "state" / "venv" / "bin" / "python",
        ROOT / ".venv" / "bin" / "python",
    ):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _free_port_wait(timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", PORT)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"server never came up on {PORT}")


def seed(db_path: Path) -> None:
    """A demo database, plus the two states the seed itself cannot produce."""
    env = {**os.environ, "RALLY_DB_PATH": str(db_path), "PYTHONPATH": str(ROOT / "src")}
    py = _python()

    subprocess.run(
        [py, "-c", "from rally.database import init_db; init_db()"],
        env=env,
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    subprocess.run([py, "-m", "rally.cli"], env=env, cwd=ROOT, check=True, capture_output=True)

    # A Pushover key on one member, so the member modal shows the field doing
    # something, and a preparedness review, which is normally an LLM call. The
    # review is injected rather than requested: a screenshot script must not
    # need an API key, and canned text keeps the image reproducible.
    extras = subprocess.run(
        [py, "-c", SEED_EXTRAS], env=env, cwd=ROOT, capture_output=True, text=True
    )
    if extras.returncode:
        # Surfaced rather than swallowed: this step depends on app internals
        # (a settings gate, an injectable LLM) and is the first thing to break
        # when they move.
        raise RuntimeError(f"seed extras failed:\n{extras.stderr.strip()}")


# One row per demo device: the token a browser would have minted, the name the
# family gave it, and what its calendar opens on. Shared between the seed and
# the shots so a rename never leaves a screenshot pointing at nothing.
DEMO_DEVICES = (
    ("demo-device-laptop", "Jon's laptop", "calendar:week"),
    ("demo-device-kitchen", "Kitchen display", "agenda:rolling30"),
    ("demo-device-phone", "Jon's phone", "agenda:day"),
)
DEVICES_BY_NAME = {token.rsplit("-", 1)[1]: token for token, _, _ in DEMO_DEVICES}


_SEED_EXTRAS_BODY = """
import json
from datetime import timedelta
from rally.database import SessionLocal
from rally.models import Connection, FamilyMember, Setting, ShoppingItem, ShoppingStore
from rally import member_prefs, prep_review
from rally.utils.timezone import now_utc

db = SessionLocal()
# Ordered by *name*, because that is the order Settings lists them in and the
# capture opens the first row — a key on any other member would leave the shot
# documenting an empty field.
member = db.query(FamilyMember).order_by(FamilyMember.name).first()
member.pushover_user_key = "uQiRzpo4DXghDmr9QzzfQu27cmVRsG"
# And the other parent, so the medication rows show both being reminded.
db.query(FamilyMember).filter_by(name="Mom").one().pushover_user_key = member.pushover_user_key

# Three devices for one person, each answering the calendar question
# differently. Two of them are desktop-width on purpose: that is the claim the
# feature makes and the one a per-form-factor setting could not make, so the
# shots have to show it rather than showing two screen sizes disagreeing.
for token, label, view in DEMO_DEVICES:
    member_prefs.touch_device(db, token, label)
    member_prefs.set_preferences(db, member.id, token, {
        member_prefs.CALENDAR_DEFAULT_VIEW: view,
    })

# The review is opt-in (it is a real LLM call in normal use), so the button is
# hidden until this is on. The screenshot documents the feature, so turn it on.
row = db.query(Setting).filter(Setting.key == "prep_review_enabled").first()
if row:
    row.value = "true"
else:
    db.add(Setting(key="prep_review_enabled", value="true"))
db.commit()

# MCP is off by default, identifies a caller by email and serves only a
# connection set up beforehand, so the audit log's Claude calls need all three.
db.add(Setting(key="mcp_enabled", value="true"))
mom = db.query(FamilyMember).filter(FamilyMember.name == "Mom").one()
mom.email = "mom@example.com"
db.add(Connection(id="demo-connection", name="Claude", auth_method="oauth", preset="full",
                  status="enabled", authorized_by=mom.id,
                  ip_allowlist=["203.0.113.0/24"]))
db.commit()

REVIEW = json.dumps({
    "assumptions": [
        "Ages are not recorded, so the suggestions below assume school-age children.",
    ],
    "gaps": [
        {"item": "Manual can opener", "priority": "high",
         "reason": "The pantry holds tinned food and nothing listed opens it without power."},
        {"item": "Spare phone charging bank", "priority": "medium",
         "reason": "No charging capacity is recorded for an outage lasting more than a day."},
        {"item": "Printed contact list", "priority": "medium",
         "reason": "Every number the family relies on is on a device that needs power."},
    ],
    "strengths": [
        "Water storage is well ahead of the usual three-day guidance.",
        "First aid is stocked and has a refresh date rather than being set and forgotten.",
    ],
})

# run_review expects (raw, model) back from the call it is given.
prep_review.run_review(db, llm=lambda *a, **k: (REVIEW, "demo-model"))

# The seed puts no list's own changes on any packing list, so the coming beach
# day gets two: a frisbee on that list only, and the umbrella's note changed
# for it alone. That is what marks a row "(changed)" and puts "1 item changed"
# beside the entry's Edit, and the frisbee, the list's own, makes each beach
# item say where it came from (⧉ Beach day, #281).
from rally.models import (
    PackingListTemplate, PackingListDay, PackingListDayItem, PackingListDayTemplate,
    PackingListTemplateItem,
)
beach = db.query(PackingListTemplate).filter(PackingListTemplate.name == "Beach day").one()
beach_day = (
    db.query(PackingListDay)
    .join(PackingListDayTemplate, PackingListDayTemplate.day_id == PackingListDay.id)
    .filter(PackingListDayTemplate.packing_list_template_id == beach.id)
    .order_by(PackingListDay.date.desc()).first()
)
umbrella = db.query(PackingListTemplateItem).filter(
    PackingListTemplateItem.packing_list_template_id == beach.id, PackingListTemplateItem.name == "Umbrella"
).one()
db.add(PackingListDayItem(
    day_id=beach_day.id, template_item_id=umbrella.id, name=umbrella.name,
    note="The big striped one: it's going to be sunny", owner_id=umbrella.owner_id,
    bag_id=umbrella.bag_id,
))
db.add(PackingListDayItem(day_id=beach_day.id, name="Frisbee", owner_id=None, bag_id=None))
db.commit()

# The seed only ever buys things today, and today's purchases stay on the list
# until midnight, so /shopping/purchased would otherwise be empty. A few days
# of earlier shopping, across both stores and the catch-all, gives it groups.
stores = {s.name: s.id for s in db.query(ShoppingStore)}
PURCHASES = [
    ("Paper towels", "Costco", 2), ("Olive oil", "Costco", 3),
    ("Sparkling water", "Costco", 6), ("Frozen dumplings", "Trader Joe's", 2),
    ("Almond milk", "Trader Joe's", 4), ("Stamps", None, 5),
]
for name, store, days_ago in PURCHASES:
    db.add(ShoppingItem(
        name=name, store_id=stores.get(store), completed=True, sort_order=0,
        completed_at=now_utc() - timedelta(days=days_ago),
    ))
db.commit()
db.close()
"""

# The device table is prepended as a literal rather than interpolated: the body
# above contains JSON braces, and an f-string would eat them.
SEED_EXTRAS = f"DEMO_DEVICES = {DEMO_DEVICES!r}\n" + _SEED_EXTRAS_BODY


@dataclass(frozen=True)
class Shot:
    """One image.

    ``element`` captures that component rather than the page, so a modal's crop
    is its own width and cannot drift with the window. ``setup`` runs before the
    shot — opening a modal, switching a view — and is given the page.

    ``device`` makes the browser arrive as one of the seeded demo devices,
    claimed by the seeded family member, the way a real one would after
    somebody picked themselves in Settings. It has to happen before the page
    loads: the landing view is decided in ``init()``, and a shot that set it
    afterwards would document a calendar nobody has.
    """

    name: str
    url: str
    width: int = 1280
    height: int = 900
    scale: int = RETINA
    full_page: bool = True
    element: str | None = None
    setup: Callable | None = None
    device: str | None = None  # a key of DEVICES_BY_NAME


def _open_member_modal(page):
    page.locator("#family-list .editable-item button", has_text="Edit").first.click()
    page.wait_for_selector("#member-modal-overlay .modal-content", state="visible")


def _calendar(view, rng):
    def go(page):
        page.select_option("#view-select", view)
        page.select_option("#range-select", rng)
        page.wait_for_timeout(600)

    return go


def _personal_defaults_section(page):
    """Scroll the Personal Defaults block into view before cropping to it."""
    page.locator("#personal-defaults").scroll_into_view_if_needed()
    page.wait_for_selector("#member-prefs-list .editable-item")
    page.wait_for_timeout(300)


def _wait_for_calendar(page):
    """Wait for whichever renderer the landing view asked for.

    Deliberately not `select_option`: these two shots exist to show the page
    choosing for itself, so driving the toolbar would prove nothing.
    """
    page.wait_for_selector(
        "#calendar-view .calendar-grid, #calendar-view .calendar-timegrid, "
        "#calendar-view .agenda-day, #calendar-view .container-empty-state"
    )
    page.wait_for_timeout(600)


def _open_sidebar(page):
    """The site menu, opened the way a reader opens it: the menu button."""
    page.locator("[data-sidebar-toggle]").click()
    page.wait_for_selector("body.sidebar-open", state="attached")
    # Off the button, so the shot shows it at rest rather than hovered.
    page.mouse.move(1, 1)
    # Let the slide finish, or the shot catches the sidebar mid-flight.
    page.wait_for_timeout(400)


def _prep_settings_section(page):
    """Scroll the Preparedness block into view before cropping to it."""
    page.locator("#preparedness-form").scroll_into_view_if_needed()
    page.wait_for_timeout(300)


def _open_kit_notes(page):
    """The First-aid kit's notes unfolded, the rest as the page opens."""
    page.locator(".prep-row", has_text="First-aid kit").locator("summary").click()
    page.mouse.move(1, 1)
    page.wait_for_timeout(200)


def _open_yearly_item(page):
    """An item that follows its location's rule, with a later printed date."""
    page.locator(".prep-row", has_text="Antihistamine").get_by_role("button", name="Edit").click()
    page.wait_for_selector("#item-schedule-preview .recurrence-preview-lead")
    page.wait_for_timeout(300)


def _open_location_rules(page):
    """A location unfolded in `Manage locations`: its guidance and its rules."""
    page.click("#btn-manage-locations")
    page.get_by_role("button", name="Edit Truck").click()
    page.wait_for_timeout(300)


def _open_rule_change(page):
    """New months for the truck's medicine, and the question about what moves."""
    _open_location_rules(page)
    months = page.get_by_role("group", name="Months for Medicine")
    for box in months.locator("input:checked").all():
        box.uncheck()
    months.locator("input").nth(9).check()
    page.locator("#location-manage-list [data-action=save]").click()
    page.wait_for_selector("#dialog-modal-overlay .dialog-list", state="visible")
    page.wait_for_timeout(300)


def _open_refreshed(page):
    """`Refreshed` on an item with a printed date asks for the new one."""
    page.locator(".prep-row", has_text="Saline").get_by_role("button", name="Refreshed").click()
    page.wait_for_selector("#refresh-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _open_recurring_edit(page):
    """Scouts repeats weekly, so the edit form shows the recurrence controls.

    Picking by title rather than by position keeps the shot showing what its
    filename claims even if the seed gains an event.
    """
    page.select_option("#view-select", "agenda")
    page.select_option("#range-select", "rolling30")
    page.wait_for_timeout(600)
    page.locator(".agenda-day .editable-item", has_text="Scouts").first.click()
    page.wait_for_selector("#detail-modal-overlay .modal-content", state="visible")
    page.locator("#btn-detail-edit").click()
    page.wait_for_selector("#event-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(400)


def _open_event_detail(page):
    """The detail modal, where `Notify attendees` lives.

    The banner the old shot carried ("Sent to X. No Pushover key for Y.") is a
    *result*, and producing it means really pushing to Pushover. A screenshot
    script must not send anybody a notification, so this documents the control
    rather than its output.
    """
    page.select_option("#view-select", "agenda")
    page.select_option("#range-select", "rolling30")
    page.wait_for_timeout(600)
    # The weekly one, so it is inside the window whatever day the seed is run on.
    page.locator(".agenda-day .editable-item", has_text="Scouts").first.click()
    page.wait_for_selector("#detail-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _wait_for_list(page):
    """Archive pages fill their list after load; wait for the rows."""
    page.wait_for_selector("#list-container .history-card, #groups-container .list-group")
    page.wait_for_timeout(300)


def _search_previous_meals(page):
    """A search, so the shot shows the results count the page gained."""
    _wait_for_list(page)
    page.fill("#search-input", "toast")
    page.click("#search-btn")
    page.wait_for_selector("#search-results-count:not([hidden])")
    page.wait_for_timeout(300)


def _open_review(page):
    """The stored review renders collapsed at the foot of the page.

    The shot is of the report, so it opens it the way a reader does rather than
    waiting for rows that are deliberately not on screen yet.
    """
    page.wait_for_selector("#review-details", timeout=8000)
    page.click("#review-details summary")
    page.wait_for_selector("#review-details .prep-row", timeout=8000)
    page.locator("#review-details").scroll_into_view_if_needed()


def _park_pointer(page):
    """Move the pointer off the content: a click leaves it resting on a row,
    and the row's hover shade would end up in the shot."""
    page.mouse.move(0, 0)
    page.wait_for_timeout(300)


def _wait_for_packing_lists(page):
    """The Packing Lists page fills its day boxes and template rows after load."""
    page.wait_for_selector("#days-container [data-day-card]")
    page.wait_for_selector("#templates-container [data-template-row]")
    page.wait_for_timeout(300)


# The seed's coming swim: owners and bags, a few things already packed.
SWIM_CARD = '[data-day-card]:has-text("Cousins are coming too")'
# The day box holding it, which is what a reader sees as one day.
SWIM_BOX = f".day-box:has({SWIM_CARD})"
# The coming beach day the screenshot seed gives changes of its own: the one
# whose entry says so (tomorrow's Beach day is another, unchanged list).
BEACH_CARD = '[data-day-card]:has-text("Beach day"):has(.day-changes)'
BEACH_BOX = f".day-box:has({BEACH_CARD})"


def _open_groups(card, names=None):
    """Unfold a packing list's groups — the named ones, or all of them. Every
    group starts folded (#256), and a shot of a list wants its rows."""
    folded = card.locator(".list-group--collapsible:not([open])")
    if names is None:
        while folded.count():
            folded.first.locator(":scope > summary").click()
        return
    for name in names:
        card.locator(
            f'.list-group--collapsible:not([open]):has(.list-group-name:text-is("{name}"))'
        ).locator(":scope > summary").click()


def _open_card(card_selector, groups=()):
    """A day's packing list is under "View more" in its entry; open it, and
    unfold `groups` (names, or `None` for every one)."""

    def go(page):
        _wait_for_packing_lists(page)
        card = page.locator(card_selector).first
        card.locator(":scope > details > summary").click()
        card.locator(".list-group").first.wait_for()
        _open_groups(card, groups)
        card.scroll_into_view_if_needed()
        _park_pointer(page)

    return go


def _open_swim_by_bag(page):
    """The same day, grouped by bag: owners move to the muted line."""
    _open_card(SWIM_CARD)(page)
    page.click('#view-chips [data-view="bag"]')
    card = page.locator(SWIM_CARD).first
    card.locator(".list-group").first.wait_for()
    _open_groups(card)
    _park_pointer(page)


# The seed's coming family vacation: bags with owners, three deep — Emma's pouch in
# her toiletries bag in Dad's suitcase — and items in somebody else's bag.
WEEK_CARD = '[data-day-card]:has-text("Family vacation")'
WEEK_BOX = f".day-box:has({WEEK_CARD})"


def _open_week(view="owner", groups=("Dad", "Emma"), top=False):
    """Family vacation opened, in a view, with the named groups unfolded; `top`
    scrolls its entry to the top of the screen, for a viewport shot."""

    def go(page):
        _open_card(WEEK_CARD)(page)
        if view == "bag":
            page.click('#view-chips [data-view="bag"]')
        card = page.locator(WEEK_CARD).first
        card.locator(".list-group").first.wait_for()
        _open_groups(card, groups)
        if top:
            card.evaluate("el => el.scrollIntoView({ block: 'start' })")
        else:
            card.scroll_into_view_if_needed()
        _park_pointer(page)

    return go


def _open_change_bags(page):
    """Change bags on Family vacation: every bag's owner and what it goes in."""
    _open_card(WEEK_CARD)(page)
    page.locator(WEEK_CARD).first.locator("[data-change-day-bags]").click()
    page.wait_for_selector("#list-bags-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _template_row(page, name):
    return page.locator("#templates-container [data-template-row]", has_text=name).first


def _open_template(page):
    """Swim at Nana's template row, opened to its items."""
    _wait_for_packing_lists(page)
    row = _template_row(page, "Swim at Nana's")
    row.locator(":scope > details > summary").click()
    row.locator(".list-group").first.wait_for()
    row.scroll_into_view_if_needed()
    _park_pointer(page)


def _open_day_edit(page):
    """Edit on the swim's entry: its name, the templates it includes, its date,
    label and lead time (#281)."""
    _wait_for_packing_lists(page)
    page.locator(SWIM_CARD).first.locator("[data-edit-day]").click()
    page.wait_for_selector("#day-edit-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _open_swim_event(page, edit=False):
    """The seeded swim's event, which brings its packing list (#270)."""
    page.select_option("#view-select", "agenda")
    page.select_option("#range-select", "rolling30")
    page.wait_for_timeout(600)
    page.locator(".agenda-day .editable-item", has_text="Swim at Nana's").first.click()
    page.wait_for_selector("#detail-modal-overlay .modal-content", state="visible")
    if edit:
        page.locator("#btn-detail-edit").click()
        page.wait_for_selector("#event-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(400)


def _open_swim_event_packing(page):
    """Edit on the swim's event with a new named packing list added (#281):
    `What to pack` shows the swim's list, and the new one's Name and Includes,
    with a template included — nothing is saved."""
    _open_swim_event(page, edit=True)
    page.select_option("#event-packing-select", value="new")
    page.fill("#event-packing-name-1", "Sleepover at Nana's")
    page.select_option("#event-packing-include-1", label="Family vacation")
    page.evaluate("() => document.activeElement.blur()")
    _park_pointer(page)


def _open_swim_remove(page):
    """Remove from day on the swim's entry: the name bold, the event quoted."""
    _open_card(SWIM_CARD, groups=None)(page)
    page.locator(SWIM_CARD).first.locator("[data-remove-day]").click()
    page.wait_for_selector("#dialog-modal-overlay .modal-content", state="visible")
    _park_pointer(page)


def _open_add_item_suggesting(page):
    """Add Item on the swim template, with "Gog" typed so a suggestion shows."""
    _open_template(page)
    _template_row(page, "Swim at Nana's").locator("[data-add-item]").click()
    page.wait_for_selector("#item-modal-overlay .modal-content", state="visible")
    page.locator("#item-name").press_sequentially("Gog")
    page.wait_for_selector("#item-suggestions .autocomplete-option")
    page.wait_for_timeout(300)


def _open_manage_bags(page):
    _wait_for_packing_lists(page)
    page.click("#btn-manage-bags")
    page.wait_for_selector("#bags-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _open_schedule(page):
    """Schedule on the school backpack, with its weekday rule unfolded."""
    _wait_for_packing_lists(page)
    _template_row(page, "School backpacks").locator("[data-schedule]").click()
    page.wait_for_selector("#schedule-modal-overlay .modal-content", state="visible")
    details = page.locator("#schedule-details")
    if not details.evaluate("d => d.open"):
        details.locator(":scope > summary").click()
    page.wait_for_selector("#schedule-modal-overlay .recurrence-preview-lead")
    page.wait_for_timeout(300)


def _open_add_packing_list(page):
    """Add Packing List for a trip (#281): its own name, including Dad's work
    bag kept in sync, dated — nothing is saved."""
    _wait_for_packing_lists(page)
    page.click("#btn-add-day")
    page.wait_for_selector("#day-add-modal-overlay .modal-content", state="visible")
    page.fill("#day-add-name", "Dad Goes to South Carolina")
    page.select_option("#day-add-includes-select", label="Dad's work bag")
    page.fill("#day-date", (date.today() + timedelta(days=9)).isoformat())
    page.fill("#day-label", "Business trip")
    page.locator("#day-label").blur()
    page.wait_for_timeout(300)


def _mcp_call(method, path, tool, arguments, body=None):
    """One request the way rally-mcp forwards a tool call.

    The addresses are documentation ranges and the secret is the throwaway
    server's, so nothing here names a real connection.
    """
    request = urllib.request.Request(
        f"{BASE}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Rally-Service-Token": MCP_SERVICE_TOKEN,
            "X-Rally-Mcp-Email": MCP_MEMBER_EMAIL,
            "X-Rally-Mcp-Jwt-Sub": "demo-subject",
            "X-Rally-Mcp-Connection-Id": "demo-connection",
            "X-Rally-Mcp-Client": "claude.ai",
            "X-Rally-Mcp-Client-Ip": "203.0.113.10",
            "X-Rally-Mcp-Tool": tool,
            "X-Rally-Mcp-Arguments": json.dumps(arguments),
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def _open_mcp_update(page):
    """Claude dates two to-dos, then the newest `todo.update` event is opened
    to its before and after."""
    with urllib.request.urlopen(f"{BASE}/api/todos", timeout=10) as response:
        todos = {t["title"]: t["id"] for t in json.load(response)}
    for days, title in ((3, "Plan weekend hike"), (7, "Schedule dentist appointments")):
        due = (date.today() + timedelta(days=days)).isoformat()
        arguments = {"todo_id": todos[title], "due_date": due}
        _mcp_call("PUT", f"/api/todos/{todos[title]}", "update_todo", arguments, {"due_date": due})
    page.reload(wait_until="networkidle")
    row = page.locator("#audit-list .list-row", has_text="todo.update").first
    row.locator("details > summary").click()
    _park_pointer(page)


def _packing_lists_settings_section(page):
    page.locator("#packing-lists-form").scroll_into_view_if_needed()
    page.wait_for_timeout(300)


def _wait_for_medications(page):
    page.wait_for_selector("#today-container [data-dose]")
    _park_pointer(page)


def _wait_for_medications_manage(page):
    page.wait_for_selector("#all-container [data-medication]")
    _park_pointer(page)


def _pick_medication(page, starts_with):
    """Choose, in Add Dose's Medication select, the option that starts so."""
    value = page.evaluate(
        "(start) => [...document.querySelectorAll('#log-med option')]"
        ".find(o => o.textContent.startsWith(start)).value",
        starts_with,
    )
    page.locator("#log-med").select_option(value)


def _wait_for_medication_history(page):
    page.wait_for_selector("#history-container [data-dose]")
    _park_pointer(page)


def _open_medication_edit(page):
    """Jake's course: two times a day, a last day, and both parents reminded."""
    _wait_for_medications_manage(page)
    row = page.locator("#all-container [data-medication]", has_text="Amoxicillin")
    row.get_by_role("button", name="Edit").click()
    page.wait_for_selector("#medication-modal-overlay .modal-content", state="visible")
    # Tall enough that the crop shows the whole form rather than its scroll.
    page.set_viewport_size({"width": page.viewport_size["width"], "height": 2200})
    page.evaluate("document.activeElement.blur()")
    page.wait_for_timeout(300)


def _open_early_dose(page):
    """Two hours after the last ibuprofen, inside its six-hour gap."""
    _wait_for_medications(page)
    page.locator("#btn-add-dose").click()
    _pick_medication(page, "Children's ibuprofen")
    page.locator("#log-modal-overlay").get_by_role("button", name="Save").click()
    page.wait_for_selector("#dialog-modal-overlay .modal-content", state="visible")
    page.wait_for_timeout(300)


def _open_add_dose(page):
    """Add Dose for the parents' shared bottle: who took it, and the amount in its unit."""
    _wait_for_medications(page)
    page.locator("#btn-add-dose").click()
    _pick_medication(page, "Acetaminophen (")
    page.locator("#log-who").select_option(label="Mom")
    page.evaluate("document.activeElement.blur()")
    page.wait_for_timeout(300)


def _open_dose_plan(page):
    """Edit on a dose nobody has marked yet: today's amount and a note."""
    _wait_for_medications(page)
    row = page.locator("#today-container [data-dose]", has_text="Cetirizine").first
    row.get_by_role("button", name="Edit").click()
    page.wait_for_selector("#dose-edit-modal-overlay .modal-content", state="visible")
    page.locator("#dose-edit-amount").fill("7.5")
    page.locator("#dose-edit-note").fill("Bad allergy day")
    page.evaluate("document.activeElement.blur()")
    page.wait_for_timeout(300)


def _medications_settings_section(page):
    page.locator("#medications-form").scroll_into_view_if_needed()
    page.wait_for_timeout(300)


SHOTS: tuple[Shot, ...] = (
    # README heroes — retina, whole page.
    Shot("readme-dashboard", "/dashboard"),
    Shot("readme-calendar", "/calendar", setup=_calendar("calendar", "month")),
    Shot("readme-tasks", "/todo"),
    Shot("readme-shopping", "/shopping"),
    Shot("readme-notes", "/notes"),
    Shot("readme-preparedness", "/preparedness", setup=_open_kit_notes),
    Shot(
        "readme-packing-lists",
        "/packing-lists",
        element=SWIM_BOX,
        setup=_open_card(SWIM_CARD, groups=None),
    ),
    Shot("readme-mobile", "/calendar", width=390, height=844, full_page=False),
    # Calendar reference shots — 1x, matching the inline docs.
    Shot("calendar-month", "/calendar", scale=1, setup=_calendar("calendar", "month")),
    Shot("calendar-agenda", "/calendar", scale=1, setup=_calendar("agenda", "rolling30")),
    Shot(
        "calendar-mobile",
        "/calendar",
        width=390,
        height=844,
        scale=1,
        setup=_calendar("calendar", "month"),
    ),
    # The site menu: docked beside the page where both fit, opened over it on
    # a laptop too narrow for that, and the phone's menu bar closed and then
    # open. Viewport-sized, since the sidebar is fixed to it.
    Shot("nav-sidebar", "/dashboard", width=1440, height=900, scale=1, full_page=False),
    Shot(
        "nav-sidebar-narrow",
        "/dashboard",
        width=1100,
        height=800,
        scale=1,
        full_page=False,
        setup=_open_sidebar,
    ),
    Shot("nav-menu-mobile", "/shopping", width=390, height=844, scale=1, full_page=False),
    Shot(
        "nav-sidebar-mobile",
        "/shopping",
        width=390,
        height=844,
        scale=1,
        full_page=False,
        setup=_open_sidebar,
    ),
    # Meal Planner and its Previous Meals subpage, plus the purchased archive,
    # which gained paging and a server-side store filter at the same time.
    Shot("meal-planner", "/meal-planner", width=1440, scale=1, full_page=False),
    Shot(
        "meal-planner-previous", "/meal-planner/previous", width=1440, scale=1, setup=_wait_for_list
    ),
    Shot(
        "meal-planner-previous-search",
        "/meal-planner/previous",
        width=1440,
        scale=1,
        setup=_search_previous_meals,
    ),
    Shot(
        "meal-planner-previous-mobile",
        "/meal-planner/previous",
        width=390,
        height=844,
        scale=1,
        full_page=False,
        setup=_wait_for_list,
    ),
    Shot("shopping-purchased", "/shopping/purchased", width=1440, scale=1, setup=_wait_for_list),
    # Packing Lists: the page; a day's entry open on a desk and a phone, by
    # owner and by bag, and with changes of its own; a template opened to its
    # items; the archive; and the modals and the Settings toggle cropped to
    # themselves.
    Shot("packing-lists", "/packing-lists", width=1440, scale=1, setup=_wait_for_packing_lists),
    Shot(
        "packing-list-day",
        "/packing-lists",
        width=1440,
        scale=1,
        element=SWIM_BOX,
        setup=_open_card(SWIM_CARD, groups=None),
    ),
    Shot(
        "packing-list-day-mobile",
        "/packing-lists",
        width=390,
        height=844,
        scale=1,
        full_page=False,
        setup=_open_card(SWIM_CARD, groups=("Emma",)),
    ),
    Shot(
        "packing-list-by-bag",
        "/packing-lists",
        width=1440,
        scale=1,
        element=SWIM_BOX,
        setup=_open_swim_by_bag,
    ),
    # Bags (#262): whose each is, what goes in what, and grabbing them — on the
    # family vacation, where the nesting goes three deep.
    Shot(
        "packing-list-bags",
        "/packing-lists",
        width=1440,
        scale=1,
        element=WEEK_BOX,
        setup=_open_week("owner", ("Dad", "Emma", "Jake")),
    ),
    Shot(
        "packing-list-bags-mobile",
        "/packing-lists",
        width=390,
        height=844,
        scale=1,
        # The phone's own screen, as `packing-list-day-mobile` is: the menu
        # button is fixed to its corner, so an element crop would float it
        # over a row.
        full_page=False,
        setup=_open_week("owner", ("Emma",), top=True),
    ),
    Shot(
        "packing-list-bags-by-bag",
        "/packing-lists",
        width=1440,
        scale=1,
        element=WEEK_BOX,
        setup=_open_week("bag", ()),
    ),
    Shot(
        "packing-list-change-bags",
        "/packing-lists",
        height=2400,
        scale=1,
        element="#list-bags-modal-overlay .modal-content",
        setup=_open_change_bags,
    ),
    Shot(
        "packing-list-day-changed",
        "/packing-lists",
        width=1440,
        scale=1,
        element=BEACH_BOX,
        setup=_open_card(BEACH_CARD),
    ),
    Shot(
        "packing-list-template",
        "/packing-lists",
        width=1440,
        scale=1,
        element='#templates-container [data-template-row]:has-text("Swim at Nana\'s")',
        setup=_open_template,
    ),
    Shot(
        "packing-lists-previous",
        "/packing-lists/previous",
        width=1440,
        scale=1,
        setup=lambda page: page.wait_for_selector("#list-container [data-day-card]"),
    ),
    Shot(
        "packing-list-day-edit",
        "/packing-lists",
        scale=1,
        element="#day-edit-modal-overlay .modal-content",
        setup=_open_day_edit,
    ),
    Shot(
        "packing-list-add-item",
        "/packing-lists",
        scale=1,
        element="#item-modal-overlay .modal-content",
        setup=_open_add_item_suggesting,
    ),
    Shot(
        "packing-list-manage-bags",
        "/packing-lists",
        scale=1,
        element="#bags-modal-overlay .modal-content",
        setup=_open_manage_bags,
    ),
    Shot(
        "packing-list-schedule",
        "/packing-lists",
        height=1800,
        scale=1,
        element="#schedule-modal-overlay .modal-content",
        setup=_open_schedule,
    ),
    Shot(
        "packing-list-add",
        "/packing-lists",
        # A modal is capped at 90vh and scrolls, so the viewport has to fit
        # the whole form or the crop ends mid-field.
        height=1400,
        scale=1,
        element="#day-add-modal-overlay .modal-content",
        setup=_open_add_packing_list,
    ),
    Shot(
        "packing-lists-settings",
        "/settings#all",
        width=1440,
        scale=1,
        element="#packing-lists-form",
        setup=_packing_lists_settings_section,
    ),
    # Preparedness reference shots.
    Shot("preparedness-inventory", "/preparedness", width=1440, scale=1, setup=_open_kit_notes),
    Shot(
        "preparedness-item",
        "/preparedness",
        height=1300,
        element="#item-modal-overlay .modal-content",
        setup=_open_yearly_item,
    ),
    Shot(
        "preparedness-location",
        "/preparedness",
        height=1500,
        element="#location-modal-overlay .modal-content",
        setup=_open_location_rules,
    ),
    Shot(
        "preparedness-rule-change",
        "/preparedness",
        width=390,
        height=844,
        element="#dialog-modal-overlay .modal-content",
        setup=_open_rule_change,
    ),
    Shot(
        "preparedness-refreshed",
        "/preparedness",
        width=390,
        height=844,
        element="#refresh-modal-overlay .modal-content",
        setup=_open_refreshed,
    ),
    Shot("preparedness-go-list", "/go-list", width=1440, scale=1),
    Shot("preparedness-review", "/preparedness", width=1440, scale=1, setup=_open_review),
    Shot(
        "preparedness-mobile",
        "/preparedness",
        width=390,
        height=844,
        scale=1,
        setup=_open_kit_notes,
    ),
    Shot(
        "preparedness-settings",
        "/settings#all",
        width=1440,
        scale=1,
        element="#preparedness-form",
        setup=_prep_settings_section,
    ),
    # Modals and sections — cropped to the component.
    Shot(
        "settings-member-pushover",
        "/settings#all",
        scale=1,
        element="#member-modal-overlay .modal-content",
        setup=_open_member_modal,
    ),
    Shot("settings-notifications", "/settings#all", scale=1, element="#notification-overview"),
    # Per-device behavioral defaults: the editor, then the same person's
    # calendar on three of their devices. The laptop and the kitchen display
    # are both captured at 1440 on purpose — two devices of identical width
    # opening on different views is the claim a per-form-factor setting could
    # not make, and a pair of shots at different sizes would quietly imply the
    # old behavior.
    Shot(
        "settings-personal-defaults",
        "/settings#all",
        scale=1,
        element="#personal-defaults",
        device="laptop",
        setup=_personal_defaults_section,
    ),
    Shot(
        "calendar-device-laptop",
        "/calendar",
        width=1440,
        scale=1,
        device="laptop",
        setup=_wait_for_calendar,
    ),
    Shot(
        "calendar-device-kitchen",
        "/calendar",
        width=1440,
        scale=1,
        device="kitchen",
        setup=_wait_for_calendar,
    ),
    Shot(
        "calendar-device-phone",
        "/calendar",
        width=390,
        height=844,
        scale=1,
        full_page=False,
        device="phone",
        setup=_wait_for_calendar,
    ),
    Shot(
        "event-notify",
        "/calendar",
        height=1200,
        scale=1,
        element="#detail-modal-overlay .modal-content",
        setup=_open_event_detail,
    ),
    Shot(
        "event-edit-recurring",
        "/calendar",
        # A modal is capped at 90vh and scrolls, so the viewport has to be tall
        # enough for the whole form or the crop simply ends mid-field.
        height=1400,
        scale=1,
        element="#event-modal-overlay .modal-content",
        setup=_open_recurring_edit,
    ),
    # Packing lists on calendar events (#270).
    Shot(
        "event-packing-lists",
        "/calendar",
        # The whole form, Save included: the modal is capped at 90vh.
        height=2000,
        scale=1,
        element="#event-modal-overlay .modal-content",
        setup=_open_swim_event_packing,
    ),
    Shot(
        "event-detail-packing-lists",
        "/calendar",
        scale=1,
        element="#detail-modal-overlay .modal-content",
        setup=_open_swim_event,
    ),
    Shot(
        "packing-list-event-day",
        "/packing-lists",
        scale=1,
        element=SWIM_BOX,
        setup=_open_card(SWIM_CARD, groups=()),
    ),
    Shot(
        "packing-list-remove-day",
        "/packing-lists",
        scale=1,
        element="#dialog-modal-overlay .modal-content",
        setup=_open_swim_remove,
    ),
    # Medications: today, on a desk and a phone; Manage Medications; the form;
    # Add Dose for a shared bottle; planning a dose not marked yet; the
    # question asked before a dose too soon; earlier days; and Settings.
    Shot("medications", "/medications", width=1440, scale=1, setup=_wait_for_medications),
    Shot(
        "medications-manage",
        "/medications/manage",
        width=1440,
        scale=1,
        setup=_wait_for_medications_manage,
    ),
    Shot(
        "medication-add-dose",
        "/medications",
        scale=1,
        element="#log-modal-overlay .modal-content",
        setup=_open_add_dose,
    ),
    Shot(
        "medication-dose-plan",
        "/medications",
        scale=1,
        element="#dose-edit-modal-overlay .modal-content",
        setup=_open_dose_plan,
    ),
    Shot(
        "medications-mobile",
        "/medications",
        width=390,
        height=844,
        scale=1,
        full_page=False,
        setup=_wait_for_medications,
    ),
    Shot(
        "medication-edit",
        "/medications/manage",
        scale=1,
        element="#medication-modal-overlay .modal-content",
        setup=_open_medication_edit,
    ),
    Shot(
        "medication-early-dose",
        "/medications",
        scale=1,
        element="#dialog-modal-overlay .modal-content",
        setup=_open_early_dose,
    ),
    Shot(
        "medications-history",
        "/medications/history",
        width=1440,
        scale=1,
        setup=_wait_for_medication_history,
    ),
    Shot(
        "settings-medications",
        "/settings#section-medications",
        scale=1,
        element="#section-medications",
        setup=_medications_settings_section,
    ),
    # Last, because its setup writes through the server: anything captured
    # after it would show Claude's changes.
    Shot(
        "readme-audit-log",
        "/audit?source=mcp&entity_type=todos&include_reads=false",
        setup=_open_mcp_update,
    ),
)


def _demo_member_id() -> int:
    """The member Settings lists first, which is the one SEED_EXTRAS configures.

    Read back from the running server rather than assumed, so the shots follow
    the seed if it ever gains a name that sorts earlier.
    """
    with urllib.request.urlopen(f"{BASE}/api/family", timeout=10) as response:
        members = json.load(response)
    return sorted(members, key=lambda m: m["name"])[0]["id"]


def capture(only: set[str] | None) -> list[str]:
    from playwright.sync_api import sync_playwright

    wanted = [s for s in SHOTS if not only or s.name in only]
    failed = []
    device_member = _demo_member_id() if any(s.device for s in wanted) else None

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for shot in wanted:
            context = browser.new_context(
                viewport={"width": shot.width, "height": shot.height},
                device_scale_factor=shot.scale,
            )
            if shot.device:
                # The same two keys `static/device_member.js` writes, set before
                # the first script on the page runs: which device this browser
                # is, and whose it is. Both halves are needed — an answer is
                # stored against the pair.
                token = DEVICES_BY_NAME[shot.device]
                context.add_init_script(
                    "try {"
                    f" localStorage.setItem('rally.device-id', '{token}');"
                    f" localStorage.setItem('rally.device-member', '{device_member}');"
                    " } catch (error) {}"
                )
            page = context.new_page()
            try:
                page.goto(f"{BASE}{shot.url}", wait_until="networkidle")
                page.wait_for_timeout(400)
                if shot.setup:
                    shot.setup(page)
                page.wait_for_timeout(300)
                target = page.locator(shot.element).first if shot.element else page
                if shot.element:
                    target.screenshot(path=OUT / f"{shot.name}.png")
                else:
                    if shot.full_page:
                        # A full-page capture stitches a tall image from a short
                        # viewport, so anything `position: fixed` is laid out
                        # against the short one: the docked sidebar stopped
                        # part-way down and the phone's menu box floated
                        # mid-list. Sizing the viewport to the page puts both
                        # where a reader scrolling it would find them.
                        full = page.evaluate("document.documentElement.scrollHeight")
                        page.set_viewport_size({"width": shot.width, "height": full})
                        page.wait_for_timeout(300)
                    page.screenshot(path=OUT / f"{shot.name}.png", full_page=shot.full_page)
                print(f"  captured {shot.name}")
            except Exception as exc:  # noqa: BLE001 — one bad shot must not stop the run
                print(f"  ! {shot.name}: {type(exc).__name__}: {str(exc).splitlines()[0][:90]}")
                failed.append(shot.name)
            finally:
                context.close()
        browser.close()
    return failed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", help="capture just these shots, by name")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="rally-shots-"))
    db_path = tmp / "screenshots.db"
    server = None
    try:
        print(f"Seeding {db_path}...")
        seed(db_path)

        env = {
            **os.environ,
            "RALLY_DB_PATH": str(db_path),
            "PYTHONPATH": str(ROOT / "src"),
            "RALLY_MCP_SERVICE_TOKEN": MCP_SERVICE_TOKEN,
        }
        server = subprocess.Popen(
            [_python(), "-m", "uvicorn", "rally.main:app", "--port", str(PORT)],
            env=env,
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _free_port_wait()
        print(f"Capturing into {OUT}...")
        failed = capture(set(args.only) if args.only else None)
    finally:
        if server:
            server.terminate()
            server.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)

    if failed:
        print(f"\n{len(failed)} shot(s) failed: {', '.join(failed)}")
        return 1
    print("\nAll shots captured.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
