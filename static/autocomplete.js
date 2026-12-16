/* A text field's suggestion menu: the Shopping list's item names, and on the
 * Packing Lists page both item names and bags, and a meal's recipe.
 *
 * Markup contract:
 *
 *   .autocomplete-wrap
 *     > input[role=combobox][aria-controls=<menu id>]
 *     + .autocomplete-menu[role=listbox]
 *
 * The page supplies where suggestions come from and what accepting one does;
 * this owns everything between — the debounce, the sequence guard that drops
 * a reply arriving after a newer keystroke's, ↑/↓/Enter/Esc, the menu, and the
 * optional × that forgets a suggestion.
 *
 *   const field = attachAutocomplete({
 *       input, menu,
 *       source: async (query) => [suggestion, …],
 *       label: (suggestion) => ({ name, detail }),  // detail is optional
 *       onAccept: (suggestion) => void,             // after the field is filled
 *       onForget: async (suggestion) => void,       // omit for no ×
 *       enabled: () => bool,                        // e.g. add mode only
 *       scrollBox,                                  // the .modal-body the menu is shown inside
 *       addOption: (query) => bool,                 // optional: offer `+ Add "<query>"` last
 *       chip: { label: (suggestion) => text,        // optional: show a pick as a .field-chip
 *               clearLabel: 'Clear bag',
 *               onEnter: () => void },              // Enter on the chip; default submits the form
 *   })
 *
 * Enter with nothing highlighted is left alone, so it submits what was typed:
 * a suggestion menu must never stand between somebody and a new item.
 *
 * `addOption` says whether the query, trimmed, would be something new. When
 * it does, the menu ends with `+ Add "<query>"`, and accepting it hands
 * `onAccept` (and `chip.label`) `{ isNew: true, name }` in place of a
 * suggestion from `source`.
 *
 * With `chip`, an accepted pick replaces the input with a `.field-chip`
 * (`.field-chip-text` + a `.field-chip-dismiss` ×) inside the wrap, and focus
 * moves to the ×. The × (a click, Space, Backspace or Delete) brings the
 * empty input back and puts the cursor in it; Enter on it submits instead, as
 * Enter in the field would. A pick or a × fires `change` on the input, so
 * `clearFormMessagesOn()` hears it; `choose()` and `clear()` from the page
 * fire nothing.
 *
 * It returns:
 *   close()                — close the menu
 *   choose(suggestion)     — show this pick as the chip (chip mode)
 *   clear({ focus })       — back to the empty input; `focus` puts the cursor in it
 *   chosen()               — the pick the chip shows, or null
 *   search()               — look the input's text up now and open the menu
 */
