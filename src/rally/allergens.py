"""Food allergies: the vocabulary, the words that signal each allergen, and the check.

The vocabulary is the FDA's nine major allergens (milk, eggs, fish, crustacean
shellfish, tree nuts, peanuts, wheat, soybeans, sesame), with tree nuts split
by nut: someone allergic to one tree nut is not necessarily allergic to
every tree nut, and "tree nut" as one category would warn about the wrong
things. ``tree_nut`` stays as "any tree nut".

The check is deliberately plain: a word list per allergen, matched as whole
words, with "-free" and "no ..." read as the opposite. It warns, never blocks,
and finding nothing is not a safety claim (``NOTE``). The connected Claude can
reason about hidden allergens on top; Rally's own answer stays deterministic.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Key -> label, in the order the family page lists them.
ALLERGENS: dict[str, str] = {
    "milk": "Milk",
    "egg": "Egg",
    "peanut": "Peanut",
    "almond": "Almond",
    "cashew": "Cashew",
    "walnut": "Walnut",
    "pecan": "Pecan",
    "pistachio": "Pistachio",
    "hazelnut": "Hazelnut",
    "tree_nut": "Tree nut (any)",
    "wheat": "Wheat",
    "soy": "Soy",
    "fish": "Fish",
    "shellfish": "Shellfish",
    "sesame": "Sesame",
}

# An allergy outside the vocabulary, named as the family typed it ("Kiwi").
# Stored under ``other_key(name)`` so each one is its own row, and checked by
# its name as a whole word.
OTHER = "other"
OTHER_PREFIX = "other:"
OTHER_NAME_MAX = 40


def is_other(key: str | None) -> bool:
    return bool(key) and key.startswith(OTHER_PREFIX)


def clean_other_name(name: str | None) -> str:
    """``name`` trimmed, with runs of spaces made one."""
    return re.sub(r"\s+", " ", (name or "").strip())


def other_key(name: str) -> str:
    """The stored key of an Other allergy: ``other:`` and its name, folded."""
    return OTHER_PREFIX + _fold(clean_other_name(name))


def vocabulary_key(name: str) -> str | None:
    """The vocabulary key ``name`` means ("Peanuts" is peanut), or None.

    A typed Other allergy that is one of the vocabulary's is that allergen, so
    it is checked against every word the vocabulary knows for it.
    """
    folded = _fold(clean_other_name(name))
    candidates = {folded}
    if folded.endswith("es"):
        candidates.add(folded[:-2])
    if folded.endswith("s"):
        candidates.add(folded[:-1])
    for key, label in ALLERGENS.items():
        names = {key, key.replace("_", " "), _fold(label), _fold(label.split(" (")[0])}
        if candidates & names:
            return key
    return None


def storage_key(allergen: str, name: str | None) -> str:
    """The key an allergy is stored and compared under."""
    return other_key(name or "") if allergen == OTHER else allergen


# FHIR AllergyIntolerance's criticality, with "unknown" for unable-to-assess.
CRITICALITIES = ("high", "low", "unknown")

NOTE = (
    "Allergen warnings come from a word list and are a prompt to check labels, not a "
    "guarantee. No warning does not mean a food is safe."
)

_TREE_NUTS = ("almond", "cashew", "walnut", "pecan", "pistachio", "hazelnut")

# Words that usually signal each allergen, singular; a plural "s"/"es" also
# matches. Multi-word entries match as a phrase.
KEYWORDS: dict[str, tuple[str, ...]] = {
    "milk": (
        "milk",
        "milkshake",
        "dairy",
        "cheesy",
        "cheeseburger",
        "creamy",
        "buttery",
        "pizza",
        "quesadilla",
        "lasagna",
        "french toast",
        "pancake",
        "waffle",
        "cake",
        "cupcake",
        "cookie",
        "brownie",
        "muffin",
        "frosting",
        "chocolate",
        "buttermilk",
        "butter",
        "cheese",
        "cream",
        "creamer",
        "whey",
        "casein",
        "caseinate",
        "ghee",
        "yogurt",
        "yoghurt",
        "kefir",
        "ranch",
        "alfredo",
        "queso",
        "parmesan",
        "parmigiano",
        "mozzarella",
        "cheddar",
        "ricotta",
        "mascarpone",
        "brie",
        "feta",
        "gouda",
        "provolone",
        "gruyere",
        "custard",
        "pudding",
        "lactose",
        "half and half",
        "ice cream",
        "bechamel",
        "paneer",
        "burrata",
        "sour cream",
        "tzatziki",
        "nougat",
        "pecorino",
        "romano",
        "asiago",
        "gorgonzola",
        "roquefort",
        "stilton",
        "camembert",
        "muenster",
        "fontina",
        "havarti",
        "manchego",
        "cotija",
        "colby",
        "swiss",
        "halloumi",
        "monterey jack",
        "pepper jack",
        "grana padano",
        "parm",
        "parmigiana",
        "creme",
        "crema",
        "leche",
        "caramel",
        "ganache",
        "fudge",
        "toffee",
        "buttercream",
        "cheesecake",
        "tiramisu",
        "gelato",
        "flan",
        "latte",
        "cappuccino",
        "white sauce",
        "vodka sauce",
        "gratin",
        "scalloped potato",
        "mashed potato",
        "stroganoff",
        "tikka masala",
        "caesar",
        "pesto",
        "nutella",
        "biscuit",
        "scone",
        "croissant",
        "brioche",
        "cornbread",
        "garlic bread",
        "texas toast",
    ),
    "egg": (
        "egg",
        "pancake",
        "waffle",
        "french toast",
        "cake",
        "cupcake",
        "cookie",
        "brownie",
        "muffin",
        "meatball",
        "meatloaf",
        "fried rice",
        "yolk",
        "albumen",
        "albumin",
        "mayonnaise",
        "mayo",
        "aioli",
        "meringue",
        "hollandaise",
        "bearnaise",
        "custard",
        "frittata",
        "omelet",
        "omelette",
        "quiche",
        "eggnog",
        "souffle",
        "carbonara",
        "brioche",
        "challah",
        "caesar",
        "ranch",
        "tartar sauce",
        "remoulade",
        "thousand island",
        "coleslaw",
        "potato salad",
        "breaded",
        "parm",
        "parmigiana",
        "schnitzel",
        "katsu",
        "tempura",
        "pad thai",
        "fresh pasta",
        "tiramisu",
        "cheesecake",
        "flan",
        "gelato",
        "crepe",
        "popover",
        "eclair",
        "profiterole",
        "macaron",
        "ladyfinger",
        "cornbread",
    ),
    "peanut": (
        "peanut",
        "groundnut",
        "goober",
        "satay",
        "arachis",
        "pad thai",
        "kung pao",
        "massaman",
        "gado gado",
        "mixed nuts",
        "trail mix",
        "nut butter",
        "granola",
    ),
    "almond": (
        "almond",
        "marzipan",
        "frangipane",
        "amaretti",
        "orgeat",
        "praline",
        "amaretto",
        "macaron",
        "biscotti",
        "romesco",
        "dukkah",
        "mixed nuts",
        "trail mix",
        "nut butter",
        "granola",
    ),
    "cashew": (
        "cashew",
        "korma",
        "pesto",
        "mixed nuts",
        "trail mix",
        "nut butter",
        "granola",
    ),
    "walnut": ("walnut",),
    "pecan": ("pecan", "praline"),
    "pistachio": ("pistachio",),
    "hazelnut": ("hazelnut", "filbert", "nutella", "gianduja", "praline"),
    "tree_nut": (
        "tree nut",
        "nut butter",
        "mixed nuts",
        "pesto",
        "marzipan",
        "nougat",
        "macadamia",
        "brazil nut",
        "pine nut",
        "praline",
        "baklava",
    ),
    "wheat": (
        "wheat",
        "flour",
        "bread",
        "breadcrumb",
        "panko",
        "pasta",
        "spaghetti",
        "noodle",
        "macaroni",
        "couscous",
        "semolina",
        "bulgur",
        "farro",
        "seitan",
        "cracker",
        "tortilla",
        "pita",
        "bagel",
        "croissant",
        "pancake",
        "waffle",
        "biscuit",
        "dumpling",
        "lasagna",
        "ravioli",
        "penne",
        "fettuccine",
        "linguine",
        "orzo",
        "udon",
        "ramen",
        "roux",
    ),
    "soy": ("soy", "soya", "soybean", "tofu", "edamame", "miso", "tempeh", "tamari", "shoyu"),
    "fish": (
        "fish",
        "anchovies",
        "salmon",
        "tuna",
        "cod",
        "tilapia",
        "halibut",
        "trout",
        "anchovy",
        "sardine",
        "mackerel",
        "haddock",
        "pollock",
        "catfish",
        "snapper",
        "bass",
        "swordfish",
        "worcestershire",
        "caesar",
    ),
    "shellfish": (
        "shellfish",
        "shrimp",
        "prawn",
        "crab",
        "lobster",
        "crawfish",
        "crayfish",
        "langoustine",
        "scampi",
    ),
    "sesame": ("sesame", "tahini", "hummus", "halva", "halvah", "benne", "za'atar", "zaatar"),
}

# Every tree nut's words also signal "any tree nut".
KEYWORDS["tree_nut"] = tuple(
    dict.fromkeys(KEYWORDS["tree_nut"] + tuple(w for n in _TREE_NUTS for w in KEYWORDS[n]))
)

# Words that contain an allergen word but are not that food.
NOT_FOOD = {
    "butternut",
    "butterscotch",
    "butterfly",
    "buttercup",
    "coconut milk",
    "oat milk",
    "almond milk",
    "soy milk",
    "rice milk",
    "cream of tartar",
    "nutmeg",
    "eggplant",
    "butter bean",
    "butter lettuce",
    "swiss chard",
    "romano bean",
    # Kitchenware a recipe's steps name.
    "cookie sheet",
    "cookie cutter",
    "cake pan",
    "cake tin",
    "cupcake liner",
    "muffin tin",
    "muffin pan",
    "waffle iron",
    "pizza stone",
    "pizza pan",
    "pizza cutter",
}
# Not dairy, though they say milk, butter or cream: a plant milk is its
# plant's allergen ("almond milk" is almond), a nut butter its nut's.
_DAIRY_EXCEPTIONS = (
    "coconut milk",
    "oat milk",
    "almond milk",
    "soy milk",
    "rice milk",
    "cashew milk",
    "coconut cream",
    "peanut butter",
    "almond butter",
    "cashew butter",
    "nut butter",
    "sunflower butter",
    "seed butter",
    "apple butter",
    "cocoa butter",
    "shea butter",
)

# A meal's notes run to many sentences, and what one says is left out ("check the
# gravy is milk-free") says nothing about the butter in the next.
_SENTENCES = re.compile(r"[.;!?]+(?=\s|$)|\n")
# "Keep it away from the egg, flour and cheese": what follows is not in the food,
# up to the end of the sentence or of the list.
_KEPT_AWAY = re.compile(
    r"(\bke(?:ep|eping|pt)\b.*?\baway from\b)"
    r"(?:(?!\b(?:while|when|until|before|after|as|then|but)\b).)*"
)

_NEGATED = re.compile(r"\b(?:no|without|free of|hold the|minus)\s+$")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.lower().replace("’", "'")


# "Blend until smooth and creamy" is how it looks, not what is in it.
_TEXTURE = re.compile(r"\b(?:until|till)\b[^,.;]*?\bcreamy\b")


def _pattern(word: str) -> re.Pattern:
    """``word`` as a whole word, also in a compound ("thai-peanut") or inflected
    ("eggs", "buttered"), but not as "<word>-free"."""
    body = r"[\s-]+".join(re.escape(part) for part in word.split())
    return re.compile(rf"(?<![\w']){body}(?:e?s|ed)?(?![\w'])(?!-free)")


_PATTERNS = {key: [(w, _pattern(w)) for w in words] for key, words in KEYWORDS.items()}


def _mask(text: str) -> str:
    """Blank out phrases that look like an allergen but aren't one."""
    text = _TEXTURE.sub(lambda m: m[0][: -len("creamy")] + " " * len("creamy"), text)
    for phrase in sorted(NOT_FOOD, key=len, reverse=True):
        if phrase in _DAIRY_EXCEPTIONS:
            continue
        text = re.sub(rf"\b{re.escape(phrase)}\w*", lambda m: " " * len(m[0]), text)
    return text


