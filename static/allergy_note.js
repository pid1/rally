/* What a food's allergen warnings say, in one line, wherever Rally shows them:
 * a meal on the Meal Planner, an item just added to the Shopping List. The
 * recipe page says the same through `allergens.note_text()`.
 *
 *   allergyNoteText(warnings) → string   "Allergies: Emma (egg, cashew), Jake (peanut)",
 *                                        or '' for no warnings. Plain text: the
 *                                        caller escapes it.
 *
 * `warnings` is an `allergen_warnings` list. It comes from a word list, so no
 * note never means a food is safe.
 */
(function () {
    'use strict';

    function allergyNoteText(warnings) {
        const byMember = new Map();
        (warnings || []).forEach(({ member, allergen, label }) => {
            if (!byMember.has(member)) byMember.set(member, []);
            // Rally's own labels are capitalized for the form; a typed one is a name.
            byMember.get(member).push(allergen === 'other' ? label : label.toLowerCase().replace(' (any)', ''));
        });
        if (byMember.size === 0) return '';
        const people = Array.from(byMember, ([member, foods]) => `${member} (${foods.join(', ')})`);
        return `Allergies: ${people.join(', ')}`;
    }

    window.allergyNoteText = allergyNoteText;
})();
