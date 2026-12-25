# Visual design system: audit and implementation

**Status:** implemented. The audit below is what was found; the sections after it are the system that was built in response, and the tests that hold it in place.

Rally's look is deliberate — an editorial, monochrome, serif command center that reads well on a wall tablet and prints cleanly. That identity is not in question here and this work did not change it.

What is in question is *consistency*. Every page was built by hand against a single 1,723-line stylesheet with no shared vocabulary, so the same idea is expressed a slightly different way on each page. Individually the differences are small. Together they are why the app feels assembled rather than designed, and why every new page costs more than the last one.

This document is the audit, the design system built to fix it, and the enforcement that keeps it from drifting back.

## How this was measured

Every page was loaded in headless Chromium at three widths — 1440×900, 834×1112, 390×844 — and measured in the DOM rather than eyeballed. Screenshots were captured alongside, but the findings below are geometry, not impressions: element boxes, computed styles, focus rings after actually focusing, and a census of every distinct value in use.

Pages: `/dashboard`, `/todo`, `/todo/completed`, `/shopping`, `/shopping/purchased`, `/meal-planner`, `/meal-planner/previous`, `/settings`. Modals: all 11, opened and measured at desktop and mobile.

The measuring code is the reason this is worth doing as a *system*: it is directly reusable as the enforcement mechanism (see "Enforcement" below), so the audit becomes a regression test rather than a one-time cleanup.

## Findings

Grouped by cause, not by page. This is the state before the rebuild; each finding names the evidence, and each is closed by the system described after it. The measurements are quoted throughout so the fixes can be checked against something specific.

### A. Page frame and vertical rhythm

**A1. Every content page has a 2px horizontal jog on desktop.** At ≥1024px the body content box is 804px wide (`max-width: 900px` minus `padding: 64px 48px`), but `.section-container` caps itself at `max-width: 800px` and centers, insetting 2px on each side. Measured left edges on all six content pages: `.header`, `nav`, `footer` at x=318; `.section-container`, `.header-container`, `.filter-toolbar`, `.list-container` at x=320. The rule under the wordmark is 4px wider than the rule under the page title, on every page. Two nested max-widths are one too many.

**A2. The gap between the page title and the toolbar is three different sizes.** Measured from the bottom of the `.header-container` rule to the top of `.filter-toolbar`: 32px on Meal Planner and Previous Meals; 61.2px on Tasks, Completed Tasks and Shopping; 92.3px on Purchased Items. The difference is whether the page happens to have a `.view-switch` link and a `.page-note`, which sit as loose siblings contributing their own margins instead of belonging to a defined header block.

**A3. The `.view-switch` link is visually attached to the wrong thing.** It sits 36px below the title rule but 0.7px above the toolbar, so "View completed tasks" reads as part of the filter bar rather than as a page-level action.

**A4. On mobile, page chrome consumes the entire first screen.** Y-coordinate of the first content row against an 844px viewport:

| Page | First content row | Share of first screen |
|---|---|---|
| Completed Tasks | 981px | 116% |
| Tasks | 864px | 102% |
| Previous Meals | 861px | 102% |
| Purchased Items | 830px | 98% |
| Shopping | 760px | 90% |
| Meal Planner | 730px | 86% |
| Dashboard | 687px | 81% |
| Settings | 623px | 74% |

On four of eight pages you must scroll before seeing a single task, item or meal. This is the "shoves the usable content downwards" complaint, quantified. The cost is fixed and repeated: 3rem wordmark, subtitle, rule, four stacked full-width nav buttons, rule, title, rule, toolbar — before any content.

**A5. Two pages opt out of the page-title pattern.** Six pages open with an `.header-container` (uppercase `h2` + rule). Dashboard and Settings do not. Settings further wraps each section in `.border-container` (32px padding + 1px border), so its content sits 33px inset from where content sits on every other page.

**A6. Three different "space between major blocks" values.** 64px between stacked `.section-container`s, 48px between `.border-container`s, 32px between everything else — none of them derived from a shared scale.

### B. The filter toolbar

This is the single largest source of visible inconsistency, and it is where the original report started.

**B1. Whether a filter label sits beside its chips or above them is decided by chip count, not by design.** `.toolbar-group` is a wrapping flex row; the `.filter-chips` block is a single flex item, so it drops to its own line the moment its content no longer fits. At 390px:

| Page | Group | Chips | Label beside chips? |
|---|---|---|---|
| Tasks | Assignee | 5 | no |
| Previous Meals | Meal Type | 4 | no |
| Meal Planner | Meal Type | 4 | no |
| Previous Meals | Rating | 3 | **yes** |
| Shopping | Store | 3 | **yes** |

