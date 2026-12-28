"""Design-system regression tests.

These encode the rules in docs/visual-design-system.md as assertions against a
real rendering. They are deliberately geometric rather than pixel-based: when
one fails it says which rule broke and by how much, which a screenshot diff
cannot.

Each test names the audit finding it protects against.
"""

from __future__ import annotations

import pytest

from .conftest import PAGES, TOOLBAR_PAGES, VIEWPORTS

ALL_PAGES = sorted(PAGES)

# Pages whose first row cannot be above a phone's fold, and why. The Audit
# Log's nine filters, its Options row, Apply and Clear Filters are taller than
# an 844px screen on their own (#372).
ABOVE_THE_FOLD_EXEMPT = {
    "audit": "the Audit Log's filters alone are taller than a phone screen",
}
TARGET_MIN = 44.0


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
@pytest.mark.parametrize("page", ALL_PAGES)
def test_page_blocks_share_a_left_edge(measure, page, viewport):
    """A1 — the header, page column and footer must line up.

    Two nested max-widths used to put every desktop page 2px out of line with
    its own header rule.
    """
    edges = measure(page, viewport)["leftEdges"]
    assert len(set(edges.values())) == 1, f"left edges disagree on {page}/{viewport}: {edges}"


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
@pytest.mark.parametrize("page", ALL_PAGES)
def test_no_horizontal_overflow(measure, page, viewport):
    """The body never scrolls sideways at any supported width."""
    frame = measure(page, viewport)["frame"]
    assert not frame["horizontalOverflow"], (
        f"{page}/{viewport} scrolls horizontally: {frame['scrollWidth']} > {frame['clientWidth']}"
    )


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
@pytest.mark.parametrize("page", TOOLBAR_PAGES)
def test_filter_labels_are_placed_by_rule_not_by_chip_count(measure, page, viewport):
    """B1 — label placement is a design decision, not an accident of wrapping.

    Stacked below 768px, inline at and above it. Before the rebuild this was
    emergent: three chips sat inline and four did not, so Previous Meals showed
    both behaviors in one toolbar and adding a family member relaid out a page.
    """
    toolbar = measure(page, viewport)["toolbar"]
    assert toolbar, f"{page} has no toolbar"
    if not toolbar["groups"]:
        # Chips are derived from the rows on the page, so a page whose archive
        # is empty in the sample data renders none. Nothing to compare.
        pytest.skip(f"{page} renders no filter chips with the seeded data")
    expected = VIEWPORTS[viewport][0] >= 768
    for group in toolbar["groups"]:
        assert group["labelInline"] is expected, (
            f"{page}/{viewport}: '{group['label']}' ({group['chipCount']} chips) "
            f"is {'inline' if group['labelInline'] else 'stacked'}, expected "
            f"{'inline' if expected else 'stacked'}"
        )


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
def test_clear_filters_occupies_one_fixed_slot_on_every_page(measure, viewport):
    """B2 — the reset control cannot drift between pages.

    It used to be a child of whichever filter group a template picked, so it
    landed in five positions across five pages, and on Previous Meals it changed
    row as well as column.
    """
    seen: dict[str, tuple[float, float]] = {}
    for page in TOOLBAR_PAGES:
        toolbar = measure(page, viewport)["toolbar"]
        assert toolbar["reset"], f"{page} has no toolbar reset slot"
        assert toolbar["resetText"] == "Clear Filters"
        assert not toolbar["resetInsideGroup"], f"{page}: the reset is inside a filter group again"
        assert toolbar["resetIsLastChild"], f"{page}: the reset is not the toolbar's last block"
        reset = toolbar["reset"]
        seen[page] = (reset["x"], round(reset["bottom"] - toolbar["box"]["bottom"], 1))

    positions = set(seen.values())
    assert len(positions) == 1, f"Clear Filters sits differently across pages at {viewport}: {seen}"


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
def test_page_header_is_the_same_distance_from_the_next_block_everywhere(measure, viewport):
    """A2/A3 — the band under the title rule comes from the stack, not luck.

    It used to be 32, 61 or 92px depending on whether a page happened to carry
    an archive link and a retention note as loose siblings.
    """
    gaps = {}
    for page in ALL_PAGES:
        data = measure(page, viewport)
        if data.get("headerToNext") is not None:
            gaps[page] = data["headerToNext"]
    assert len(gaps) >= 6, f"expected most pages to use .page-header, got {sorted(gaps)}"
    assert len(set(gaps.values())) == 1, f"header-to-content gap varies at {viewport}: {gaps}"


@pytest.mark.parametrize("page", ALL_PAGES)
def test_content_starts_above_the_fold_on_a_phone(measure, page):
    """A4 — a phone must show real content without scrolling.

    Four of eight pages used to place the first row below an 844px viewport;
    Completed Tasks needed 981px before anything actionable appeared.
    """
    if page in ABOVE_THE_FOLD_EXEMPT:
        pytest.skip(ABOVE_THE_FOLD_EXEMPT[page])
    data = measure(page, "mobile")
    first, height = data["firstContent"], data["frame"]["viewportHeight"]
    assert first, f"{page} renders no content container"
    assert first["y"] < height, (
        f"{page}: first content row at {first['y']}px, below the {height}px fold"
    )


@pytest.mark.parametrize("page", ALL_PAGES)
def test_touch_targets_meet_44px_on_a_phone(measure, page):
    """E2 — every hit area is at least 44×44 where fingers are used.

    Measured at the effective target: a checkbox inside a label is tapped via
    the label, so the label is what has to be big enough.
    """
    too_small = [
        t for t in measure(page, "mobile")["targets"] if t["w"] < TARGET_MIN or t["h"] < TARGET_MIN
    ]
    assert not too_small, f"{page} has undersized touch targets: {too_small[:6]}"


@pytest.mark.parametrize("page", ALL_PAGES)
def test_every_control_shows_a_focus_ring(measure, page):
    """E1 — no control may suppress focus without replacing it.

    The whole filter toolbar used to set `outline: none` on `:focus`, leaving
    keyboard users with no indication of where they were.
    """
    blind = [f for f in measure(page, "desktop")["focusable"] if not f["ring"]]
    assert not blind, f"{page} has controls with no visible focus ring: {blind}"


@pytest.mark.parametrize("viewport", sorted(VIEWPORTS))
@pytest.mark.parametrize("page", ALL_PAGES)
def test_type_sizes_come_from_the_scale(measure, page, viewport):
    """C1 — every rendered font-size is one of the six type tokens.

    There were 17 declared sizes, nine of them inside a 0.4rem band.
    """
    data = measure(page, viewport)
    allowed = {round(v, 2) for v in data["tokens"]["textPx"]}
    used = {round(float(size.rstrip("px")), 2) for size in data["fontSizes"]}
    assert used <= allowed, (
        f"{page}/{viewport} renders off-scale type: "
        f"{sorted(used - allowed)} (scale: {sorted(allowed)})"
    )