# "<these>-free" in a text says that allergen is left out of it ("egg-free mayo").
FREE_OF = {
    "milk": ("milk", "dairy", "lactose"),
    "egg": ("egg",),
    "peanut": ("peanut", "nut"),
    "tree_nut": ("nut", "tree nut"),
    "wheat": ("wheat", "gluten"),
    "soy": ("soy",),
    "sesame": ("sesame",),
}


def find(text: str | None, allergen: str, name: str | None = None) -> str | None:
    """The first word in ``text`` that signals ``allergen``, or None.

    Read a sentence at a time, so "milk-free" in one cannot hide the butter in
    another. An Other allergy (``is_other``) is found by its ``name`` alone, as
    a whole word or phrase.
    """
    for sentence in _SENTENCES.split(_fold(text or "")):
        sentence = _KEPT_AWAY.sub(r"\1 ", sentence)
        if is_other(allergen):
            word = _find_other(sentence, name or allergen[len(OTHER_PREFIX) :])
        else:
            word = _find_listed(sentence, allergen)
        if word:
            return word
    return None


def _find_listed(folded: str, allergen: str) -> str | None:
    folded = _mask(folded)
    free = FREE_OF.get(allergen, (allergen.replace("_", " "), "nut", "tree nut"))
    for w in free:
        # "egg-free", or "without eggs": the text says this allergen is left out.
        said = re.escape(w)
        if re.search(rf"\b{said}s?[\s-]free\b|\b(?:no|without|free of)\s+{said}(?:e?s)?\b", folded):
            return None
    if allergen == "milk" and re.search(r"\bnon-?dairy\b", folded):
        return None
    if allergen == "milk":
        for phrase in _DAIRY_EXCEPTIONS:
            folded = folded.replace(phrase, " " * len(phrase))
    for word, pattern in _PATTERNS.get(allergen, ()):
        for match in pattern.finditer(folded):
            if _NEGATED.search(folded[: match.start()]):
                continue
            return word
    return None


