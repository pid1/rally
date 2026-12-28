"""A medication's dose: the amount's rules, the units, and how the two read."""

import pytest

from rally import dose


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("1", "1"),
        ("  2 ", "2"),
        (".5", "0.5"),
        ("7.50", "7.5"),
        ("10.0", "10"),
        ("1/2", "1/2"),
        ("2/4", "1/2"),
        ("3/2", "1 1/2"),
        ("1 1/2", "1 1/2"),
        ("1 / 2", "1/2"),
        ("½", "1/2"),
        ("1½", "1 1/2"),
        ("4/2", "2"),
    ],
)
def test_an_amount_is_stored_tidied(typed, stored):
    assert dose.clean_amount(typed) == stored


@pytest.mark.parametrize(
    ("typed", "words"),
    [
        ("", "Enter an amount."),
        ("1-2", "Enter one amount, like 1, 0.5, or 1/2."),
        ("1 to 2", "Enter one amount, like 1, 0.5, or 1/2."),
        ("1/0", "Enter one amount, like 1, 0.5, or 1/2."),
        ("two", "Enter one amount, like 1, 0.5, or 1/2."),
        ("0", "The amount has to be more than 0."),
        ("0/3", "The amount has to be more than 0."),
        ("1001", "The amount can be at most 1000."),
    ],
)
def test_an_amount_that_is_not_one_number_is_refused(typed, words):
    with pytest.raises(ValueError, match=words):
        dose.clean_amount(typed)


@pytest.mark.parametrize(
    ("amount", "unit", "label"),
    [
        ("1", "tablet", "1 tablet"),
        ("2", "tablet", "2 tablets"),
        ("1/2", "tablet", "½ tablet"),
        ("1 1/2", "tablet", "1½ tablets"),
        ("0.5", "tablet", "0.5 tablet"),
        ("1 3/5", "tablet", "1 3/5 tablets"),
        ("5", "mL", "5 mL"),
        ("2", "patch", "2 patches"),
        ("1", "patch", "1 patch"),
    ],
)
def test_a_dose_reads_in_the_right_number(amount, unit, label):
    assert dose.label(amount, unit) == label


def test_a_dose_missing_a_half_reads_as_nothing():
    assert dose.label(None, "tablet") is None
    assert dose.label("1", None) is None
    assert dose.label("1", "tsp") is None


def test_the_dropdown_reads_every_unit_in_a_neutral_form():
    assert dose.neutral("tablet") == "tablet(s)"
    assert dose.neutral("patch") == "patch(es)"
    assert dose.neutral("mL") == "mL"
    keys = [unit.key for _, units in dose.groups() for unit in units]
    assert keys == [unit.key for unit in dose.UNITS]


def test_strength_and_spoons_are_not_units():
    """Strength goes in the name, and liquids are measured in mL."""
    for left_out in ("mg", "mcg", "g", "IU", "tsp", "tbsp"):
        with pytest.raises(ValueError):
            dose.check_unit(left_out)
