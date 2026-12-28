/* The add/edit medication modal (templates/_medication_modal.html), shared by
 * Medications and Manage Medications. Loaded after medications.js.
 *
 * The page hands it the family and the medications it has loaded
 * (`setData`), opens it (`add()`, `open(med)`), and is told after a save or
 * a delete (`onSaved`) so it can reload.
 */
(function () {
    'use strict';

    const { request, nameList, amountProblems, refuseAll } = Medications;
    const el = (id) => document.getElementById(id);

    let members = [];
    let medications = [];
    let editingId = null;
    // Until somebody picks who to remind, it follows who takes it.
    let recipientsPicked = false;
    let onSaved = async () => {};
    // The schedule the form had before sharing locked it to As needed, so it
    // comes back when one person is checked again.
    let scheduleBeforeShared = null;
    let refuseBlankName = () => false;
    let refuseNoUnit = () => false;

    const checkedValues = (id) => [...document.querySelectorAll(`#${id} input:checked`)].map(i => parseInt(i.value, 10));

    function addTimeRow(value) {
        const row = document.createElement('div');
        row.className = 'manage-row';
        row.innerHTML = `<input type="time" aria-label="Time" value="${escapeHtml(value)}">
            <button type="button" class="btn btn--sm btn--quiet" data-remove-time aria-label="Remove this time">Remove</button>`;
        el('med-times').append(row);
        return row.querySelector('input');
    }

    function fillRecipients(ids) {
        el('med-recipients').innerHTML = members.map(m => `
            <label class="checkbox-label"><input type="checkbox" value="${m.id}"${ids.includes(m.id) ? ' checked' : ''}> ${escapeHtml(m.name)}</label>`).join('');
        noteUnreachable();
    }

    // A reminder nobody can receive looks exactly like one that works,
    // so the form says so while it is being chosen.
    function noteUnreachable() {
        const chosen = checkedValues('med-recipients');
        const without = members.filter(m => chosen.includes(m.id) && !(m.pushover_user_key || '').trim());
        el('med-recipients-note').textContent = without.length
            ? `${nameList(without.map(m => m.name))} ${without.length === 1 ? 'has' : 'have'} no Pushover key, so a reminder can't reach them. Add one under Settings → Family.`
            : '';
    }

    function syncForm() {
        // Shared has no set times: no one person to remind or mark missed.
        const shared = checkedValues('med-members').length !== 1;
        if (shared && scheduleBeforeShared === null) {
            scheduleBeforeShared = el('med-schedule').value;
            el('med-schedule').value = 'as_needed';
        } else if (!shared && scheduleBeforeShared !== null) {
            el('med-schedule').value = scheduleBeforeShared;
            scheduleBeforeShared = null;
        }
        el('med-schedule').disabled = shared;
        el('med-schedule-shared').hidden = !shared;
        const schedule = el('med-schedule').value;
        document.querySelectorAll('#medication-form [data-for]').forEach(part => {
            part.hidden = part.dataset.for !== schedule;
        });
        el('med-remind-fields').hidden = !el('med-remind').checked;
        const scroll = document.querySelector('#medication-modal-overlay .modal-scroll');
        if (window.updateModalFade) window.updateModalFade(scroll);
    }

    function open(med) {
        editingId = med ? med.id : null;
        recipientsPicked = Boolean(med);
        scheduleBeforeShared = null;
        el('medication-modal-title').textContent = med ? 'Edit Medication' : 'Add Medication';
        const takers = med ? med.member_ids : [];
        el('med-members').innerHTML = members.map(m => `
            <label class="checkbox-label"><input type="checkbox" value="${m.id}"${takers.includes(m.id) ? ' checked' : ''}> ${escapeHtml(m.name)}</label>`).join('');
        const values = med || {
            member_ids: [], name: '', dose_amount: '', dose_unit: '', instructions: '', schedule: 'scheduled', times: ['08:00'],
            weekdays: null, start_date: '', end_date: '', min_hours_between: '', remind: true,
            follow_up_minutes: 30, recipient_ids: [],
        };
        el('med-name').value = values.name;
        el('med-amount').value = values.dose_amount || '';
        el('med-unit').value = values.dose_unit || '';
        el('med-instructions').value = values.instructions || '';
        el('med-schedule').value = values.schedule;
        el('med-times').innerHTML = '';
        (values.times.length ? values.times : ['08:00']).forEach(addTimeRow);
        document.querySelectorAll('#med-weekdays input').forEach(box => {
            box.checked = values.weekdays == null || values.weekdays.includes(parseInt(box.value, 10));
        });
        el('med-start').value = values.start_date || '';
        el('med-end').value = values.end_date || '';
        el('med-gap').value = values.min_hours_between || '';
        el('med-remind').checked = values.remind;
        const followUp = values.follow_up_minutes == null ? '' : String(values.follow_up_minutes);
        // One set through the API can be any number of minutes; keep it.
        const select = el('med-follow-up');
        select.querySelectorAll('[data-custom]').forEach(option => option.remove());
        if (![...select.options].some(option => option.value === followUp)) {
            select.insertAdjacentHTML('beforeend', `<option value="${followUp}" data-custom>After ${followUp} minutes</option>`);
        }
        select.value = followUp;
        fillRecipients(values.recipient_ids);
        el('btn-delete-medication').style.display = med ? '' : 'none';
        clearFormMessages('medication-modal-overlay');
        syncForm();
        showModalOverlay('medication-modal-overlay');
    }

    async function add() {
        if (!members.length) {
            await alertModal({ messageHtml: 'Add a family member first, under Settings → Family.' });
            return;
        }
        open(null);
    }

    function readForm() {
        const scheduled = el('med-schedule').value === 'scheduled';
        const gap = el('med-gap').value.trim();
        return {
            member_ids: checkedValues('med-members'),  // none is Anyone
            name: el('med-name').value.trim(),
            dose_amount: el('med-amount').value.trim(),
            dose_unit: el('med-unit').value,
            instructions: el('med-instructions').value.trim() || null,
            schedule: el('med-schedule').value,
            times: scheduled ? [...document.querySelectorAll('#med-times input')].map(i => i.value).filter(Boolean) : [],
            weekdays: scheduled ? checkedValues('med-weekdays') : null,
            start_date: el('med-start').value || null,
            end_date: el('med-end').value || null,
            min_hours_between: scheduled || !gap ? null : Number(gap),
            remind: el('med-remind').checked,
            follow_up_minutes: scheduled && el('med-follow-up').value ? parseInt(el('med-follow-up').value, 10) : null,
            recipient_ids: checkedValues('med-recipients'),
        };
    }

    // Every problem at once, each under its field; the cursor goes to the first.
    function refuse(data) {
        const scheduled = data.schedule === 'scheduled';
        const badGap = el('med-gap').validity.badInput
            || (data.min_hours_between !== null && !(data.min_hours_between > 0 && data.min_hours_between <= 168));
        return refuseAll([[refuseBlankName, 'med-name'], [refuseNoUnit, 'med-unit']], [
            ...amountProblems(data.dose_amount, 'med-amount'),
            [scheduled && !data.times.length, 'med-times-message', 'Add at least one time.', 'btn-add-time'],
            [scheduled && !data.weekdays.length, 'med-weekdays-message', 'Pick at least one day.', null],
            [!scheduled && badGap, 'med-gap-message', 'Enter a number of hours, up to 168.', 'med-gap'],
            [data.start_date && data.end_date && data.end_date < data.start_date,
                'med-end-message', "The last day can't be before the first.", 'med-end'],
            [scheduled && data.remind && !data.recipient_ids.length,
                'med-recipients-message', 'Choose who to remind, or turn reminders off.', null],
        ]);
    }

    function init(options = {}) {
        if (options.onSaved) onSaved = options.onSaved;
        refuseBlankName = requireText('med-name', 'med-name-message', "A name can't be empty.");
        refuseNoUnit = requireChoice('med-unit', 'med-unit-message', 'Choose a unit.');

        el('medication-form').addEventListener('submit', async (e) => {
            e.preventDefault();
            clearFormMessages('medication-modal-overlay');
            const data = readForm();
            if (refuse(data)) return;
            const save = document.querySelector('[form="medication-form"]');
            save.disabled = true;
            try {
                await request(editingId ? `/api/medications/${editingId}` : '/api/medications', {
                    method: editingId ? 'PUT' : 'POST', body: JSON.stringify(data),
                });
            } catch (error) {
                if (error.refusal) showFormMessage('medication-message', error.refusal);
                else await alertModal({ messageHtml: escapeHtml(error.message) });
                return;
            } finally {
                save.disabled = false;
            }
            hideModalOverlay('medication-modal-overlay');
            await onSaved();
            announce(`${data.name} saved.`);
        });
        ['input', 'change'].forEach(type => el('medication-form').addEventListener(type,
            () => clearFormMessages('medication-modal-overlay')));

        el('med-schedule').addEventListener('change', syncForm);
        el('med-remind').addEventListener('change', syncForm);
        el('med-recipients').addEventListener('change', () => { recipientsPicked = true; noteUnreachable(); });
        el('med-members').addEventListener('change', () => {
            syncForm();
            if (recipientsPicked) return;
            const ids = checkedValues('med-members');
            fillRecipients(ids.length === 1 ? ids : []);
        });
        el('btn-add-time').addEventListener('click', () => {
            clearFormMessage('med-times-message');
            addTimeRow('').focus();
            syncForm();
        });
        el('med-times').addEventListener('click', (e) => {
            if (!e.target.closest('[data-remove-time]')) return;
            e.target.closest('.manage-row').remove();
            syncForm();
            el('btn-add-time').focus();
        });
        el('btn-cancel-medication').addEventListener('click', () => hideModalOverlay('medication-modal-overlay'));

        el('btn-delete-medication').addEventListener('click', async () => {
            const med = medications.find(m => m.id === editingId);
            if (!med) return;
            const confirmed = await confirmModal({
                title: 'Delete medication',
                messageHtml: `Delete <strong>${escapeHtml(med.name)}</strong> and every dose recorded for it? To stop it and keep the history, suspend it instead.`,
                confirmLabel: 'Delete',
            });
            if (!confirmed) return;
            try {
                await request(`/api/medications/${med.id}`, { method: 'DELETE' });
            } catch (error) {
                await alertModal({ messageHtml: escapeHtml(`${med.name} could not be deleted. Please try again.`) });
                return;
            }
            hideModalOverlay('medication-modal-overlay');
            await onSaved();
            announce(`${med.name} deleted.`);
        });
    }

    function setData(family, meds) {
        members = family;
        medications = meds;
    }

    window.MedicationForm = { init, setData, add, open };
})();
