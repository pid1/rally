"""Recipe book router for Rally. Read-only: recipes arrive through ``rally.recipe_import``."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import nullslast
from sqlalchemy.orm import Session

from rally import recipes as recipe_text
from rally.database import get_db
from rally.models import Recipe
from rally.schemas import CourseCount, RecipePage, RecipeResponse, RecipeSummary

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
    return RecipePage(
        items=[RecipeSummary(**_summary_fields(r)) for r in found[offset : offset + limit]],
        has_more=len(found) > offset + limit,
        total=len(found),
        courses=[CourseCount(name=name, count=count) for name, count in counts.items()],
    )


@router.get("/{recipe_id}", response_model=RecipeResponse)
def get_recipe(recipe_id: int, db: Session = Depends(get_db)):
    """Get one recipe in full: ingredients, steps, notes and what has to start early.

    Find its id with list_recipes.
    """
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return to_response(recipe)
