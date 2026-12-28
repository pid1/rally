/* The event modals: the detail view, the Add/Edit Event form and the
 * question of which events a change to a series reaches (#358).
 *
 * Shared by /calendar and /calendar/search, which include their markup from
 * templates/_event_modals.html. It is a classic script, so everything here is
 * a page global, as it was when it lived inside calendar.html; a page loads
 * it after phone_links.js and before its own script.
 *
 * What a page does after a change is its own, and it says so through
 * `eventModalHooks`:
 *
 *   saved(saved, payload, adding)  after a save: `saved` is the response,
 *                                  `payload` what was sent, `adding` whether
 *                                  it was a new event. An add, or an edit
 *                                  that sent a start, is announced on both
 *                                  pages with savedEventMessage(); the
 *                                  calendar lands on the event (#348), and
 *                                  search refreshes, clearing a chip that
 *                                  would hide it (#368).
 *   changed()                      after a delete or a confirmed booking.
 *   familyLoaded()                 once `familyMembers` is filled, for a page
 *                                  that draws member chips of its own.
 *
 * A page that opens an event for Add calls openAddEventModal(dateIso), with
 * no date for today; one
 * that shows an occurrence calls openDetail(occurrence). The family, the
 * native calendars and the packing templates are fetched by the page, through
 * fetchFamilyMembers(), fetchNativeCalendars() and fetchPackingTemplates().
 */

const eventModalHooks = {
    saved: () => {},
    changed: () => {},
    familyLoaded: () => {},
};

let familyMembers = [];
let nativeCalendars = [];     // Rally-owned calendars, the only ones an event can sit on
// Every calendar's owner by calendar id, feeds included: who an
// external event belongs to, which Duplicate checks (#370).
let calendarOwners = {};

let editingEvent = null;      // Full event record while the modal is open
let editingOccurrence = null; // The occurrence that was clicked
let scopeAction = 'save';     // What the scope modal confirms: 'save' or 'delete'
let detailOccurrence = null;
// What to pack: every template, the lists this form has, and what it
// opened with, so a save only sends packing lists when they changed.
// A list is `{ key, name, template_ids, composing }`: `key` is its
// identity on the event (none yet for one added here), `composing` one
// from `New packing list…`, whose name and templates are still open.
// The title, notes and location the edit form opened on: the occurrence's
// own (#362), so a save sends them only when they were edited, as it does
// reminders and attendees. Null while adding.
let textOpened = null;
// The rule a duplicate copied (#370), sent even when the form can only
// show it as `Custom schedule`. Null for an ordinary add or an edit.
let duplicateRule = null;
let packingTemplates = [];
let packingChosen = [];
let packingOpened = [];

function todayIso() {
    return isoDate(new Date());
}


/* Open a fragment in upper case without touching the rest of it.
   `describe_recurrence` returns words meant to sit mid-sentence, and the
   detail modal is the one place they head a value instead. Only the
   first character moves — "every 2 weeks on Tuesday and Thursday" must
   keep its weekday capitals and its lowercase "weeks". */
function sentenceCase(text) {
    if (!text) return '';
    return text.charAt(0).toUpperCase() + text.slice(1);
}


async function fetchFamilyMembers() {
    const response = await fetch('/api/family');
    familyMembers = await response.json();
    renderAttendeeCheckboxes();
    renderCalendarOptions();
    eventModalHooks.familyLoaded();
}

async function fetchPackingTemplates() {
    const response = await fetch('/api/packing-list-templates');
    if (!response.ok) return;
    packingTemplates = (await response.json())
        .map(t => ({ id: t.id, name: t.name }))
        .sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
    renderPackingSection();
}

/* Only Rally's own calendars can hold an event: the external feeds are
   read-only, and an event pointed at one is filtered out of every view
   by `collect_native`. So the picker offers natives and nothing else. */
async function fetchNativeCalendars() {
    const response = await fetch('/api/calendars');
    if (!response.ok) return;
    const all = await response.json();
    nativeCalendars = all.filter(c => c.cal_type === 'native');
    calendarOwners = Object.fromEntries(all.map(c => [c.id, c.family_member_id]));
    renderCalendarOptions();
}


// --- Add / edit

function renderAttendeeCheckboxes() {
    const box = document.getElementById('event-attendees');
    box.innerHTML = familyMembers
        .map(m => `<label class="checkbox-label"><input type="checkbox" id="event-attendee-${m.id}" value="${m.id}"> ${escapeHtml(m.name)}</label>`)
        .join('') || '<small>No family members yet — add one in Settings.</small>';
    box.querySelectorAll('input').forEach(input => {
        input.addEventListener('change', updateNotifyHelp);
        input.addEventListener('change', () => clearFormMessage('event-attendees-message'));
    });
}

function checkedAttendeeIds() {
    return [...document.querySelectorAll('#event-attendees input:checked')].map(i => Number(i.value));
}

/* The people the form opened on, by id: the occurrence's own list when
   it has one, marked `(changed)`, else the series' (#360). */
let attendeesOpened = [];

function setAttendeesForm(ids, own = false) {
    attendeesOpened = [...ids];
    document.querySelectorAll('#event-attendees input').forEach(input => {
        input.checked = ids.includes(Number(input.value));
    });
    document.getElementById('event-attendees-changed').hidden = !own;
}

/* Attendees travel only when they changed, the habit `remindersChange()`
   keeps: editing the title of one Tuesday must not give it a list of
   its own. A new event always says who is on it. */
function attendeesChange() {
    const checked = checkedAttendeeIds();
    if (editingEvent && sameReminders(checked.map(String), attendeesOpened.map(String))) return {};
    return { attendee_ids: checked };
}

/* `All events` and `This and following` change the series' list, and
   the form shows one occurrence's. Apply what the form added and
   removed to the series', as `seriesReminders()` does. */
function seriesAttendees() {
    const checked = checkedAttendeeIds();
    const removed = new Set(attendeesOpened.filter(id => !checked.includes(id)));
    const series = (editingEvent.attendee_ids || []).filter(id => !removed.has(id));
    return [...series, ...checked.filter(id => !series.includes(id) && !attendeesOpened.includes(id))];
}

const AT_LEAST_ONE_ATTENDEE = 'Events need at least one attendee.';

/* Every event needs somebody on it. Returns true when it refused. */
function refuseNoAttendees(ids) {
    if (ids.length || !familyMembers.length) return false;
    showFormMessage('event-attendees-message', AT_LEAST_ONE_ATTENDEE);
    const first = document.querySelector('#event-attendees input');
    if (first) first.focus();
    return true;
}

/* Grouped by owner rather than listed flat: a member may own more than
   one Rally calendar, and "Whose calendar" is a question about the
   person first. Both lists come from `/api/family`'s name order, so
   the picker, the filter chips and the legend agree without a second
   sort rule living here. */
function renderCalendarOptions() {
    const select = document.getElementById('event-calendar');
    if (!familyMembers.length || !nativeCalendars.length) {
        select.innerHTML = '';
        return;
    }
    const previous = select.value;
    const only = nativeCalendars.length === 1;
    /* No default when there is a real choice to make — landing on
       somebody's calendar by position is the bug this fixes. One
       calendar is not a choice, so it is preselected instead. */
    const placeholder = only
        ? ''
        : '<option value="" disabled selected>Choose a calendar…</option>';
    const groups = familyMembers.map(member => {
        const owned = nativeCalendars.filter(c => c.family_member_id === member.id);
        if (!owned.length) return '';
        const options = owned
            .map(c => `<option value="${c.id}">${escapeHtml(c.label)}</option>`)
            .join('');
        return `<optgroup label="${escapeHtml(member.name)}">${options}</optgroup>`;
    }).join('');
    /* A calendar whose owner is no longer a family member would other-
       wise vanish from the picker while still holding events, so an
       event on it could not be edited without silently moving. */
    const orphans = nativeCalendars.filter(
        c => !familyMembers.some(m => m.id === c.family_member_id)
    );
    const orphanGroup = orphans.length
        ? `<optgroup label="Unassigned">${orphans
            .map(c => `<option value="${c.id}">${escapeHtml(c.label)}</option>`)
            .join('')}</optgroup>`
        : '';
    select.innerHTML = placeholder + groups + orphanGroup;
    if (previous) select.value = previous;
    else if (only) select.value = String(nativeCalendars[0].id);
}

/* Picking a calendar checks its owner, because "on Maya's calendar"
   almost always means Maya is involved. It never *unchecks* anyone:
   attendees decide who a reminder reaches, and quietly dropping a
   recipient while somebody edits an unrelated field is how a person
   stops being told about their own event. */
function checkCalendarOwner() {
    const calendarId = Number(document.getElementById('event-calendar').value);
    const calendar = nativeCalendars.find(c => c.id === calendarId);
    if (!calendar) return;
    const box = document.getElementById(`event-attendee-${calendar.family_member_id}`);
    if (box && !box.checked) {
        box.checked = true;
        updateNotifyHelp();
    }
}

/* Naming who a reminder will actually reach, while it is being set. An
   event with a reminder and nobody reachable should say so now, not
   fail silently later. */
function updateNotifyHelp() {
    const help = document.getElementById('event-notify-help');
    if (remindersChosen.length >= MAX_REMINDERS) {
        help.textContent = `Up to ${MAX_REMINDERS} reminders.`;
        return;
    }
    if (!remindersChosen.length) {
        help.textContent = 'Reminders are sent by Pushover.';
        return;
    }
    const ids = checkedAttendeeIds();
    const chosen = familyMembers.filter(m => ids.includes(m.id));
    const reachable = chosen.filter(m => m.pushover_user_key);
    if (!chosen.length) {
        help.textContent = 'Nobody is on this event yet, so nobody will be reminded.';
    } else if (!reachable.length) {
        help.textContent = `No Pushover key for ${chosen.map(m => m.name).join(', ')} — add one in Settings or nobody will be reminded.`;
    } else {
        help.textContent = `Will notify ${reachable.map(m => m.name).join(', ')}.`;
    }
}

function toggleAllDayFields() {
    const allDay = document.getElementById('event-all-day').checked;
    document.getElementById('event-timed-group').style.display = allDay ? 'none' : '';
    document.getElementById('event-allday-group').style.display = allDay ? '' : 'none';
    // The start that is showing is the required one, so an empty one
    // is refused under it (requireDate) like any required date.
    document.getElementById('event-start-time').required = !allDay;
    document.getElementById('event-start-date').required = allDay;
}

// --- Reminders (#336)

/* The presets, in the words the server gives them (`lead_time_label`,
   `lead_days_label`), so a picked one reads the same before Save as
   after. Anything else is `Custom…`, and a saved custom reminder reads
   as the server words it: the page never words a length itself. */
const TIMED_PRESETS = [
    { minutes_before: 0, label: 'When it starts' },
    { minutes_before: 10, label: '10 minutes before' },
    { minutes_before: 30, label: '30 minutes before' },
    { minutes_before: 60, label: '1 hour before' },
    { minutes_before: 120, label: '2 hours before' },
    { minutes_before: 1440, label: '1 day before' },
];
const ALL_DAY_PRESETS = [
    { days_before: 1, at_time: '09:00', label: '1 day before at 9:00 AM' },
];
const MAX_REMINDERS = 5;
const MAX_LEAD_DAYS = 35;
const MINUTES_PER_UNIT = { minutes: 1, hours: 60, days: 1440, weeks: 10080 };
const DEFAULT_REMINDER_TIME = '09:00';