@pytest.mark.parametrize("page", ALL_PAGES)
def test_colours_come_from_the_palette(measure, page):
    """C4 — every rendered text color is a palette role."""
    data = measure(page, "desktop")

    def norm(value: str) -> tuple[int, ...]:
        if value.startswith("#"):
            v = value.lstrip("#")
            return tuple(int(v[i : i + 2], 16) for i in (0, 2, 4))
        return tuple(int(float(n)) for n in __import__("re").findall(r"\d+(?:\.\d+)?", value)[:3])

    allowed = {norm(c) for c in data["tokens"]["colors"]}
    used = {norm(c) for c in data["colors"]}
    assert used <= allowed, f"{page} renders off-palette colors: {sorted(used - allowed)}"


@pytest.mark.parametrize("page", ALL_PAGES)
def test_text_meets_wcag_aa_contrast(measure, page):
    """C5 — no run of text falls below 4.5:1.

    #999999 was used as a text color in ten rules at 2.85:1, carrying real
    information: purchase dates, "Not yet rated", the paused state on
    recurring tasks.
    """
    failures = [c for c in measure(page, "desktop")["contrast"] if c["ratio"] < 4.5]
    assert not failures, f"{page} has text below 4.5:1: {failures[:6]}"


@pytest.mark.parametrize("page", ALL_PAGES)
def test_every_modal_uses_the_shared_chassis(measure, page):
    """D2 — one modal chassis, so scrollable content signals itself the same way.

    Five modals had the scroll wrapper and six did not; on a phone the ones
    without filled ~90% of the viewport with no fade to say more lay below.
    """
    for modal in measure(page, "desktop")["modals"]:
        # The verification dialog is the documented exception: no title, no
        # form, a single centered status block.
        if not modal["hasTitle"]:
            continue
        assert modal["hasScroll"] and modal["hasBody"], (
            f"{page}: modal #{modal['id']} is missing the .modal-scroll/.modal-body chassis"
        )


def _open(browser, live_server, path: str, height: int = 900):
    """A real page at desktop width, for assertions the probe cache cannot make."""
    context = browser.new_context(viewport={"width": 1440, "height": height})
    page = context.new_page()
    page.goto(live_server + path, wait_until="networkidle")
    return context, page


def test_empty_inventory_does_not_blame_the_filters(browser, live_server):
    """A fresh install has no items and no filters set.

    Telling somebody "nothing matches these filters" when they have set none
    sends them hunting for a filter to clear, which is the one thing that
    cannot help. The two empty states are different problems with different
    fixes, so they say different things.
    """
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    try:
        # The seeded inventory is deliberately full — an empty one is the state
        # of a fresh install, served here rather than by deleting the sample
        # data every other test on this server depends on.
        page.route(
            "**/api/preparedness/items?**",
            lambda route: route.fulfill(status=200, content_type="application/json", body="[]"),
        )
        page.goto(live_server + "/preparedness", wait_until="networkidle")
        page.wait_for_selector("#groups-container .container-empty-state")
        empty = page.locator("#groups-container .container-empty-state").inner_text()
        assert "No items yet" in empty
        assert "filter" not in empty.lower()
    finally:
        context.close()


def test_over_filtered_inventory_does_blame_the_filters(browser, live_server):
    """With a filter actually applied, the filter message is the right one."""
    context, page = _open(browser, live_server, "/preparedness")
    try:
        page.wait_for_selector("#groups-container .section-group, #groups-container .editable-item")
        page.fill("#search-input", "kryptonite")
        page.wait_for_function(
            "() => document.querySelector('#groups-container .container-empty-state')"
            "?.innerText.includes('filters')"
        )
        empty = page.locator("#groups-container .container-empty-state").inner_text()
        assert "Nothing matches these filters" in empty
    finally:
        context.close()


# --- calendar views on a phone --------------------------------------------------


def _calendar(browser, live_server, width=390):
    context = browser.new_context(viewport={"width": width, "height": 844})
    page = context.new_page()
    page.goto(live_server + "/calendar", wait_until="networkidle")
    page.wait_for_selector("#calendar-view")
    return context, page


def test_every_view_is_reachable_on_a_phone(browser, live_server):
    """The month grid used to be hidden below 768px and the selector with it,
    so a phone had no view choice at all.

    View and Range are two controls now: the renderer and the slice of time.
    Each rolling range belongs to one View: `Next 30 days` is list-only and
    `Next 3 days` is grid-only, so each is detached under the other View rather
    than offered and then refused.
    """
    context, page = _calendar(browser, live_server)
    try:
        views = page.eval_on_selector_all("#view-select option", "els => els.map(e => e.value)")
        assert views == ["calendar", "agenda"]
        assert page.is_visible("#view-select"), "the selector must not be hidden on a phone"
        assert page.is_visible("#range-select"), "the selector must not be hidden on a phone"

        def ranges():
            return page.eval_on_selector_all("#range-select option", "els => els.map(e => e.value)")

        # Removed from the DOM, not `hidden`: iOS Safari ignores `hidden` on <option>.
        assert ranges() == ["day", "week", "month", "rolling3"], (
            "Calendar cannot draw a rolling 30 days, so it must not offer it"
        )
        page.select_option("#view-select", "agenda")
        page.wait_for_timeout(400)
        assert ranges() == ["day", "week", "month", "rolling30"], (
            "Agenda is a list, so it must not offer the three-column grid"
        )
        page.select_option("#view-select", "calendar")
        page.wait_for_timeout(400)
        assert ranges() == ["day", "week", "month", "rolling3"]
    finally:
        context.close()


def test_next_3_days_is_a_three_column_grid_that_steps_by_three(browser, live_server):
    """Three days is wide enough to read and short enough to see at a glance.

    On a 390px phone a Week column is 50px; three columns are about 116px, and
    every one must still clear the 44px hit-area floor. Prev/Next move by the
    window's own length, so consecutive windows never overlap.
    """
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "rolling3")
        page.wait_for_function(
            "document.querySelectorAll('.calendar-timegrid-daylabel').length === 3"
        )

        widths = page.eval_on_selector_all(
            ".calendar-timegrid-daylabel", "els => els.map(e => e.getBoundingClientRect().width)"
        )
        assert all(width >= 44 for width in widths), f"columns under the 44px floor: {widths}"

        first = page.evaluate("isoDate(anchor)")
        page.click("#btn-next")
        page.wait_for_timeout(400)
        moved = page.evaluate(
            # Rounded: a window crossing a clock change is not a whole number of 24-hour days.
            "(iso) => Math.round((parseIsoDate(isoDate(anchor)) - parseIsoDate(iso)) / 86400000)",
            first,
        )
        assert moved == 3, f"Next must step three days, stepped {moved}"
        page.click("#btn-today")
        page.wait_for_timeout(400)
        assert page.evaluate("isoDate(anchor)") == page.evaluate("todayIso()")
    finally:
        context.close()