Previous Meals exhibits both behaviors *in the same toolbar*: "Meal Type" above its chips, "Rating" beside its chips, "Sort" beside its select. Adding a family member or a store silently changes the layout of the page.

**B2. "Clear Filters" lands wherever the preceding chips end.** It is a child of whichever `.toolbar-group` each template happened to put it in, so it has no fixed slot. Measured x-position and row at 1440px:

| Page | Attached to | x | Row |
|---|---|---|---|
| Tasks | Assignee | 771 | 1 |
| Meal Planner | Meal Type | 732 | 1 |
| Shopping | Store | 654 | 1 |
| Previous Meals | Rating | 628 | **2** |
| Purchased Items | Store | 384 | 1 |

Between Meal Planner and Previous Meals — two views of the same feature, reached from the same nav dropdown — the control changes both column and row. On Previous Meals it is stranded mid-row between the Rating chips and the Sort label, so it reads as if it belongs to Sort.

**B3. `.filter-clear` styles two unrelated kinds of action.** It is both the reset control ("Clear Filters", "Clear Search") and a navigation control ("Manage stores", which opens a modal). Identical appearance, entirely different consequence, sitting side by side in the Shopping toolbar.

**B4. Three treatments for "quiet, link-like control".** `.view-switch` (0.9rem), `.filter-clear` (0.85rem), `.btn-ghost` (0.9rem) — all underlined gray text, all different padding, no rule for which to use.

**B5. The toolbar is the heaviest block on mobile.** Measured heights at 390px: 110px (Shopping) to 370px (Completed Tasks). The Completed Tasks toolbar alone is 44% of the viewport.

### C. Tokens: there is no shared vocabulary

**C1. 17 distinct `font-size` declarations**, nine of them inside the 0.7–1.1rem band (0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1, 1.05, 1.1) — differences too small to read as intentional but each individually specified. Rendered desktop pages use 11 distinct computed sizes. `:root` declares colors and two font families; there are no type or spacing tokens at all.

**C2. 18 distinct spacing values**, including the one-offs 5px, 14px, 26px and 28px. There is no 4px or 8px grid to snap to.

**C3. 7 distinct `letter-spacing` values** across an identity that leans heavily on letter-spacing.

**C4. The palette is named by appearance, not role.** `--charcoal`, `--dark-gray`, `--medium-gray`, `--light-gray`, `--pale-gray`, `--silver`, `--off-white`. Nothing in the name says "this is a border", "this is secondary text", or "this is a sunken surface", so there is no way to reason about a change, and no path to a dark or e-ink variant.

