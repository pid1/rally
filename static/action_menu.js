/* A small menu of commands behind one button (#370): the event detail view's
 * ⋯, holding `Notify attendees` and `Duplicate`.
 *
 * Markup contract:
 *
 *   <div class="action-menu">
 *       <button type="button" class="action-menu-toggle" data-action-menu-toggle
 *               aria-haspopup="menu" aria-expanded="false"
 *               aria-controls="<menu id>" aria-label="More actions" title="More actions">⋯</button>
 *       <div class="action-menu-list" id="<menu id>" role="menu" hidden>
 *           <button type="button" class="action-menu-item" role="menuitem">…</button>
 *       </div>
 *   </div>
 *
 * The page wires each item's own click, and shows or hides an item with its
 * `hidden` attribute; this file only opens, closes and moves focus, through
 * listeners on the document, so a menu drawn after load works with nothing
 * to attach. Choosing an item closes the menu after the item's own handler
 * has run.
 *
 * It holds commands, never content, which is why it is not the "second modal
 * chassis" Rally otherwise refuses: nothing is read or edited in it.
 *
 * Loaded by base.html on every page.
 *
 *   closeActionMenus()   close every open menu, focus left where it is: what a
 *                        page calls when it redraws what a menu belongs to.
 */
(function () {
    'use strict';

    function menuOf(toggle) {
        return document.getElementById(toggle.getAttribute('aria-controls'));
    }

    function toggleOf(menu) {
        return document.querySelector(`[data-action-menu-toggle][aria-controls="${menu.id}"]`);
    }

    function items(menu) {
        return [...menu.querySelectorAll('[role="menuitem"]')].filter(item => !item.hidden && !item.disabled);
    }

    function open(toggle, focusFirst) {
        closeAll();
        const menu = menuOf(toggle);
        if (!menu) return;
        menu.hidden = false;
        toggle.setAttribute('aria-expanded', 'true');
        if (focusFirst) {
            const first = items(menu)[0];
            if (first) first.focus();
        }
    }

    function close(menu, returnFocus) {
        if (!menu || menu.hidden) return;
        menu.hidden = true;
        const toggle = toggleOf(menu);
        if (!toggle) return;
        toggle.setAttribute('aria-expanded', 'false');
        if (returnFocus) toggle.focus();
    }

    function closeAll() {
        document.querySelectorAll('.action-menu-list:not([hidden])').forEach(menu => close(menu, false));
    }

    window.closeActionMenus = closeAll;

    document.addEventListener('click', function (event) {
        const toggle = event.target.closest('[data-action-menu-toggle]');
        if (toggle) {
            const menu = menuOf(toggle);
            if (menu && !menu.hidden) close(menu, false);
            // `detail` is 0 for a click made with Enter or Space, which is
            // when focus belongs on the first item.
            else open(toggle, event.detail === 0);
            return;
        }
        const item = event.target.closest('.action-menu-list [role="menuitem"]');
        if (item) {
            close(item.closest('.action-menu-list'), true);
            return;
        }
        // A click anywhere else closes an open menu and goes on to whatever
        // it landed on.
        closeAll();
    });

    document.addEventListener('keydown', function (event) {
        const toggle = event.target.closest && event.target.closest('[data-action-menu-toggle]');
        if (toggle && event.key === 'ArrowDown') {
            event.preventDefault();
            open(toggle, true);
            return;
        }
        const menu = event.target.closest && event.target.closest('.action-menu-list');
        const openMenu = menu || (toggle && !menuOf(toggle).hidden ? menuOf(toggle) : null);
        if (!openMenu) return;
        if (event.key === 'Escape') {
            // Only the menu closes, not the modal it sits in.
            event.preventDefault();
            event.stopPropagation();
            close(openMenu, true);
            return;
        }
        if (!menu) return;
        const list = items(menu);
        const at = list.indexOf(document.activeElement);
        let next = null;
        if (event.key === 'ArrowDown') next = list[(at + 1) % list.length];
        else if (event.key === 'ArrowUp') next = list[(at - 1 + list.length) % list.length];
        else if (event.key === 'Home') next = list[0];
        else if (event.key === 'End') next = list[list.length - 1];
        if (next) {
            event.preventDefault();
            next.focus();
        }
    });

    // Tabbing out of a menu, or anything else that takes focus away from both
    // it and its button, closes it.
    document.addEventListener('focusout', function (event) {
        const menu = event.target.closest && event.target.closest('.action-menu-list');
        if (!menu || menu.hidden) return;
        const to = event.relatedTarget;
        if (to && (menu.contains(to) || to === toggleOf(menu))) return;
        // No relatedTarget is a click on something that takes no focus; the
        // click listener settles that one.
        if (!to) return;
        close(menu, false);
    });
})();