// Saved and picked reminders carry `label`; one from `Custom…` is
// `composing` (an amount, a unit and, all-day, a time) until Save.
let remindersChosen = [];
let remindersOpened = [];

function eventIsAllDay() {
    return document.getElementById('event-all-day').checked;
}

/* A composing row as the reminder it would save, or null while its
   amount is missing. */
function composedReminder(reminder) {
    if (!reminder.composing) return reminder;
    if (reminder.amount === '' || reminder.amount == null) return null;
    const amount = Number(reminder.amount);
    if (!Number.isInteger(amount) || amount < 0) return null;
    if (eventIsAllDay()) {
        const days = amount * (reminder.unit === 'weeks' ? 7 : 1);
        return { days_before: days, at_time: reminder.time || DEFAULT_REMINDER_TIME };
    }
    return { minutes_before: amount * MINUTES_PER_UNIT[reminder.unit] };
}

// The server's `key`: `m60`, `d1@09:00`.
function reminderKey(reminder) {
    const found = composedReminder(reminder);
    if (!found) return null;
    return found.days_before != null
        ? `d${found.days_before}@${found.at_time}`
        : `m${found.minutes_before}`;
}

// An unfinished `Custom…` row sends nothing; `refuseReminders()`
// stops the save before it is sent.
function reminderAsSent(reminder) {
    const found = composedReminder(reminder);
    if (!found) return {};
    return found.days_before != null
        ? { days_before: found.days_before, at_time: found.at_time }
        : { minutes_before: found.minutes_before };
}

// Shortest first, as the server orders them; `Custom…` rows last.
function reminderOrder(reminder) {
    if (reminder.composing) return [2, 0, ''];
    return reminder.days_before != null
        ? [1, reminder.days_before, reminder.at_time]
        : [0, reminder.minutes_before, ''];
}

function sortReminders() {
    remindersChosen.sort((a, b) => {
        const [x, y] = [reminderOrder(a), reminderOrder(b)];
        return x[0] - y[0] || x[1] - y[1] || x[2].localeCompare(y[2]);
    });
}

function reminderRowHtml(reminder, index) {
    if (!reminder.composing) {
        return `
        <div class="manage-row">
            <div class="manage-row-text">${escapeHtml(reminder.label)}</div>
            <button type="button" class="btn btn--sm btn--quiet" data-remove-reminder="${index}"
                    aria-label="Remove ${escapeHtml(reminder.label)}">Remove</button>
        </div>`;
    }
    const allDay = eventIsAllDay();
    const units = allDay ? ['days', 'weeks'] : ['minutes', 'hours', 'days', 'weeks'];
    const unitNames = { minutes: 'Minutes', hours: 'Hours', days: 'Days', weeks: 'Weeks' };
    const time = allDay ? `
            <div class="form-group">
                <label for="event-reminder-time-${index}">At</label>
                <input type="time" id="event-reminder-time-${index}" data-reminder-time="${index}"
                       value="${escapeHtml(reminder.time)}">
            </div>` : '';
    return `
        <div class="manage-row manage-row--editing" data-reminder-row="${index}">
            <div class="form-group">
                <label for="event-reminder-amount-${index}">Before the event</label>
                <div class="custom-recurrence-row">
                    <input type="number" id="event-reminder-amount-${index}" data-reminder-amount="${index}"
                           class="remind-days-input" min="0" step="1" inputmode="numeric"
                           value="${escapeHtml(reminder.amount)}">
                    <select id="event-reminder-unit-${index}" data-reminder-unit="${index}" aria-label="Unit" style="flex:1;">
                        ${units.map(unit => `<option value="${unit}"${unit === reminder.unit ? ' selected' : ''}>${unitNames[unit]}</option>`).join('')}
                    </select>
                </div>
            </div>${time}
            <div class="manage-row-actions">
                <button type="button" class="btn btn--sm btn--quiet" data-remove-reminder="${index}">Remove</button>
            </div>
        </div>`;
}

function renderReminders(focusId = null) {
    document.getElementById('event-reminder-list').innerHTML =
        remindersChosen.map((reminder, index) => reminderRowHtml(reminder, index)).join('');
    const taken = new Set(remindersChosen.map(reminderKey).filter(Boolean));
    const presets = (eventIsAllDay() ? ALL_DAY_PRESETS : TIMED_PRESETS)
        .filter(preset => !taken.has(reminderKey(preset)));
    const select = document.getElementById('event-reminder-select');
    select.innerHTML = '<option value="">Add a reminder…</option>' +
        presets.map(preset => `<option value="${reminderKey(preset)}">${escapeHtml(preset.label)}</option>`).join('') +
        '<option value="custom">Custom…</option>';
    document.getElementById('event-reminder-add-row').hidden = remindersChosen.length >= MAX_REMINDERS;
    updateNotifyHelp();
    if (focusId) {
        const target = document.getElementById(focusId);
        if (target) target.focus();
    }
}

/* Opens on the occurrence's reminders: its own list when it has one,
   marked `(changed)`, else the series'. */
function setRemindersForm(reminders, own = false) {
    remindersChosen = reminders.map(reminder => ({ ...reminder }));
    remindersOpened = reminders.map(reminderKey);
    document.getElementById('event-reminders-changed').hidden = !own;
    renderReminders();
}

function remindersOf(occurrence) {
    return (occurrence.reminders || []).map(r => ({
        minutes_before: r.minutes_before,
        days_before: r.days_before,
        at_time: r.at_time,
        label: r.label,
    }));
}

function sameReminders(keys, otherKeys) {
    return JSON.stringify([...keys].sort()) === JSON.stringify([...otherKeys].sort());
}

/* Reminders travel only when they changed, the habit `packingChange()`
   keeps: a title-only save must leave them exactly as they are. */
function remindersChange() {
    const keys = remindersChosen.map(reminderKey);
    return sameReminders(keys, remindersOpened)
        ? {}
        : { reminders: remindersChosen.map(reminderAsSent) };
}

/* `All events` and `This and following` change the series' list, and
   the form shows one occurrence's. Apply what the form added and
   removed to the series', as `seriesPackingLists()` does. */
function seriesReminders() {
    const series = (editingEvent.reminders || []);
    const opened = new Set(remindersOpened);
    const chosen = new Set(remindersChosen.map(reminderKey));
    const removed = new Set(remindersOpened.filter(key => !chosen.has(key)));
    const inSeries = new Set(series.map(r => r.key));
    return [
        ...series.filter(r => !removed.has(r.key)),
        ...remindersChosen.filter(r => !opened.has(reminderKey(r)) && !inSeries.has(reminderKey(r))),
    ].map(reminderAsSent);
}

/* The checks the API makes, made first so the answer reads under the
   field before the scope question. Returns true when it refused. */
/* What is wrong with one reminder on the list, in the words a save
   would refuse it with, or '' when nothing is. */
function reminderProblem(reminder) {
    const found = composedReminder(reminder);
    if (!found) return 'Enter how long before the event.';
    if ((found.days_before ?? found.minutes_before / 1440) > MAX_LEAD_DAYS) {
        return `A reminder can be at most ${MAX_LEAD_DAYS} days before the event.`;
    }
    const key = reminderKey(reminder);
    if (remindersChosen.some(other => other !== reminder && reminderKey(other) === key)) {
        return 'That reminder is already on the list.';
    }
    return '';
}

function refuseReminders() {
    for (const [index, reminder] of remindersChosen.entries()) {
        const fieldId = `event-reminder-amount-${index}`;
        const words = reminderProblem(reminder);
        if (words) {
            showFormMessage('event-reminders-message', words);
            const target = document.getElementById(fieldId);
            if (target) target.focus();
            return true;
        }
    }
    return false;
}

/* A `Custom…` row folds into an ordinary row as soon as focus leaves
   it, so several custom reminders read as a list rather than a stack
   of open fields. The label is the server's (`describe-reminder`), the
   words a saved reminder has. An empty row goes quietly; one a save
   would refuse stays open with its reason under the field. */
async function collapseReminder(reminder) {
    if (!reminder.composing || !remindersChosen.includes(reminder)) return;
    if (reminder.amount === '' || reminder.amount == null) {
        remindersChosen.splice(remindersChosen.indexOf(reminder), 1);
        renderReminders();
        return;
    }
    const words = reminderProblem(reminder);
    if (words) {
        showFormMessage('event-reminders-message', words);
        return;
    }
    const response = await fetch('/api/events/describe-reminder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(reminderAsSent(reminder)),
    });
    const body = await response.json().catch(() => ({}));
    // Edited, removed or saved meanwhile: this answer is not its own.
    if (!remindersChosen.includes(reminder) || reminderKey(reminder) !== reminderKey(body)) {
        if (!response.ok && typeof body.detail === 'string') {
            showFormMessage('event-reminders-message', body.detail);
        }
        return;
    }
    const index = remindersChosen.indexOf(reminder);
    remindersChosen[index] = {
        minutes_before: body.minutes_before,
        days_before: body.days_before,
        at_time: body.at_time,
        label: body.label,
    };
    sortReminders();
    renderReminders();
}

/* A minute offset and a day at a time of day do not convert one to
   one, so a change between timed and all-day clears the list, and
   says so. */
function clearRemindersForKindChange() {
    if (remindersChosen.length) {
        remindersChosen = [];
        showFormMessage('event-reminders-message',
            'Reminders were cleared because the event changed between all-day and timed.', 'status');
    }
    renderReminders();
}

// --- What to pack

function packingName(id) {
    const template = packingTemplates.find(t => t.id === id);
    return template ? template.name : '';
}

// A list's identity on the event: the server's `key`, else its name
// as the server would key it (trimmed, ignoring case).
function packingKey(list) {
    return list.key || list.name.trim().toLowerCase();
}

/* One row per list. A list reads as its name and the templates it
   includes, which for a picked template is just its name; one from
   `New packing list…` has a Name field and its own Includes select,
   until Save. */
