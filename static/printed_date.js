/* A date typed the way packaging prints it: month and year, sometimes a day.
 *
 * A date picker cannot hold "03/2028", and most medicine and food is stamped
 * exactly like that. So a printed date is three controls written by the
 * `printed_date_fields` macro in templates/_printed_date_fields.html: a Month
 * select, an optional Day and a Year. Rally counts a month alone as good until
 * its last day (`_printed_date` in schemas.py), so what is sent is `YYYY-MM`
 * or `YYYY-MM-DD`.
 *
 *   readPrintedDate(prefix)          { value, error }: value is null when all
 *                                    three are blank; error is the text to
 *                                    show when they don't make a date
 *   fillPrintedDate(prefix, value)   put a stored YYYY-MM-DD, or nothing, in
 */
(function () {
    'use strict';

    const control = (prefix, part) => document.getElementById(`${prefix}-${part}`);

    function readPrintedDate(prefix) {
        const month = control(prefix, 'month').value;
        const day = control(prefix, 'day').value.trim();
        let year = control(prefix, 'year').value.trim();
        if (!month && !day && !year) return { value: null, error: null };
        // "EXP 03/28" is how a lot of it is stamped.
        if (/^\d{2}$/.test(year)) year = `20${year}`;
        if (!month || !/^20\d{2}$/.test(year)) {
            return { value: null, error: 'Enter the month and year, or leave all three blank.' };
        }
        if (!day) return { value: `${year}-${month}`, error: null };
        const last = new Date(Number(year), Number(month), 0).getDate();
        if (!/^\d{1,2}$/.test(day) || Number(day) < 1 || Number(day) > last) {
            return { value: null, error: `${MONTHS[Number(month) - 1]} ${year} has no day ${day}.` };
        }
        return { value: `${year}-${month}-${day.padStart(2, '0')}`, error: null };
    }

    function fillPrintedDate(prefix, value) {
        const [year, month, day] = value ? value.split('-') : ['', '', ''];
        control(prefix, 'month').value = month;
        control(prefix, 'day').value = day ? String(Number(day)) : '';
        control(prefix, 'year').value = year;
    }

    window.readPrintedDate = readPrintedDate;
    window.fillPrintedDate = fillPrintedDate;
})();
