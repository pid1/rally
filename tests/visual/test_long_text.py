"""Long task descriptions, folded to their first sentences in a real browser.

`longTextHtml()` (static/long_text.js) decides where a long description folds
and builds the `View more` toggle; a click anywhere on the text opens and
closes it. The cut is worth pinning down — it should end where a sentence
ends, never mid-word at a hard count — and so is the toggle, because a click
on a phone number inside the text has to dial rather than fold.
"""

from __future__ import annotations

import json
import urllib.request

import pytest

TWO_SENTENCES = (
    "The library is open Monday through Thursday between 9am and 6pm, Friday "
    "from 9am to noon, and the first Saturday of the month from 10am to 2pm. "
    "Books can be renewed online anytime up to three times before they are due."
)
LONG = (
    TWO_SENTENCES + " Bring the library card, not a photo of it. Ask at the desk for Dana if "
    "the hold shelf is empty. Parking is behind the building, off Elm Street."
)


@pytest.fixture(scope="module")
def page(browser, live_server):
    context = browser.new_context()
    page = context.new_page()
    page.goto(f"{live_server}/todo")
    page.wait_for_function("typeof longTextHtml === 'function'")
    try:
        yield page
    finally:
        context.close()


def cut(page, text):
    return page.evaluate("(t) => longTextCut(t)", text)


def test_short_text_is_shown_whole(page):
    assert cut(page, "Call the plumber.") is None
    assert cut(page, TWO_SENTENCES) is None
    html = page.evaluate("(t) => longTextHtml(t, 'x')", "Call 800-111-1234.")
    assert "long-text" not in html and "phone-link" in html


def test_long_text_folds_at_a_sentence_end(page):
    fold = cut(page, LONG)
    assert fold is not None and not fold["ellipsis"]
    assert LONG[: fold["cut"]] == TWO_SENTENCES


def test_abbreviations_do_not_end_a_sentence(page):
    text = "x" * 200 + " see Dr. Ruiz first today. " + "Then " + "z" * 120 + ". The end."
    fold = cut(page, text)
    assert text[: fold["cut"]].endswith("first today.")


def test_a_steps_number_does_not_end_a_sentence(page):
    text = "x" * 200 + ".\n1. Heat.\n2. " + "Bake it well, " * 12
    assert text[: cut(page, text)["cut"]].endswith("1. Heat.")


def test_text_with_no_sentence_end_folds_at_a_word(page):
    text = "word " * 100
    fold = cut(page, text)
    assert fold["ellipsis"]
    assert text[fold["cut"]] == " "


def test_a_line_break_counts_as_a_sentence_end(page):
    text = "a" * 120 + "\n" + "b " * 150
    assert cut(page, text)["cut"] == 120


def test_clicking_the_text_toggles_it_and_a_phone_link_does_not(page):
    text = LONG + " Questions: 800-111-1234."
    page.evaluate(
        """(t) => {
            const host = document.createElement('div');
            host.id = 'long-text-probe';
            host.className = 'editable-item-description';
            host.innerHTML = longTextHtml(t, 'probe');
            document.querySelector('main, body').prepend(host);
        }""",
        text,
    )
    probe = page.locator("#long-text-probe .long-text")
    assert page.locator("#long-text-probe .long-text-short").is_visible()
    assert not page.locator("#long-text-probe .long-text-full").is_visible()

    page.locator("#long-text-probe .long-text-short").click()
    assert "is-expanded" in probe.get_attribute("class")
    assert (
        page.locator("#long-text-probe .long-text-toggle").get_attribute("aria-expanded") == "true"
    )

    page.locator("#long-text-probe .long-text-full .phone-link").evaluate(
        "(a) => a.addEventListener('click', (e) => e.preventDefault())"
    )
    page.locator("#long-text-probe .long-text-full .phone-link").click()
    assert "is-expanded" in probe.get_attribute("class")

    page.locator("#long-text-probe .long-text-toggle").click()
    assert "is-expanded" not in probe.get_attribute("class")

    # The open state outlives a re-render under the same key.
    page.locator("#long-text-probe .long-text-short").click()
    html = page.evaluate("(t) => longTextHtml(t, 'probe')", text)
    assert "long-text is-expanded" in html