function packingRowHtml(list, index) {
    const included = list.template_ids.filter(id => packingName(id));
    if (!list.composing) {
        const includes = included.length && !(included.length === 1 && packingName(included[0]) === list.name)
            ? `<div class="editable-item-description">Includes ${escapeHtml(included.map(packingName).join(' · '))}</div>`
            : '';
        return `
        <div class="manage-row">
            <div class="manage-row-text">${escapeHtml(list.name)}${includes}</div>
            <button type="button" class="btn btn--sm btn--quiet" data-remove-packing="${index}">Remove</button>
        </div>`;
    }
    const left = packingTemplates.filter(t => !list.template_ids.includes(t.id));
    const chips = included.map(id => `
            <div class="manage-row">
                <div class="manage-row-text">${escapeHtml(packingName(id))}</div>
                <button type="button" class="btn btn--sm btn--quiet" data-uninclude-packing="${index}:${id}"
                        aria-label="Remove ${escapeHtml(packingName(id))}">Remove</button>
            </div>`).join('');
    return `
        <div class="manage-row manage-row--editing" data-packing-row="${index}">
            <div class="form-group">
                <label for="event-packing-name-${index}">Name</label>
                <input type="text" id="event-packing-name-${index}" data-packing-name="${index}" maxlength="100"
                       value="${escapeHtml(list.name)}" placeholder="e.g. Dad Goes to South Carolina">
            </div>
            <div class="form-group">
                <label for="event-packing-include-${index}">Includes</label>
                <div class="picked-list">${chips}</div>
                ${left.length ? `<select id="event-packing-include-${index}" data-include-packing="${index}">
                    <option value="">Include a template…</option>
                    ${left.map(t => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join('')}
                </select>` : ''}
            </div>
            <div class="manage-row-actions">
                <button type="button" class="btn btn--sm btn--quiet" data-remove-packing="${index}">Remove</button>
            </div>
        </div>`;
}

function renderPackingSection(focusId = null) {
    document.getElementById('event-packing-list').innerHTML =
        packingChosen.map((list, index) => packingRowHtml(list, index)).join('');
    // A template already brought as a list of its own is not offered
    // again; it can still be included in a new list.
    const taken = new Set(packingChosen.map(packingKey));
    const left = packingTemplates.filter(t => !taken.has(t.name.trim().toLowerCase()));
    document.getElementById('event-packing-select').innerHTML =
        '<option value="">Add a packing list…</option>' +
        '<option value="new">New packing list…</option>' +
        left.map(t => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join('');
    if (focusId) {
        const target = document.getElementById(focusId);
        if (target) target.focus();
    }
}

function packingAsSent(list) {
    const sent = { name: list.name.trim(), packing_list_template_ids: list.template_ids.slice() };
    if (list.key) sent.key = list.key;
    return sent;
}

function sameLists(a, b) {
    const shape = lists => JSON.stringify(lists.map(packingAsSent)
        .sort((x, y) => packingKey(x).localeCompare(packingKey(y))));
    return shape(a) === shape(b);
}

/* Opens on the occurrence's own lists, so Tuesday shows its gym bag
   and Wednesday does not. */
function setPackingForm(lists) {
    packingChosen = lists.map(list => ({ ...list, template_ids: list.template_ids.slice() }));
    packingOpened = lists.map(list => ({ ...list }));
    renderPackingSection();
}

function occurrencePackingLists(occurrence) {
    return (occurrence.packing_lists || []).map(p => ({
        key: p.key,
        name: p.name,
        template_ids: p.packing_list_template_ids || [],
        composing: false,
    }));
}

/* Moving an event to another day means moving it, not restating how
   long it lasts. The end follows the start by whatever gap the two
   already had, so 9–10 AM on the 16th becomes 9–10 AM on the 17th.
   This needs the start the field held *before* the edit, which the
   change event no longer carries — hence remembering it. */
let previousStart = { timed: '', allDay: '' };

function rememberStartValues() {
    previousStart = {
        timed: document.getElementById('event-start-time').value,
        allDay: document.getElementById('event-start-date').value
    };
}

/* The times the modal opened on, so a save can tell "the user moved
   this" from "the user renamed it and left the time alone".

   `null` while adding, where there is nothing to leave alone and the
   API requires a start. `previousStart` above cannot serve here: it is
   deliberately rewritten by `shiftTimedEnd` as the user types, which
   is what keeps the end following the start. */
let originalTimes = null;

function rememberOriginalTimes() {
    originalTimes = {
        allDay: document.getElementById('event-all-day').checked,
        timedStart: document.getElementById('event-start-time').value,
        timedEnd: document.getElementById('event-end-time').value,
        dayStart: document.getElementById('event-start-date').value,
        dayEnd: document.getElementById('event-end-date').value
    };
}

function timesUntouched() {
    if (!originalTimes) return false;
    const allDay = document.getElementById('event-all-day').checked;
    if (allDay !== originalTimes.allDay) return false;
    return allDay
        ? document.getElementById('event-start-date').value === originalTimes.dayStart
            && document.getElementById('event-end-date').value === originalTimes.dayEnd
        : document.getElementById('event-start-time').value === originalTimes.timedStart
            && document.getElementById('event-end-time').value === originalTimes.timedEnd;
}

function shiftTimedEnd() {
    const startField = document.getElementById('event-start-time');
    const endField = document.getElementById('event-end-time');
    const oldStart = previousStart.timed;
    previousStart.timed = startField.value;
    if (!startField.value) return;

    const newStart = new Date(startField.value);
    const priorStart = oldStart ? new Date(oldStart) : null;
    const priorEnd = endField.value ? new Date(endField.value) : null;
    // An hour is the default the Add dialog offers; fall back to it
    // when there is no sane prior span to preserve.
    let duration = 60 * 60 * 1000;
    if (priorStart && priorEnd && priorEnd >= priorStart) {
        duration = priorEnd - priorStart;
    }
    endField.value = localDateTimeValue(new Date(newStart.getTime() + duration));
}

function shiftAllDayEnd() {
    const startField = document.getElementById('event-start-date');
    const endField = document.getElementById('event-end-date');
    const oldStart = previousStart.allDay;
    previousStart.allDay = startField.value;
    if (!startField.value) return;

    let span = 0;
    if (oldStart && endField.value) {
        const days = Math.round((parseIsoDate(endField.value) - parseIsoDate(oldStart)) / 86400000);
        if (days >= 0) span = days;
    }
    endField.value = isoDate(addDays(parseIsoDate(startField.value), span));
}

function localDateTimeValue(date) {
    const hours = String(date.getHours()).padStart(2, '0');
    const minutes = String(date.getMinutes()).padStart(2, '0');
    return `${isoDate(date)}T${hours}:${minutes}`;
}

/* A series asks which events a save or delete reaches only after Save
   or Delete is pressed, so the edit modal's buttons always say what
   they do. Nothing is chosen in advance and the confirm button waits
   for a choice: a preselected scope is how the wrong one gets picked,
   and there is no undo behind a delete. */
function openScopeModal(action) {
    scopeAction = action;
    const deleting = action === 'delete';
    document.getElementById('event-scope-modal-title').textContent =
        deleting ? 'Delete repeating event' : 'Save repeating event';
    const confirmButton = document.getElementById('btn-scope-confirm');
    confirmButton.textContent = deleting ? 'Delete' : 'Save';
    confirmButton.disabled = true;
    document.querySelectorAll('input[name="event-scope"]').forEach(input => {
        input.checked = false;
    });

    let help = '';
    if (deleting) {
        const occurrenceDate = document.getElementById('event-occurrence-date').value;
        help = occurrenceDate
            ? `"This occurrence" and "This and following" are measured from ${occurrenceDate}. Deleting cannot be undone.`
            : 'Deleting cannot be undone.';
    } else {
        const moved = editingEvent.overrides.filter(o => !o.cancelled).length;
        if (moved) help = `${moved} occurrence(s) have their own changes. "All events" keeps them.`;
    }
    document.getElementById('event-scope-modal-help').textContent = help;
    showModalOverlay('event-scope-modal-overlay');
}

/* The scope modal closes before the request goes out: on success the
   edit modal closes behind it, and on failure the edit modal is left
   open with the edits still in it, to fix and try again. */
function confirmScope() {
    const chosen = document.querySelector('input[name="event-scope"]:checked');
    if (!chosen) return;
    hideModalOverlay('event-scope-modal-overlay');
    if (scopeAction === 'delete') askDelete(chosen.value);
    else saveEvent(chosen.value);
}


function openAddEventModal(dateIso) {
    editingEvent = null;
    editingOccurrence = null;
    textOpened = null;
    duplicateRule = null;
    document.getElementById('event-own-group').style.display = 'none';
    document.getElementById('event-modal-title').textContent = 'Add Event';
    document.getElementById('event-history-link').hidden = true;
    document.getElementById('event-form').reset();
    document.getElementById('event-id').value = '';
    document.getElementById('event-occurrence-date').value = '';
    // `form.reset()` restores the markup's selected option, which for a
    // rebuilt select is whatever was last rendered — rebuild it so Add
    // opens on the placeholder rather than on the last event's owner.
    renderCalendarOptions();
    const calendarSelect = document.getElementById('event-calendar');
    calendarSelect.value = nativeCalendars.length === 1 ? String(nativeCalendars[0].id) : '';

    const day = dateIso || todayIso();
    document.getElementById('event-start-time').value = `${day}T09:00`;
    document.getElementById('event-end-time').value = `${day}T10:00`;
    document.getElementById('event-start-date').value = day;
    document.getElementById('event-end-date').value = day;

    applyRuleToForm(null, day);
    setAttendeesForm([]);
    // The only calendar is preselected rather than picked, and its owner
    // is checked the same way a pick would (#360).
    if (nativeCalendars.length === 1) checkCalendarOwner();
    setPackingForm([]);
    setRemindersForm([]);

    document.getElementById('btn-delete-event').style.display = 'none';
    rememberStartValues();
    toggleAllDayFields();
    // Nothing to leave alone when adding: the API needs a start.
    originalTimes = null;
    updateNotifyHelp();
    clearFormMessages('event-modal-overlay');
    showModalOverlay('event-modal-overlay');
}

/* Duplicate (#370): Add Event, filled in from what the detail view
   showed: the occurrence's own title, times, repeat rule, place, notes,
   calendar, people, reminders and packing lists. Nothing ties the new
   event to the original, and it saves as any add does.

   It is an add, so it opens with nothing to compare against: every
   "opened" baseline stays empty and everything copied is sent. Taking
   the copied values as the baseline, as an edit does, would make the
   reminders and packing lists read as unchanged and drop them. */
function openDuplicateEventModal(occurrence) {
    openAddEventModal(occurrence.start_date);

    document.getElementById('event-title').value = occurrence.title || '';
    document.getElementById('event-description').value = occurrence.description || '';
    document.getElementById('event-location').value = occurrence.location || '';

    document.getElementById('event-all-day').checked = occurrence.all_day;
    if (occurrence.all_day) {
        document.getElementById('event-start-date').value = occurrence.start_form;
        document.getElementById('event-end-date').value = occurrence.end_form;
    } else {
        document.getElementById('event-start-time').value = occurrence.start_form;
        document.getElementById('event-end-time').value = occurrence.end_form;
    }
    toggleAllDayFields();
    rememberStartValues();

    // The series' rule, against the copied start. A rule richer than the
    // controls opens as `Custom schedule`, which an add would otherwise
    // never send.
    duplicateRule = occurrence.rrule || null;
    applyRuleToForm(duplicateRule, occurrence.start_form.slice(0, 10));
    refreshRecurrencePreview();

    // Where this occurrence sits, when that is one of Rally's own
    // calendars; an external event's stays as Add Event leaves it.
    const calendarSelect = document.getElementById('event-calendar');
    const native = nativeCalendars.some(c => c.id === occurrence.calendar_id);
    if (native) calendarSelect.value = String(occurrence.calendar_id);

    if (occurrence.editable) {
        setAttendeesForm(occurrence.attendee_ids || []);
    } else {
        // An external event has no attendee ids, only its feed's owner.
        const owner = calendarOwners[occurrence.calendar_id];
        setAttendeesForm(owner ? [owner] : []);
        // The only Rally calendar, preselected, checks its owner too.
        if (calendarSelect.value) checkCalendarOwner();
    }

    setRemindersForm(remindersOf(occurrence));
    remindersOpened = [];
    // Each list by name and templates, without its key: a key is the
    // list's identity on the original event.
    setPackingForm(occurrencePackingLists(occurrence).map(({ key, ...list }) => list));
    packingOpened = [];

    updateNotifyHelp();
}

async function openEditEventModal(occurrence) {
    const response = await fetch(`/api/events/${occurrence.event_id}`);
    if (!response.ok) { fail('Could not load that event'); return; }
    editingEvent = await response.json();
    editingOccurrence = occurrence;

    document.getElementById('event-modal-title').textContent = 'Edit Event';
    // Every change to this event, from any source, on the Audit Log page.
    const historyLink = document.getElementById('event-history-link');
    historyLink.href = `/audit?entity_type=events&entity_id=${editingEvent.id}&include_reads=false`;
    historyLink.hidden = false;
    document.getElementById('event-id').value = editingEvent.id;
    document.getElementById('event-occurrence-date').value = occurrence.occurrence_date || '';
    /* The occurrence's own title, notes and location, not the series':
       reading the series here is what made a `This occurrence` save
       write the series' title over the occurrence's own (#362). */
    document.getElementById('event-title').value = occurrence.title ?? editingEvent.title;
    document.getElementById('event-description').value =
        occurrence.description ?? editingEvent.description ?? '';
    document.getElementById('event-location').value =
        occurrence.location ?? editingEvent.location ?? '';
    textOpened = textFields();
    /* An occurrence with changes of its own saves to itself alone: an
       edit for every event would miss it, since its own values win, and
       a time edit would move the whole series to its date (#362). */
    document.getElementById('event-own-group').style.display =
        ownChanges() ? '' : 'none';
    document.getElementById('event-all-day').checked = editingEvent.all_day;

    /* The occurrence's own values, not the series'. Reading the series
       here is what made every occurrence after the first open on the
       wrong date — and then sent that date back.

       An occurrence that names none falls back to the series, which is
       what "edit this event" rather than "edit this Tuesday" means.
       `start_form` is required on every occurrence the API returns, so
       in the page this only ever applies to a caller that built one by
       hand. */
    const startForm = occurrence.start_form ?? editingEvent.start;
    const endForm = occurrence.end_form ?? editingEvent.end;
    if (editingEvent.all_day) {
        document.getElementById('event-start-date').value = startForm;
        document.getElementById('event-end-date').value = endForm;
    } else {
        document.getElementById('event-start-time').value = startForm;
        document.getElementById('event-end-time').value = endForm;
    }
    rememberStartValues();

    // `rruleFor` reads the date half either way; slicing keeps the
    // stored rule and the live form value in the same shape.
    applyRuleToForm(editingEvent.rrule, editingEvent.start.slice(0, 10));
    // This occurrence's people, not the series' (#360).
    setAttendeesForm(occurrence.attendee_ids ?? editingEvent.attendee_ids, occurrence.attendees_own);

    /* Opens on where this occurrence actually sits, which is not always
       the series' calendar: an override may have moved this one date.
       `occurrence.calendar_id` already carries the resolved answer. */
    renderCalendarOptions();
    document.getElementById('event-calendar').value =
        String(occurrence.calendar_id || editingEvent.calendar_id || '');

    setPackingForm(occurrencePackingLists(occurrence));
    setRemindersForm(remindersOf(occurrence), occurrence.reminders_own);

    document.getElementById('btn-delete-event').style.display = '';

    toggleAllDayFields();
    // After the fields are populated and all-day has settled, so an
    // untouched form compares equal to what was actually shown.
    rememberOriginalTimes();
    updateNotifyHelp();
    clearFormMessages('event-modal-overlay');
    showModalOverlay('event-modal-overlay');
}

/* The UI speaks Rally's dialect; the API stores RFC 5545. The mapping
   is deliberately small — anything more expressive should be typed as
   an RRULE, not grown into a second recurrence vocabulary. */
function rruleFor(choice, startIso) {
    const day = parseIsoDate(startIso.slice(0, 10));
    const byday = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'][day.getDay()];
    switch (choice) {
        case 'daily': return 'FREQ=DAILY';
        case 'weekly': return `FREQ=WEEKLY;BYDAY=${byday}`;
        case 'biweekly': return `FREQ=WEEKLY;INTERVAL=2;BYDAY=${byday}`;
        case 'monthly': return `FREQ=MONTHLY;BYMONTHDAY=${day.getDate()}`;
        case 'yearly': return 'FREQ=YEARLY';
        default: return null;
    }
}

/* The note only belongs on screen while `other` is actually selected —
   once somebody picks a real choice, the rule it describes is gone. */
function updateRepeatHelp() {
    const isOther = document.getElementById('event-repeat').value === 'other';
    document.getElementById('event-repeat-help').style.display = isOther ? '' : 'none';
}

/* The cadence half of a rule: every part except the bound, normalized so
   two rules that say the same thing compare equal regardless of the
   order they were written in. `UNTIL`/`COUNT` are excluded because they
   answer "until when", not "how often" — a weekly series that stops in
   December is still weekly, and the form has no control for the bound. */
function cadenceParts(rrule) {
    if (!rrule) return '';
    return rrule.toUpperCase().split(';')
        .map(part => part.trim())
        .filter(part => part && !part.startsWith('UNTIL=') && !part.startsWith('COUNT='))
        .sort()
        .join(';');
}

function sameCadence(a, b) {
    return cadenceParts(a) === cadenceParts(b);
}

// Everything the custom controls can build. A rule using anything else
// — BYSETPOS, BYMONTH, BYWEEKNO — is beyond the form and stays read-only.
const CUSTOM_RULE_PARTS = new Set(['FREQ', 'INTERVAL', 'BYDAY', 'BYMONTHDAY', 'UNTIL', 'COUNT']);
/* Week order, Sunday first — the order the calendar grid, the weekday
   picker and the read-back sentence all use. `rruleFor` builds the same
   order off `Date.getDay()`, where 0 is Sunday. */
const WEEKDAY_CODES = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'];

function ruleParts(rrule) {
    const out = {};
    for (const chunk of (rrule || '').toUpperCase().replace(/^RRULE:/, '').split(';')) {
        const [name, ...rest] = chunk.split('=');
        if (name.trim()) out[name.trim()] = rest.join('=').trim();
    }
    return out;
}

/* Every part, sorted — the bound included this time. The `Ends` control
   owns the bound now, so a rule differing only by its end date is a real
   edit rather than something to preserve behind the form's back. */
function normalizeRule(rrule) {
    if (!rrule) return '';
    return rrule.toUpperCase().replace(/^RRULE:/, '').split(';')
        .map(part => part.trim()).filter(Boolean).sort().join(';');
}

/* RFC 5545 requires `UNTIL` to match `DTSTART`'s value type: a bare date
   for an all-day event, a UTC instant otherwise. `_until_value` applies
   the same rule server-side, and end-of-day is what makes the chosen day
   inclusive, as the field says it is. */
function untilPart(dateIso, allDay) {
    const day = (dateIso || '').replaceAll('-', '');
    if (!/^\d{8}$/.test(day)) return '';
    return allDay ? `UNTIL=${day}` : `UNTIL=${day}T235959Z`;
}

function endsMode() {
    const checked = document.querySelector('input[name="event-ends"]:checked');
    return checked ? checked.value : 'never';
}

function endsPart(allDay) {
    const mode = endsMode();
    if (mode === 'until') {
        return untilPart(document.getElementById('event-ends-until').value, allDay);
    }
    if (mode === 'count') {
        const times = parseInt(document.getElementById('event-ends-count').value, 10);
        return times > 0 ? `COUNT=${times}` : '';
    }
    return '';
}

/* The custom controls as a cadence, or null when they do not describe one
   — an unchecked weekly rule has no days, and a rule with no days is not
   a rule. Returning null keeps that state out of the payload entirely
   rather than saving something the user did not mean. */
function customCadence() {
    const freq = document.getElementById('event-custom-freq').value;
    const raw = parseInt(document.getElementById('event-custom-interval').value, 10);
    const interval = raw > 0 ? raw : 1;
    const every = interval > 1 ? `;INTERVAL=${interval}` : '';

    if (freq === 'daily') {
        // `BYDAY` on a daily rule is how "every weekday" is written, and
        // an interval cannot ride along with it: RRULE has no way to say
        // "every third weekday", so the control forces the interval to 1.
        if (document.getElementById('event-custom-weekdays-only').checked) {
            return 'FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR';
        }
        return `FREQ=DAILY${every}`;
    }
    if (freq === 'weekly') {
        const days = [...document.querySelectorAll('#event-custom-weekdays input:checked')]
            .map(input => input.value);
        if (!days.length) return null;
        // Written in week order rather than click order, so the same
        // selection always compiles to the same string.
        days.sort((a, b) => WEEKDAY_CODES.indexOf(a) - WEEKDAY_CODES.indexOf(b));
        return `FREQ=WEEKLY${every};BYDAY=${days.join(',')}`;
    }
    if (freq === 'monthly') {
        const mode = document.querySelector('input[name="event-custom-monthly-mode"]:checked');
        if (mode && mode.value === 'weekday') {
            const ordinal = document.getElementById('event-custom-ordinal').value;
            const weekday = document.getElementById('event-custom-weekday').value;
            return `FREQ=MONTHLY${every};BYDAY=${ordinal}${weekday}`;
        }
        const day = document.getElementById('event-custom-monthly-day').value;
        return `FREQ=MONTHLY${every};BYMONTHDAY=${day}`;
    }
    if (freq === 'yearly') return `FREQ=YEARLY${every}`;
    return null;
}

/* A complete rule from whatever the Repeats row is showing. */
function compileRepeat(choice, startIso, allDay) {
    const cadence = choice === 'custom' ? customCadence() : rruleFor(choice, startIso);
    if (!cadence) return null;
    const bound = endsPart(allDay);
    return bound ? `${cadence};${bound}` : cadence;
}

/* A stored rule as custom-control values, or null when the controls
   cannot hold it. This is what decides `custom` against `other`. */
function customFromRrule(rrule) {
    const parts = ruleParts(rrule);
    if (Object.keys(parts).some(name => !CUSTOM_RULE_PARTS.has(name))) return null;

    const freq = (parts.FREQ || '').toLowerCase();
    if (!['daily', 'weekly', 'monthly', 'yearly'].includes(freq)) return null;
    const interval = parts.INTERVAL ? parseInt(parts.INTERVAL, 10) : 1;
    if (!(interval > 0)) return null;
    const byday = parts.BYDAY ? parts.BYDAY.split(',').map(day => day.trim()) : [];

    if (freq === 'daily') {
        if (!byday.length) return { freq, interval, weekdaysOnly: false };
        const chosen = new Set(byday);
        const isWeekdays = chosen.size === 5
            && ['MO', 'TU', 'WE', 'TH', 'FR'].every(day => chosen.has(day));
        // A partial weekday set on a daily rule is legal but not
        // something these controls can build, so it stays read-only.
        return isWeekdays && interval === 1
            ? { freq, interval: 1, weekdaysOnly: true }
            : null;
    }
    if (freq === 'weekly') {
        if (!byday.length || byday.some(day => !WEEKDAY_CODES.includes(day))) return null;
        return { freq, interval, weekdays: byday };
    }
    if (freq === 'monthly') {
        if (parts.BYMONTHDAY && !byday.length) {
            const day = parseInt(parts.BYMONTHDAY, 10);
            if (!((day >= 1 && day <= 31) || day === -1)) return null;
            return { freq, interval, monthlyMode: 'day', monthDay: String(day) };
        }
        if (byday.length === 1 && !parts.BYMONTHDAY) {
            const match = /^(-?\d+)(MO|TU|WE|TH|FR|SA|SU)$/.exec(byday[0]);
            if (!match) return null;
            const ordinal = parseInt(match[1], 10);
            if (![1, 2, 3, 4, -1].includes(ordinal)) return null;
            return {
                freq, interval, monthlyMode: 'weekday',
                ordinal: String(ordinal), weekday: match[2]
            };
        }
        return null;
    }
    // Yearly takes an interval and nothing else.
    return byday.length || parts.BYMONTHDAY ? null : { freq, interval };
}

/* Which choice a stored rule came from — a comparison against what each
   choice compiles to, never a prefix test. `FREQ=WEEKLY;BYDAY=TU,TH`
   starts with `FREQ=WEEKLY` but is not "Weekly on this day", and
   answering that it is, is how a rule gets narrowed on the next save. */
function repeatFromRrule(rrule, startIso) {
    if (!rrule) return '';
    for (const choice of ['daily', 'weekly', 'biweekly', 'monthly', 'yearly']) {
        if (sameCadence(rrule, rruleFor(choice, startIso))) return choice;
    }
    return customFromRrule(rrule) ? 'custom' : 'other';
}

/* What to send for `rrule`, as a zero- or one-entry object spread into
   the payload. Omitting the key is meaningful: `EventUpdate` defaults it
   to `UNSET`, which tells the API to leave the stored rule alone, so the
   form only speaks about recurrence when the user actually changed it. */
function rruleChange(choice, startIso, allDay) {
    // `other` names the stored rule rather than building one, so choosing
    // it can only mean "leave it". The option is only in the select for
    // such a rule, but relying on that to hold would make a cleared
    // recurrence the failure mode.
    if (choice === 'other') return !editingEvent && duplicateRule ? { rrule: duplicateRule } : {};
    const compiled = compileRepeat(choice, startIso, allDay);
    if (!editingEvent) return { rrule: compiled };
    if (normalizeRule(compiled) === normalizeRule(editingEvent.rrule)) return {};
    return { rrule: compiled };
}

// --- Showing the right controls ------------------------------------

/* Populate the day-of-month select once. `Last day` is a first-class
   entry, not a synonym for 31: `BYMONTHDAY=31` *skips* the five months
   without a 31st, while `-1` lands on the end of every month. Rent and
   meter readings mean the latter and there is no other way to say it. */
(function initMonthlyDays() {
    const select = document.getElementById('event-custom-monthly-day');
    for (let day = 1; day <= 31; day++) {
        select.add(new Option(String(day), String(day)));
    }
    select.add(new Option('Last day', '-1'));
})();

function updateCustomGroups() {
    const freq = document.getElementById('event-custom-freq').value;
    const weekdaysOnly = document.getElementById('event-custom-weekdays-only');
    document.getElementById('event-custom-weekdays-only-group').style.display =
        freq === 'daily' ? '' : 'none';
    document.getElementById('event-custom-weekly-group').style.display =
        freq === 'weekly' ? '' : 'none';
    document.getElementById('event-custom-monthly-group').style.display =
        freq === 'monthly' ? '' : 'none';
    if (freq !== 'daily') weekdaysOnly.checked = false;

    // "Every weekday" has no interval to offer, so the field is disabled
    // and pinned rather than silently ignored.
    const interval = document.getElementById('event-custom-interval');
    const pinned = freq === 'daily' && weekdaysOnly.checked;
    if (pinned) interval.value = '1';
    interval.disabled = pinned;

    const mode = document.querySelector('input[name="event-custom-monthly-mode"]:checked');
    const byDay = !mode || mode.value === 'day';
    document.getElementById('event-custom-monthly-day-group').style.display =
        byDay ? '' : 'none';
    document.getElementById('event-custom-monthly-weekday-group').style.display =
        byDay ? 'none' : '';

    // 29, 30 and 31 do not exist in every month, and RRULE skips rather
    // than clamps. Say so where the choice is made.
    const chosenDay = parseInt(document.getElementById('event-custom-monthly-day').value, 10);
    document.getElementById('event-custom-monthly-day-hint').style.display =
        byDay && chosenDay >= 29 ? '' : 'none';
}

function updateEndsGroups() {
    const mode = endsMode();
    document.getElementById('event-ends-until-group').style.display =
        mode === 'until' ? '' : 'none';
    document.getElementById('event-ends-count-group').style.display =
        mode === 'count' ? '' : 'none';
}

/* `Ends` belongs to any repeating event, not only a custom one — a bound
   is orthogonal to a cadence, and hiding it behind `Custom` would push
   people into `Custom` purely to get an end date. */
function updateRepeatGroups() {
    const choice = document.getElementById('event-repeat').value;
    document.getElementById('event-custom-group').style.display =
        choice === 'custom' ? '' : 'none';
    document.getElementById('event-ends-group').style.display =
        choice && choice !== 'other' ? '' : 'none';
    updateRepeatHelp();
    if (choice === 'custom') updateCustomGroups();
    updateEndsGroups();
    refreshRecurrencePreview();
}

// --- Reading a stored rule into the controls -------------------------

function applyCustomToForm(spec) {
    document.getElementById('event-custom-freq').value = spec.freq;
    document.getElementById('event-custom-interval').value = String(spec.interval);
    document.getElementById('event-custom-weekdays-only').checked = Boolean(spec.weekdaysOnly);
    document.querySelectorAll('#event-custom-weekdays input').forEach(input => {
        input.checked = Boolean(spec.weekdays && spec.weekdays.includes(input.value));
    });
    if (spec.monthlyMode) {
        const radio = document.querySelector(
            `input[name="event-custom-monthly-mode"][value="${spec.monthlyMode}"]`);
        if (radio) radio.checked = true;
    }
    if (spec.monthDay) document.getElementById('event-custom-monthly-day').value = spec.monthDay;
    if (spec.ordinal) document.getElementById('event-custom-ordinal').value = spec.ordinal;
    if (spec.weekday) document.getElementById('event-custom-weekday').value = spec.weekday;
}

function applyEndsToForm(rrule) {
    const parts = ruleParts(rrule);
    let mode = 'never';
    if (parts.UNTIL) {
        mode = 'until';
        const day = parts.UNTIL.slice(0, 8);
        document.getElementById('event-ends-until').value =
            /^\d{8}$/.test(day) ? `${day.slice(0, 4)}-${day.slice(4, 6)}-${day.slice(6, 8)}` : '';
    } else if (parts.COUNT) {
        mode = 'count';
        document.getElementById('event-ends-count').value = parts.COUNT;
    }
    const radio = document.querySelector(`input[name="event-ends"][value="${mode}"]`);
    if (radio) radio.checked = true;
}

/* Set the whole Repeats row from a stored rule: the choice, the custom
   controls behind it, and the bound. Defaults first, so a rule that says
   nothing about a control leaves it in a known state rather than showing
   whatever the last event happened to put there. */
/* `Custom schedule` is in the select only while the open event's stored
   rule needs it, where it is the current choice and choosing it again
   means "leave the rule alone". Detached rather than `hidden` for the
   reason VIEW_ONLY_OPTIONS gives: Safari, on a Mac as on a phone,
   ignores `hidden` on an <option>, so a hidden entry was still offered
   on every new event. Captured once, before the first detach. */
const OTHER_REPEAT_OPTION = document.querySelector('#event-repeat option[value="other"]');
OTHER_REPEAT_OPTION.remove();

function applyRuleToForm(rrule, startIso) {
    document.querySelectorAll('#event-custom-weekdays input').forEach(i => { i.checked = false; });
    document.getElementById('event-custom-freq').value = 'daily';
    document.getElementById('event-custom-interval').value = '1';
    document.getElementById('event-custom-interval').disabled = false;
    document.getElementById('event-custom-weekdays-only').checked = false;
    document.querySelector('input[name="event-custom-monthly-mode"][value="day"]').checked = true;
    document.getElementById('event-custom-monthly-day').value = '1';
    document.getElementById('event-custom-ordinal').value = '1';
    document.getElementById('event-custom-weekday').value = 'MO';
    document.querySelector('input[name="event-ends"][value="never"]').checked = true;
    document.getElementById('event-ends-until').value = '';
    document.getElementById('event-ends-count').value = '10';

    const choice = repeatFromRrule(rrule, startIso);
    const repeatSelect = document.getElementById('event-repeat');
    if (choice === 'other') repeatSelect.appendChild(OTHER_REPEAT_OPTION);
    else OTHER_REPEAT_OPTION.remove();
    repeatSelect.value = choice;
    if (choice === 'custom') applyCustomToForm(customFromRrule(rrule));
    if (choice && choice !== 'other') applyEndsToForm(rrule);
    updateRepeatGroups();
    return choice;
}

// --- The read-back ---------------------------------------------------

/* The sentence under the controls, in the vocabulary the notices use.
   It comes from the server because `describe_recurrence` is the only
   thing that knows the vocabulary, and a second copy in JavaScript is
   how the two drift — the same reasoning as the recurring-task preview.
   Debounced, because the interval field fires on every keystroke. */
let previewTimer = null;
let previewSequence = 0;

function refreshRecurrencePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(runRecurrencePreview, 150);
}

async function runRecurrencePreview() {
    const box = document.getElementById('event-recurrence-preview');
    const choice = document.getElementById('event-repeat').value;
    if (!choice || choice === 'other') { box.textContent = ''; return; }

    const allDay = document.getElementById('event-all-day').checked;
    const start = allDay
        ? document.getElementById('event-start-date').value
        : document.getElementById('event-start-time').value;
    const rrule = compileRepeat(choice, start, allDay);
    if (!rrule) {
        box.textContent = choice === 'custom'
            ? 'Pick at least one day for this to repeat on.'
            : '';
        return;
    }
    /* Say it here rather than letting the save bounce off the API. The
       two dates are independent fields, so the contradiction is easy to
       reach and impossible to see in the result — the series would draw
       the first occurrence and nothing else. */
    const endsOn = endsMode() === 'until' && document.getElementById('event-ends-until').value;
    if (endsOn && start && endsOn < start.slice(0, 10)) {
        box.textContent = 'This ends before the event starts, so it would never repeat.';
        return;
    }

    const ticket = ++previewSequence;
    try {
        const response = await fetch('/api/events/describe-recurrence', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ rrule })
        });
        if (!response.ok) throw new Error('describe failed');
        const { description } = await response.json();
        // A slower earlier request must not overwrite a newer answer.
        if (ticket !== previewSequence) return;
        box.textContent = description ? `Repeats ${description}.` : '';
    } catch {
        if (ticket === previewSequence) box.textContent = '';
    }
}

