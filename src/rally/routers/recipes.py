"""Recipe book router for Rally. Read-only: recipes arrive through ``rally.recipe_import``."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, nullslast
from sqlalchemy.orm import Session

from rally import allergens, connections
from rally import recipes as recipe_text
from rally.audit import mcp_policy
from rally.database import get_db
from rally.models import FamilyMember, Recipe
from rally.schemas import AllergenWarning, CourseCount, RecipePage, RecipeResponse, RecipeSummary

router = APIRouter(prefix="/api/recipes", tags=["recipes"])


def _summary_fields(recipe: Recipe) -> dict:
    return {
        "id": recipe.id,
        "slug": recipe.slug,
        "name": recipe.name,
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


def _check(recipe: Recipe, allergies: list[allergens.Allergy] | None) -> dict:
    if allergies is None:
        return {}
    texts = [recipe.name, recipe.description, *recipe_text.ingredient_lines(recipe)]
    return {
        "allergen_warnings": [AllergenWarning(**w) for w in allergens.check(texts, allergies)],
        "allergen_note": allergens.NOTE,
    }


def to_response(recipe: Recipe) -> RecipeResponse:
    return RecipeResponse(
        **_summary_fields(recipe),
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
    db: Session = Depends(get_db),
):
    """List or search the family's own recipes, in the order of their recipe book.

    Start here to decide what to cook, or to find what can be made with an
    ingredient. Each result gives its course, yield and what has to start
    early (``plan_ahead``: an overnight rest, a step of an hour or more, or
    something to thaw). get_recipe has the ingredients and steps. To put one
    on the meal planner, pass its ``id`` to create_meal_plan as ``recipe_id``.
    """
    # The whole book is read and matched in Python: a family's recipes number
    # in the hundreds, and SQLite's LIKE can neither ignore accents nor look
    # inside the JSON as it was typed.
    book = db.query(Recipe).order_by(nullslast(Recipe.position.asc()), Recipe.name, Recipe.id).all()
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
            RecipeSummary(**_summary_fields(r), **_check(r, allergies))
            for r in found[offset : offset + limit]
        ],
        has_more=len(found) > offset + limit,
        total=len(found),
        courses=[CourseCount(name=name, count=count) for name, count in counts.items()],
    )


@router.get("/{recipe_id}", response_model=RecipeResponse)
def get_recipe(recipe_id: int, for_member: str | None = FOR_MEMBER, db: Session = Depends(get_db)):
    """Get one recipe in full: ingredients, steps, notes and what has to start early.

    Find its id with list_recipes.
    """
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    body = to_response(recipe)
    for key, value in _check(recipe, _allergies_for(db, for_member)).items():
        setattr(body, key, value)
    return body
