"""Load a Markdown cookbook into the recipe book, and prove nothing was lost.

    python -m rally.recipe_import recipes.md             # add the recipes not there yet
    python -m rally.recipe_import recipes.md --update    # also overwrite the ones that differ
    python -m rally.recipe_import recipes.md --check     # change nothing; compare and report

The file has a ``#`` heading per course and a ``##`` heading per recipe. Under
a recipe come its description and yield, then ``**Ingredients**`` (a bulleted
list, in groups when a line such as ``_For the sauce:_`` introduces one) and
``**Instructions**`` (a numbered list). An optional ``Tags: a, b`` line may sit
in the description, and an optional ``**Notes**`` section may follow. Any other
line under Ingredients is kept in the notes. What the importer would have to
drop or guess at, such as an image, text that belongs to no recipe or steps
numbered out of order, is refused by name before anything is written.

A recipe is matched to the book by its slug, so running this again adds
nothing twice, and a recipe is never deleted. One that differs is left alone
unless ``--update`` is given, so a later edit in Rally is safe from a re-run.
Only its place in the book always follows the file, or adding one recipe near
the top would make every later one differ.

Every run ends with the check: the counts, each stored recipe against the file
field by field, and every word of the file against what was stored, which is
what catches a line the parser did not understand. Exit status 1 if any fails.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

from sqlalchemy.exc import OperationalError

from rally.audit.context import job_context
from rally.database import DB_PATH, SessionLocal, init_db
from rally.models import Recipe
from rally.recipes import ingredient_lines, slugify

FIELDS = (
    "name",
    "course",
    "description",
    "yield_text",
    "ingredients",
    "steps",
    "notes",
    "tags",
    "position",
)

_HEADING = re.compile(r" {0,3}(#{1,2})(?:\s+(.*?))?(?:\s+#+)?\s*")
_SECTION = re.compile(r"(?:#+\s*)?[*_]*(Ingredients|Instructions|Notes)[*_]*:?[*_]*", re.IGNORECASE)
_ITEM = re.compile(r"(?:[*+]\s+|[-–•](?!-)\s*)(.*)")
_STEP = re.compile(r"(\d+)[.)](?!\d)\s*(.*)")
_RULE = re.compile(r"([-*_])(?:\s*\1){2,}")  # "---": a divider, with nothing in it to keep
# A line that names the steps after it: "### Sauce", "**For the sauce**", "_Sauce:_"
_LABEL = re.compile(
    r"#{3,}\s.*|([*_]{1,3})(?:For\b[^*]*|[^*]*:)\1|([*_]{1,3})[^*]+\2:", re.IGNORECASE
)
# "Special equipment: a smoker" says something itself, so it is no group's heading.
_REMARK = re.compile(r"(?!For\b)[^*_#:][^:]*:\s+\S.*")
# "Makes 8 tacos", not "Makes great leftovers"
_YIELD = re.compile(
    r"(?:Makes|Serves|Yields?:?)\s.*?(?:\d|[½¼¾⅓⅔]|\b(?:one|two|three|four|five|six|seven|eight"
    r"|nine|ten|eleven|twelve|dozen|enough)\b)",
    re.IGNORECASE,
)
_TAGS = re.compile(r"Tags:\s*(.*)", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!])\s+(?![a-z\d])")


# A numbered line this much further in than its step is a list inside the step.
NESTED = 3


class RecipeFormatError(ValueError):
    """The file holds something this importer would have to drop or guess at."""


def parse(source: str) -> list[dict]:
    """Every recipe in the file, as ``Recipe`` column values plus its ``source`` text."""
    recipes: list[dict] = []
    course = None
    unused_course = None  # A course heading no recipe has followed yet
    block: list[str] | None = None
    for line in source.splitlines():
        heading = _HEADING.fullmatch(line)
        if heading and not heading[2]:
            raise RecipeFormatError(f"a heading with no name: {line.strip()!r}")
        if heading and heading[1] == "#":
            if unused_course:
                raise RecipeFormatError(f"no recipes under the heading {unused_course!r}")
            course = unused_course = heading[2]
            block = None
        elif heading:
            block = []
            unused_course = None
            recipes.append({"name": heading[2], "course": course, "lines": block})
        elif block is not None:
            block.append(line)
        elif line.strip() and not _RULE.fullmatch(line.strip()):
            where = f"under {course!r}, before its first" if course else "before the first"
            raise RecipeFormatError(f"text {where} recipe: {line.strip()!r}")
    if unused_course:
        raise RecipeFormatError(f"no recipes under the heading {unused_course!r}")
    if not recipes:
        raise RecipeFormatError("no recipes: each one starts with a '## ' heading")

    parsed = [_parse_recipe(r, position) for position, r in enumerate(recipes, start=1)]
    by_slug: dict[str, list[str]] = {}
    for recipe in parsed:
        by_slug.setdefault(recipe["slug"], []).append(recipe["name"])
    doubled = [" and ".join(names) for names in by_slug.values() if len(names) > 1]
    if doubled:
        raise RecipeFormatError(f"two recipes share a name: {', '.join(doubled)}")
    return parsed


def _indent(line: str) -> int:
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _parse_recipe(raw: dict, position: int) -> dict:
    name = raw["name"]
    text = "\n".join(raw["lines"])
    if re.search(r"!\[|<img", text, re.IGNORECASE):
        raise RecipeFormatError(f"{name}: has an image, which the recipe book can't hold yet")
    if not slugify(name):
        raise RecipeFormatError(f"{name}: a recipe's name needs a letter or a number")

    paragraphs: list[list[str]] = [[]]
    groups: list[dict] = []
    steps: list[str] = []
    notes: list[str] = []
    tags: list[str] = []
    yield_text = None
    heading = None  # A line inside Ingredients, until an item says it was a group's heading.
    label = None  # The same inside Instructions: it goes with the step after it.
    last_number = 0
    step_indent = 0
    after_item = False  # The line before was an ingredient, which an indented line continues.
    part = "description"
    seen: set[str] = set()

    for full_line in raw["lines"]:
        line = full_line.strip()
        indent = _indent(full_line)
        if _RULE.fullmatch(line):
            line = ""
        section = _SECTION.fullmatch(line)
        continues, after_item = after_item and indent > 0, False
        if section:
            if heading is not None:
                notes.append(heading)
                heading = None
            part = section[1].lower()
            if part in seen:
                raise RecipeFormatError(f"{name}: has two {section[1]} sections")
            seen.add(part)
        elif not line:
            if part == "description":
                paragraphs.append([])
        elif part == "description":
            if m := _TAGS.fullmatch(line):
                tags += [tag.strip() for tag in m[1].split(",") if tag.strip()]
                continue
            if _ITEM.match(line) or _STEP.match(line) or line.startswith("#"):
                paragraphs.append([])  # A list stays one item to a line.
            for sentence in _SENTENCE.split(line):
                if yield_text is None and _YIELD.match(sentence):
                    yield_text = sentence.rstrip(".")
                else:
                    paragraphs[-1].append(sentence)
        elif part == "notes":
            notes.append(line)
        elif part == "ingredients":
            # "**For the sauce**" starts with a bullet's character, but is a heading.
            m = _ITEM.match(line)
            if m and m[1]:
                if heading is not None and _REMARK.fullmatch(heading):
                    notes.append(heading)
                    heading = None
                if heading is not None or not groups:
                    title = heading.strip("#_*: ") if heading else None
                    groups.append({"heading": title or None, "items": []})
                    heading = None
                groups[-1]["items"].append(m[1].strip())
                after_item = True
            elif continues:
                groups[-1]["items"][-1] += f" {line}"
                after_item = True
            else:
                if heading is not None:
                    notes.append(heading)
                heading = line
        elif (m := _STEP.match(line)) and not (steps and indent >= step_indent + NESTED):
            number = int(m[1])
            # "1. 1. 1." is valid Markdown, and a labeled part may start again at 1.
            # Anything else may be a wrapped line ("bake at / 350. Then rest").
            if number not in (1, last_number + 1):
                raise RecipeFormatError(
                    f"{name}: step {number} comes after step {last_number}: {line!r}"
                )
            if not m[2]:
                raise RecipeFormatError(f"{name}: step {number} is empty")
            steps.append(f"{label}\n{m[2]}" if label else m[2])
            label = None
            last_number = number
            step_indent = indent
        elif _LABEL.fullmatch(line):
            label = f"{label}\n{line}" if label else line
        elif label:
            label += f"\n{line}"
        elif steps:
            steps[-1] += f"\n{line}"
        else:
            raise RecipeFormatError(f"{name}: can't place {line!r}")

    if not steps or not groups:
        raise RecipeFormatError(f"{name}: no ingredients or no instructions")
    if heading is not None:
        notes.append(heading)
    if label:
        steps[-1] += f"\n{label}"
    return {
        "slug": slugify(name),
        "name": name,
        "course": raw["course"],
        "description": "\n\n".join(" ".join(p) for p in paragraphs if p) or None,
        "yield_text": yield_text,
        "ingredients": groups,
        "steps": steps,
        "notes": "\n".join(notes) or None,
        "tags": tags,
        "position": position,
        "source": text,
    }


def _words(text: str) -> Counter:
    return Counter(re.findall(r"[^\W_]+", text))


def lost_words(source: str, recipe: Recipe) -> Counter:
    """Words of the recipe's source that its stored record does not hold.

    Only what the record keeps another way is left out: the section headings,
    the word ``Tags:``, and the steps' own numbers, which the list's order
    keeps (``parse`` refuses a number that is out of order).
    """
    kept = []
    in_steps = False
    step_indent = None
    for full_line in source.splitlines():
        line, indent = full_line.strip(), _indent(full_line)
        if section := _SECTION.fullmatch(line):
            in_steps = section[1].lower() == "instructions"
        elif (
            in_steps
            and (m := _STEP.match(line))
            and (step_indent is None or indent < step_indent + NESTED)
        ):
            step_indent = indent
            kept.append(m[2])
        else:
            kept.append(re.sub(r"^Tags:", "", line, flags=re.IGNORECASE))
    stored = [
        recipe.description or "",
        recipe.yield_text or "",
        recipe.notes or "",
        *(recipe.tags or []),
        *(group["heading"] or "" for group in recipe.ingredients),
        *ingredient_lines(recipe),
        *recipe.steps,
    ]
    return _words("\n".join(kept)) - _words("\n".join(stored))


def differences(wanted: dict, recipe: Recipe) -> list[str]:
    return [field for field in FIELDS if getattr(recipe, field) != wanted[field]]


def load(parsed: list[dict], db, *, update: bool = False) -> dict[str, list[str]]:
    """Add what is missing, and overwrite what differs when ``update``."""
    stored = {recipe.slug: recipe for recipe in db.query(Recipe).all()}
    done: dict[str, list[str]] = {"added": [], "updated": [], "unchanged": [], "different": []}
    for wanted in parsed:
        values = {field: wanted[field] for field in FIELDS}
        recipe = stored.get(wanted["slug"])
        if recipe is None:
            db.add(Recipe(slug=wanted["slug"], **values))
            done["added"].append(wanted["name"])
            continue
        if recipe.position != wanted["position"]:
            recipe.position = wanted["position"]
        if not differences(wanted, recipe):
            done["unchanged"].append(wanted["name"])
        elif update:
            for field, value in values.items():
                setattr(recipe, field, value)
            done["updated"].append(wanted["name"])
        else:
            done["different"].append(wanted["name"])
    db.commit()
    return done


def check(parsed: list[dict], db) -> list[str]:
    """Every way the recipe book falls short of the file; empty when it holds it all."""
    stored = {recipe.slug: recipe for recipe in db.query(Recipe).all()}
    problems = []
    for wanted in parsed:
        recipe = stored.get(wanted["slug"])
        if recipe is None:
            problems.append(f"{wanted['name']}: not in Rally")
            continue
        if changed := differences(wanted, recipe):
            problems.append(f"{wanted['name']}: differs in {', '.join(changed)}")
        if lost := lost_words(wanted["source"], recipe):
            problems.append(f"{wanted['name']}: missing words: {', '.join(lost.elements())}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rally.recipe_import", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument("file", type=Path, help="the Markdown cookbook")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true", help="overwrite recipes that differ")
    mode.add_argument("--check", action="store_true", help="compare only; change nothing")
    args = parser.parse_args(argv)

    try:
        # utf-8-sig: a file saved on Windows may start with a byte order mark.
        parsed = parse(args.file.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        print(f"✗ {args.file}: not UTF-8 text")
        return 1
    except (OSError, RecipeFormatError) as error:
        print(f"✗ {args.file}: {error}")
        return 1

    print(f"Rally's database: {DB_PATH}")
    if args.check:
        # Connecting would create an empty file, and a check changes nothing.
        if DB_PATH != ":memory:" and not Path(DB_PATH).exists():
            print("✗ There is no database there")
            return 1
    else:
        init_db()
    try:
        with job_context("recipe_import"), SessionLocal() as db:
            if not args.check:
                done = load(parsed, db, update=args.update)
                print(", ".join(f"{len(names)} {what}" for what, names in done.items()))
                if done["different"]:
                    print(f"  Left as they are in Rally: {', '.join(done['different'])}")
                    print("  Run again with --update to take the file's version.")
            problems = check(parsed, db)
            slugs = [wanted["slug"] for wanted in parsed]
            present = db.query(Recipe).filter(Recipe.slug.in_(slugs)).count()
            total = db.query(Recipe).count()
    except OperationalError as error:
        print(f"✗ {error.orig}. Start this version of Rally once, so it updates its database.")
        return 1

    print(f"Recipes in the file: {len(parsed)}")
    print(f"Of those, in Rally:  {present}")
    print(f"All recipes in Rally: {total}")
    for problem in problems:
        print(f"✗ {problem}")
    if problems:
        return 1
    print("✓ Every recipe is in Rally, field for field, with no word of the file missing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