function textFields() {
    return {
        title: document.getElementById('event-title').value.trim(),
        description: document.getElementById('event-description').value.trim() || null,
        location: document.getElementById('event-location').value.trim() || null,
    };
}

/* The title, notes and location a save sends: all three for a new event,
   and for an edit only those changed from what the form opened on, so a
   save that left them alone never writes them onto an occurrence. */
function textChange() {
    const now = textFields();
    if (!textOpened) return now;
    return Object.fromEntries(Object.entries(now).filter(([key, value]) => value !== textOpened[key]));
}

/* Whether the occurrence being edited holds anything differently from
   its series. Such an occurrence is saved as `This occurrence`, with no
   scope question (#362). */
function ownChanges() {
    return Boolean(editingEvent && editingEvent.rrule && editingOccurrence
        && (editingOccurrence.changed || []).length);
}

function formPayload() {
    const allDay = document.getElementById('event-all-day').checked;
    const start = allDay
        ? document.getElementById('event-start-date').value
        : document.getElementById('event-start-time').value;
    const end = allDay
        ? document.getElementById('event-end-date').value
        : document.getElementById('event-end-time').value;
    return {
        ...textChange(),
        all_day: allDay,
        start,
        end,
        ...rruleChange(document.getElementById('event-repeat').value, start, allDay),
        ...remindersChange(),
        ...attendeesChange(),
        calendar_id: Number(document.getElementById('event-calendar').value) || null,
        ...packingChange()
    };
}

