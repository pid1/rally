/* Rally's own questions and messages, in place of the browser's confirm() and
 * alert(), and the in-place messages a form reports with.
 *
 * The dialog is `#dialog-modal-overlay` (templates/_dialog_modal.html), which
 * base.html includes after every page's content. Every overlay shares one
 * z-index, so the later one in the document draws on top: the dialog can be
 * asked over any page modal (removing an item from the item modal).
 *
 * Loaded by base.html on every page, after modal.js, which opens and closes it.
 *
 *   confirmModal({ title, messageHtml, confirmLabel })  → Promise<boolean>
 *       A question: the action as the title, the verb on the confirm button,
 *       and Cancel. True on the confirm button, false on Cancel or a click on
 *       the backdrop.
 *   confirmModal({ title, messageHtml, confirmLabel, choices }) → Promise<value|false>
 *       A question with an answer to pick: `choices` is `[{ value, labelHtml }]`,
 *       drawn as radios under the message with nothing chosen, and the
 *       confirm button waits for one (#313). Resolves to the chosen `value`,
 *       or false on Cancel or the backdrop.
 *   confirmModal({ title, messageHtml, confirmLabel, choices, multiple: true })
 *                                                       → Promise<value[]|false>
 *       A question with several answers to pick (#362): the same `choices`,
 *       drawn as checkboxes with none checked, and the confirm button waits
 *       for one. Resolves to the checked values in the order given, or false.
 *       `allLabel` adds a checkbox above them: checking or unchecking it does
 *       the same to every one, and it reads checked exactly when they all
 *       are. It is never in the answer.
 *   alertModal({ messageHtml })                          → Promise<void>
 *       A failure: the message and OK, with no title. Resolves when it closes.
 *   showFormMessage(id, text, role) / clearFormMessage(id)
 *       A form check ("alert") or a notice ("status") in a `.form-message`,
 *       next to what it is about, with the form left open.
 *   clearFormMessages(scope)
 *       Every `.form-message` inside a modal, cleared at once: what a
 *       confirmed delete in a "Manage …" modal does, since it settles the
 *       modal and no refusal in it still applies.
 *   clearFormMessagesOn(controls, scope, type = 'change')
 *       A control that changes what the form is asking (a calendar's Type, a
 *       team's league, a note's date): changing it clears every
 *       `.form-message` in `scope`, since the form is a new attempt and no
 *       refusal from the last Save still applies.
 *   requireText(input, messageId, text)                 → () => boolean
 *       A required text field that refuses a missing value in place, never
 *       with the browser's bubble. Call once per field; call what it returns
 *       first thing in the submit handler, and stop when it says true.
 *   refuseBlank(input, messageId, text)                 → boolean
 *       The same check for a field that is drawn later (a row in a "Manage …"
 *       list), called in the handler that saves it.
 *   requireChoice(select, messageId, text)              → () => boolean
 *       A required select with nothing chosen, refused in place the same way.
 *       Its check is for the rare form that cannot rely on `required` alone.
 *   requireDate(input, messageId)
 *       A required date field: an empty one is refused in place with
 *       REQUIRED_DATE, the one wording every date uses. A date cannot be only
 *       spaces, so there is no check to call.
 *   joinNames(names)
 *       Names in a sentence, quoted, with the Oxford comma.
 *   enterSubmitsWith(input, button, { when })
 *       Enter in `input` submits its form as `button` (Save & Add Another)
 *       rather than as the form's first button, while `when()` says so (add
 *       mode). Register it after any attachAutocomplete() on the same input.
 *   announce(text)
 *       Say something to a screen reader through the one polite live region,
 *       `#live-status` in base.html: an item added while a modal stays open,
 *       a row moved by its grip.
 *
 * `messageHtml` and each choice's `labelHtml` are inserted as markup, so the
 * caller escapes every name in them before wrapping it in <strong>.
 */
