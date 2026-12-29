/* Log a Dose (templates/_log_dose_modal.html), shared by Medications, where
 * Add Dose opens it with a Medication select, and Manage Medications, where a
 * row's Log dose opens it for that medication. Loaded after medications.js.
 *
 * The page hands it the family, the medications it has loaded and today's
 * local date (`setData`), and is told after a dose is logged (`onSaved`).
 */
(function () {
    'use strict';

    const { request, isShared, whose, byName, whoOptions, amountProblems, refuseAll } = Medications;
    const el = (id) => document.getElementById(id);

    let members = [];
    let medications = [];
    let today = '';
    let loggingMed = null;
    let picking = false;  // the Medication select is showing
    let onSaved = async () => {};
    let refuseNoMedication = () => false;
    let refuseNoTaker = () => false;

    // A medication taken today: active, started, not finished. A to Z by
    // name, which is what each option starts with: "Cetirizine (Emma)", or
    // only "Antacid" for Anyone.
    function currentMedications() {
        return medications
            .filter(m => m.active && !m.ended && !(m.start_date && m.start_date > today))
            .sort(byName);
    }

    // Fill the fields that depend on which medication it is.
    function showMedication(med) {
        loggingMed = med;
        const shared = Boolean(med) && isShared(med);
        el('log-extra-hint').hidden = !med || med.schedule !== 'scheduled';
        el('log-who-group').hidden = !shared;
        el('log-who').innerHTML = shared ? whoOptions(members, med, null) : '';
        el('log-amount').value = med ? med.dose_amount || '' : '';
        el('log-unit').textContent = med ? med.dose_unit_label || '' : '';
    }

    function open(med) {
        picking = !med;
        el('log-form').reset();
        el('log-at-group').hidden = true;
        el('log-med-group').hidden = !picking;
        el('log-what').hidden = picking;
        if (picking) {
            el('log-med').innerHTML = '<option value="">Choose…</option>' + currentMedications()
                .map(m => `<option value="${m.id}">${escapeHtml(m.member_ids.length ? `${m.name} (${m.member_name})` : m.name)}</option>`).join('');
        } else {
            el('log-what').textContent = whose(med);
        }
        showMedication(med);
        clearFormMessages('log-modal-overlay');
        showModalOverlay('log-modal-overlay');
        el(picking ? 'log-med' : 'log-amount').focus();
    }

    // Add Dose: any current medication, picked in the form.
    async function openPicker() {
        if (!currentMedications().length) {
            await alertModal({ messageHtml: 'There are no medications to log yet. Add one under Manage medications.' });
            return;
        }
        open(null);
    }

    // A row's Log dose: that medication.
    function openFor(med) {
        open(med);
    }

    function init(options = {}) {
        if (options.onSaved) onSaved = options.onSaved;
        refuseNoMedication = requireChoice('log-med', 'log-med-message', 'Choose a medication.');
        refuseNoTaker = requireChoice('log-who', 'log-who-message', 'Choose who took it.');

        el('log-med').addEventListener('change', () => {
            showMedication(medications.find(m => m.id === parseInt(el('log-med').value, 10)) || null);
        });
        el('log-when').addEventListener('change', () => {
            el('log-at-group').hidden = el('log-when').value !== 'earlier';
        });
        ['input', 'change'].forEach(type => el('log-form').addEventListener(type,
            () => clearFormMessages('log-modal-overlay')));
        el('btn-cancel-log').addEventListener('click', () => hideModalOverlay('log-modal-overlay'));

        el('log-form').addEventListener('submit', async (e) => {
            e.preventDefault();
            clearFormMessages('log-modal-overlay');
            const med = loggingMed;
            const shared = Boolean(med) && isShared(med);
            const earlier = el('log-when').value === 'earlier';
            const amount = el('log-amount').value.trim();
            // Every problem at once, each under its field; the cursor goes to the first.
            const checks = [];
            if (picking) checks.push([refuseNoMedication, 'log-med']);
            if (shared) checks.push([refuseNoTaker, 'log-who']);
            if (refuseAll(checks, [
                ...(med ? amountProblems(amount, 'log-amount') : []),
                [earlier && !el('log-at').value, 'log-at-message', 'Enter when it was taken.', 'log-at'],
            ]) || !med) return;
            const data = {
                status: 'taken',
                taken_at: earlier ? `${today}T${el('log-at').value}` : null,
                note: el('log-note').value.trim() || null,
            };
            if (shared) data.member_id = parseInt(el('log-who').value, 10);
            if (med.schedule === 'scheduled') data.extra = true;  // outside its schedule
            // Only an amount that differs from the medication's is the dose's own.
            if (amount !== med.dose_amount) data.dose_amount = amount;
            const send = (early) => request(`/api/medications/${med.id}/doses`, {
                method: 'POST', body: JSON.stringify({ ...data, early }),
            });
            try {
                try {
                    await send(false);
                } catch (error) {
                    // Inside the gap: what was given and when is the whole
                    // point, so it is asked in full before anything is saved.
                    if (error.status !== 409) throw error;
                    const anyway = await confirmModal({
                        title: 'Too soon for another dose?',
                        messageHtml: `${escapeHtml(error.refusal)} Log this dose anyway?`,
                        confirmLabel: 'Log anyway',
                    });
                    if (!anyway) return;
                    await send(true);
                }
            } catch (error) {
                if (error.refusal) showFormMessage('log-message', error.refusal);
                else await alertModal({ messageHtml: escapeHtml(error.message) });
                return;
            }
            hideModalOverlay('log-modal-overlay');
            await onSaved();
            announce(`${med.name} logged.`);
        });
    }

    function setData(family, meds, todayIso) {
        members = family;
        medications = meds;
        today = todayIso;
    }

    window.LogDose = { init, setData, openPicker, openFor, currentMedications };
})();