/* Packing lists travel only when they changed, the habit `rruleChange()`
   keeps: a title-only edit at `This occurrence` must write no
   occurrence lists. These are the occurrence's lists as the form shows
   them; `saveEvent()` turns them into the series' for a series scope. */
function packingChange() {
    return sameLists(packingChosen, packingOpened)
        ? {}
        : { packing_lists: packingChosen.map(packingAsSent) };
}

/* `All events` and `This and following` change the series, and the form
   shows one occurrence. Apply what the form added and removed to the
   series' own lists, so Tuesday's extra gym bag does not become every
   day's because the series was edited from Tuesday. */
function seriesPackingLists() {
    const series = (editingEvent.packing_lists || []).map(p => ({
        key: p.key, name: p.name, template_ids: p.packing_list_template_ids || [],
    }));
    const opened = new Set(packingOpened.map(packingKey));
    const chosen = new Set(packingChosen.map(packingKey));
    const added = packingChosen.filter(list => !opened.has(packingKey(list)));
    const removed = new Set(packingOpened.filter(list => !chosen.has(packingKey(list))).map(packingKey));
    const inSeries = new Set(series.map(packingKey));
    return [
        ...series.filter(list => !removed.has(packingKey(list))),
        ...added.filter(list => !inSeries.has(packingKey(list))),
    ].map(packingAsSent);
}

