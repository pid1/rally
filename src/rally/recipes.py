"""What Rally reads out of a recipe: search, and what has to happen ahead of time.

A recipe is stored as it was written (``models.Recipe``): ingredient lines in
their groups, and steps in order. Everything here is worked out from that text
when it is asked for and never stored, so a recipe edited later cannot keep an
old answer beside its new steps.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rally.models import Recipe

# A step this long or longer decides when cooking has to start. Shorter ones
# are part of making dinner, and flagging them would bury the ones that matter.
LONG_STEP_MINUTES = 60

_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "sixty": 60,
    "ninety": 90,
    "a couple of": 2,
    "half": 0.5,
    "half a": 0.5,
    "half an": 0.5,
    "a half": 0.5,
    "one half": 0.5,
}
# Longest first, so "half an" is not read as "half". "1 1/2" before "1".
_NUMBER = (
    rf"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|{'|'.join(sorted(_WORDS, key=len, reverse=True))})"
)
_DURATION = re.compile(
    r"(?P<rate>\b(?:every|once|twice|times|per)\s+)?"
    rf"(?<![\w/.])(?:(?P<low>{_NUMBER})\s*(?:-|–|—|to|or)\s*)?(?P<high>{_NUMBER})[\s-]*"
    r"(?P<unit>hours?|hrs?|minutes?|mins?|days?)\b\.?(?!-old|\s+old)"
    # "1 hour 30 minutes", "an hour and fifteen minutes", "an hour and a half"
    rf"(?:,?\s*(?:and\s+)?(?:(?P<more>{_NUMBER})[\s-]*min(?:ute)?s?\b|(?P<half>(?<=and )a half\b)))?",
    re.IGNORECASE,
)
_FRACTION = re.compile("[¼½¾⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞]")
_OVERNIGHT = re.compile(
    r"\bovernight\b|\b(?:days?|nights?) (?:ahead|before|in advance)\b", re.IGNORECASE
)
_THAW = re.compile(r"\b(?:thaw|defrost)(?:ed)?\b", re.IGNORECASE)
# "no need to thaw", "do not thaw", "doesn't need to be thawed", "not thawed"
_NO_THAW = re.compile(
    r"(?:\b(?:no|not|never|without)|n['’]t)\s+(?:(?:need|have|to|be|it|them)\s+)*(?:thaw|defrost)",
    re.IGNORECASE,
)
# How long the finished dish keeps says nothing about when to start it.
_KEEPS = re.compile(
    r"\b(?:keeps|lasts|leftovers?|(?:will|can|should) (?:keep|last)"
    r"|(?:can|may) be (?:stored|kept|frozen|refrigerated)|store(?!-bought))\b",
    re.IGNORECASE,
)
# A new sentence starts with a capital, so "approx. 2 hours" stays in one
# piece. A line break is only a wrapped line unless a list item follows it.
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?![a-z\d])|(?<=;)\s+|\n(?=[-*+•]\s)")
_UNIT_MINUTES = {"h": 60, "m": 1, "d": 24 * 60}


def slugify(text: str) -> str:
    """``Jalapeño Poppers`` → ``jalapeno-poppers``: a recipe's address.

    Letters of any alphabet stay, so a name in Japanese has an address too.
    """
    return re.sub(r"[\W_]+", "-", fold(text).replace("'", "")).strip("-")


def fold(text: str) -> str:
    """Lowercase with accents removed, so ``jalapeno`` finds ``jalapeño``."""
    plain = unicodedata.normalize("NFKD", text.replace("’", "'"))
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def ingredient_lines(recipe: Recipe) -> list[str]:
    return [item for group in recipe.ingredients or [] for item in group["items"]]


def matches(recipe: Recipe, search: str) -> bool:
    """Whether every word of ``search`` is somewhere in the recipe.

    Each word may match a different part, so ``chicken peaches`` finds a
    recipe with chicken in its name and peaches in its ingredients.
    """
    text = fold(
        "\n".join(
            [
                recipe.name,
                recipe.course or "",
                recipe.description or "",
                recipe.notes or "",
                *(recipe.tags or []),
                *(group.get("heading") or "" for group in recipe.ingredients or []),
                *ingredient_lines(recipe),
            ]
        )
    )
    return all(word in text for word in re.split(r"[\s,;]+", fold(search)))


def _amount(text: str) -> float:
    text = " ".join(text.lower().split())
    if text in _WORDS:
        return _WORDS[text]
    total = 0.0
    for part in text.split():  # "1 1/2" is 1 and 1/2
        top, _, bottom = part.partition("/")
        total += float(top) / (float(bottom or 1) or 1)
    return total


def longest_minutes(text: str) -> int | None:
    """The longest duration a piece of text names; a range counts as its high end.

    ``every 30 minutes`` and ``twice a day`` are how often to do something, not
    how long it takes.
    """
    text = _FRACTION.sub(
        lambda m: " " + unicodedata.normalize("NFKC", m[0]).replace("\u2044", "/"), text
    )
    found = []
    for m in _DURATION.finditer(text):
        if m["rate"]:
            continue
        unit = _UNIT_MINUTES[m["unit"][0].lower()]
        minutes = _amount(m["high"]) * unit
        if m["half"]:
            minutes += unit / 2
        elif m["more"] and unit > 1:
            minutes += _amount(m["more"])
        found.append(minutes)
    return round(max(found)) if found else None


def plan_ahead(recipe: Recipe) -> list[dict]:
    """The parts of a recipe that decide when somebody has to start, verbatim.

    Each is ``{kind, text, step, minutes}``: ``overnight`` (best done the day
    before), ``long`` (a step of an hour or more) or ``thaw`` (an ingredient
    to take out of the freezer). ``step`` is 1-based, None for an ingredient;
    ``minutes`` is how long a ``long`` step takes, None for the others.
    The words are the recipe's own, so nothing here can state a time the
    recipe does not.
    """
    found = [
        {"kind": "thaw", "text": line, "step": None, "minutes": None}
        for line in ingredient_lines(recipe)
        if _THAW.search(line) and not _NO_THAW.search(line)
    ]
    for number, step in enumerate(recipe.steps or [], start=1):
        for sentence in _SENTENCE.split(step):
            minutes = None if _KEEPS.search(sentence) else longest_minutes(sentence)
            if _OVERNIGHT.search(sentence):
                # "Up to 1 day ahead" says when, not how long it takes.
                kind, minutes = "overnight", None
            elif minutes is not None and minutes >= LONG_STEP_MINUTES:
                kind = "long"
            else:
                continue
            found.append(
                {"kind": kind, "text": sentence.strip(), "step": number, "minutes": minutes}
            )
    return found