def _find_other(folded: str, name: str) -> str | None:
    word = _fold(clean_other_name(name))
    if not word:
        return None
    said = re.escape(word)
    if re.search(
        rf"\b{said}(?:e?s)?[\s-]free\b|\b(?:no|without|free of)\s+{said}(?:e?s)?\b", folded
    ):
        return None
    pattern = _pattern(word)
    for match in pattern.finditer(folded):
        if _NEGATED.search(folded[: match.start()]):
            continue
        return word
    return None


@dataclass(frozen=True)
class Allergy:
    member_id: int
    member: str
    allergen: str  # A vocabulary key, or an Other allergy's stored key
    criticality: str
    verified: bool
    name: str | None = None  # An Other allergy's name, as typed

    @property
    def label(self) -> str:
        if is_other(self.allergen):
            return self.name or self.allergen[len(OTHER_PREFIX) :]
        return ALLERGENS.get(self.allergen, self.allergen)


def household(db) -> list[Allergy]:
    """Every member's allergies, by member name then the vocabulary's order."""
    from rally.models import FamilyMember, MemberAllergy

    order = {key: i for i, key in enumerate(ALLERGENS)}
    rows = (
        db.query(MemberAllergy, FamilyMember)
        .join(FamilyMember, FamilyMember.id == MemberAllergy.member_id)
        .all()
    )
    found = [
        Allergy(m.id, m.name, a.allergen, a.criticality, bool(a.verified), a.name) for a, m in rows
    ]
    return sorted(found, key=lambda a: (a.member.lower(), order.get(a.allergen, 99)))