def test_switching_to_agenda_leaves_next_3_days_for_day(browser, live_server):
    """Agenda cannot draw the grid's three-day window, so it lands on Day —
    the narrowest range — rather than keeping a value the select no longer
    offers."""
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "rolling3")
        page.wait_for_function(
            "document.querySelectorAll('.calendar-timegrid-daylabel').length === 3"
        )
        page.select_option("#view-select", "agenda")
        page.wait_for_timeout(400)
        assert page.input_value("#range-select") == "day"
    finally:
        context.close()


def test_a_phone_lands_on_the_day_view(browser, live_server):
    """What is happening today is what you open a calendar on a phone to find."""
    context, page = _calendar(browser, live_server)
    try:
        assert page.input_value("#view-select") == "calendar"
        assert page.input_value("#range-select") == "day"
    finally:
        context.close()


def test_the_month_grid_renders_on_a_phone(browser, live_server):
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "month")
        page.wait_for_selector(".calendar-grid", state="visible")
        assert page.is_visible(".calendar-grid")
    finally:
        context.close()


def test_the_month_cell_shows_event_text_on_a_phone(browser, live_server):
    """A date and a dot is a heat map: it says Tuesday is busy without saying
    with what, so checking any one day cost a tap and a round trip.

    The rows are real targets, not inert text. Making them inert would only
    block the pointer — they are <button>s, so they would stay in the tab
    order and still fire on Enter, leaving a control a keyboard can reach and
    a finger cannot. The generic 44px sweep covers the measurement; this pins
    the behavior that the text is there and the row is genuinely tappable.
    """
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "month")
        page.wait_for_selector(".calendar-grid", state="visible")
        event = page.query_selector(".calendar-day .calendar-event")
        if event is None:
            return  # No seeded events this month; nothing to assert about.
        assert event.is_visible(), "month cells must carry event text on a phone"
        assert event.inner_text().strip(), "the row must carry text, not just a dot"
        assert (
            page.eval_on_selector(
                ".calendar-day .calendar-event", "el => getComputedStyle(el).pointerEvents"
            )
            != "none"
        ), "an event row that is a <button> must be tappable, not keyboard-only"
    finally:
        context.close()


def test_the_week_starts_on_sunday(browser, live_server):
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "month")
        page.wait_for_selector(".calendar-weekday")
        labels = page.eval_on_selector_all(
            ".calendar-weekday", "els => els.map(e => e.textContent.trim())"
        )
        assert labels[0] == "Sun", f"week must start on Sunday, got {labels}"
        assert labels == ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    finally:
        context.close()


def test_the_arrows_move_by_the_selected_slice(browser, live_server):
    """Prev/Next must mean a day at Range=Day and a week at Range=Week.

    The label reads from `.calendar-range-title`, which now sits on top of the
    content rather than in the page header: a caption three controls away from
    the grid it names was too quiet, and print hides `.page-header-meta`
    entirely, so a printed calendar carried no date at all.
    """
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "day")
        page.wait_for_timeout(400)
        first = page.inner_text(".calendar-range-title")
        page.click("#btn-next")
        page.wait_for_timeout(500)
        assert page.inner_text(".calendar-range-title") != first

        page.select_option("#range-select", "week")
        page.wait_for_timeout(500)
        week_label = page.inner_text(".calendar-range-title")
        assert "–" in week_label, f"a week is a range, got {week_label!r}"
    finally:
        context.close()


def test_the_range_title_leads_the_content_in_every_mode(browser, live_server):
    """One heading, always in the same place. It used to live in the page
    header, so switching View moved it — the inconsistency this replaces."""
    context, page = _calendar(browser, live_server)
    try:
        assert page.query_selector("#range-label") is None, (
            "the page-header caption is gone; the title leads the content instead"
        )
        for view, rng in [
            ("calendar", "month"),
            ("calendar", "week"),
            ("calendar", "day"),
            ("agenda", "month"),
            ("agenda", "rolling30"),
        ]:
            page.select_option("#view-select", view)
            page.wait_for_timeout(300)
            page.select_option("#range-select", rng)
            page.wait_for_timeout(500)
            title = page.query_selector("#calendar-view > .calendar-range-title")
            assert title is not None, f"{view}+{rng} has no range title"
            assert title.inner_text().strip(), f"{view}+{rng} has an empty range title"
            assert page.eval_on_selector(
                "#calendar-view > .calendar-range-title",
                "el => el === el.parentElement.firstElementChild",
            ), f"{view}+{rng} must lead with its title"
    finally:
        context.close()


def test_a_day_view_is_titled_once_and_says_when_it_is_today(browser, live_server):
    """A Day range names exactly one date, so the title is where that is said.

    Agenda dropped its own day heading, which repeated the title an inch below,
    and the heading's "Today" marker moved up rather than being lost. Calendar
    already marks today structurally, but both Day views carry the words so
    they cannot disagree. Week and Month name a span, and today is not a span.
    """
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#view-select", "agenda")
        page.wait_for_timeout(400)
        page.select_option("#range-select", "day")
        page.wait_for_timeout(600)
        page.click("#btn-today")
        page.wait_for_timeout(600)

        assert page.query_selector(".agenda-heading") is None, (
            "Agenda + Day must not repeat the date the title already carries"
        )
        title = page.inner_text(".calendar-range-title")
        assert "Today" in title.title(), f"the Today marker must move to the title, got {title!r}"

        # Every other range still separates its days.
        page.select_option("#range-select", "week")
        page.wait_for_timeout(600)
        headings = page.query_selector_all(".agenda-heading")
        assert headings, "Agenda + Week still needs headings to separate days"
        assert "Today" not in page.inner_text(".calendar-range-title").title(), (
            "the marker belongs to the single-day case only"
        )

        # Both Day views say it, since both name exactly one date.
        page.select_option("#view-select", "calendar")
        page.wait_for_timeout(400)
        page.select_option("#range-select", "day")
        page.wait_for_timeout(600)
        page.click("#btn-today")
        page.wait_for_timeout(600)
        assert "Today" in page.inner_text(".calendar-range-title").title(), (
            "Calendar + Day names one date too, so it carries the marker as well"
        )

        # ...and only when that date really is today.
        page.click("#btn-next")
        page.wait_for_timeout(600)
        assert "Today" not in page.inner_text(".calendar-range-title").title(), (
            "the marker must follow the anchor, not the range"
        )
    finally:
        context.close()