/* Run before the scope modal opens, so nobody picks which events a
   change reaches and is then sent back to fix a field. The Save button
   submits the form, so `required` has already run by the time this
   does; these are the checks `required` cannot make. */
function eventFormReady(payload, scope) {
    clearFormMessage('event-form-message');
    if (refuseBlankTitle()) return false;
    if (!payload.start) {
        showFormMessage(startMessageId(), 'Date is a required field.');
        return false;
    }
    if (nativeCalendars.length && refuseNoCalendar()) return false;
    if (refuseNoAttendees(checkedAttendeeIds())) return false;
    if (refuseReminders()) return false;
    // A new list needs a name, or a template to be named after.
    const unnamed = packingChosen.findIndex(list => list.composing && !list.name.trim() && !list.template_ids.length);
    if (unnamed >= 0) {
        showFormMessage('event-packing-message', 'Give the new packing list a name, or include a template.');
        const field = document.getElementById(`event-packing-name-${unnamed}`);
        if (field) field.focus();
        return false;
    }
    /* A one-time event, or one occurrence, moved before today while it
       has packing lists. The API refuses this for every scope; this is
       the early answer where the page can see it. */
    const onePlace = !editingEvent || !editingEvent.rrule || scope === 'this';
    const hasLists = editingOccurrence && (editingOccurrence.packing_lists || []).length > 0;
    if (editingEvent && onePlace && hasLists && !timesUntouched()
        && payload.start.slice(0, 10) < todayIso()) {
        showFormMessage(startMessageId(),
            'This event has packing lists. Remove them before moving it to a day that has passed.');
        return false;
    }
    /* A list added to a one-time event, or one occurrence, whose first
       day has passed (#290, #281): the API's rule. The API refuses it
       for every scope, a whole series included; this is the early
       answer where the page can see it. */
    const repeats = editingEvent ? editingEvent.rrule : payload.rrule;
    const opened = new Set(packingOpened.map(packingKey));
    const added = packingChosen.filter(list => !opened.has(packingKey(list)));
    const landsOn = payload.start.slice(0, 10);
    if ((!repeats || scope === 'this') && added.length && landsOn < todayIso()) {
        showFormMessage('event-packing-message',
            "This event has already passed, so a packing list can't be added to it.");
        return false;
    }
    return true;
}

/* The server's sentence with each list's name in bold. Names arrive in
   straight double quotes, so they are found after escaping. */
function boldNames(text) {
    // escapeHtml() writes each " as &quot;, so the names are found by that.
    return escapeHtml(text).replace(/&quot;((?:(?!&quot;).)+)&quot;/g, '"<strong>$1</strong>"');
}

/* Lists this would take off days nobody else uses (#313): whether
   they stay there as ordinary lists or go. The server words it;
   resolves to "keep", "remove", or false on Cancel. */
function askRelease(detail, { title, confirmLabel, lead = '' }) {
    return confirmModal({
        title,
        messageHtml: lead + boldNames(detail.message),
        confirmLabel,
        choices: [
            { value: 'keep', labelHtml: boldNames(detail.keep_label) },
            { value: 'remove', labelHtml: boldNames(detail.remove_label) },
        ],
    });
}

function releaseTitle(releases) {
    const names = new Set(releases.map(r => r.name));
    return names.size === 1 ? 'Remove packing list' : 'Remove packing lists';
}

async function saveEvent(scope, adopt = false, release = null) {
    const payload = formPayload();
    if (!eventFormReady(payload, scope)) return;
    if (editingEvent && scope !== 'this' && payload.packing_lists) {
        payload.packing_lists = seriesPackingLists();
    }
    if (editingEvent && scope !== 'this' && payload.reminders) {
        payload.reminders = seriesReminders();
    }
    if (editingEvent && scope !== 'this' && payload.attendee_ids) {
        payload.attendee_ids = seriesAttendees();
        // Taking off the series' last person from an occurrence that had
        // its own list: still nobody on the series.
        if (refuseNoAttendees(payload.attendee_ids)) return;
    }

    /* An edit that did not touch the times says nothing about them, so
       the request carries no `start`/`end` and the API's "leave alone"
       path applies. Sending them regardless is what made a title-only
       edit move an occurrence: `Only this event` wrote the form's date
       onto the override, and `This and future` started the tail series
       there instead of at the split, duplicating the overlap. Validated
       above first — the guard is about the form, not the payload. */
    if (editingEvent && timesUntouched()) {
        delete payload.start;
        delete payload.end;
    }

    // A new event can be asked the same question an edit can: a list
    // it brings may land on a day its template is already on (#291).
    let url = adopt ? '/api/events?adopt=true' : '/api/events';
    let method = 'POST';
    if (editingEvent) {
        const params = new URLSearchParams({ scope: scope || 'all' });
        const occurrenceDate = document.getElementById('event-occurrence-date').value;
        if (scope && scope !== 'all' && occurrenceDate) params.set('occurrence_date', occurrenceDate);
        if (adopt) params.set('adopt', 'true');
        if (release) params.set('release', release);
        url = `/api/events/${editingEvent.id}?${params.toString()}`;
        method = 'PUT';
    }

    const response = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        /* The save would put a list on a date its template is already
           on. Nothing was saved; asked first, it goes ahead and the
           event uses the list already there. Cancel leaves the form as
           it was, like any failed save. */
        /* The save would take a list off a day nobody else uses: keep
           it there or let it go. A join the same save makes is in the
           same question, so answering goes ahead with both. */
        if (response.status === 409 && detail.detail && detail.detail.releases) {
            const joins = detail.detail.adopts.length > 0;
            const answer = await askRelease(detail.detail, {
                title: joins ? 'Save event' : releaseTitle(detail.detail.releases),
                confirmLabel: 'Save',
            });
            if (answer) saveEvent(scope, adopt || joins, answer);
            return;
        }
        if (response.status === 409 && detail.detail && detail.detail.adopts) {
            // A list only added (no `from_date`) moves nothing: the
            // event simply uses the one already there.
            const moves = detail.detail.adopts.some(a => a.from_date !== null);
            const confirmed = await confirmModal({
                title: moves ? 'Move event' : 'Use packing list',
                // The server's own sentence, with each list's name in bold.
                messageHtml: boldNames(detail.detail.message),
                confirmLabel: 'Continue',
            });
            if (confirmed) saveEvent(scope, true, release);
            return;
        }
        // A refusal the API explains (a 422 with words) reads above the
        // buttons, with the form kept open. Anything else is a failure.
        if (response.status === 422 && typeof detail.detail === 'string') {
            showFormMessage('event-form-message', detail.detail);
        } else {
            fail('Failed to save the event');
        }
        return;
    }
    /* An add, or an edit that sent a start (one that left the times
       alone sent none, above), lands on the event: the person sees it
       where it went (#348). Anything else reloads in place. */
    const saved = await response.json();
    const adding = !editingEvent;
    // An edit sends its title only when it changed, and the page's
    // announcement names the event either way.
    const named = { ...payload, title: payload.title ?? document.getElementById('event-title').value.trim() };
    closeEventModal();
    fetchPackingTemplates();
    eventModalHooks.saved(saved, named, adding);
}


/* How a page announces a save that added or moved an event (#348, #368):
   `Added Dentist on Tuesday, December 8.` or `Moved Dentist to Wednesday,
   December 9 at 3:00 PM.` (the date alone for an all-day event). `dateIso`
   and `time` are the start the form sent. */
function savedEventMessage(payload, dateIso, time, adding) {
    const date = formatDate(dateIso, {
        weekday: true, month: 'long', year: 'unlessThisYear', today: todayIso(),
    });
    if (adding) return `Added ${payload.title} on ${date}.`;
    if (payload.all_day || !time) return `Moved ${payload.title} to ${date}.`;
    const [hours, minutes] = time.split(':').map(Number);
    const at = formatTime(new Date(2000, 0, 1, hours, minutes));
    return `Moved ${payload.title} to ${date} at ${at}.`;
}

function deleteParams(scope) {
    const params = new URLSearchParams({ scope });
    const occurrenceDate = document.getElementById('event-occurrence-date').value;
    if (scope !== 'all' && occurrenceDate) params.set('occurrence_date', occurrenceDate);
    return params;
}

/* Asked once the scope is known (a one-time event's is "all"). The
   server says which packing lists the delete would take off days
   nobody else uses (#313); with any, the question offers keeping
   them. With none, a one-time event still asks, and a series has been
   asked already by the scope modal. */