**C5. `--light-gray` (#999999) fails WCAG AA as a text color and is used as one in 10 rules.** Contrast on white is **2.85:1**, below the 4.5:1 minimum for body text and below even the 3:1 large-text minimum. It carries real information: `.shopping-completed-at`, `.no-review-text`, `.recurring-paused`, `.recurring-meta`, `.todo-meta`, `.todo-completed-date`, `.shopping-group-count`. For reference: `--medium-gray` #666 is 5.74:1 and passes.

**C6. Four sizes for one heading idea.** Uppercase, letter-spaced, serif headings exist at 1rem (`.shopping-group-name`), 1.1rem (`.card-header`), 1.3rem (`.modal-content h3`) and 1.5rem (`h2`) — four steps with no scale relating them.

### D. Components

**D1. Two primary buttons, both labeled "Save", both on the Settings page.** `.btn-save` (padding 10px 24px, 1rem) is used by Settings' nine inline forms; `.btn-primary` (padding 8px 16px, 0.9rem) is used by all 11 modals — including the four modals that open *from* Settings. Measured: **80×43 at 16px** versus **61×37 at 14.4px**. Same word, two controls, one page. Note which one is correct: `.btn-save` at 43px nearly meets the 44px touch target that `.btn-primary` misses by seven.

**D2. The modal chassis is split in two.** Five modals (task, recurring, item, stores) use `.modal-scroll` + `.modal-body` and get the scroll-fade affordance and a body that flexes. Six (meal, review, member, calendar, team) do not, and fall back to `.modal-content { overflow: auto }`. At 390px the Add Team modal fills 89.8% of the viewport and the Add Meal modal 88%, both with no fade to signal that content continues.

**D3. Two modal id conventions.** `#modal-overlay` (todo, meal edit) versus namespaced `#item-modal-overlay`, `#review-modal-overlay`, and so on.

**D4. Four paddings for "a box of content".** 16px (`.editable-item`, `.history-card`), 20px (`.plan-card`), 24px (`.card`), 32px (`.border-container`).

**D5. Two checkbox appearances.** `.todo-checkbox input` is sized 18×18 with a `border` declaration that native checkboxes ignore; `.checkbox-label input` is left at the browser default 13×13 with `accent-color`. Both appear on Settings.

**D6. Body copy is justified on desktop and ragged on mobile.** `.card-content p` sets `text-align: justify`, overridden to `left` under 768px. Justified serif text in an 800px measure with no hyphenation produces uneven word spacing on the Dashboard's summary cards.

**D7. Modals reopened wherever they were last left.** Found after the audit, from a screenshot of Add Item opening with its first label already scrolled off. A hidden modal keeps its `scrollTop`, and `showModalOverlay()` never reset it: scrolling to the bottom of Add Item, cancelling, and opening it again came back at 189px of 189 — a form that appears to start part-way through itself.

The reason it was not uniform is that only some modals opened through the helper at all. Nineteen call sites across `settings.html`, `meal_planner_previous.html`, `todo.html` and `shopping.html` set `.style.display` on the overlay by hand, skipping the fade computation as well. One way in, one way out, and the reset lives in the helper where every modal gets it.

### E. Accessibility

**E1. The toolbar has no visible keyboard focus at all.** `.filter-chip`, `.filter-clear`, `.search-input` and `.search-btn` each set `outline: none` on `:focus` with no replacement. Verified by focusing each control and reading the computed style: no outline, no box-shadow, no border change. Every other control in the app relies on the browser default, so focus styling is both absent where it is suppressed and undesigned where it is not.

**E2. Interactive targets below 44px are the norm, not the exception.** Measured at 390px: `.btn-edit` 49×32 (36 instances across the app), `.filter-chip` ~29px tall, `.filter-clear` 26px, `.view-switch` 24.5px, and the todo/shopping checkbox 18×18 — which is the primary "check it off" gesture on a touch device. Form fields inside modals already set `min-height: 2.75rem` (44px), so the convention exists; it just is not applied outside forms.

**E3. One default-blue link.** The `forecast.weather.gov` help link on Settings renders at `rgb(0, 0, 238)` — the only non-grayscale pixel in the app.

**E4. A third font family appears unstyled.** `<code>` is used in seven places on Settings and renders in the browser's monospace default.

**E5. Every modal clipped the left side of its own focus ring.** Found after the audit, from a screenshot of the Add Item field on Preparedness. `.modal-body` sets `overflow-y: auto`, which makes `overflow-x` compute to `auto` as well, so the box clips its children's ink on both sides. Its fields are `width: 100%` and the ring lands 4px outside their border box (2px offset + 2px outline); there were 4px of room on the right and 0 on the left. Measured on `#item-name`: `gapLeft: 0, gapRight: 4` — the ring drew as three sides of a rectangle. All eight pages that own a modal were affected. E1 could not see it: it measures visible controls, and a closed modal has none.

### F. Stylesheet health

**F1. Verbatim duplicate rules.** `footer`, `footer a` and `footer a:hover` are declared twice, identically (lines 79–98 and 132–151, both under a `/** Footer Styles **/` banner). `.modal-scroll::after` and `.nav-dropdown-btn.active` are also declared twice.

**F2. Dead rules.** The entire `.plan-*` family (`.plan-card`, `.plan-date`, `.plan-content`, `.plan-actions`, `.plan-meta`, `.plan-meta-row`) is unused — Meal Planner now renders `.editable-item`. Also unused: `.assignee-badge`, `.todo-meta`, `.member-badge`, `.settings-actions`, `.settings-status`, `.history-card-meta`, `.form-actions`.

**F3. Organized by page, not by layer.** One flat 1,723-line file where a global rule and a shopping-only rule sit at the same level, so there is no signal about blast radius when editing.

## The system, as built

Five layers, smallest first. `static/styles.css` is now organized in exactly this order, so a rule's position tells you its blast radius.

### 1. Tokens

Raw grays stay as private primitives; everything else references a role. Every token override — the responsive page padding, the touch target — lives in this layer too, so the scales have one home.

```css
/* space — one 4px-based scale, replacing 18 ad hoc values */
--space-1: 0.25rem;  --space-2: 0.5rem;   --space-3: 0.75rem;  --space-4: 1rem;
--space-5: 1.5rem;   --space-6: 2rem;     --space-7: 3rem;     --space-8: 4rem;

/* type — six steps, replacing 17 declared sizes */
--text-xs: 0.875rem; --text-sm: 1rem;     --text-base: 1.125rem;
--text-lg: 1.375rem; --text-xl: 1.875rem; --text-display: 3rem;   /* xl is 1.5rem below 768px */

/* color by role, not appearance */
--ink: #1a1a1a;          /* primary text, strong rules   */
--ink-muted: #666666;    /* secondary text — 5.74:1      */
--ink-subtle: #767676;   /* tertiary text — 4.54:1       */
--ink-strong: #000000;   /* emphasis inside body copy    */
--rule: #cccccc;         /* hairlines — never text       */
--rule-subtle: #e5e5e5;
--surface: #ffffff;
--surface-sunken: #f5f5f5;
--inverse: #ffffff;      /* text on --ink                */

--target-min: 2.25rem;   /* 2.75rem under (pointer: coarse) and below 768px */

/* family member identity — the only color on a calendar page */
--member-ink-blue: #315277;  --member-crimson: #af2c3d;  --member-violet: #8859b1;
--member-forest: #3b8c61;    --member-amber: #a38b43;
```

The member palette is the second place the system leaves grayscale, and the
only one a family sees every day. It is a **closed** set of five, validated in
`rally.member_colors` and asserted against these tokens by
`tests/test_member_colors.py`, because its value is a guarantee rather than a
selection: any two members are distinguishable on any display Rally runs on.

Five is what the constraints allow, not a preference. Ordered darkest first,
adjacent entries sit **at least 1.24x apart in relative luminance** — that
spacing, not hue, is what keeps five members apart on a monochrome e-ink panel,
where color is discarded entirely. Six entries compress it to 1.20x and eight
to 1.15x. Every entry clears 3:1 on both `--surface` and `--surface-sunken`
(WCAG 1.4.11: a dot is a UI component, not text), and hues sit at least 53
degrees apart near primaries a color e-ink panel reproduces — a layer such a
display adds on top of a set that already works without it.

The one substantive color change: `--ink-subtle` (#767676) replaced `--light-gray` (#999999) everywhere it carried text, clearing WCAG AA at 4.54:1. #999 no longer exists.

Three steps carry the headings — 1rem, 1.25rem, 1.5rem — so the four unrelated uppercase sizes collapsed to three related ones (C6): `.list-group-name` at base, `.card-header` and every modal `h3` at lg, page `h2` at xl.

Headings are uppercase, with one exception (#334): a modal heading that is **entirely the user's own text** — the calendar's event detail view, headed by the event's title — takes `.modal-title--as-typed`, which keeps the casing it was typed in and tightens the tracking to `--tracking-normal`. A heading that mixes Rally's words with a name (`Schedule: <name>`, `Edit <name>`) stays uppercase.

### 2. Layout primitives

- **`.page`** — the content column. Width is owned by `body` alone; the second `max-width` that put every desktop page 2px out of line with its own header is gone (A1).
- **`.page-header`** — title, actions, and any secondary links as *one* block with defined internal spacing. The archive switch and retention note are now inside it instead of being loose siblings with their own margins (A2, A3). Dashboard and Settings use the same primitives; Settings gained a page-level `h2` and its section headings became `h3` (A5).
- **`.stack`** — vertical rhythm via `> * + *`. The space between blocks comes from one declaration, tightened one step on mobile (A6).

### 3. Components

The button family collapsed from nine ad hoc classes (`.btn-add`, `.btn-primary`, `.btn-save`, `.btn-cancel`, `.btn-edit`, `.btn-delete`, `.btn-ghost`, `.btn-load-more`, `.filter-clear`) to `.btn` plus three modifiers: `--primary`, `--quiet`, `--sm`. Save is now the same control everywhere it appears, including on Settings, where it used to be two different sizes on one page (D1).

A button's role is named by its modifier, never by the absence of one (#272). Plain `.btn` is the outlined button every action uses: `--surface` with an `--ink` border at rest, `--surface-sunken` on hover. `.btn--primary` is filled (`--ink`, with `--inverse` text) and marks the one button that commits a form or a modal: every full-size `Save`, the modal commits `Resync`, `Update schedule`, `Change Version`, `Save Review` and the calendar's scope confirm, and the shared dialog's confirm and `OK`. It is also the page's own Add button (`Add Meal`), one to a page, in its `.page-header`. Hovered, it keeps its fill and gains the ring the chosen member swatch wears (a 2px `--surface` gap, then a 1px `--ink` line), lighter than the `:focus-visible` ring so hover and focus stay distinguishable. Disabled, it keeps a faded `--ink-subtle` fill, white on which is still AA (4.54:1). The old `--secondary`, which would now look exactly like plain `.btn`, is retired. A compact `Save` in a Manage row is not the modal's commit and stays plain.

Everything focusable shows a ring: one `:focus-visible` rule in the base layer, and no component may switch it off (E1). Hit areas are ≥44px wherever a finger is likely — keyed off `(pointer: coarse)` as well as width, because the wall tablet is a coarse pointer at desktop size (E2).

A quiet button reads as text at every size, so `--sm` does not give it back the horizontal padding `--quiet` removes. Two quiet buttons side by side are a list of links and get a `·` between them, in a 16px space outside either hit area: "Change bags · Remove from day", "Refreshed · Edit". A wrapped line never opens with the dot. CSS cannot tell where a line wraps, and the clipping trick that keeps "Goggles · Pool bag" tidy would clip a button's focus ring as well, so `static/inline_separators.js` (loaded by the base layout) marks a quiet button that starts a line `.is-line-start`. That hides its dot and shifts it back to the line's edge with `left`, which moves nothing else, so the mark cannot change where the line wraps.

`.phone-link` and `.inline-link` are the components that deliberately stay inline and under 44px: one wraps a phone number, the other a URL, found inside a line of text somebody else wrote. Each takes its size, color and italics from that line and adds only an underline. A 44px target would break the sentence around it, which is the case WCAG 2.5.8 exempts.

`.rich-text` is the structure for block content that arrives as markup (paragraphs, emphasis, lists): the spacing between blocks and nothing else, with size and color inherited from wherever it sits. A Daily Note card and an event's Notes row both use it.

`.printed-date-row` is a date as packaging prints it, a Month select with an optional Day and a Year, written by the `printed_date_fields` macro and read by `static/printed_date.js`: a date picker cannot hold `03/2028`. `.month-checkboxes` is the twelve months in even columns, each a `.weekday-label`. Both are on Preparedness.

Several components are named for what they are rather than for the page that introduced them, and the findings above use their earlier names. `.item-checkbox` (formerly `.todo-checkbox`) is the full-size hit area around a row's checkbox, on Tasks, Shopping and a day's packing list. `.list-group` and its `-header`, `-name`, `-rule` and `-count` parts (formerly `.shopping-group`) are a titled group of rows, on Shopping, Purchased and both packing list pages; `static/list_group.js` writes the markup so no page builds it by hand. `.manage-row` (formerly `.store-manage-row`) is one editable row in a "Manage …" modal: stores, locations and packing list bags. It holds a text field or a select, so the event modal's `What to pack` uses it too: one row per packing list the event brings, then a select that adds whatever is picked in it (a template, or `New packing list…`, whose row unfolds as `.manage-row--editing` with its Name and Includes until Save). Rows a form has picked and will save with it go in a `.picked-list`, which sets each `.manage-row` on `--surface-sunken` with a small gap in place of the hairline, so the names read as the form's contents rather than as more of its labels. A row that edits more than its name unfolds in place as `.manage-row--editing`, its fields stacked and its buttons in `.manage-row-actions` beneath them; folded, its name and a muted line under it sit in `.manage-row-text`. Manage Bags opens one row at a time this way, and a packing list's Change bags shows each of its bags this way. `.recurring-icon` (formerly `.todo-recurring-icon`) heads a recurring task template's row. Inline, after a name, a small muted glyph with its words in a `title` is `.title-indicator` (formerly `.recurring-indicator`): ↻ marks a task made from a template, a packing list template on a schedule, and a day a schedule added; ⧉ marks a day whose packing list comes from a template, so a day without one — its template was deleted — reads plainly; ▣ marks a bag to grab, at the head of its owner's group; ⚭ marks a day a calendar event put its packing list on, which moves and goes with the event. `.template-item` (formerly `.recurring-template`) is the dashed outline that says a row is a template rather than a thing to do, on Recurring Tasks and Packing List Templates. On the calendar the same dashed outline, as `.is-pending`, marks an appointment requested through an MCP connection (the busy-only tools) that the family has not yet confirmed, with `.pending-mark` (◌ and the word **Pending**, uppercase and muted) before its title: three signals, none of them color. A phone month cell is too narrow for the word, so there it is kept for screen readers only and the glyph and outline carry it; the detail view spells it out.

`.list-row` is the `.editable-item` box for a row that cannot be acted on, with no hover, since nothing happens under the pointer: an audit event. It takes the `.editable-item-*` parts for its content. `.tag` (formerly both `.history-current-badge` and `.audit-badge`, the same rule under two names) is a word worth a second look in a bordered box: Version History's `Current`, a connection's status, an audit event's `failure`; `.tag--strong` is the same tag inverted, for a denial or a disabled connection (#372).

`.day-box` (formerly `.meal-day`) is one day's plans read like a menu: each plan is a `.day-box-entry` (formerly `.meal-day-meal`) stacked inside it, and the date is stated once, as the box's heading (`h3.date-label.date-label--heading`). The Meal Planner's meals and the Packing Lists page's packing lists. `.day-box--divided` adds an inset hairline between entries; only Packing Lists uses it so far, and the Meal Planner could take it later. On the Meal Planner each meal type is stated once, as a course (#374): an `h4.course-heading` heads that type's entries, every course headed even when it has one meal, so the box reads like a prix fixe menu. `.day-box--menu` sets the course small in a column of its own beside its dishes, over them on a phone. `.item-mark` is a muted note on a row about how it differs, `(changed)` on a template item a packing list has edited for itself (a list's own items are its own, so they carry none), `.item-source` is a muted note after a template item's name saying which template it comes from, `⧉ Dad's Overnight Bag`, on a list that mixes templates or has items of its own (#281), and `.is-read-only` is a row that cannot be acted on: an archived day's items, grayed whether packed or not.

`.disclosure` is part of a row kept folded away until asked for: a native `<details>` whose summary reads like `.link-quiet` at a full target height, with no underline, and `.disclosure-more` / `.disclosure-less` as the words it swaps when it opens. A packing list's day entry and its template row each hold their items in one. Inside it, each of the packing list's groups folds too: `listGroupHtml({ collapsible: true })` writes the `.list-group` as a `<details>` with the modifier `.list-group--collapsible`, whose `<summary>` is the `.list-group-header`, so the whole header row is the toggle, a full target tall, with the same caret. The count stays in the header, so a folded group still says how far along it is. A list's groups start folded, except a lone one: when only one group is drawn it is drawn open, since opening the list already said which group was wanted (`groupIsOpen()` in `static/packing_lists.js`). Rows that head a group without being part of its order — a person's bags, above their items — are `.list-group-lead`, written by `listGroupHtml({ leadHtml })` between the header and the `.list-container`. They cannot go in the list: `drag_reorder.js` holds dragged rows above the first row in a list it cannot drag, so a non-draggable row at the top would trap everything above it. The repeat controls shared by Recurring Tasks and packing list schedules are a partial, `templates/_recurrence_fields.html`, driven by `static/recurrence_form.js`. `Start from` (`Blank list` or a copy of a template, with the select of templates under it) is a second partial, `templates/_start_from_fields.html`, shared by Add Packing List and Add Packing List Template. A packing list's `Includes` (the templates it includes, kept in sync: a `.picked-list` of `.manage-row`s with a quiet `Remove`, then a select that includes whatever is picked) is a third, `templates/_includes_fields.html`, shared by Add and Edit Packing List.

A text field's suggestion menu is `.autocomplete-wrap > input + .autocomplete-menu`, written by `attachAutocomplete()` in `static/autocomplete.js`; a suggestion's muted second part is `.autocomplete-detail` (formerly `.autocomplete-store`). It serves the shopping list's item names and a packing list item's name and bag.

A value a field has picked is `.field-chip`: shown in the field's place, at a field's height, on the `--surface-sunken` ground a `.picked-list` row uses, with `.field-chip-text` and a `.field-chip-dismiss` × that is a full `--target-min` target and brings the empty field back. `attachAutocomplete()` draws it when given `chip`; a packing list item's bag reads `Swim bag (Emma)`.

Rally asks its questions and reports its failures in its own dialog, never the browser's `confirm()` or `alert()` (#272), which take plain text only and draw in the browser's font and chrome. The dialog is `#dialog-modal-overlay` (`templates/_dialog_modal.html`), included by the base layout after every page's content: every overlay shares one z-index, so the dialog draws over any page modal it is asked from. `static/dialogs.js`, also loaded by the base layout, opens it. `confirmModal({title, messageHtml, confirmLabel})` is a question on the narrow chassis: the action as its title (`Delete task`), the thing it touches named in bold in the message (`Delete **Buy milk**?`), the verb as its `--primary` button and a plain `Cancel`; it resolves true or false. `alertModal({messageHtml})` is a failure: no title, the message, and one `OK`. Both close on their buttons or a click on the backdrop, like every Rally modal. `messageHtml` is markup, so the caller escapes every name in it. A form check (anything checked in the browser, or a `409` or a string-`422` refusal) is not a dialog: it reads in a `.form-message` next to what it is about, through `showFormMessage(id, text, role)` (`"alert"` for a check, `"status"` for a notice), with the form left open, and clears on the next change. Pages move to it one at a time (#272); Preparedness and Packing Lists have, and #271's page-level `#confirm-modal-overlay` is gone.

A few commands behind one button are an **action menu** (#370): `.action-menu > .action-menu-toggle + .action-menu-list > .action-menu-item`, opened and closed by `static/action_menu.js`, which the base layout loads. The toggle is a lone glyph, `⋯`, drawn as the field chip's × is (no border, no underline, `--ink-muted`, a full `--target-min`), named `More actions` for a screen reader and in its tooltip. The list is the autocomplete menu's shape: a bordered list on `--surface`, each item a full target, `--surface-sunken` on hover and focus. A click, Enter, Space or ↓ opens it; ↑ and ↓ move; Esc closes it and returns to the button, without closing the modal it sits in; a click outside or Tab out closes it. An item that does not apply is left out with `hidden`, not disabled. Rally otherwise has no popover, because a popover of content (a day's events) would be a second modal chassis; an action menu holds commands, never content, so it is not one. It sits beside a modal's heading in a `.modal-heading` row, the title taking the width and wrapping beside it: the event detail view's `Notify attendees` and `Duplicate`.

An open modal locks the page behind it. `static/modal.js` sets `html.modal-open` while any overlay is shown, which stops the page scrolling under a wheel or a finger in the modal, and reserves the scrollbar's gutter so the page does not shift sideways when the scrollbar goes. Overlays are shown and hidden with `showModalOverlay()` / `hideModalOverlay()` so the lock is always released.

### 4. The toolbar

The one deliberate shape change.

- Label placement is explicit — **stacked below 768px, inline at and above it** — rather than emergent from flex wrapping. Chip count no longer affects layout (B1).
- The toolbar is **one grid**, not one grid per group: `display: contents` promotes each group's label and control into it, so every label shares a column and every control starts at the same x.
- **"Clear Filters" has a fixed slot**, rendered by the toolbar as its last block. It sits at an identical position on every page at every width (B2), and shows only while there is something to clear.
- **"Manage stores" moved out of the filter bar** to the page header, where its consequence matches its position (B3).
- **A text or date field is the same box as a select** (`input.toolbar-control`): border, `--target-min` height, body font and size. Field styles otherwise live only in `.form-group`, so a toolbar field used to fall back to the browser's own (#372).
- **A toolbar that filters on a button** puts it in `.toolbar-submit`, a row of its own above the reset slot, so the reset slot still holds `Clear Filters` alone. Only the Audit Log does, since each of its changes is a server query.
- **Checkboxes that answer one toolbar question** are `label.checkbox-label`s in a `.checkbox-group`, in the control column under a label of their own (the Audit Log's `Options`).

### 5. Documentation

- This file — the tokens, the primitives, the rules.
- **`/styleguide`** — every component and state, rendered from the real stylesheet, reading its scales back out of the cascade so it cannot describe a scale the CSS no longer has.

## Enforcement

Two suites, cheapest first.

**`tests/test_stylesheet.py`** — static, no browser, runs in the ordinary test job. Asserts that no selector is declared twice in the same context, that no rule suppresses the focus ring, and that colors, type sizes and spacing are taken from tokens rather than typed. It earned its place immediately: it caught a stale duplicate `.toolbar-search` rule that was silently overriding the new grid, and a second `:root` block in the same media query.

`tests/test_pages.py` carries one static rule of the same kind for the markup: no template may set `display` on a modal overlay by hand, because that is how nineteen call sites came to skip the scroll reset and the fade (D7).

**`tests/visual/`** — the audit's measuring code turned into assertions, run in its own CI job against a real browser and a seeded database. Every test names the finding it protects against:

| Test | Guards |
|---|---|
| page blocks share a left edge | A1 |
| header is the same distance from the next block everywhere | A2, A3 |
| content starts above the fold on a phone | A4 |
| filter labels are placed by rule, not chip count | B1 |
| Clear Filters occupies one fixed slot on every page | B2 |
| type sizes come from the scale | C1 |
| colors come from the palette | C4 |
| text meets WCAG AA contrast | C5 |
| every modal uses the shared chassis | D2 |
| every modal reopens at the top | D7 |
| every control shows a focus ring | E1 |
| touch targets meet 44px on a phone | E2 |
| focus rings are not clipped inside modals | E5 |
| no horizontal overflow | — |

The calendar's time grid adds a second kind: **geometry tests** that inject
occurrences, call `render()`, and assert the result in *minutes* rather than
pixels — a fifteen-minute event has a fifteen-minute tab, a floored body pushes
its neighbor aside instead of covering it, an event crossing midnight is drawn
on both days. The hour row is a token and may move; the rules are what hold.
They were written after the fact, because every defect in that arithmetic had
been found by eye instead.

They are geometric rather than pixel-based on purpose: when one fails it says which rule broke and by how much, which a screenshot diff cannot. The suite skips itself when Playwright is absent, so `uv run pytest` stays fast and browser-free for anyone not working on the design system.

To run it locally:

```bash
uv sync --group visual
uv run playwright install chromium
uv run pytest tests/visual -v
```

## What changed, measured

| | Before | After |
|---|---|---|
| Distinct rendered font sizes | 11 | 6, all tokens |
| Declared `font-size` values | 17 | 6 tokens |
| Declared spacing values | 18 | 8 tokens |
| Positions of "Clear Filters" across pages | 5 | 1 |
| Label/chip placement rules | emergent, chip-count dependent | 1 per breakpoint |
| Pages with content below the mobile fold | 4 of 8 | 0 of 8 |
| Text below WCAG AA | 10 rules | 0 |
| Controls with no focus ring | 4 | 0 |
| Modals missing the scroll chassis | 6 of 11 | 0 |
| Duplicate rule blocks | 4 | 0, enforced |

## The December 2026 pass

A second pass, against [Impeccable](https://impeccable.style)'s guidance for product interfaces and the parts of [Taste](https://tasteskill.dev) that are about dashboards. The identity stayed: serif, monochrome, hairlines. What changed is hierarchy, legibility and what is in the way.

| Was | Now | Why |
|---|---|---|
| Each page named itself three times: wordmark block, subtitle, `h2` | A slim wordmark line and the `h2` | One title per page; content starts higher |
| Type from 12px, body 16px | Every step a size up, about 1.2 apart | Crimson Text has a small x-height and is read from across a kitchen |
| A box around every row, often inside another box | Hairlines | Nested boxes; more rows to a screen |
| An outlined `Edit` on every row, an outlined `Add` on the page | Row actions as underlined text, `Add` filled | One main action |
| Descriptions in small muted italic | Upright, 70ch at most | Legibility and measure |
| Dates under what they date | Dates over it, in the markup too | Read first, heard first |
| Finished rows at 60% opacity, about 2.5:1 | Struck through in `--ink-subtle`, 4.54:1 | Contrast |
| `Clear Filters` always there | There when a filter is on | No control that does nothing |
| Settings: 17 open sections, over 10,000px | Three groups of folded rows, each saying what is in it | Find, then open |
| Phone menu floating over the last rows | In a bar that stays at the top | It covered `Edit` |

Not taken: load animations, photographs and page sections (both guides aim those at marketing sites), and any second typeface.

## Non-goals

- **No redesign.** (Of the first pass. The one above changed more.) The serif, monochrome, editorial identity is the point of Rally and did not change. Every change here applies it consistently.
- **No CSS framework, no build step, no JS framework.** Plain CSS with custom properties, matching how the app is written.
- **No dark mode.** Role-based tokens make it possible later; shipping it was not part of this.

## Decisions taken

- **The density pass tightened spacing and the nav; it did not touch the wordmark's identity.** On mobile the four stacked full-width nav buttons became a 2×2 grid and the wordmark stepped down one size on the type scale. That was enough to bring every page's first content row above the fold, so nothing more aggressive was needed.
- **`/styleguide` ships in production.** It is unlinked from the nav, and a styleguide that only exists in development stops matching what production looks like.
- **No screenshot baselines in the repo.** The geometry assertions and the stylesheet lint cover the failures worth catching, and they explain themselves when they break. Baselines would add churn and a binary diff for every intentional change.
- **The verification dialog keeps a variant.** `.modal-content--narrow` with no scroll wrapper: it has no title and no form, just a centered status block. The test exempts titleless modals rather than pretending the variant does not exist. `.modal-content--narrow` itself is only a width: the calendar's scope question (*Save repeating event* / *Delete repeating event*) uses it on the full chassis, title and all, because it is a short question asked over another modal.
- **`/dashboard` still has no `h2`.** The wordmark and today's date above it are already the page title. It uses the same `.page`/`.stack` primitives as everywhere else; only the redundant heading is omitted.