def test_add_event_defaults_to_the_day_on_screen(browser, live_server):
    """Adding an event while reading a day means adding it to that day.

    The button used to hand the form today's date whatever you were looking
    at, so an event added from Saturday's page was saved on Monday.
    """
    context, page = _calendar(browser, live_server)
    try:
        page.select_option("#range-select", "day")
        page.wait_for_timeout(400)
        page.click("#btn-next")
        page.wait_for_timeout(500)
        viewed = page.evaluate("() => isoDate(anchor)")
        assert viewed != page.evaluate("() => todayIso()"), "Next did not move off today"

        page.click("#btn-add-event")
        page.wait_for_selector("#event-modal-overlay", state="visible")
        assert page.input_value("#event-start-time").startswith(viewed)
        assert page.input_value("#event-end-time").startswith(viewed)

        page.check("#event-all-day")
        assert page.input_value("#event-start-date") == viewed
        assert page.input_value("#event-end-date") == viewed
    finally:
        context.close()


# Every focusable field, measured against the padding edge of each ancestor
# that clips it. Only the inline axis, and only where that ancestor cannot
# scroll horizontally: ink outside a box that scrolls is still reachable, ink
# outside one that does not is simply gone.
FOCUS_CLIP_JS = r"""
(overlayId) => {
  const overlay = document.getElementById(overlayId);
  overlay.style.display = 'flex';
  const clipped = [];
  const fields = overlay.querySelectorAll(
    'input:not([type=hidden]), select, textarea, button, a[href]');
  for (const el of fields) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    el.focus();
    const cs = getComputedStyle(el);
    if (cs.outlineStyle === 'none') { el.blur(); continue; }
    const ring = parseFloat(cs.outlineWidth) + Math.max(0, parseFloat(cs.outlineOffset));
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      const ncs = getComputedStyle(n);
      if (ncs.overflowX === 'visible') continue;
      if (n.scrollWidth > n.clientWidth + 1) continue;  // scrollable: ink is reachable
      const nr = n.getBoundingClientRect();
      const left = r.left - (nr.left + parseFloat(ncs.borderLeftWidth));
      const right = (nr.right - parseFloat(ncs.borderRightWidth)) - r.right;
      if (left < ring - 0.5 || right < ring - 0.5) {
        clipped.push({
          field: el.id || el.tagName.toLowerCase(),
          clipper: (n.className || n.tagName).toString().slice(0, 40),
          ring, left: Math.round(left * 10) / 10, right: Math.round(right * 10) / 10,
        });
      }
    }
    el.blur();
  }
  overlay.style.display = 'none';
  return clipped;
}
"""


@pytest.mark.parametrize("page", ALL_PAGES)
def test_focus_rings_are_not_clipped_inside_modals(browser, live_server, page):
    """E5 — a focus ring must survive the box it is drawn in.

    `.modal-body` scrolls vertically, which makes the browser clip the
    horizontal axis too. Fields inside it are full-width and the ring sits 4px
    outside their border box; there were 4px of room on the right and none on
    the left, so every focused field in every modal was drawn as three sides of
    a rectangle. E1 never caught it because a closed modal has no visible
    controls to measure.
    """
    context, p = _open(browser, live_server, PAGES[page])
    try:
        overlays = p.eval_on_selector_all(
            ".modal-overlay", "els => els.map(e => e.id).filter(Boolean)"
        )
        if not overlays:
            pytest.skip(f"{page} has no modals")
        for overlay_id in overlays:
            clipped = p.evaluate(FOCUS_CLIP_JS, overlay_id)
            assert not clipped, f"{page}/#{overlay_id} clips focus rings: {clipped[:4]}"
    finally:
        context.close()


# Every button in a modal's actions, scrolled to the end of the modal, measured
# against the bottom of the box that clips it. The room it needs is the larger
# of its focus ring and, for a primary button, the hover ring, read back out of
# the stylesheet so the test follows the rule rather than a copy of it.
ACTIONS_CLIP_JS = r"""
(overlayId) => {
  const hoverRing = (() => {
    for (const sheet of document.styleSheets) {
      let rules;
      try { rules = sheet.cssRules; } catch (e) { continue; }
      for (const rule of rules) {
        if (rule.selectorText !== '.btn--primary:hover:not(:disabled)') continue;
        const spreads = [...rule.style.boxShadow.matchAll(/0(?:px)? 0(?:px)? 0(?:px)? (\d+(?:\.\d+)?)px/g)]
          .map(m => parseFloat(m[1]));
        return spreads.length ? Math.max(...spreads) : 0;
      }
    }
    return null;
  })();
  const overlay = document.getElementById(overlayId);
  const body = overlay.querySelector('.modal-body');
  if (!body) return { hoverRing, clipped: [], measured: 0 };
  showModalOverlay(overlayId);
  body.scrollTop = body.scrollHeight;
  const br = body.getBoundingClientRect();
  const bottom = br.bottom - parseFloat(getComputedStyle(body).borderBottomWidth);
  const clipped = [];
  let measured = 0;
  for (const el of body.querySelectorAll('.modal-actions .btn')) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    el.focus();
    const cs = getComputedStyle(el);
    const focusRing = cs.outlineStyle === 'none'
      ? 0 : parseFloat(cs.outlineWidth) + Math.max(0, parseFloat(cs.outlineOffset));
    el.blur();
    const ring = Math.max(focusRing, el.classList.contains('btn--primary') ? hoverRing : 0);
    const room = bottom - r.bottom;
    measured += 1;
    if (room < ring - 0.5) {
      clipped.push({
        button: el.id || (el.textContent || '').trim().slice(0, 20),
        ring, room: Math.round(room * 10) / 10,
      });
    }
  }
  hideModalOverlay(overlayId);
  return { hoverRing, clipped, measured };
}
"""


@pytest.mark.parametrize("page", ALL_PAGES)
def test_rings_below_modal_actions_are_not_clipped(browser, live_server, page):
    """#272 — a modal's last row of buttons keeps its rings whole.

    `.modal-body` is the modal's scroll box and clips whatever its children
    draw outside it. Its actions are its last row, and with no room below them
    the bottom edge of the primary button's hover ring (and of every button's
    focus ring) was cut off — first seen on Save in Preparedness' Add Item.
    """
    context, p = _open(browser, live_server, PAGES[page], height=460)
    try:
        overlays = p.eval_on_selector_all(
            ".modal-overlay", "els => els.map(e => e.id).filter(Boolean)"
        )
        if not overlays:
            pytest.skip(f"{page} has no modals")
        measured = 0
        for overlay_id in overlays:
            result = p.evaluate(ACTIONS_CLIP_JS, overlay_id)
            assert result["hoverRing"], "no hover ring found on .btn--primary"
            measured += result["measured"]
            assert not result["clipped"], (
                f"{page}/#{overlay_id} clips the rings below its actions: {result['clipped']}"
            )
        assert measured, f"{page} has modals but no action buttons were measured"
    finally:
        context.close()


