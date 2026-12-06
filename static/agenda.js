/* One agenda row, drawn the same way on /calendar and /calendar/search (#358).
 *
 * The row is a `.editable-item` with `data-occurrence` set to the index the
 * page knows the occurrence by; the page wires the click to its detail view.
 */

/* An occurrence's time label in the agenda, on one of its dates. */
function agendaTimeLabel(occurrence, dateIso) {
    if (occurrence.all_day) return 'All day';
    if (occurrence.start_date === dateIso) return occurrence.time_label;
    if (occurrence.end_date === dateIso) return `Until ${occurrence.end_time_label}`;
    return 'All day';
}

/* A booking made through a connection (the busy-only tools) waits for
   the family to confirm it. Said in a glyph and a word, never by color
   alone, and the chip's dashed outline says the same thing again. */
function pendingMark(occurrence) {
    return occurrence.pending_confirmation
        ? '<span class="pending-mark" title="Requested through a connection. Not yet reviewed: waiting for the family to confirm it.">◌ <span class="pending-mark-word">Pending</span></span>'
        : '';
}

function dotFor(occurrence) {
    const color = occurrence.member_color || '';
    return `<span class="calendar-dot"${color ? ` style="background:${escapeHtml(color)}"` : ''}></span>`;
}

/* One row: the time, the member dot, the title (with any Pending mark), the
   location with its phone numbers linked, and who is involved. `time` is the
   label the page chose for the date the row sits under. */
function agendaRowHtml(occurrence, index, time) {
    const who = occurrence.attendees.length ? occurrence.attendees.join(', ') : (occurrence.member || '');
    return `
        <div class="editable-item" data-occurrence="${index}" role="button" tabindex="0">
            <div class="agenda-time">${escapeHtml(time)}</div>
            <div class="editable-item-content">
                <div class="editable-item-title">${dotFor(occurrence)} ${pendingMark(occurrence)}${escapeHtml(occurrence.title)}</div>
                ${occurrence.location ? `<div class="editable-item-description">${escapeHtmlWithPhoneLinks(occurrence.location)}</div>` : ''}
                ${who ? `<div class="assignee-label">${escapeHtml(who)}</div>` : ''}
            </div>
        </div>`;
}

/* Says which external calendars failed their last sync, in
   `#calendar-notice`, so a quiet stretch is not mistaken for a feed that is
   down. */
function renderNotice(failures) {
    const notice = document.getElementById('calendar-notice');
    if (!failures.length) {
        notice.style.display = 'none';
        return;
    }
    // A feed being down shortens the list; saying which one is the
    // difference between "quiet week" and "Google is unreachable".
    notice.style.display = 'block';
    notice.textContent = `Could not reach: ${failures.join(', ')}. Everything else is shown.`;
}
