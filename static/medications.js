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

    // The shapes rally.dose takes (1, 7.5, .5, 1/2, 1 1/2, ½, 1½), so a typo is
    // said under the field; the server still decides, and refuses 0 and over 1000.
    const AMOUNT = /^\s*(\d+|\d*\.\d+|(\d+\s+)?\d+\s*\/\s*\d+|\d*\s*[½⅓⅔¼¾⅛⅜⅝⅞])\s*$/;

    // An amount field's refusals, as a form's problem list takes them:
    // [wrong, message id, text, focus id].
    const amountProblems = (amount, id) => [
        [!amount, `${id}-message`, 'Enter an amount.', id],
        [amount && !AMOUNT.test(amount), `${id}-message`, 'Enter one amount, like 1, 0.5, or 1/2.', id],
    ];

    /* Every refusal of one Save at once, the cursor in the first refused field.
       `checks` are the shared required-field checks (requireText() /
       requireChoice() return them) paired with their field's id; `problems`
       are the form's own: [wrong, message id, text, focus id]. The forms are
       `novalidate`, so the browser never stops a Save before these all run. */
    function refuseAll(checks, problems) {
        const refused = [];
        checks.forEach(([check, id]) => { if (check()) refused.push(document.getElementById(id)); });
        problems.filter(([wrong]) => wrong).forEach(([, messageId, text, focusId]) => {
            showFormMessage(messageId, text);
            refused.push(focusId
                ? document.getElementById(focusId)
                : document.getElementById(messageId).parentElement.querySelector('input'));
        });
        const first = refused.filter(Boolean).sort((a, b) =>
            (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) ? -1 : 1)[0];
        if (first) first.focus();
        return refused.length > 0;
    }

    function pill(tone, text) {
        return `<span class="state-pill state-pill--${tone}">${escapeHtml(text)}</span>`;
    }

    function nameHtml(item) {
        const dose = item.dose ? `, ${item.dose}` : '';
        return `<div class="editable-item-title">${escapeHtml(item.name + dose)}</div>`;
    }

    // "Mom", "Mom and Dad", "Mom, Dad, and Emma".
    function nameList(names) {
        return names.length < 3 ? names.join(' and ')
            : `${names.slice(0, -1).join(', ')}, and ${names[names.length - 1]}`;
    }

    // Several people, or nobody checked (Anyone).
    const isShared = (med) => med.member_ids.length !== 1;

    // "Emma's Cetirizine", or only "Acetaminophen" for a shared one.
    const whose = (med) => isShared(med) ? med.name : `${med.member_name}'s ${med.name}`;

    // A to Z by medication name, ignoring case; the same name by who takes it.
    const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' })
        || a.member_name.localeCompare(b.member_name, undefined, { sensitivity: 'base' })
        || a.id - b.id;

    // A "Who took it" select's options: the people a shared medication is
    // for, or everybody for Anyone.
    const whoOptions = (members, med, chosen) => '<option value="">Choose…</option>'
        + members.filter(m => !med.member_ids.length || med.member_ids.includes(m.id))
            .map(m => `<option value="${m.id}"${m.id === chosen ? ' selected' : ''}>${escapeHtml(m.name)}</option>`).join('');

    // Who a scheduled medication's reminder reaches, in words.
    function reminderText(med) {
        if (med.schedule !== 'scheduled' || !med.active || med.ended) return '';
        if (!med.remind) return 'No reminders';
        const parts = [];
        if (med.reminds.length) parts.push(`Reminds ${nameList(med.reminds)}`);
        if (med.not_reached.length) parts.push(`Can't reach ${nameList(med.not_reached)}`);
        return parts.join(' · ') || 'Reminds nobody';
    }

    function doseKey(dose) {
        return `${dose.medication_id}|${dose.date}|${dose.time || dose.id}`;
    }

    // `who` adds the person, for a list that isn't already grouped by them.
    // `readOnly` draws no buttons: history can't be changed.
    function doseRowHtml(dose, { who = false, readOnly = false } = {}) {
        const meta = [];
        if (who) meta.push(`<span>${escapeHtml(dose.member_name)}</span>`);
        meta.push(`<span>${escapeHtml(dose.time_label || (dose.extra ? 'Extra dose' : 'As needed'))}</span>`);
        if (PILLS[dose.status]) meta.push(pill(...PILLS[dose.status]));
        if (dose.taken_label) meta.push(`<span>at ${escapeHtml(dose.taken_label)}</span>`);
        const answered = dose.status === 'taken' || dose.status === 'skipped';
        const label = `${dose.member_name}'s ${dose.name}${dose.time_label ? ', ' + dose.time_label : ''}`;
        const button = (action, text) => `<button type="button" class="btn btn--quiet btn--sm"
            data-dose-action="${action}" aria-label="${escapeHtml(`${text}: ${label}`)}">${text}</button>`;
        // Taking back a scheduled dose leaves it to be marked again (Undo); an
        // as-needed or extra dose has nothing to go back to, so it goes (Remove).
        const takeBack = dose.time ? button('undo', 'Undo') : button('remove', 'Remove');
        const notes = [answered ? null : dose.instructions, dose.note].filter(Boolean)
            .map(text => `<div class="editable-item-description">${escapeHtml(text)}</div>`).join('');
        return `
            <div class="editable-item${answered ? ' is-read-only' : ''}" data-dose="${escapeHtml(doseKey(dose))}">
                <div class="editable-item-content">
                    ${nameHtml(dose)}
                    <div class="row-meta">${meta.join('')}</div>
                    ${notes}
                </div>
                ${readOnly ? '' : `<div class="editable-item-actions">
                    ${answered ? takeBack : button('taken', 'Taken') + button('skipped', 'Skip')}${button('edit', 'Edit')}
                </div>`}
            </div>`;
    }

    function answer(dose, action) {
        const base = `/api/medications/${dose.medication_id}/doses`;
        if (action === 'undo' || action === 'remove') return request(`/api/medications/${dose.medication_id}/doses/${dose.id}`, { method: 'DELETE' });
        return request(base, {
            method: 'POST',
            body: JSON.stringify({ status: action, date: dose.date, time: dose.time }),
        });
    }

    // Wire the row buttons in `container`. `find` maps a row's key to its dose
    // and `reload` redraws the list; focus goes back to the same row. `onEdit`
    // opens the page's own Edit Dose form.
    function wireDoses(container, find, reload, { onEdit } = {}) {
        container.addEventListener('click', async (e) => {
            const button = e.target.closest('[data-dose-action]');
            if (!button) return;
            const key = button.closest('[data-dose]').dataset.dose;
            const dose = find(key);
            if (!dose) return;
            const action = button.dataset.doseAction;
            if (action === 'edit') {
                if (onEdit) onEdit(dose);
                return;
            }
            // Remove deletes the dose, and there is no undoing it: ask first.
            if (action === 'remove') {
                const when = dose.taken_label ? `, taken at ${escapeHtml(dose.taken_label)}` : '';
                const confirmed = await confirmModal({
                    title: 'Remove dose',
                    messageHtml: `Remove <strong>${escapeHtml(dose.name)}</strong>${when}?`,
                    confirmLabel: 'Remove',
                });
                if (!confirmed) {
                    focusDose(container, key);
                    return;
                }
            }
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
                const words = { taken: 'marked taken', skipped: 'marked skipped', undo: 'set back to not marked', remove: 'removed' };
                announce(`${dose.name} ${words[action]}.`);
            }
        });
    }

    function focusDose(container, key) {
        const row = [...container.querySelectorAll('[data-dose]')].find(el => el.dataset.dose === key);
        const button = row && row.querySelector('button');
        if (button) button.focus({ preventScroll: true });
    }

    window.Medications = {
        request, pill, nameHtml, nameList, isShared, whose, byName, whoOptions, reminderText,
        doseKey, doseRowHtml, wireDoses, focusDose, amountProblems, refuseAll,
    };
})();