# Open a modal, drive it to the bottom, close it, and open it again. A short
# viewport is what makes this measurable: a modal only scrolls when its content
# outruns the 90vh cap.
REOPEN_JS = r"""
(overlayId) => {
  const overlay = document.getElementById(overlayId);
  const body = overlay.querySelector('.modal-body');
  if (!body) return null;
  showModalOverlay(overlayId);
  body.scrollTop = body.scrollHeight;
  const left = body.scrollTop;
  hideModalOverlay(overlayId);
  showModalOverlay(overlayId);
  const reopened = body.scrollTop;
  hideModalOverlay(overlayId);
  return {left, reopened};
}
"""


@pytest.mark.parametrize("page", ALL_PAGES)
def test_every_modal_reopens_at_the_top(browser, live_server, page):
    """D7 — a modal opens at its first field, never where it was left.

    A hidden modal keeps its scrollTop. Scrolling to the bottom of Add Item,
    cancelling and reopening it put you back at the bottom, with the first
    field's label above the fold — a form that appears to start part-way
    through itself.
    """
    context, p = _open(browser, live_server, PAGES[page], height=460)
    try:
        overlays = p.eval_on_selector_all(
            ".modal-overlay", "els => els.map(e => e.id).filter(Boolean)"
        )
        if not overlays:
            pytest.skip(f"{page} has no modals")
        scrolled = 0
        for overlay_id in overlays:
            result = p.evaluate(REOPEN_JS, overlay_id)
            if result is None or result["left"] == 0:
                continue  # this modal fits; it has no scroll state to carry
            scrolled += 1
            assert result["reopened"] == 0, (
                f"{page}/#{overlay_id} reopened at {result['reopened']}px, "
                f"not at the top (it had been left at {result['left']}px)"
            )
        if not scrolled:
            pytest.skip(f"{page} has no modal tall enough to scroll")
    finally:
        context.close()


# Every label that wraps a checkbox or radio, measured against the control it
# wraps. Modals are shown first: most of these rows live in one, and a closed
# modal has nothing to measure.
CONTROL_ROW_JS = r"""
() => {
  const overlays = [...document.querySelectorAll('.modal-overlay')];
  const shown = overlays.filter(o => getComputedStyle(o).display === 'none');
  shown.forEach(o => { o.style.display = 'flex'; });

  const rows = [];
  for (const label of document.querySelectorAll('label')) {
    const control = label.querySelector('input[type=checkbox], input[type=radio]');
    if (!control) continue;
    const lr = label.getBoundingClientRect();
    const cr = control.getBoundingClientRect();
    if (!lr.height || !cr.height) continue;
    rows.push({
      label: (label.textContent || '').trim().slice(0, 30),
      cls: (label.className || '').toString().slice(0, 40),
      display: getComputedStyle(label).display,
      // Positive means the control sits above the middle of its own row.
      offset: Math.round(((lr.y + lr.height / 2) - (cr.y + cr.height / 2)) * 10) / 10,
      rowHeight: Math.round(lr.height * 10) / 10,
      controlHeight: Math.round(cr.height * 10) / 10,
    });
  }

  shown.forEach(o => { o.style.display = 'none'; });
  return rows;
}
"""


@pytest.mark.parametrize("page", ALL_PAGES)
def test_a_label_centres_the_control_it_wraps(browser, live_server, page):
    """A checkbox sits in the middle of its row, not on the text baseline.

    `.form-group label` is a block, and it outranked the bare `.checkbox-label`
    and `.weekday-label` classes — so inside a form every one of these rows
    silently lost its flex layout and the box floated a few pixels high, most
    visibly in the calendar's "Who's involved" chips.
    """
    context, p = _open(browser, live_server, PAGES[page])
    try:
        rows = p.evaluate(CONTROL_ROW_JS)
        if not rows:
            pytest.skip(f"{page} has no label-wrapped checkboxes")
        # A row taller than its control has wrapped onto more than one line;
        # centering a control against a paragraph is not what this measures.
        single_line = [r for r in rows if r["rowHeight"] <= r["controlHeight"] + TARGET_MIN]
        off_centre = [r for r in single_line if abs(r["offset"]) > 1]
        assert not off_centre, f"{page} has off-center controls: {off_centre[:4]}"
    finally:
        context.close()


# --- Time-grid geometry -------------------------------------------------------
#
# The grid's arithmetic had no test until now, and every defect found in it was
# found by eye: a half-hour event that read as three quarters of one, a block
# inflated to the hit-area floor, a floored body sitting on top of its
# neighbor. Those are all `paintGeometry` and `layoutColumns`, so they are what
# these pin.
#
# Assertions are in **minutes**, never pixels. The hour row is a token and may
# move; "a fifteen-minute event has a fifteen-minute tab" is the rule itself.
# Occurrences are injected and `render()` called directly, so the input is exact
# and the arithmetic is not being tested through the seed data.

_MEASURE = """
(spec) => {
    mode = spec.mode;
    range = spec.range;
    anchor = new Date(spec.year, spec.month - 1, spec.day);
    occurrences = spec.occurrences.map(o => ({
        uid: o.title, source: 'native', title: o.title, description: '', location: '',
        all_day: !!o.all_day, start: '', end: '',
        start_date: o.start_date, end_date: o.end_date,
        time_label: o.time_label || '', end_time_label: o.end_time_label || '',
        dates: o.dates, calendar_id: 1, calendar_label: '',
        member: 'Mom', member_color: '#4a6741', attendees: [],
        event_id: 1, occurrence_date: null, recurring: false,
        editable: true, reminders: [], reminders_display: [], reminders_own: false,
    }));
    render();
    const hourEl = document.querySelector('.calendar-timegrid-hour');
    const hour = hourEl.getBoundingClientRect().height;
    const min = px => Math.round((px / hour) * 60 * 100) / 100;
    const blocks = [...document.querySelectorAll('.calendar-timegrid-event')].map(b => {
        const col = b.parentElement.getBoundingClientRect();
        const r = b.getBoundingClientRect();
        const tab = b.querySelector('.calendar-timegrid-event-tab');
        return {
            title: b.querySelector('.calendar-event-title').textContent,
            startMin: min(r.top - col.top),
            blockMin: min(r.height),
            tabMin: tab ? min(tab.getBoundingClientRect().height) : null,
            widthPct: Math.round((r.width / col.width) * 100),
            leftPct: Math.round(((r.left - col.left) / col.width) * 100),
            colIndex: [...b.parentElement.parentElement.children].indexOf(b.parentElement),
        };
    });
    const colW = document.querySelector('.calendar-timegrid-col').getBoundingClientRect().width;
    const bars = [...document.querySelectorAll('.calendar-timegrid-allday-event')].map(el => ({
        title: el.querySelector('.calendar-event-title').textContent,
        gridColumn: el.style.gridColumn,
        widthInColumns: Math.round((el.getBoundingClientRect().width / colW) * 10) / 10,
    }));
    return { blocks, bars };
}
"""

