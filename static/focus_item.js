/*
 * Deep links to one row: /todos/<id> and /shopping/items/<id> (#widget links).
 *
 *   revealItem(container, id, missingText)
 *       Scroll the row whose data-id is `id` inside `container` to the middle
 *       of the screen, mark it with `.is-linked` and tell a screen reader. A
 *       row that is not on the page (done, deleted, or hidden by a filter)
 *       is said instead, so a link never just lands on a list silently.
 *       Runs once per page load: later re-renders don't scroll the page away
 *       from wherever someone has moved on to.
 */
(function () {
    'use strict';

    let revealed = false;

    function revealItem(container, id, missingText) {
        if (revealed || id == null) return;
        revealed = true;
        const row = container.querySelector(`[data-id="${CSS.escape(String(id))}"]`);
        if (!row) {
            const note = document.createElement('p');
            note.className = 'linked-missing';
            note.setAttribute('role', 'status');
            note.textContent = missingText;
            container.before(note);
            return;
        }
        row.classList.add('is-linked');
        row.scrollIntoView({ block: 'center' });
        const title = row.querySelector('.editable-item-title');
        if (window.announce && title) window.announce(`Showing ${title.textContent.trim()}`);
    }

    window.revealItem = revealItem;
})();
