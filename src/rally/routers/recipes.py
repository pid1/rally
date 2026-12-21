"""Recipes router for Rally: the recipe book, and drafts written for a meal.

Rally is the only home of the family's recipes. A recipe is ``book`` (in the
recipe book) or ``draft`` (written for a meal, hidden from the book until
saved). Saving a draft changes its status and nothing else, so every meal
linked to it stays linked.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, nullslast
from sqlalchemy.orm import Session

from rally import allergens, connections
from rally import recipes as recipe_text
from rally.audit import mcp_policy
from rally.database import get_db
from rally.models import FamilyMember, MealPlan, Recipe
from rally.schemas import (
    UNSET,
    AllergenWarning,
    CourseCount,
    RecipeCreate,
    RecipePage,
    RecipeResponse,
    RecipeSaveToBook,
    RecipeSummary,
    RecipeUpdate,
    StartAheadText,
)
from rally.utils.timezone import now_utc

router = APIRouter(prefix="/api/recipes", tags=["recipes"])


def _summary_fields(recipe: Recipe, last_meal: dict[int, str] | None = None) -> dict:
    return {
        "id": recipe.id,
        "slug": recipe.slug,
        "name": recipe.name,
        "status": recipe.status or "book",
        "saved_to_book_at": recipe.saved_to_book_at,
        "origin_meal_plan_id": recipe.origin_meal_plan_id,
        "last_meal_date": (last_meal or {}).get(recipe.id),
        "course": recipe.course,
        "description": recipe.description,
        "yield_text": recipe.yield_text,
        "tags": recipe.tags or [],
        "ingredient_count": len(recipe_text.ingredient_lines(recipe)),
        "step_count": len(recipe.steps or []),
        "plan_ahead": recipe_text.plan_ahead(recipe),
    }


FOR_MEMBER = Query(
    None,
    description="Check each recipe against this family member's food allergies (their name or "
    "id), or 'everyone' for the whole household. Matches come back as allergen_warnings.",
)


def _allergies_for(db: Session, for_member: str | None) -> list[allergens.Allergy] | None:
    """The allergies to check against, or None for no check (none asked, or not allowed)."""
    if for_member is None or not connections.may_use(db, mcp_policy.ALLERGIES_TOOL):
        return None
    wanted = for_member.strip()
    found = allergens.household(db)
    if wanted.lower() in ("everyone", "all", "household"):
        return found
    member = None
    if wanted.isdigit():
        member = db.get(FamilyMember, int(wanted))
    if member is None:
        # Compared exactly (any case), so "%" is a name nobody has, not a pattern.
        member = (
            db.query(FamilyMember).filter(func.lower(FamilyMember.name) == wanted.lower()).first()
        )
    if member is None:
        raise HTTPException(status_code=422, detail=f"No family member named {for_member!r}")
    return [a for a in found if a.member_id == member.id]


def _texts(recipe: Recipe) -> list[str | None]:
    """The parts of a recipe that say what is in it."""
    return [recipe.name, recipe.description, *recipe_text.ingredient_lines(recipe)]


def _check(recipe: Recipe, allergies: list[allergens.Allergy] | None) -> dict:
    if allergies is None:
        return {}
    return {
        "allergen_warnings": [
            AllergenWarning(**w) for w in allergens.check(_texts(recipe), allergies)
        ],
        "allergen_note": allergens.NOTE,
    }


def _last_meal_dates(db: Session, recipe_id: int | None = None) -> dict[int, str]:
    """The latest meal date that used each recipe."""
    query = db.query(MealPlan.recipe_id, func.max(MealPlan.date)).filter(
        MealPlan.recipe_id.isnot(None)
    )
    if recipe_id is not None:
        query = query.filter(MealPlan.recipe_id == recipe_id)
    return dict(query.group_by(MealPlan.recipe_id).all())


def allergy_note(db: Session, recipe: Recipe) -> str:
    """What the recipe's own page says about the household's allergies."""
    return allergens.note_text(allergens.check(_texts(recipe), allergens.household(db)))


def course_names(db: Session) -> list[str]:
    """Every course in the book, in its order."""
    rows = (
        db.query(Recipe.course)
        .filter(Recipe.status == "book", Recipe.course.isnot(None))
        .order_by(nullslast(Recipe.position.asc()), Recipe.name)
        .all()
    )
    return list(dict.fromkeys(name for (name,) in rows))


def to_response(recipe: Recipe, last_meal: dict[int, str] | None = None) -> RecipeResponse:
    return RecipeResponse(
        **_summary_fields(recipe, last_meal),
        ingredients=recipe.ingredients or [],
        steps=recipe.steps or [],
        notes=recipe.notes,
        created_at=recipe.created_at,
        updated_at=recipe.updated_at,
    )


@router.get("", response_model=RecipePage)
def list_recipes(
    search: str | None = Query(
        None,
        description="Words to find in the name, course, description, tags or ingredients. "
        "Every word must match, so search one ingredient at a time to see what could be made "
        "with any of several. Accents don't matter.",
    ),
    course: list[str] | None = Query(
        None,
        description="Only these courses, by the names in the result's ``courses``, e.g. Mains.",
    ),
    limit: int = Query(100, ge=1, le=200),
    offset: int = Query(0, ge=0),
    for_member: str | None = FOR_MEMBER,
    status: Literal["book", "draft", "all"] = Query(
        "book",
        description="book (the default): the recipe book. draft: recipes written for a meal "
        "and not saved to the book, most recently cooked first. all: both.",
    ),
    db: Session = Depends(get_db),
):
    """List or search the family's own recipes, in the order of their recipe book.

    Start here to decide what to cook, or to find what can be made with an
    ingredient. Each result gives its course, yield and what has to start
    early (``plan_ahead``: an overnight rest, a step of an hour or more, or
    something to thaw). get_recipe has the ingredients and steps. To put one
    on the meal planner, pass its ``id`` to create_meal_plan as ``recipe_id``.
    Drafts are left out unless ``status`` asks for them; each draft gives the
    meal it was written for and the latest date a meal used it.
    """
    # The whole book is read and matched in Python: a family's recipes number
    # in the hundreds, and SQLite's LIKE can neither ignore accents nor look
    # inside the JSON as it was typed.
    last_meal = _last_meal_dates(db)
    every = (
        db.query(Recipe).order_by(nullslast(Recipe.position.asc()), Recipe.name, Recipe.id).all()
    )
    in_book = [r for r in every if (r.status or "book") == "book"]
    drafts = sorted(
        (r for r in every if r.status == "draft"),
        key=lambda r: (last_meal.get(r.id) or "", r.created_at),
        reverse=True,
    )
    book = {"book": in_book, "draft": drafts, "all": in_book + drafts}[status]
    counts: dict[str, int] = {}
    for recipe in book:
        if recipe.course:
            counts[recipe.course] = counts.get(recipe.course, 0) + 1

    wanted = {recipe_text.fold(name.strip()) for name in course or []}
    found = [
        recipe
        for recipe in book
        if (not wanted or recipe_text.fold(recipe.course or "") in wanted)
        and (not search or recipe_text.matches(recipe, search))
    ]
    allergies = _allergies_for(db, for_member)
    return RecipePage(
        items=[
            RecipeSummary(**_summary_fields(r, last_meal), **_check(r, allergies))
            for r in found[offset : offset + limit]
        ],
        has_more=len(found) > offset + limit,
        total=len(found),
        courses=[CourseCount(name=name, count=count) for name, count in counts.items()],
    )


@router.post("/start-ahead", response_model=list[str])
def suggest_start_ahead(body: StartAheadText):
    """What Rally finds to start early in the text of a recipe being written."""
    return recipe_text.find_ahead([{"items": body.ingredients}], body.steps)


@router.get("/{recipe_id}", response_model=RecipeResponse)
def get_recipe(recipe_id: int, for_member: str | None = FOR_MEMBER, db: Session = Depends(get_db)):
    """Get one recipe in full: ingredients, steps, notes and what has to start early.

    Find its id with list_recipes.
    """
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    body = to_response(recipe, _last_meal_dates(db, recipe.id))
    for key, value in _check(recipe, _allergies_for(db, for_member)).items():
        setattr(body, key, value)
    return body


def _clean(value: str | None) -> str | None:
    return (value or "").strip() or None


def _tags(values: list[str] | None) -> list[str]:
    return list(dict.fromkeys(t.strip() for t in values or [] if t and t.strip()))


def _lines(values: list[str]) -> list[str]:
    return [line for line in map(recipe_text.one_line, values) if line]


def unique_slug(db: Session, name: str) -> str:
    """The recipe's address from its name, with -2, -3 ... when it is taken.

    ``new`` is the Add Recipe page's address, so a recipe called that takes
    ``new-2``.
    """
    base = recipe_text.slugify(name) or "recipe"
    taken = {
        slug
        for (slug,) in db.query(Recipe.slug)
        .filter((Recipe.slug == base) | Recipe.slug.like(f"{base}-%"))
        .all()
    }
    if base not in taken and base != "new":
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def _course_name(db: Session, course: str) -> str:
    """A course as the book already spells it ("mains" → "Mains"), or as given."""
    wanted = recipe_text.fold(course.strip())
    for (name,) in db.query(Recipe.course).filter(Recipe.course.isnot(None)).distinct():
        if recipe_text.fold(name) == wanted:
            return name
    return course.strip()


def _place_in_book(db: Session, recipe: Recipe) -> None:
    """Put a recipe at the end of its course in the book, moving later ones down one."""
    book = (
        db.query(Recipe)
        .filter(Recipe.status == "book", Recipe.id != recipe.id, Recipe.position.isnot(None))
        .all()
    )
    same = [r.position for r in book if r.course == recipe.course]
    if same:
        position = max(same) + 1
        for other in book:
            if other.position >= position:
                other.position += 1
    else:
        position = max((r.position for r in book), default=0) + 1
    recipe.position = position


def new_recipe(db: Session, body: RecipeCreate, origin_meal_plan_id: int | None = None) -> Recipe:
    """Add a recipe to the session (not committed): the caller commits once."""
    recipe = Recipe(
        slug=unique_slug(db, body.name),
        name=body.name.strip(),
        course=_course_name(db, body.course) if _clean(body.course) else None,
        description=_clean(body.description),
        yield_text=_clean(body.yield_text),
        ingredients=[g.model_dump() for g in body.ingredients],
        steps=list(body.steps),
        # Left out, the model fills it from the text.
        **({} if body.start_ahead is None else {"start_ahead": _lines(body.start_ahead)}),
        notes=_clean(body.notes),
        tags=_tags(body.tags),
        status=body.status,
        origin_meal_plan_id=origin_meal_plan_id,
    )
    db.add(recipe)
    if body.status == "book":
        recipe.saved_to_book_at = now_utc()
        _place_in_book(db, recipe)
    db.flush()
    return recipe


def _find(db: Session, recipe_id: int) -> Recipe:
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


@router.post("", response_model=RecipeResponse, status_code=201)
def create_recipe(body: RecipeCreate, db: Session = Depends(get_db)):
    """Write a new recipe: a draft, unless ``status`` is ``book`` (which needs a course).

    A draft is hidden from the recipe book until save_recipe_to_book. To write
    a recipe for a meal, give it to create_meal_plan as ``recipe`` instead, so
    the two are made and linked together. Put the reusable how-to in the
    recipe; a meal's notes keep only that night's specifics.
    """
    recipe = new_recipe(db, body)
    db.commit()
    db.refresh(recipe)
    return to_response(recipe)


@router.put("/{recipe_id}", response_model=RecipeResponse)
def update_recipe(recipe_id: int, body: RecipeUpdate, db: Session = Depends(get_db)):
    """Change a recipe, draft or in the book. Only the fields sent change.

    ``ingredients`` and ``steps`` replace the whole list; what has to start
    early (``plan_ahead``) follows them unless ``start_ahead`` says. A recipe keeps its
    address when renamed, so links to it still work.
    """
    recipe = _find(db, recipe_id)
    if body.name is not None:
        recipe.name = body.name.strip()
    ingredients = (
        recipe.ingredients
        if body.ingredients is None
        else [g.model_dump() for g in body.ingredients]
    )
    steps = recipe.steps if body.steps is None else list(body.steps)
    if body.start_ahead is not None:
        recipe.start_ahead = _lines(body.start_ahead)
    else:
        recipe.start_ahead = recipe_text.carry_ahead(
            [item["text"] for item in recipe_text.plan_ahead(recipe)], recipe, ingredients, steps
        )
    recipe.ingredients = ingredients
    recipe.steps = steps
    if body.tags is not None:
        recipe.tags = _tags(body.tags)
    for field in ("description", "yield_text", "notes"):
        value = getattr(body, field)
        if value is not UNSET:
            setattr(recipe, field, _clean(value))
    if body.course is not UNSET:
        course = _clean(body.course)
        if course is None and recipe.status == "book":
            raise HTTPException(status_code=422, detail="A recipe in the book needs a course.")
        new_course = _course_name(db, course) if course else None
        if recipe.status == "book" and new_course != recipe.course:
            recipe.course = new_course
            _place_in_book(db, recipe)
        else:
            recipe.course = new_course
    db.commit()
    db.refresh(recipe)
    return to_response(recipe, _last_meal_dates(db, recipe.id))


@router.delete("/{recipe_id}", status_code=204)
def delete_recipe(recipe_id: int, db: Session = Depends(get_db)):
    """Delete a recipe, draft or in the book, for good. Confirm with the user first.

    Every meal that used it is kept, with no recipe linked.
    """
    recipe = _find(db, recipe_id)
    for meal in db.query(MealPlan).filter(MealPlan.recipe_id == recipe.id).all():
        meal.recipe_id = None
    db.delete(recipe)
    db.commit()
    return None


@router.post("/{recipe_id}/save-to-book", response_model=RecipeResponse)
def save_recipe_to_book(recipe_id: int, body: RecipeSaveToBook, db: Session = Depends(get_db)):
    """Save a draft into the recipe book, at the end of its course.

    It keeps its id and address, so every meal linked to it stays linked.
    Optionally rename it or change its description and tags on the way in.
    Saving is one way: to take a recipe out of the book, delete it.
    """
    recipe = _find(db, recipe_id)
    if recipe.status == "book":
        raise HTTPException(status_code=409, detail="This recipe is already in the recipe book.")
    if body.name is not None:
        recipe.name = body.name.strip()
    if body.description is not None:
        recipe.description = _clean(body.description)
    if body.tags is not None:
        recipe.tags = _tags(body.tags)
    recipe.course = _course_name(db, body.course)
    recipe.status = "book"
    recipe.saved_to_book_at = now_utc()
    _place_in_book(db, recipe)
    db.commit()
    db.refresh(recipe)
    return to_response(recipe, _last_meal_dates(db, recipe.id))