DAY = "2026-09-02"  # A Wednesday, clear of anything the seed puts on the calendar.


def _label(hhmm):
    hour, minute = hhmm
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _timed(title, start, end, day=DAY, end_day=None):
    """One timed occurrence, in the shape `/api/events` returns."""
    return {
        "title": title,
        "all_day": False,
        "time_label": _label(start),
        "end_time_label": _label(end),
        "start_date": day,
        "end_date": end_day or day,
        "dates": [day] if end_day is None else [day, end_day],
    }


def _measure(page, occurrences, *, mode="calendar", range_="day", day=DAY):
    year, month, dom = (int(part) for part in day.split("-"))
    return page.evaluate(
        _MEASURE,
        {
            "mode": mode,
            "range": range_,
            "year": year,
            "month": month,
            "day": dom,
            "occurrences": occurrences,
        },
    )


# --- The now line and the opening scroll ---------------------------------------
#
# Both read the clock, so both are stubbed rather than measured against the
# wall: `nowMinutes()` is the single seam the grid asks the time through, and
# overriding it is how these can assert "4:30 PM opens at 3 PM" without the
# suite behaving differently at 3 AM. Geometry is in minutes and in pixels
# relative to the grid body, never absolute.

_NOW_MEASURE = """
(spec) => {
    nowMinutes = () => spec.now;
    mode = 'calendar';
    range = spec.range;
    anchor = new Date(spec.year, spec.month - 1, spec.day);
    occurrences = [];
    render();
    const body = document.querySelector('.calendar-timegrid-body').getBoundingClientRect();
    const gutter = document.querySelector('.calendar-timegrid-gutter').getBoundingClientRect();
    const cols = [...document.querySelectorAll('.calendar-timegrid-col')]
        .map(c => c.getBoundingClientRect());
    const lines = [...document.querySelectorAll('.calendar-timegrid-now')];
    const rect = lines.length ? lines[0].getBoundingClientRect() : null;
    const hour = document.querySelector('.calendar-timegrid-hour').getBoundingClientRect().height;
    const scroller = document.querySelector('.calendar-timegrid-scroll');
    const round = n => Math.round(n * 10) / 10;
    return {
        lines: lines.length,
        todayColumns: document.querySelectorAll('.calendar-timegrid-col.is-today').length,
        lineMin: rect ? Math.round(((rect.top - body.top) / hour) * 60) : null,
        lineLeft: rect ? round(rect.left - body.left) : null,
        lineRight: rect ? round(body.right - rect.right) : null,
        gutterWidth: round(gutter.width),
        firstColLeft: round(cols[0].left - body.left),
        lastColRight: round(body.right - cols[cols.length - 1].right),
        scrollMinutes: Number(scroller.dataset.scrollMinutes),
        scrolledMin: Math.round((scroller.scrollTop / hour) * 60),
    };
}
"""


def _now_measure(page, *, now, range_="week", day=DAY):
    year, month, dom = (int(part) for part in day.split("-"))
    return page.evaluate(
        _NOW_MEASURE,
        {"now": now, "range": range_, "year": year, "month": month, "day": dom},
    )


def test_the_now_line_crosses_every_column_and_stops_at_the_gutter(browser, live_server):
    """One line for the grid, not one per column.

    Drawn inside today's column it was a mark on Thursday rather than a time,
    and a column is `overflow: hidden`, so it could not have been widened in
    place however its left and right were set.
    """
    context, page = _grid(browser, live_server)
    try:
        got = _now_measure(page, now=16 * 60 + 30, range_="week")
        assert got["lines"] == 1, "one line for the whole grid"
        assert got["lineLeft"] == got["gutterWidth"] == got["firstColLeft"], (
            f"the line must start where the columns do, not inside the gutter: {got}"
        )
        assert got["lineRight"] == got["lastColRight"], (
            f"the line must reach the last column's edge: {got}"
        )
    finally:
        context.close()


def test_the_now_line_is_drawn_on_a_week_that_does_not_contain_today(browser, live_server):
    """A week three months out is where the line is doing the most work: it is
    the only reference a 3 PM block has. Which column is today's, if any, is
    said by `is-today` instead."""
    context, page = _grid(browser, live_server)
    try:
        got = _now_measure(page, now=9 * 60, range_="week", day="2027-04-14")
        assert got["lines"] == 1, "the line does not depend on today being in range"
        assert got["todayColumns"] == 0, "and this week genuinely does not contain today"
        assert got["lineMin"] == 9 * 60, "drawn at the current time, not at the week's"
    finally:
        context.close()


@pytest.mark.parametrize("range_", ["day", "week"])
def test_the_now_line_sits_at_the_current_time(browser, live_server, range_):
    """Day and Week are one component; the line must agree in both."""
    context, page = _grid(browser, live_server)
    try:
        got = _now_measure(page, now=13 * 60 + 45, range_=range_)
        assert got["lineMin"] == 13 * 60 + 45
    finally:
        context.close()


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (16 * 60 + 30, 15 * 60),  # 4:30 PM opens at 3 PM — hour-aligned, not 3:30
        (7 * 60, 6 * 60),
        (23 * 60 + 40, 22 * 60),  # late evening anchors normally and bottoms out
        (0, 0),  # midnight clamps: nothing above it to show
        (0 * 60 + 59, 0),
        (60, 0),  # 1 AM is the first hour that has an hour above it
    ],
)
def test_the_grid_opens_an_hour_before_the_current_hour(browser, live_server, now, expected):
    """The opening scroll is a question about when you are asking, not about
    what the day contains. The rule this replaced opened an hour ahead of the
    day's first event, so every visit started around 6 AM."""
    context, page = _grid(browser, live_server)
    try:
        got = _now_measure(page, now=now)
        assert got["scrollMinutes"] == expected
    finally:
        context.close()