def check(texts: list[str | None], allergies: list[Allergy]) -> list[dict]:
    """One warning per (member, allergen) that a word in ``texts`` signals."""
    warnings = []
    for allergy in allergies:
        for text in texts:
            word = find(text, allergy.allergen, allergy.name)
            if word:
                warnings.append(
                    {
                        "member_id": allergy.member_id,
                        "member": allergy.member,
                        "allergen": OTHER if is_other(allergy.allergen) else allergy.allergen,
                        "label": allergy.label,
                        "criticality": allergy.criticality,
                        "verified": allergy.verified,
                        "matched": word,
                    }
                )
                break
    return warnings


def note_text(warnings: list[dict]) -> str:
    """``Allergies: Emma (egg, cashew), Jake (peanut)``, or "" for no warnings.

    What the UI says about food, in one line beside the food itself. The pages
    that draw their rows in the browser say the same through
    ``static/allergy_note.js``.
    """
    by_member: dict[str, list[str]] = {}
    for w in warnings:
        # Rally's own labels are capitalized for the form; a typed one is a name.
        food = w["label"] if w["allergen"] == OTHER else w["label"].lower().replace(" (any)", "")
        by_member.setdefault(w["member"], []).append(food)
    if not by_member:
        return ""
    people = ", ".join(f"{member} ({', '.join(foods)})" for member, foods in by_member.items())
    return f"Allergies: {people}"