def test_the_toggle_works_from_the_keyboard(page):
    page.evaluate(
        """(t) => {
            const host = document.createElement('div');
            host.id = 'long-text-keys';
            host.innerHTML = longTextHtml(t, 'keys');
            document.querySelector('main, body').prepend(host);
        }""",
        LONG,
    )
    toggle = page.locator("#long-text-keys .long-text-toggle")
    toggle.focus()
    page.keyboard.press("Enter")
    assert toggle.get_attribute("aria-expanded") == "true"
    page.keyboard.press(" ")
    assert toggle.get_attribute("aria-expanded") == "false"


def test_view_more_sits_under_the_text_and_looks_like_a_disclosure(page):
    page.evaluate(
        """(t) => {
            const host = document.createElement('div');
            host.id = 'long-text-layout';
            host.className = 'editable-item-description';
            host.innerHTML = longTextHtml(t, 'layout');
            document.querySelector('main, body').prepend(host);
        }""",
        LONG,
    )
    text = page.locator("#long-text-layout .long-text-short").bounding_box()
    toggle = page.locator("#long-text-layout .long-text-toggle")
    box = toggle.bounding_box()
    # Below the text's last line, not beside it, and a full target tall.
    assert box["y"] >= text["y"] + text["height"] - 1
    target = page.evaluate(
        "() => parseFloat(getComputedStyle(document.documentElement)"
        ".getPropertyValue('--target-min')) * 16"
    )
    assert box["height"] >= target - 0.5
    style = toggle.evaluate(
        """(el) => {
            const s = getComputedStyle(el);
            return {
                underline: s.textDecorationLine,
                italic: s.fontStyle,
                caret: getComputedStyle(el, '::before').content,
            };
        }"""
    )
    assert style == {"underline": "none", "italic": "normal", "caret": '"▸"'}
    toggle.click()
    assert toggle.evaluate("(el) => getComputedStyle(el, '::before').content") == '"▾"'


@pytest.mark.parametrize("size", [(1440, 900), (390, 844)])
def test_a_recipe_kept_in_a_meals_notes_folds_and_keeps_its_lines(browser, live_server, size):
    notes = (
        "About 50 min. Serves 3.\n\nINGREDIENTS: 1 lb chicken, flour, eggs, breadcrumbs, "
        "parmesan, marinara, mozzarella, spaghetti, garlic bread, olive oil, salt, pepper and a salad kit to serve on the side.\n\n"
        "1. Heat the oven to 425 degrees.\n2. Bread the chicken.\n3. Bake for 12 minutes, until the cheese is golden."
    )
    body = json.dumps({"date": "2099-07-01", "plan": "Fold probe", "notes": notes}).encode()
    headers = {"Content-Type": "application/json"}
    url = f"{live_server}/api/meal-planner"
    with urllib.request.urlopen(
        urllib.request.Request(url, data=body, headers=headers, method="POST"), timeout=5
    ) as response:
        meal = json.load(response)
    context = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = context.new_page()
    try:
        page.goto(f"{live_server}/meal-planner", wait_until="networkidle")
        row = page.locator(f'.day-box-entry[data-id="{meal["id"]}"]')
        shown = row.locator(".meal-notes")
        assert "3. Bake" not in shown.inner_text()
        folded = shown.bounding_box()["height"]
        row.locator(".long-text-toggle").click()
        assert "degrees.\n2. Bread the chicken.\n3. Bake" in shown.inner_text()
        assert shown.bounding_box()["height"] > folded
        # What matters stays in sight either way.
        assert "Allergies: Emma (egg)" in row.locator(".meal-allergies").inner_text()
    finally:
        context.close()
        urllib.request.urlopen(
            urllib.request.Request(f"{url}/{meal['id']}", method="DELETE"), timeout=5
        ).close()