def test_an_early_event_no_longer_moves_the_opening_scroll(browser, live_server):
    """What is on the day used to decide where the grid opened. It no longer
    does: a 5 AM start is visible one scroll up, and paying for it on every
    visit was the whole cost being removed."""
    context, page = _grid(browser, live_server)
    try:
        page.evaluate(
            _MEASURE,
            {
                "mode": "calendar",
                "range": "day",
                "year": 2026,
                "month": 9,
                "day": 2,
                "occurrences": [_timed("Early shift", (5, 0), (6, 0))],
            },
        )
        got = page.evaluate(
            "() => Number(document.querySelector('.calendar-timegrid-scroll').dataset.scrollMinutes)"
        )
        opens_at = page.evaluate("() => (Math.floor(nowMinutes() / 60) - 1) * 60")
        assert got == max(0, opens_at), "the 5 AM event must not pull the grid to the top"
    finally:
        context.close()


def test_the_grid_scrolls_to_where_it_says_it_opens(browser, live_server):
    """`data-scroll-minutes` is the intent; scrollTop is whether it happened."""
    context, page = _grid(browser, live_server)
    try:
        got = _now_measure(page, now=16 * 60 + 30)
        assert got["scrollMinutes"] == 15 * 60
        assert abs(got["scrolledMin"] - 15 * 60) <= 5, (
            f"the scroller did not land on its own anchor: {got}"
        )
    finally:
        context.close()


_TICK_MEASURE = """
(spec) => {
    nowMinutes = () => spec.from_;
    todayIso = () => spec.today;
    tickDate = spec.today;
    mode = 'calendar';
    range = 'week';
    anchor = new Date(spec.year, spec.month - 1, spec.day);
    occurrences = [];
    render();
    const hour = document.querySelector('.calendar-timegrid-hour').getBoundingClientRect().height;
    const at = () => {
        const body = document.querySelector('.calendar-timegrid-body').getBoundingClientRect();
        const line = document.querySelector('.calendar-timegrid-now').getBoundingClientRect();
        return Math.round(((line.top - body.top) / hour) * 60);
    };
    const scroller = document.querySelector('.calendar-timegrid-scroll');
    const before = at();
    // Somebody has scrolled the grid to read the morning. The tick must not
    // take that away from them.
    scroller.scrollTop = 0;
    nowMinutes = () => spec.to;
    tick();
    return { before, after: at(), scrollTop: scroller.scrollTop, anchor: isoDate(anchor) };
}
"""

_ROLLOVER_MEASURE = """
async (spec) => {
    nowMinutes = () => 30;
    todayIso = () => spec.today;
    tickDate = spec.yesterday;
    mode = 'calendar';
    range = spec.range;
    anchor = new Date(spec.year, spec.month - 1, spec.day);
    tick();
    await new Promise(resolve => setTimeout(resolve, 750));
    const cols = [...document.querySelectorAll('.calendar-timegrid-col')];
    return {
        anchor: isoDate(anchor),
        tickDate,
        markedToday: cols.map((c, i) => [c, i]).filter(([c]) => c.classList.contains('is-today')).map(([, i]) => i),
    };
}
"""


def test_the_tick_moves_the_line_and_touches_nothing_else(browser, live_server):
    """Five minutes on, the line has moved and the page has not.

    Re-rendering on the tick would be the easy implementation and the wrong
    one: it throws away an open modal and yanks the scroll out from under
    whoever is reading the grid.
    """
    context, page = _grid(browser, live_server)
    try:
        got = page.evaluate(
            _TICK_MEASURE,
            {
                "from_": 9 * 60,
                "to": 9 * 60 + 5,
                "today": DAY,
                "year": 2026,
                "month": 9,
                "day": 2,
            },
        )
        assert got["before"] == 9 * 60
        assert got["after"] == 9 * 60 + 5, "the line must follow the clock"
        assert got["scrollTop"] == 0, "the tick must not re-anchor the scroll"
        assert got["anchor"] == DAY, "nor move the displayed week"
    finally:
        context.close()


@pytest.mark.parametrize(
    ("range_", "expected", "marked"),
    [
        # Day names exactly one date, so it follows the date over: a tablet
        # nobody touches has to be showing today at breakfast.
        ("day", "2026-09-03", [0]),
        # Week names a span and keeps the one it is on. Sept 2 is a Wednesday,
        # so the week it draws still contains the new date — in the next
        # column along, which is the mark having actually moved.
        ("week", DAY, [4]),
    ],
)
def test_midnight_rollover_re_renders_and_day_follows_the_date(
    browser, live_server, range_, expected, marked
):
    """Everything that says which day it is goes stale at once at midnight."""
    context, page = _grid(browser, live_server)
    try:
        got = page.evaluate(
            _ROLLOVER_MEASURE,
            {
                "today": "2026-09-03",
                "yesterday": DAY,
                "range": range_,
                "year": 2026,
                "month": 9,
                "day": 2,
            },
        )
        assert got["tickDate"] == "2026-09-03", "the tick must not roll over twice"
        assert got["anchor"] == expected
        assert got["markedToday"] == marked, (
            "`is-today` has to move with the date, which is what the re-render is for"
        )
    finally:
        context.close()


def _grid(browser, live_server):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.goto(live_server + "/calendar", wait_until="networkidle")
    page.wait_for_selector("#calendar-view")
    return context, page


def test_block_heights_round_to_five_minutes_with_a_thirty_minute_floor(browser, live_server):
    """The body is never under thirty minutes; above that it is proportional.

    Rounding happens *before* the short test, which is why twenty-eight minutes
    becomes thirty and loses its tab: the block is then drawn to scale and has
    nothing left to reconcile.
    """
    context, page = _grid(browser, live_server)
    try:
        # Spaced two hours apart so each is its own cluster and keeps full width.
        result = _measure(
            page,
            [
                _timed("One", (8, 0), (8, 1)),
                _timed("Six", (10, 0), (10, 6)),
                _timed("TwentyTwo", (12, 0), (12, 22)),
                _timed("TwentyEight", (14, 0), (14, 28)),
                _timed("Thirty", (16, 0), (16, 30)),
                _timed("FortySeven", (18, 0), (18, 47)),
                _timed("Ninety", (20, 0), (21, 30)),
            ],
        )
        got = {b["title"]: (b["blockMin"], b["tabMin"]) for b in result["blocks"]}
        assert got == {
            "One": (30, 5),  # rounds up to the 5-minute tab floor
            "Six": (30, 5),  # 6 → 5
            "TwentyTwo": (30, 20),  # 22 → 20
            "TwentyEight": (30, None),  # 28 → 30, so not short: no tab
            "Thirty": (30, None),
            "FortySeven": (45, None),  # 47 → 45, drawn to scale
            "Ninety": (90, None),
        }
    finally:
        context.close()