(function () {
    'use strict';

    const DEBOUNCE_MS = 150;

    function attachAutocomplete(config) {
        const { input, menu, source, label, onAccept, onForget, scrollBox, addOption, chip } = config;
        const enabled = config.enabled || (() => true);

        let suggestions = [];
        let active = -1;
        let sequence = 0;
        let timer = null;
        let picked = null;

        // What an option reads as: the page's words, or `+ Add "<name>"`.
        function optionLabel(suggestion) {
            return suggestion.isNew ? { name: `+ Add "${suggestion.name}"` } : label(suggestion);
        }

        // The chip lives in the wrap beside the input and takes its place.
        let chipEl = null;
        let chipText = null;
        let chipDismiss = null;
        if (chip) {
            chipEl = document.createElement('div');
            chipEl.className = 'field-chip';
            chipEl.hidden = true;
            chipText = document.createElement('span');
            chipText.className = 'field-chip-text';
            chipDismiss = document.createElement('button');
            chipDismiss.type = 'button';
            chipDismiss.className = 'field-chip-dismiss';
            chipDismiss.setAttribute('aria-label', chip.clearLabel || 'Clear');
            chipDismiss.textContent = '×';
            chipEl.append(chipText, chipDismiss);
            input.after(chipEl);
            const dismiss = () => {
                clear({ focus: true });
                input.dispatchEvent(new Event('change', { bubbles: true }));
            };
            chipDismiss.addEventListener('click', dismiss);
            // Enter on the chip does what Enter in the field does: submit
            // (`chip.onEnter`, else the form's own submit), so a pick by
            // keyboard is type, Enter, Enter. Clearing is a click, Space,
            // Backspace or Delete.
            chipDismiss.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    if (chip.onEnter) chip.onEnter();
                    else if (input.form) input.form.requestSubmit();
                } else if (e.key === 'Backspace' || e.key === 'Delete') {
                    e.preventDefault();
                    dismiss();
                }
            });
        }

        function choose(suggestion) {
            if (!chip) return;
            if (!suggestion) {
                clear();
                return;
            }
            picked = suggestion;
            chipText.textContent = chip.label(suggestion);
            input.value = '';
            input.hidden = true;
            chipEl.hidden = false;
        }

        function clear({ focus = false } = {}) {
            picked = null;
            if (chip) {
                chipEl.hidden = true;
                input.hidden = false;
            }
            input.value = '';
            close();
            if (focus) input.focus();
        }

        function close() {
            sequence++; // a reply still on its way must not reopen the menu
            suggestions = [];
            active = -1;
            menu.classList.remove('open');
            menu.innerHTML = '';
            input.setAttribute('aria-expanded', 'false');
        }

        function render() {
            if (suggestions.length === 0) {
                close();
                return;
            }
            menu.innerHTML = suggestions.map((suggestion, index) => {
                const { name, detail } = optionLabel(suggestion);
                return `
                    <div class="autocomplete-option ${index === active ? 'active' : ''}"
                         role="option" aria-selected="${index === active}" data-index="${index}">
                        <span class="autocomplete-name">${escapeHtml(name)}</span>
                        ${detail ? `<span class="autocomplete-detail">${escapeHtml(detail)}</span>` : ''}
                        ${onForget && !suggestion.isNew ? `<button type="button" class="autocomplete-dismiss" data-dismiss="${index}"
                                aria-label="Forget ${escapeHtml(name)}">×</button>` : ''}
                    </div>
                `;
            }).join('');
            menu.classList.add('open');
            input.setAttribute('aria-expanded', 'true');
            revealMenu();
        }

        /* A modal body is a scroll box, so the menu cannot spill outside it:
         * whatever part of it is below the box's bottom edge is out of sight.
         * Scroll just far enough to bring the whole (height-capped) menu into
         * view, and never so far that the field being typed in goes above the
         * top. When the menu already fits, nothing moves.
         *
         * This replaced scrolling to the top on every keystroke, which suited
         * a field at the top of its form and threw any field lower down (a
         * packing list item's Bag) to the bottom edge, its menu out of sight. */
        function revealMenu() {
            if (!scrollBox) return;
            const box = scrollBox.getBoundingClientRect();
            const hidden = menu.getBoundingClientRect().bottom - box.bottom;
            if (hidden <= 0) return;
            const room = input.getBoundingClientRect().top - box.top;
            scrollBox.scrollTop += Math.min(hidden, Math.max(0, room));
        }

        async function lookup() {
            const query = input.value.trim();
            if (!query) {
                close();
                return;
            }
            const mine = ++sequence;
            try {
                const found = await source(query);
                if (mine !== sequence) return; // a newer keystroke already answered
                suggestions = found || [];
                if (addOption && addOption(query)) suggestions = [...suggestions, { isNew: true, name: query }];
                active = -1;
                render();
            } catch (error) {
                console.error('Error fetching suggestions:', error);
            }
        }

        function highlight(index) {
            active = index;
            menu.querySelectorAll('.autocomplete-option').forEach((el, i) => {
                el.classList.toggle('active', i === index);
                el.setAttribute('aria-selected', String(i === index));
            });
            const current = menu.querySelector('.autocomplete-option.active');
            if (current) current.scrollIntoView({ block: 'nearest' });
        }

        function accept(index) {
            const suggestion = suggestions[index];
            if (!suggestion) return;
            input.value = suggestion.isNew ? suggestion.name : label(suggestion).name;
            if (onAccept) onAccept(suggestion);
            close();
            if (chip) {
                choose(suggestion);
                chipDismiss.focus();
                input.dispatchEvent(new Event('change', { bubbles: true }));
            } else {
                input.focus();
            }
        }

        async function forget(index) {
            const suggestion = suggestions[index];
            if (!suggestion) return;
            try {
                await onForget(suggestion);
                suggestions = suggestions.filter(s => s !== suggestion);
                active = -1;
                render();
            } catch (error) {
                console.error('Error removing suggestion:', error);
            }
        }

        input.addEventListener('input', () => {
            if (!enabled()) return;
            clearTimeout(timer);
            timer = setTimeout(lookup, DEBOUNCE_MS);
        });

        input.addEventListener('keydown', (e) => {
            const open = menu.classList.contains('open');
            if (e.key === 'ArrowDown' && open) {
                e.preventDefault();
                highlight((active + 1) % suggestions.length);
            } else if (e.key === 'ArrowUp' && open) {
                e.preventDefault();
                highlight((active - 1 + suggestions.length) % suggestions.length);
            } else if (e.key === 'Enter') {
                if (open && active >= 0) {
                    e.preventDefault();
                    accept(active);
                }
            } else if (e.key === 'Escape' && open) {
                // Closing the menu is all Esc does here; it should not also
                // close the modal underneath.
                e.stopPropagation();
                close();
            }
        });

        // Delayed so a click on an option lands before the menu closes.
        input.addEventListener('blur', () => setTimeout(close, DEBOUNCE_MS));
        menu.addEventListener('mousedown', (e) => e.preventDefault());
        menu.addEventListener('click', (e) => {
            const dismiss = e.target.closest('.autocomplete-dismiss');
            if (dismiss) {
                e.preventDefault();
                e.stopPropagation();
                forget(parseInt(dismiss.dataset.dismiss, 10));
                return;
            }
            const option = e.target.closest('.autocomplete-option');
            if (option) accept(parseInt(option.dataset.index, 10));
        });

        return {
            close,
            choose,
            clear,
            chosen: () => picked,
            search: () => {
                clearTimeout(timer);
                lookup();
            },
        };
    }

    window.attachAutocomplete = attachAutocomplete;
})();