async function askDelete(scope) {
    if (!editingEvent) return;
    const params = deleteParams(scope);
    const response = await fetch(
        `/api/events/${editingEvent.id}/delete-question?${params.toString()}`);
    if (!response.ok) { fail('Failed to delete the event'); return; }
    const question = await response.json();
    const lead = `Delete <strong>${escapeHtml(editingEvent.title)}</strong>? `;
    if (question.releases.length) {
        const answer = await askRelease(question, {
            title: 'Delete event', confirmLabel: 'Delete', lead,
        });
        if (answer) deleteEvent(scope, answer);
        return;
    }
    if (!editingEvent.rrule) {
        const confirmed = await confirmModal({
            title: 'Delete event', messageHtml: lead.trim(), confirmLabel: 'Delete',
        });
        if (!confirmed) return;
    }
    deleteEvent(scope);
}

async function deleteEvent(scope, release = null) {
    if (!editingEvent) return;
    const params = deleteParams(scope);
    if (release) params.set('release', release);
    const response = await fetch(`/api/events/${editingEvent.id}?${params.toString()}`, { method: 'DELETE' });
    // Something changed between the question and the answer: ask again.
    if (response.status === 409) { askDelete(scope); return; }
    if (!response.ok) { fail('Failed to delete the event'); return; }
    closeEventModal();
    eventModalHooks.changed();
}

function closeEventModal() {
    hideModalOverlay('event-scope-modal-overlay');
    hideModalOverlay('event-modal-overlay');
    editingEvent = null;
    editingOccurrence = null;
    textOpened = null;
}

// --- Detail: an occurrence read, Notify attendees and Duplicate


const CHANGED_MARK = ' <span class="item-mark">(changed)</span>';

/* A detail row whose value is text: escaped (numbers become links), and
   followed by the `(changed)` mark when it has one, which makes it
   markup. */
function markedRow(key, label, text, markHtml) {
    return markHtml ? [key, label, escapeHtmlWithPhoneLinks(text) + markHtml, true] : [key, label, text];
}

/* The mark at the end of a block of markup: inside its last paragraph,
   so it reads after the words rather than on a line of its own. */
function markLast(html, markHtml) {
    if (!markHtml) return html;
    return html.endsWith('</p>') ? html.slice(0, -4) + markHtml + '</p>' : html + markHtml;
}

function openDetail(occurrence) {
    detailOccurrence = occurrence;
    /* What this occurrence holds differently from its series (#362):
       each such row says `(changed)`, and Reset can put it back. */
    const changed = new Set(occurrence.changed || []);
    const mark = (part) => changed.has(part) ? CHANGED_MARK : '';
    document.getElementById('detail-modal-title').innerHTML =
        escapeHtml(occurrence.title) + mark('title');
    document.getElementById('detail-notify-result').innerHTML = '';

    /* Each row carries a stable key as well as its label. The key is
       what the row *is*; the label is display copy that will be
       reworded eventually, and an id derived from it would move when it
       was. The key becomes `detail-row-<key>` / `detail-value-<key>`,
       which is how a test names one row without matching on its text. */
    const rows = [
        /* Dates and lead times are worded by the server
           (`rally.utils.display`), never here, so the rule exists once
           and matches the notices. */
        markedRow('when', 'When', occurrence.when_display, mark('when')),
    ];
    /* A connection's booking says so first: whether it still needs
       confirming, and that its title, notes and contact are the
       caller's words rather than the family's. */
    if (occurrence.booked_by_connection) {
        rows.unshift(['booking', 'Booking', occurrence.pending_confirmation
            ? '◌ Pending — requested through a connection, not yet reviewed. Confirm it, or edit or delete it.'
            : 'Confirmed — requested through a connection.']);
        const contact = [occurrence.contact_name, occurrence.contact_phone].filter(Boolean).join(', ');
        rows.push(['contact', 'Contact', contact || '—']);
    }
    /* "Is this the one Tuesday or every Tuesday?" is asked here, and
       until now could only be answered by opening the edit form. Every
       source names its cadence: a CalDAV server expands its own
       recurrences, so Rally asks it a second time for the unexpanded
       rule. The fallback is for the rare case where that request is
       refused — say "repeats, schedule unknown" rather than omitting
       the row, which would claim a one-off. */
    if (occurrence.recurrence_text) {
        /* `describe_recurrence` returns a lowercase fragment because it
           is embedded mid-sentence elsewhere ("This event repeats …").
           Here it is a value beside a label rather than a sentence, so
           it opens in upper case. */
        /* A moved occurrence no longer keeps that cadence, so the row
           says where it moved from, the date worded by the server. */
        const moved = occurrence.moved_from_display
            ? ` · moved from ${occurrence.moved_from_display}` : '';
        rows.push(['repeats', 'Repeats', sentenceCase(occurrence.recurrence_text) + moved]);
    } else if (occurrence.recurring) {
        rows.push(['repeats', 'Repeats', 'Yes — Rally could not read the schedule.']);
    }
    const who = occurrence.attendees.length ? occurrence.attendees.join(', ') : (occurrence.member || 'Nobody in particular');
    rows.push(markedRow('where', 'Where', occurrence.location || '—', mark('where')));
    rows.push(markedRow('who', 'Who', who, mark('who')));
    /* Each list links to the Packing Lists page. Built as markup, so
       each name is escaped here. An occurrence that left out every list
       still has the row, to say so. */
    const packing = occurrence.packing_lists || [];
    if (packing.length || changed.has('packing_lists')) {
        rows.push(['packing-lists', 'Packing lists', (packing.length
            ? packing
                .map(p => `<a class="inline-link" href="/packing-lists">${escapeHtml(p.name)}</a>`)
                .join(', ')
            : '—') + mark('packing_lists'), true]);
    }
    rows.push(
        markedRow('calendar', 'Calendar', occurrence.calendar_label || occurrence.source,
            mark('calendar')),
        /* Notes arrives as markup: the server has already turned the
           description into paragraphs, line breaks and links (see
           `rally.rich_text`), so it is inserted as it is rather than
           escaped, with the mark in its last paragraph. */
        ['notes', 'Notes', markLast(occurrence.description_html || '—', mark('notes')), true]
    );
    /* Each label is the server's. An occurrence that dropped every
       reminder still has the row, to say so. */
    const reminders = occurrence.reminders_display || [];
    if (reminders.length || changed.has('reminders')) {
        rows.push(markedRow('reminders', 'Reminders',
            reminders.length ? reminders.join(' · ') : '—', mark('reminders')));
    }
    if (!occurrence.editable) {
        // Answering "why can't I change this?" on the screen where it
        // is asked, rather than by disabling a control silently.
        rows.push(['readonly', 'Read-only', 'This event lives on an external calendar Rally can only read.']);
    }

    document.getElementById('detail-body').innerHTML = rows
        .map(([key, label, value, isHtml]) => {
            const cell = isHtml
                ? `<div class="event-detail-value rich-text" id="detail-value-${key}">${value}</div>`
                : `<span class="event-detail-value" id="detail-value-${key}">${escapeHtmlWithPhoneLinks(value)}</span>`;
            return `<div class="event-detail-row" id="detail-row-${key}"><span class="event-detail-label">${label}</span>${cell}</div>`;
        })
        .join('');
    // A number in the notes was a link before they were formatted, and
    // still is: the escaped-text helper cannot run on markup, so this
    // wraps the numbers where they stand.
    linkPhoneNumbers(document.getElementById('detail-value-notes'));

    document.getElementById('btn-detail-edit').style.display = occurrence.editable ? '' : 'none';
    document.getElementById('btn-detail-reset').style.display =
        occurrence.editable && occurrence.recurring && occurrence.event_id && changed.size
            ? '' : 'none';
    document.getElementById('btn-confirm-booking').style.display =
        occurrence.pending_confirmation && occurrence.event_id ? '' : 'none';
    /* In the ⋯ menu, left out rather than disabled when there is
       nobody Rally could notify (#370). Duplicate is always there. */
    document.getElementById('btn-notify-attendees').hidden =
        !(occurrence.editable && occurrence.attendees.length);
    closeActionMenus();
    showModalOverlay('detail-modal-overlay');
}

// --- Reset (#362): one occurrence back the way its series has it

// The parts by the detail view's row names, in its order.
const RESET_LABELS = {
    title: 'Title',
    when: 'When',
    where: 'Where',
    who: 'Who',
    packing_lists: 'Packing lists',
    calendar: 'Calendar',
    notes: 'Notes',
    reminders: 'Reminders',
};

/* One part asks in the shared dialog; several ask which, as
   checkboxes with none checked. */
async function askReset() {
    const occurrence = detailOccurrence;
    if (!occurrence || !occurrence.event_id) return;
    const parts = occurrence.changed || [];
    if (!parts.length) return;
    const named = `<strong>${escapeHtml(occurrence.title)}</strong>, ${escapeHtml(occurrence.start_date_display)}`;
    if (parts.length === 1) {
        const confirmed = await confirmModal({
            title: 'Reset',
            messageHtml: `Reset <strong>${RESET_LABELS[parts[0]]}</strong> on ${named}, to match the series?`,
            confirmLabel: 'Reset',
        });
        if (confirmed) resetOccurrence(occurrence, parts);
        return;
    }
    const chosen = await confirmModal({
        title: 'Reset',
        messageHtml: `Reset which parts of ${named}, to match the series?`,
        confirmLabel: 'Reset',
        choices: parts.map(part => ({ value: part, labelHtml: RESET_LABELS[part] })),
        multiple: true,
        allLabel: 'All',
    });
    if (chosen) resetOccurrence(occurrence, chosen);
}

/* Putting When back is a move and putting Packing lists back can take
   a list off a day, so a reset is asked what a save is asked. */