def test_starts_snap_to_five_minutes(browser, live_server):
    """The grid is a five-minute lattice in both axes, not just in height."""
    context, page = _grid(browser, live_server)
    try:
        result = _measure(page, [_timed("Odd start", (17, 47), (18, 15))])
        block = result["blocks"][0]
        assert block["startMin"] == 17 * 60 + 45, "17:47 must be drawn at 17:45"
        assert block["blockMin"] == 30, "28 minutes rounds to 30"
    finally:
        context.close()


def test_a_floored_body_pushes_its_neighbour_aside_rather_than_covering_it(browser, live_server):
    """Packing is on the painted rectangle, not the true span.

    A 15-minute event at 3:45 is drawn thirty minutes tall, so it runs into a
    4:00 event. Packed on true spans the two merely touch, and the surplus sat
    on top of the later block and covered ~42% of its own title.
    """
    context, page = _grid(browser, live_server)
    try:
        result = _measure(
            page,
            [_timed("Pickup", (15, 45), (16, 0)), _timed("Retro", (16, 0), (17, 0))],
        )
        by = {b["title"]: b for b in result["blocks"]}
        assert by["Pickup"]["widthPct"] == 50
        assert by["Retro"]["widthPct"] == 50
        assert by["Pickup"]["leftPct"] != by["Retro"]["leftPct"], "they must not stack"
        assert by["Pickup"]["tabMin"] == 15, "the tab still reports the true length"
    finally:
        context.close()


def test_an_event_with_room_after_it_keeps_the_whole_column(browser, live_server):
    """Only genuinely colliding paint is split — the rule must not over-cluster."""
    context, page = _grid(browser, live_server)
    try:
        result = _measure(
            page,
            [_timed("Pickup", (15, 45), (16, 0)), _timed("Later", (17, 0), (18, 0))],
        )
        assert [b["widthPct"] for b in result["blocks"]] == [100, 100]
    finally:
        context.close()


def test_three_overlapping_events_each_take_a_third(browser, live_server):
    """n events sharing a span take 1/n each; that is what makes a collision
    visible rather than something you work out from two timestamps."""
    context, page = _grid(browser, live_server)
    try:
        result = _measure(
            page,
            [
                _timed("Dentist", (10, 0), (11, 0)),
                _timed("Standup", (10, 15), (10, 45)),
                _timed("Piano", (10, 30), (11, 30)),
            ],
        )
        assert sorted(b["widthPct"] for b in result["blocks"]) == [33, 33, 33]
        assert len({b["leftPct"] for b in result["blocks"]}) == 3, "each needs its own column"
    finally:
        context.close()


def test_an_event_crossing_midnight_is_drawn_on_both_days(browser, live_server):
    """To the bottom of the first day and from the top of the next.

    Drawing it once, on the day it started, is how a 9 PM–5 AM shift disappears
    from tomorrow.
    """
    context, page = _grid(browser, live_server)
    try:
        result = _measure(
            page,
            [_timed("Night shift", (21, 0), (5, 0), day="2026-08-31", end_day="2026-09-01")],
            range_="week",
            day="2026-08-31",
        )
        blocks = sorted(result["blocks"], key=lambda b: b["colIndex"])
        assert len(blocks) == 2, "a midnight crossing is two rectangles"
        assert blocks[0]["startMin"] == 21 * 60
        assert blocks[0]["blockMin"] == 180, "9 PM to midnight"
        assert blocks[1]["startMin"] == 0
        assert blocks[1]["blockMin"] == 300, "midnight to 5 AM"
        assert blocks[1]["colIndex"] == blocks[0]["colIndex"] + 1, "and on consecutive days"
    finally:
        context.close()


def test_an_all_day_event_spans_every_column_it_covers(browser, live_server):
    """All-day events leave the time axis entirely. A Mon–Wed trip is one bar
    across three columns, not three disconnected chips."""
    context, page = _grid(browser, live_server)
    try:
        result = _measure(
            page,
            [
                {
                    "title": "Grandma visiting",
                    "all_day": True,
                    "start_date": "2026-08-31",
                    "end_date": "2026-09-02",
                    "dates": ["2026-08-31", "2026-09-01", "2026-09-02"],
                }
            ],
            range_="week",
            day="2026-08-31",
        )
        assert len(result["bars"]) == 1, "one event, one bar"
        bar = result["bars"][0]
        # The week starts Sunday, so Mon–Wed is columns 2–4 of the subgrid.
        assert bar["gridColumn"] == "2 / 5"
        assert bar["widthInColumns"] >= 2.5, f"the bar must span three days, got {bar}"
        assert not result["blocks"], "an all-day event must not enter the time axis"
    finally:
        context.close()


def test_clear_filters_shows_only_with_something_to_clear(browser, live_server):
    """A reset with nothing to reset is a control that does nothing."""
    context, page = _open(browser, live_server, "/meal-planner")
    try:
        reset = page.locator("#filter-clear")
        assert not reset.is_visible()
        page.click("#meal-type-filters >> text=Dinner")
        assert reset.is_visible()
        reset.click()
        assert not reset.is_visible()
        # A View chip is always on, so it is not something to clear.
        page.goto(f"{live_server}/packing-lists", wait_until="networkidle")
        assert page.locator("#view-chips .active").count() == 1
        assert not reset.is_visible()
        # Preparedness clears its search too.
        page.goto(f"{live_server}/preparedness", wait_until="networkidle")
        page.fill("#search-input", "water")
        assert reset.is_visible()
    finally:
        context.close()


def test_settings_sections_fold_and_open_from_an_address(browser, live_server):
    context, page = _open(browser, live_server, "/settings")
    try:
        opened = ".settings-section[open]"
        assert page.locator(opened).count() == 0
        page.click("#section-calendars > summary")
        assert page.locator("#btn-add-calendar").is_visible()
        assert page.url.endswith("#section-calendars")
        page.reload(wait_until="networkidle")
        assert page.locator(opened).count() == 1
        page.click("#btn-open-all")
        assert page.locator(opened).count() == page.locator(".settings-section").count()
        assert page.inner_text("#btn-open-all") == "Close all"
        page.click("#btn-open-all")
        assert page.locator(opened).count() == 0
    finally:
        context.close()


def test_the_phone_menu_never_covers_the_page(browser, live_server):
    """It floated over the bottom-right corner, on top of a row's Edit."""
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    page = context.new_page()
    try:
        page.goto(f"{live_server}/todo", wait_until="networkidle")
        page.evaluate("window.scrollTo(0, 600)")
        button, header = page.locator(".menu-button"), page.locator(".header")
        assert button.is_visible() and header.bounding_box()["y"] == 0
        assert button.bounding_box()["y"] < header.bounding_box()["height"]
    finally:
        context.close()
