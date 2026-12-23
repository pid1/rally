/* A medication dose as a list row, and the requests that answer for one.
 *
 * Shared by /medications (today's doses) and /medications/history (earlier
 * days), so a dose reads and is corrected the same way on both. Every word
 * about a time comes from the server (`time_label`, `taken_label`), which
 * knows the family's zone; this file never formats a clock.
 */
(function () {
    'use strict';

    const PILLS = {
        due: ['due', 'Due now'],
        late: ['overdue', 'Not marked'],
        missed: ['overdue', 'Missed'],
        taken: ['ok', 'Taken'],
        skipped: ['ok', 'Skipped'],
    };

    // The server's own sentence for a refusal, else a plain one.
    async function request(url, options = {}) {
        const response = await fetch(url, {
            headers: { 'Content-Type': 'application/json' },
            ...options,
        });
        if (response.ok) return response.status === 204 ? null : response.json();
        const body = await response.json().catch(() => ({}));
        const error = new Error('That could not be saved. Please try again.');
        error.status = response.status;
        if (response.status === 409 || response.status === 422) {
            error.refusal = typeof body.detail === 'string'
                ? body.detail
                : (body.detail || []).map(d => d.msg.replace(/^Value error, /, '')).join(' ');
        }
        throw error;
    }

    function pill(tone, text) {
        return `<span class="pill pill--${tone}">${escapeHtml(text)}</span>`;
    }

    function nameHtml(item) {
        const dose = item.dose ? `, ${item.dose}` : '';
        return `<div class="editable-item-title">${escapeHtml(item.name + dose)}</div>`;
    }

    // "Mom", "Mom and Dad", "Mom, Dad and Emma".
    function nameList(names) {
        return names.length < 3 ? names.join(' and ')
            : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
    }

    function doseKey(dose) {
        return `${dose.medication_id}|${dose.date}|${dose.time || dose.id}`;
    }

    // `who` adds the person, for a list that isn't already grouped by them.
    function doseRowHtml(dose, { who = false } = {}) {
        const meta = [];
        if (who) meta.push(`<span>${escapeHtml(dose.member_name)}</span>`);
        meta.push(`<span>${escapeHtml(dose.time_label || 'As needed')}</span>`);
        if (PILLS[dose.status]) meta.push(pill(...PILLS[dose.status]));
        if (dose.taken_label) meta.push(`<span>at ${escapeHtml(dose.taken_label)}</span>`);
        const answered = dose.status === 'taken' || dose.status === 'skipped';
        const label = `${dose.member_name}'s ${dose.name}${dose.time_label ? ', ' + dose.time_label : ''}`;
        const button = (action, text) => `<button type="button" class="btn btn--quiet btn--sm"
            data-dose-action="${action}" aria-label="${escapeHtml(`${text}: ${label}`)}">${text}</button>`;
        const notes = [answered ? null : dose.instructions, dose.note].filter(Boolean)
            .map(text => `<div class="editable-item-description">${escapeHtml(text)}</div>`).join('');
        return `
            <div class="editable-item${answered ? ' is-read-only' : ''}" data-dose="${escapeHtml(doseKey(dose))}">
                <div class="editable-item-content">
                    ${nameHtml(dose)}
                    <div class="prep-meta">${meta.join('')}</div>
                    ${notes}
                </div>
                <div class="editable-item-actions">
                    ${answered ? button('undo', 'Undo') : button('taken', 'Taken') + button('skipped', 'Skip')}
                </div>
            </div>`;
    }

    function answer(dose, action) {
        const base = `/api/medications/${dose.medication_id}/doses`;
        if (action === 'undo') return request(`/api/medications/${dose.medication_id}/doses/${dose.id}`, { method: 'DELETE' });
        return request(base, {
            method: 'POST',
            body: JSON.stringify({ status: action, date: dose.date, time: dose.time }),
        });
    }

    // Wire the row buttons in `container`. `find` maps a row's key to its dose
    // and `reload` redraws the list; focus goes back to the same row.
    function wireDoses(container, find, reload) {
        container.addEventListener('click', async (e) => {
            const button = e.target.closest('[data-dose-action]');
            if (!button) return;
            const key = button.closest('[data-dose]').dataset.dose;
            const dose = find(key);
            if (!dose) return;
            const action = button.dataset.doseAction;
            button.disabled = true;
            let failure = null;
            try {
                await answer(dose, action);
            } catch (error) {
                failure = error;
            }
            // Reload first either way: a refusal means somebody else already
            // answered, and the row should say so behind the message.
            await reload();
            focusDose(container, key);
            if (failure) {
                await alertModal({ messageHtml: escapeHtml(failure.refusal || failure.message) });
            } else {
                const words = { taken: 'marked taken', skipped: 'marked skipped', undo: 'set back to not marked' };
                announce(`${dose.name} ${words[action]}.`);
            }
        });
    }

    function focusDose(container, key) {
        const row = [...container.querySelectorAll('[data-dose]')].find(el => el.dataset.dose === key);
        const button = row && row.querySelector('button');
        if (button) button.focus({ preventScroll: true });
    }

    window.Medications = { request, pill, nameHtml, nameList, doseKey, doseRowHtml, wireDoses, focusDose };
})();