(function () {
    'use strict';

    const OVERLAY_ID = 'dialog-modal-overlay';
    const CHOICE_NAME = 'dialog-modal-choice';
    const ALL_ID = 'dialog-modal-choice-all';
    let resolvePending = null;
    // Whether the open question has choices, so the confirm button answers
    // with the one picked rather than with true, and whether several can be.
    let choosing = false;
    let choosingMany = false;

    function part(id) {
        return document.getElementById(id);
    }

    function close(answer) {
        hideModalOverlay(OVERLAY_ID);
        const resolve = resolvePending;
        resolvePending = null;
        if (resolve) resolve(answer);
    }

    function wire() {
        const overlay = part(OVERLAY_ID);
        if (!overlay || overlay.dataset.dialogWired) return;
        overlay.dataset.dialogWired = 'true';
        part('btn-dialog-modal-confirm').addEventListener('click', () => {
            if (!choosing) { close(true); return; }
            const chosen = [...overlay.querySelectorAll(`input[name="${CHOICE_NAME}"]:checked`)]
                .map((input) => input.value);
            if (!chosen.length) return;
            close(choosingMany ? chosen : chosen[0]);
        });
        part('dialog-modal-choices').addEventListener('change', (e) => {
            const boxes = [...overlay.querySelectorAll(`input[name="${CHOICE_NAME}"]`)];
            const all = part(ALL_ID);
            if (all && e.target === all) {
                boxes.forEach((box) => { box.checked = all.checked; });
            } else if (all) {
                all.checked = boxes.every((box) => box.checked);
            }
            part('btn-dialog-modal-confirm').disabled = !boxes.some((box) => box.checked);
        });
        part('btn-dialog-modal-cancel').addEventListener('click', () => close(false));
        overlay.addEventListener('click', (e) => {
            if (e.target === overlay) close(false);
        });
    }

    function open({
        title, messageHtml, confirmLabel, cancellable, choices = null, multiple = false,
        allLabel = null,
    }) {
        wire();
        // A dialog asked while another is still open answers the first one
        // as Cancel: only one question is ever waiting.
        if (resolvePending) close(false);
        const heading = part('dialog-modal-title');
        heading.textContent = title || '';
        // Set inline rather than through `hidden`, which a rule that sets
        // `display` (as `.btn` does) would outrank.
        heading.style.display = title ? '' : 'none';
        part('dialog-modal-message').innerHTML = messageHtml;
        // Nothing is chosen in advance, the scope modal's rule: a preselected
        // answer is how the wrong one gets picked.
        choosing = Boolean(choices && choices.length);
        choosingMany = choosing && multiple;
        const list = part('dialog-modal-choices');
        // Checkboxes are a group, radios a radiogroup.
        list.setAttribute('role', choosingMany ? 'group' : 'radiogroup');
        const type = choosingMany ? 'checkbox' : 'radio';
        // The All box has no name, so it is never one of the answers.
        const allBox = choosingMany && allLabel
            ? `<label><input type="checkbox" id="${ALL_ID}"> <span>${allLabel}</span></label>`
            : '';
        list.innerHTML = choosing
            ? allBox + choices.map((choice) => `<label><input type="${type}" name="${CHOICE_NAME}"
                value="${String(choice.value).replace(/[&"<>]/g, (c) => `&#${c.charCodeAt(0)};`)}">
                <span>${choice.labelHtml}</span></label>`).join('')
            : '';
        list.style.display = choosing ? '' : 'none';
        part('btn-dialog-modal-confirm').disabled = choosing;
        part('btn-dialog-modal-confirm').textContent = confirmLabel;
        part('btn-dialog-modal-cancel').style.display = cancellable ? '' : 'none';
        showModalOverlay(OVERLAY_ID);
        return new Promise((resolve) => { resolvePending = resolve; });
    }

    function confirmModal({
        title, messageHtml, confirmLabel, choices = null, multiple = false, allLabel = null,
    }) {
        return open({
            title, messageHtml, confirmLabel, cancellable: true, choices, multiple, allLabel,
        });
    }

    function alertModal({ messageHtml }) {
        return open({ title: '', messageHtml, confirmLabel: 'OK', cancellable: false })
            .then(() => undefined);
    }

    /* A form check (role "alert") or a notice (role "status"), reported in
       the form's `.form-message`, cleared by the next change to what it is
       about. */
    function showFormMessage(id, text, role = 'alert') {
        const message = part(id);
        if (!message) return;
        message.setAttribute('role', role);
        message.textContent = text;
        message.hidden = false;
        // A form scrolls, and a refusal nobody can see is no refusal.
        message.scrollIntoView({ block: 'nearest' });
    }

    function clearFormMessage(id) {
        const message = part(id);
        if (message) message.hidden = true;
    }

    function clearFormMessages(scope) {
        const root = field(scope);
        if (!root) return;
        root.querySelectorAll('.form-message').forEach((message) => {
            message.hidden = true;
        });
    }

    function clearFormMessagesOn(controls, scope, type = 'change') {
        [].concat(controls).forEach((control) => {
            field(control).addEventListener(type, () => clearFormMessages(scope));
        });
    }

    function field(input) {
        return typeof input === 'string' ? part(input) : input;
    }

    /* Refuse a value that is empty or only spaces: say so in the field's
       `.form-message` and put the cursor back in it. True when refused. */
    // One Save can refuse several fields at once, in whatever order their
    // checks run (the browser's `invalid` events first, a field of only
    // spaces after). The cursor goes to the one that comes first in the form,
    // as the browser's own check does: a field takes it only when no field
    // refused earlier in this Save sits above it.
    let firstRefused = null;

    function takeFocus(el) {
        const above = firstRefused
            && !(el.compareDocumentPosition(firstRefused) & Node.DOCUMENT_POSITION_FOLLOWING);
        if (above) return;
        if (!firstRefused) setTimeout(() => { firstRefused = null; });
        firstRefused = el;
        el.focus();
    }

    function refuseBlank(input, messageId, text) {
        const el = field(input);
        if (el.value.trim()) return false;
        showFormMessage(messageId, text);
        takeFocus(el);
        return true;
    }

    /* A required field whose missing value is refused in place, with
       everything else entered kept. An empty one is caught by `required`,
       whose `invalid` event is taken here in place of the browser's bubble.
       Only a missing value is: a field refused for anything else (a date
       before its `min`) keeps the browser's own message, since swallowing it
       would leave Save doing nothing with nothing said. The message clears on
       the next change to the field; clearing it when the form opens is the
       page's, as for any message. */
    function requireValue(el, messageId, text) {
        el.addEventListener('input', () => clearFormMessage(messageId));
        el.addEventListener('invalid', (e) => {
            if (!el.validity.valueMissing) return;
            e.preventDefault();
            refuseBlank(el, messageId, text);
        });
    }

    /* A required text field. One of only spaces passes `required`, so the
       submit handler asks the returned check. */
    function requireText(input, messageId, text) {
        const el = field(input);
        requireValue(el, messageId, text);
        const check = () => refuseBlank(el, messageId, text);
        if (el.form) textChecksOf(el.form).add({ el, check });
        return check;
    }

    /* A Save the browser stops (a field missing, a date before its `min`)
       never reaches the submit handler, so a text field of only spaces in the
       same form would go unmentioned until the next try. Every refusal is said
       at once instead: when any field in a form is invalid, each of its
       requireText() fields runs its check too, once per Save. `invalid` does
       not bubble, so the form listens in the capture phase. */
    const textChecks = new WeakMap();
    let checksRun = false;

    function textChecksOf(form) {
        if (!textChecks.has(form)) {
            textChecks.set(form, new Set());
            form.addEventListener('invalid', () => {
                if (checksRun) return;
                checksRun = true;
                setTimeout(() => { checksRun = false; });
                // After this field's own handler, so the first refused field
                // keeps the cursor. A field the form is not using right now
                // (hidden, disabled, read-only, or not required just now, like
                // a password editing leaves as stored) is not asked.
                setTimeout(() => textChecks.get(form).forEach(({ el, check }) => {
                    if (el.disabled || el.readOnly || !el.required || !el.getClientRects().length) return;
                    check();
                }));
            }, true);
        }
        return textChecks.get(form);
    }

    function requireChoice(input, messageId, text) {
        const el = field(input);
        requireValue(el, messageId, text);
        return () => refuseBlank(el, messageId, text);
    }

    const REQUIRED_DATE = 'Date is a required field.';

    function requireDate(input, messageId) {
        requireValue(field(input), messageId, REQUIRED_DATE);
    }

    /* Names in a sentence, each in straight double quotes so a title with
       "and" in it never reads as two, joined with the Oxford comma. The
       server's `packing_lists.join_names` says the same thing. */
    function joinNames(names) {
        const quoted = names.map(name => `"${name}"`);
        if (quoted.length <= 2) return quoted.join(' and ');
        return `${quoted.slice(0, -1).join(', ')}, and ${quoted[quoted.length - 1]}`;
    }

    /* Enter in a field that is how a list is entered from the keyboard (an
       item's name) runs Save & Add Another, not the form's first button
       (Save), which would close the modal after every entry. Only while
       `when()` is true: in edit mode Enter is left to the browser, which
       submits as Save. An Enter already taken (`defaultPrevented`, which is
       how attachAutocomplete() accepts a highlighted suggestion) or still
       composing is left alone, so this must be registered after any
       autocomplete on the same input. `requestSubmit()` runs the browser's
       required-field check and the submit handler, so a missing name is
       refused exactly as Save refuses it. */
    function enterSubmitsWith(input, button, { when = () => true } = {}) {
        field(input).addEventListener('keydown', (e) => {
            if (e.key !== 'Enter' || e.defaultPrevented || e.isComposing || !when()) return;
            e.preventDefault();
            button.form.requestSubmit(button);
        });
    }

    /* The one polite live region every page shares (`#live-status`, in
       base.html). Something that changes only behind a modal, or only by
       moving, is otherwise silent to a screen reader. */
    function announce(text) {
        const region = part('live-status');
        if (region) region.textContent = text;
    }

    window.confirmModal = confirmModal;
    window.alertModal = alertModal;
    window.showFormMessage = showFormMessage;
    window.clearFormMessage = clearFormMessage;
    window.clearFormMessages = clearFormMessages;
    window.clearFormMessagesOn = clearFormMessagesOn;
    window.requireText = requireText;
    window.refuseBlank = refuseBlank;
    window.requireChoice = requireChoice;
    window.requireDate = requireDate;
    window.joinNames = joinNames;
    window.enterSubmitsWith = enterSubmitsWith;
    window.announce = announce;
})();