async function resetOccurrence(occurrence, fields, adopt = false, release = null) {
    const params = new URLSearchParams();
    if (adopt) params.set('adopt', 'true');
    if (release) params.set('release', release);
    const query = params.toString() ? `?${params.toString()}` : '';
    const response = await fetch(
        `/api/events/${occurrence.event_id}/occurrences/${occurrence.occurrence_date}/reset${query}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ fields }),
        });
    if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        if (response.status === 409 && detail.detail && detail.detail.releases) {
            const joins = detail.detail.adopts.length > 0;
            const answer = await askRelease(detail.detail, {
                title: joins ? 'Reset' : releaseTitle(detail.detail.releases),
                confirmLabel: 'Reset',
            });
            if (answer) resetOccurrence(occurrence, fields, adopt || joins, answer);
            return;
        }
        if (response.status === 409 && detail.detail && detail.detail.adopts) {
            const moves = detail.detail.adopts.some(a => a.from_date !== null);
            const confirmed = await confirmModal({
                title: moves ? 'Move event' : 'Use packing list',
                messageHtml: boldNames(detail.detail.message),
                confirmLabel: 'Continue',
            });
            if (confirmed) resetOccurrence(occurrence, fields, true, release);
            return;
        }
        fail(response.status === 422 && typeof detail.detail === 'string'
            ? detail.detail
            : 'Failed to reset the event');
        return;
    }
    hideModalOverlay('detail-modal-overlay');
    eventModalHooks.changed();
}

async function confirmBooking() {
    if (!detailOccurrence || !detailOccurrence.event_id) return;
    const button = document.getElementById('btn-confirm-booking');
    button.disabled = true;
    try {
        const response = await fetch(`/api/events/${detailOccurrence.event_id}/confirm`, { method: 'POST' });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        hideModalOverlay('detail-modal-overlay');
        eventModalHooks.changed();
    } catch (error) {
        document.getElementById('detail-notify-result').innerHTML =
            '<div class="notify-result">Could not reach Rally to confirm that.</div>';
    } finally {
        button.disabled = false;
    }
}

async function notifyAttendees() {
    if (!detailOccurrence || !detailOccurrence.event_id) return;
    const button = document.getElementById('btn-notify-attendees');
    button.disabled = true;
    try {
        const response = await fetch(`/api/events/${detailOccurrence.event_id}/notify`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ occurrence_date: detailOccurrence.occurrence_date })
        });
        const data = await response.json();
        const parts = [];
        if (data.sent && data.sent.length) parts.push(`Sent to ${data.sent.join(', ')}.`);
        if (data.skipped && data.skipped.length) parts.push(`No Pushover key for ${data.skipped.join(', ')}.`);
        if (data.failed && data.failed.length) parts.push(`Failed for ${data.failed.join(', ')}.`);
        if (data.error) parts.push(data.error);
        document.getElementById('detail-notify-result').innerHTML =
            `<div class="notify-result">${escapeHtml(parts.join(' ') || 'Nothing to send.')}</div>`;
    } catch (error) {
        document.getElementById('detail-notify-result').innerHTML =
            '<div class="notify-result">Could not reach Rally to send that.</div>';
    } finally {
        button.disabled = false;
    }
}


document.getElementById('btn-cancel-event').addEventListener('click', closeEventModal);
document.getElementById('btn-close-detail').addEventListener('click', () => hideModalOverlay('detail-modal-overlay'));
document.getElementById('btn-notify-attendees').addEventListener('click', notifyAttendees);
document.getElementById('btn-confirm-booking').addEventListener('click', confirmBooking);
document.getElementById('btn-detail-reset').addEventListener('click', askReset);
document.getElementById('btn-detail-edit').addEventListener('click', () => {
    hideModalOverlay('detail-modal-overlay');
    if (detailOccurrence) openEditEventModal(detailOccurrence);
});
document.getElementById('btn-detail-duplicate').addEventListener('click', () => {
    hideModalOverlay('detail-modal-overlay');
    if (detailOccurrence) openDuplicateEventModal(detailOccurrence);
});

document.getElementById('event-all-day').addEventListener('change', toggleAllDayFields);
document.getElementById('event-all-day').addEventListener('change', refreshRecurrencePreview);
document.getElementById('event-reminder-select').addEventListener('change', (e) => {
    const value = e.target.value;
    if (!value) return;
    clearFormMessage('event-reminders-message');
    if (value === 'custom') {
        remindersChosen.push({
            composing: true,
            amount: '',
            unit: eventIsAllDay() ? 'days' : 'minutes',
            time: DEFAULT_REMINDER_TIME,
        });
        renderReminders(`event-reminder-amount-${remindersChosen.length - 1}`);
        return;
    }
    const preset = (eventIsAllDay() ? ALL_DAY_PRESETS : TIMED_PRESETS)
        .find(p => reminderKey(p) === value);
    if (preset) remindersChosen.push({ ...preset });
    sortReminders();
    renderReminders('event-reminder-select');
});
const reminderList = document.getElementById('event-reminder-list');
reminderList.addEventListener('click', (e) => {
    const remove = e.target.closest('[data-remove-reminder]');
    if (!remove) return;
    remindersChosen.splice(Number(remove.dataset.removeReminder), 1);
    clearFormMessage('event-reminders-message');
    renderReminders('event-reminder-select');
});
reminderList.addEventListener('focusout', (e) => {
    const row = e.target.closest('[data-reminder-row]');
    // Moving between the row's own fields, or to its Remove, is not
    // leaving it.
    if (!row || (e.relatedTarget && row.contains(e.relatedTarget))) return;
    const reminder = remindersChosen[Number(row.dataset.reminderRow)];
    const next = e.relatedTarget;
    collapseReminder(reminder).then(() => {
        // A re-render replaced the rows; keep focus where it was going.
        if (next && !next.isConnected) document.getElementById('event-reminder-select').focus();
    });
});
reminderList.addEventListener('input', (e) => {
    const target = e.target;
    const reminder = (key) => remindersChosen[Number(target.dataset[key])];
    if (target.dataset.reminderAmount !== undefined) reminder('reminderAmount').amount = target.value;
    else if (target.dataset.reminderUnit !== undefined) reminder('reminderUnit').unit = target.value;
    else if (target.dataset.reminderTime !== undefined) reminder('reminderTime').time = target.value;
    else return;
    clearFormMessage('event-reminders-message');
});
document.getElementById('event-all-day').addEventListener('change', clearRemindersForKindChange);
document.getElementById('event-repeat').addEventListener('change', updateRepeatGroups);

/* Anything that changes the rule changes the sentence describing it, and
   the monthly/weekday sub-controls change which fields are even shown.
   One handler for both keeps the two from drifting apart. */
[
    'event-custom-freq', 'event-custom-interval', 'event-custom-weekdays-only',
    'event-custom-monthly-day', 'event-custom-ordinal', 'event-custom-weekday',
].forEach(id => {
    const control = document.getElementById(id);
    control.addEventListener('change', () => { updateCustomGroups(); refreshRecurrencePreview(); });
    control.addEventListener('input', refreshRecurrencePreview);
});
document.querySelectorAll('input[name="event-custom-monthly-mode"]').forEach(radio => {
    radio.addEventListener('change', () => { updateCustomGroups(); refreshRecurrencePreview(); });
});
document.querySelectorAll('#event-custom-weekdays input').forEach(box => {
    box.addEventListener('change', refreshRecurrencePreview);
});
document.querySelectorAll('input[name="event-ends"]').forEach(radio => {
    radio.addEventListener('change', () => { updateEndsGroups(); refreshRecurrencePreview(); });
});
['event-ends-until', 'event-ends-count'].forEach(id => {
    const control = document.getElementById(id);
    control.addEventListener('change', refreshRecurrencePreview);
    control.addEventListener('input', refreshRecurrencePreview);
});

document.getElementById('event-start-time').addEventListener('change', shiftTimedEnd);
document.getElementById('event-start-date').addEventListener('change', shiftAllDayEnd);
document.getElementById('event-start-time').addEventListener('change', refreshRecurrencePreview);
document.getElementById('event-start-date').addEventListener('change', refreshRecurrencePreview);

/* Only the Save button saves. Enter in a field would otherwise submit
   the form — the browser's implicit submission — and a half-typed
   title or a date being stepped through is not a decision to save.
   Activating the Save button itself, by click or keyboard, still does;
   a textarea keeps Enter for its line breaks. */
document.getElementById('event-form').addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    const field = event.target;
    if (field.tagName === 'INPUT' || field.tagName === 'SELECT') event.preventDefault();
});

// Save always submits, so `required` runs for a series too. A series
// then asks which events the change reaches, unless the occurrence has
// changes of its own, which saves to it alone (#362); anything else just
// saves.
document.getElementById('event-form').addEventListener('submit', (event) => {
    event.preventDefault();
    if (ownChanges()) {
        saveEvent('this');
        return;
    }
    if (editingEvent && editingEvent.rrule) {
        if (eventFormReady(formPayload())) openScopeModal('save');
        return;
    }
    saveEvent('all');
});

document.getElementById('event-calendar').addEventListener('change', checkCalendarOwner);

// Each refusal reads under the field it is about, never in the
// browser's bubble, and clears on the next change to it (dialogs.js).
function fail(message) {
    alertModal({ messageHtml: escapeHtml(message) });
}
const refuseBlankTitle = requireText('event-title', 'event-title-message', "A title can't be empty.");
const refuseNoCalendar = requireChoice('event-calendar', 'event-calendar-message', 'Pick whose calendar this goes on');
requireDate('event-start-time', 'event-start-time-message');
requireDate('event-start-date', 'event-start-date-message');
function startMessageId() {
    return document.getElementById('event-all-day').checked
        ? 'event-start-date-message'
        : 'event-start-time-message';
}
// A refusal the API gave is about the form as a whole: any change to
// it is a new attempt.
['input', 'change'].forEach(type => document.getElementById('event-form')
    .addEventListener(type, () => clearFormMessage('event-form-message')));

/* Picking adds it: a template brings a list named after it, nothing
   more to fill in, and "New packing list…" a list to name and compose.
   A pick that waited for a separate Add button was a pick Save
   silently dropped: the select reads like a field whose value is
   saved, so nobody thinks to press Add. */
document.getElementById('event-packing-select').addEventListener('change', (e) => {
    const value = e.target.value;
    if (!value) return;
    clearFormMessage('event-packing-message');
    if (value === 'new') {
        packingChosen.push({ name: '', template_ids: [], composing: true });
        renderPackingSection(`event-packing-name-${packingChosen.length - 1}`);
        return;
    }
    const id = Number(value);
    packingChosen.push({ name: packingName(id), template_ids: [id], composing: false });
    renderPackingSection('event-packing-select');
});
const packingList = document.getElementById('event-packing-list');
packingList.addEventListener('click', (e) => {
    const remove = e.target.closest('[data-remove-packing]');
    const uninclude = e.target.closest('[data-uninclude-packing]');
    if (remove) {
        packingChosen.splice(Number(remove.dataset.removePacking), 1);
        clearFormMessage('event-packing-message');
        renderPackingSection('event-packing-select');
    } else if (uninclude) {
        const [index, id] = uninclude.dataset.unincludePacking.split(':').map(Number);
        const list = packingChosen[index];
        list.template_ids = list.template_ids.filter(chosen => chosen !== id);
        renderPackingSection(`event-packing-include-${index}`);
    }
});
packingList.addEventListener('change', (e) => {
    const include = e.target.closest('[data-include-packing]');
    if (!include || !include.value) return;
    const index = Number(include.dataset.includePacking);
    const list = packingChosen[index];
    const id = Number(include.value);
    if (!list.template_ids.includes(id)) list.template_ids.push(id);
    // An unnamed list takes its first template's name, until typed.
    if (!list.name.trim()) list.name = packingName(id);
    clearFormMessage('event-packing-message');
    renderPackingSection(`event-packing-include-${index}`);
});
packingList.addEventListener('input', (e) => {
    const field = e.target.closest('[data-packing-name]');
    if (!field) return;
    packingChosen[Number(field.dataset.packingName)].name = field.value;
    clearFormMessage('event-packing-message');
});
['event-start-time', 'event-end-time', 'event-start-date', 'event-end-date'].forEach(id => {
    // A new date may give an added list a day to go on.
    document.getElementById(id).addEventListener('change', () => clearFormMessage('event-packing-message'));
});

document.getElementById('btn-delete-event').addEventListener('click', () => {
    if (!editingEvent) return;
    if (editingEvent.rrule) {
        openScopeModal('delete');
        return;
    }
    askDelete('all');
});

document.querySelectorAll('input[name="event-scope"]').forEach(input => {
    input.addEventListener('change', () => {
        document.getElementById('btn-scope-confirm').disabled = false;
    });
});
document.getElementById('btn-scope-confirm').addEventListener('click', confirmScope);
// Back to the edit modal, edits and all: only the scope modal closes.
document.getElementById('btn-scope-cancel').addEventListener('click', () => {
    hideModalOverlay('event-scope-modal-overlay');
});
