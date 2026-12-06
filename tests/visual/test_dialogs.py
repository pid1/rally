"""The shared dialog's `choices` (#313): a question with an answer to pick.

`confirmModal()` without `choices` is pinned wherever a page asks; what is
pinned here is the radios: drawn with nothing chosen, the verb waiting for one,
and the promise resolving to the value picked.
"""

from __future__ import annotations

import pytest

ASK = """() => {
    window.__answer = 'pending';
    confirmModal({
        title: 'Remove packing list',
        messageHtml: '"<strong>Beach day</strong>" is on Saturday, Oct 10, 2026.',
        confirmLabel: 'Save',
        choices: [
            { value: 'keep', labelHtml: 'Keep it on Saturday' },
            { value: 'remove', labelHtml: 'Remove <strong>it</strong>' },
        ],
    }).then(answer => { window.__answer = answer; });
}"""


@pytest.fixture
def page(browser, live_server):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    try:
        page.goto(live_server + "/styleguide", wait_until="networkidle")
        yield page
    finally:
        page.close()
        context.close()


def test_choices_wait_for_one_and_answer_with_it(page):
    page.evaluate(ASK)
    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    radios = page.locator('#dialog-modal-choices input[type="radio"]')
    assert radios.count() == 2
    assert (
        page.evaluate(
            "() => [...document.querySelectorAll('#dialog-modal-choices input')].some(i => i.checked)"
        )
        is False
    )
    assert page.is_disabled("#btn-dialog-modal-confirm")
    # A label carries markup, as the message does.
    assert page.inner_text("#dialog-modal-choices strong") == "it"

    radios.nth(1).check()
    assert page.is_enabled("#btn-dialog-modal-confirm")
    page.click("#btn-dialog-modal-confirm")
    page.wait_for_function("window.__answer !== 'pending'")
    assert page.evaluate("window.__answer") == "remove"
    assert not page.is_visible("#dialog-modal-overlay")


def test_cancel_answers_false_and_the_next_question_starts_unchosen(page):
    page.evaluate(ASK)
    page.locator('#dialog-modal-choices input[value="keep"]').check()
    page.click("#btn-dialog-modal-cancel")
    page.wait_for_function("window.__answer !== 'pending'")
    assert page.evaluate("window.__answer") is False

    page.evaluate(ASK)
    assert page.is_disabled("#btn-dialog-modal-confirm")
    assert not page.is_checked('#dialog-modal-choices input[value="keep"]')


def test_a_question_without_choices_is_unchanged(page):
    page.evaluate(ASK)
    page.click("#btn-dialog-modal-cancel")
    page.click("#sg-dialog-confirm")
    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    assert not page.is_visible("#dialog-modal-choices")
    assert page.is_enabled("#btn-dialog-modal-confirm")


ASK_MANY = """() => {
    window.__answer = 'pending';
    confirmModal({
        title: 'Reset',
        messageHtml: 'Reset which parts of <strong>Scouts</strong>?',
        confirmLabel: 'Reset',
        choices: [
            { value: 'when', labelHtml: 'When' },
            { value: 'who', labelHtml: 'Who' },
            { value: 'reminders', labelHtml: 'Reminders' },
        ],
        multiple: true,
    }).then(answer => { window.__answer = answer; });
}"""


def test_multiple_draws_checkboxes_and_answers_with_every_one_checked(page):
    """`multiple: true` (#362): checkboxes, none checked, the verb waiting for
    one, and the checked values in the order given."""
    page.evaluate(ASK_MANY)
    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    boxes = page.locator('#dialog-modal-choices input[type="checkbox"]')
    assert boxes.count() == 3
    assert page.get_attribute("#dialog-modal-choices", "role") == "group"
    assert page.is_disabled("#btn-dialog-modal-confirm")

    boxes.nth(2).check()
    boxes.nth(0).check()
    assert page.is_enabled("#btn-dialog-modal-confirm")
    boxes.nth(2).uncheck()
    boxes.nth(0).uncheck()
    assert page.is_disabled("#btn-dialog-modal-confirm")

    boxes.nth(2).check()
    boxes.nth(0).check()
    page.click("#btn-dialog-modal-confirm")
    page.wait_for_function("window.__answer !== 'pending'")
    assert page.evaluate("window.__answer") == ["when", "reminders"]


def test_a_single_choice_question_after_a_multiple_one_is_radios_again(page):
    page.evaluate(ASK_MANY)
    page.click("#btn-dialog-modal-cancel")
    page.evaluate(ASK)
    assert page.locator('#dialog-modal-choices input[type="radio"]').count() == 2
    assert page.get_attribute("#dialog-modal-choices", "role") == "radiogroup"


def test_all_checks_and_unchecks_every_choice_and_is_never_an_answer(page):
    """`allLabel` (#362): All checks or unchecks every choice, and reads
    checked exactly when every one is."""
    page.evaluate(ASK_MANY.replace("multiple: true,", "multiple: true, allLabel: 'All',"))
    page.wait_for_selector("#dialog-modal-overlay", state="visible")
    all_box = page.locator("#dialog-modal-choice-all")
    boxes = page.locator('#dialog-modal-choices input[name="dialog-modal-choice"]')
    assert page.inner_text("#dialog-modal-choices label >> nth=0") == "All"
    assert not all_box.is_checked()

    all_box.check()
    assert [boxes.nth(i).is_checked() for i in range(3)] == [True, True, True]
    assert page.is_enabled("#btn-dialog-modal-confirm")

    boxes.nth(1).uncheck()
    assert not all_box.is_checked()
    assert [boxes.nth(i).is_checked() for i in range(3)] == [True, False, True]

    # Checking the last one by hand checks All.
    boxes.nth(1).check()
    assert all_box.is_checked()

    # Unchecking All unchecks every one.
    all_box.uncheck()
    assert [boxes.nth(i).is_checked() for i in range(3)] == [False, False, False]
    assert page.is_disabled("#btn-dialog-modal-confirm")

    for i in range(3):
        boxes.nth(i).check()
    assert all_box.is_checked()
    page.click("#btn-dialog-modal-confirm")
    page.wait_for_function("window.__answer !== 'pending'")
    assert page.evaluate("window.__answer") == ["when", "who", "reminders"]


def test_no_all_without_all_label(page):
    page.evaluate(ASK_MANY)
    assert page.locator("#dialog-modal-choice-all").count() == 0
