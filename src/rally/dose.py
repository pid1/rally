"""A medication's dose: an amount and a unit, and how the two read together.

The amount is a whole number, a decimal or a fraction (``1``, ``7.5``,
``1/2``, ``1 1/2``, ``½``), never a range: one dose is one amount. It is
stored as typed, tidied (``.5`` is ``0.5``, ``2/4`` is ``1/2``, ``3/2`` is
``1 1/2``) and read back with fraction glyphs (``1½``).

The unit is a key from ``UNITS``. Its dropdown shows a neutral form
(``tablet(s)``); everywhere else the dose reads in the right number
(``1 tablet``, ``1½ tablets``, ``5 mL``).

Nothing here judges a dose. Strength (mg, mcg) belongs in the name, and
spoons are left out on purpose: liquids are measured in mL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction


@dataclass(frozen=True)
class Unit:
    key: str
    singular: str
    plural: str
    neutral: str  # the dropdown's form, for any amount
    group: str


def _unit(key: str, group: str, plural: str | None = None, neutral: str | None = None) -> Unit:
    plural = plural or f"{key}s"
    return Unit(key, key, plural, neutral or f"{key}(s)", group)


PILLS = "Pills and solids"
LIQUIDS = "Liquids"
DROPS = "Drops and sprays"
SKIN = "On the skin"
OTHER = "Injections and specialty"

UNITS: tuple[Unit, ...] = (
    _unit("tablet", PILLS),
    _unit("capsule", PILLS),
    _unit("caplet", PILLS),
    _unit("chewable", PILLS),
    _unit("softgel", PILLS),
    _unit("lozenge", PILLS),
    _unit("packet", PILLS),
    _unit("mL", LIQUIDS, plural="mL", neutral="mL"),
    _unit("drop", DROPS),
    _unit("spray", DROPS),
    _unit("puff", DROPS),
    _unit("patch", SKIN, plural="patches", neutral="patch(es)"),
    _unit("application", SKIN),
    _unit("pump", SKIN),
    _unit("unit", OTHER),
    _unit("injection", OTHER),
    _unit("vial", OTHER),
)

BY_KEY = {unit.key: unit for unit in UNITS}

MAX_AMOUNT = 1000

AMOUNT_MESSAGE = "Enter one amount, like 1, 0.5, or 1/2."

_GLYPHS = {
    "1/2": "½",
    "1/3": "⅓",
    "2/3": "⅔",
    "1/4": "¼",
    "3/4": "¾",
    "1/8": "⅛",
    "3/8": "⅜",
    "5/8": "⅝",
    "7/8": "⅞",
}
_FROM_GLYPH = {glyph: text for text, glyph in _GLYPHS.items()}

_WHOLE = re.compile(r"\d+")
_DECIMAL = re.compile(r"\d*\.\d+")
_FRACTION = re.compile(r"(?:(\d+)\s+)?(\d+)\s*/\s*(\d+)")


def groups() -> list[tuple[str, list[Unit]]]:
    """The units under their headings, in dropdown order."""
    out: dict[str, list[Unit]] = {}
    for unit in UNITS:
        out.setdefault(unit.group, []).append(unit)
    return list(out.items())


def _value(amount: str) -> Fraction:
    if "/" in amount:
        whole, _, part = amount.rpartition(" ")
        return int(whole or 0) + Fraction(part)
    return Fraction(Decimal(amount))


def clean_amount(text: str | None) -> str:
    """The amount as stored, or ValueError with words for the form."""
    text = (text or "").strip()
    for glyph, part in _FROM_GLYPH.items():
        text = re.sub(rf"(\d)\s*{glyph}", rf"\1 {part}", text).replace(glyph, part)
    if not text:
        raise ValueError("Enter an amount.")
    if _WHOLE.fullmatch(text):
        value, stored = Fraction(int(text)), str(int(text))
    elif _DECIMAL.fullmatch(text):
        try:
            number = Decimal(text).normalize()
        except InvalidOperation as exc:
            raise ValueError(AMOUNT_MESSAGE) from exc
        value, stored = Fraction(number), format(number, "f")
    elif match := _FRACTION.fullmatch(text):
        whole, top, bottom = (int(part) if part else 0 for part in match.groups())
        if not bottom:
            raise ValueError(AMOUNT_MESSAGE)
        value = whole + Fraction(top, bottom)
        whole, part = divmod(value, 1)
        stored = (
            " ".join(bit for bit in (str(whole) if whole else "", str(part) if part else "") if bit)
            or "0"
        )
    else:
        raise ValueError(AMOUNT_MESSAGE)
    if value <= 0:
        raise ValueError("The amount has to be more than 0.")
    if value > MAX_AMOUNT:
        raise ValueError(f"The amount can be at most {MAX_AMOUNT}.")
    return stored


def check_unit(key: str | None) -> str:
    """A unit key, or ValueError."""
    if not key:
        raise ValueError("Choose a unit.")
    if key not in BY_KEY:
        raise ValueError("Choose a unit from the list.")
    return key


def amount_label(amount: str) -> str:
    """``1 1/2`` → ``1½``; a fraction with no glyph stays ``1 3/5``."""
    whole, _, part = amount.rpartition(" ") if "/" in amount else ("", "", amount)
    glyph = _GLYPHS.get(part)
    if glyph:
        return f"{whole}{glyph}"
    return f"{whole} {part}".strip()


def neutral(unit: str | None) -> str | None:
    """The unit as the dropdown reads it, ``tablet(s)``, for any amount."""
    found = BY_KEY.get(unit or "")
    return found.neutral if found else None


def label(amount: str | None, unit: str | None) -> str | None:
    """How a dose reads: ``1 tablet``, ``½ tablet``, ``1½ tablets``, ``5 mL``.

    None when either half is missing (a row from before the split).
    """
    found = BY_KEY.get(unit or "")
    if not amount or found is None:
        return None
    try:
        many = _value(amount) > 1
    except ValueError, ZeroDivisionError, InvalidOperation:
        many = False
    return f"{amount_label(amount)} {found.plural if many else found.singular}"
