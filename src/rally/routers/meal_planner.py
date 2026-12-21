"""Meal planner router for Rally."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, nullslast, or_
from sqlalchemy.orm import Session

from rally import allergens, connections
from rally import recipes as recipe_text
from rally.audit import mcp_policy
from rally.database import get_db
from rally.models import MealPlan, Recipe
from rally.routers import recipes as recipes_router
from rally.schemas import (
    MEAL_TYPES,
    UNSET,
    AllergenWarning,
    ArchivePage,
    MealPlanCreate,
    MealPlanResponse,
    MealPlanReviewUpdate,
    MealPlanUpdate,
)
from rally.utils.settings import today_local_str

router = APIRouter(prefix="/api/meal-planner", tags=["meal-planner"])

# Fixed meal type sort order: Breakfast < Lunch < Dinner < Snacks
_MEAL_TYPE_ORDER = case(
    {"Breakfast": 0, "Lunch": 1, "Dinner": 2, "Snacks": 3},
    value=MealPlan.meal_type,
    else_=99,
)


def _clean_notes(notes: str | None) -> str | None:
    """Blank or whitespace-only notes are stored as NULL.

    A cleared field in the form sends an empty string, not ``null``; without
    this, a blank submission would leave an empty notes line on the card
    instead of no line at all.
    """
    if notes is None:
        return None
    stripped = notes.strip()
    return stripped or None


def _find_recipe(recipe_id: int | None, db: Session) -> Recipe | None:
    """The recipe a meal is being linked to, refused when there is no such recipe."""
    if recipe_id is None:
        return None
    recipe = db.query(Recipe).filter(Recipe.id == recipe_id).first()
    if not recipe:
        raise HTTPException(status_code=422, detail=f"There is no recipe with id {recipe_id}")
    return recipe


def allergen_fields(db: Session, texts: list[str | None], member_ids=None) -> dict:
    """``allergen_warnings`` and ``allergen_note`` for food described by ``texts``.

    Checked against the allergies of ``member_ids``, or of everyone when it is
    empty or None (a meal with no attendees is the whole family's). Left out
    when the caller may not see allergies.
    """
    if not connections.may_use(db, mcp_policy.ALLERGIES_TOOL):
        return {}
    found = allergens.household(db)
    if member_ids:
        found = [a for a in found if a.member_id in set(member_ids)]
    return {
        "allergen_warnings": [AllergenWarning(**w) for w in allergens.check(texts, found)],
        "allergen_note": allergens.NOTE,
    }


def _checked(db: Session, plan: MealPlan) -> MealPlanResponse:
    """The meal, checked against its attendees' allergies: name, notes, recipe."""
    texts = [plan.plan, plan.notes]
    if plan.recipe is not None:
        texts += [plan.recipe.name, *recipe_text.ingredient_lines(plan.recipe)]
    body = MealPlanResponse.model_validate(plan)
    for key, value in allergen_fields(db, texts, plan.attendee_ids).items():
        setattr(body, key, value)
    return body


@router.get("", response_model=list[MealPlanResponse])
def list_meal_plans(
    check_allergies: bool = Query(
        False,
        description="Also check each meal from today on against its attendees' food allergies "
        "(everyone's when it has none). Matches come back as allergen_warnings.",
    ),
    db: Session = Depends(get_db),
):
    """List all meal plans ordered by date then meal type."""
    plans = db.query(MealPlan).order_by(MealPlan.date.asc(), _MEAL_TYPE_ORDER).all()
    if not check_allergies:
        return plans
    today = today_local_str(db)
    return [_checked(db, plan) if plan.date >= today else plan for plan in plans]


@router.post("", response_model=MealPlanResponse, status_code=201)
def create_meal_plan(plan: MealPlanCreate, db: Session = Depends(get_db)):
    """Put a meal on the meal planner. A date may have several.

    Give ``recipe_id`` for a meal from the family's recipes (find it with
    list_recipes), ``recipe`` to write a new recipe for it (kept as a draft,
    out of the recipe book until saved with save_recipe_to_book), or only
    ``plan``, the meal's name. Reusable instructions belong in the recipe;
    ``notes`` hold only that night's specifics.
    """
    if plan.recipe is not None:
        # The draft and the meal are made together: one commit, so a failure
        # leaves neither.
        recipe = recipes_router.new_recipe(db, plan.recipe)
    else:
        recipe = _find_recipe(plan.recipe_id, db)
    db_plan = MealPlan(
        date=plan.date,
        meal_type=plan.meal_type,
        plan=plan.plan or recipe.name,
        notes=_clean_notes(plan.notes),
        attendee_ids=plan.attendee_ids,
        cook_id=plan.cook_id,
        recipe_id=recipe.id if recipe else None,
    )
    db.add(db_plan)
    if plan.recipe is not None:
        db.flush()
        recipe.origin_meal_plan_id = db_plan.id
    db.commit()
    db.refresh(db_plan)
    return _checked(db, db_plan)


@router.get("/previous", response_model=ArchivePage[MealPlanResponse])
def list_previous_meals(
    sort: str = Query("rating_desc", pattern="^(rating_desc|date_desc|date_asc)$"),
    min_rating: int | None = Query(None, ge=1, le=5),
    meal_type: list[str] | None = Query(None),
    search: str | None = Query(
        None,
        description="Case-insensitive keyword matched against the meal, its notes, or its review.",
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List past meal plans (before today in the user's timezone).

    Sort options:
    - rating_desc: highest rated first, null ratings last
    - date_desc: most recent first
    - date_asc: oldest first

    Every sort ends in ``id``: two dinners on one date, or two 5-star meals on
    one date, otherwise tie, and offset paging over a tie can show a meal twice
    or skip it.

    ``meal_type`` may be repeated to filter to any of the given types (e.g.
    ``?meal_type=Breakfast&meal_type=Lunch``); each value must be a known meal
    type.

    Searching and pagination are server-side because the client only ever holds
    the pages it has loaded. ``total`` counts matches across every page.
    """
    if meal_type:
        invalid = [m for m in meal_type if m not in MEAL_TYPES]
        if invalid:
            raise HTTPException(status_code=422, detail=f"Invalid meal_type value(s): {invalid}")

    today = today_local_str(db)

    query = db.query(MealPlan).filter(MealPlan.date < today)

    if min_rating is not None:
        query = query.filter(MealPlan.rating >= min_rating)

    if meal_type:
        query = query.filter(MealPlan.meal_type.in_(meal_type))

    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(
            or_(
                MealPlan.plan.ilike(term),
                MealPlan.notes.ilike(term),
                MealPlan.review.ilike(term),
            )
        )

    total = query.count()

    if sort == "rating_desc":
        query = query.order_by(
            nullslast(MealPlan.rating.desc()), MealPlan.date.desc(), MealPlan.id.desc()
        )
    elif sort == "date_asc":
        query = query.order_by(MealPlan.date.asc(), _MEAL_TYPE_ORDER, MealPlan.id.asc())
    else:  # date_desc
        query = query.order_by(MealPlan.date.desc(), _MEAL_TYPE_ORDER, MealPlan.id.desc())

    # One extra row answers "is there another page" without a second count.
    rows = query.offset(offset).limit(limit + 1).all()
    return ArchivePage[MealPlanResponse](
        items=rows[:limit], has_more=len(rows) > limit, total=total
    )


@router.get("/date/{date}", response_model=list[MealPlanResponse])
def get_meal_plans_by_date(date: str, db: Session = Depends(get_db)):
    """Get all meal plans for a specific date (YYYY-MM-DD)."""
    plans = db.query(MealPlan).filter(MealPlan.date == date).order_by(_MEAL_TYPE_ORDER).all()
    return plans


@router.get("/{plan_id}", response_model=MealPlanResponse)
def get_meal_plan(plan_id: int, db: Session = Depends(get_db)):
    """Get a specific meal plan by ID."""
    plan = db.query(MealPlan).filter(MealPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Meal plan not found")
    return _checked(db, plan)


@router.put("/{plan_id}", response_model=MealPlanResponse)
def update_meal_plan(
    plan_id: int,
    plan: MealPlanUpdate,
    db: Session = Depends(get_db),
):
    """Update a meal plan. Only the fields sent change.

    ``recipe_id`` links the meal to a recipe, or unlinks it when null.
    ``recipe`` writes a new draft recipe and links it in its place; to change
    the recipe a meal already has, use update_recipe. Linking does not rename
    the meal: to swap it for another recipe, send ``plan`` with
    that recipe's name too.
    """
    db_plan = db.query(MealPlan).filter(MealPlan.id == plan_id).first()
    if not db_plan:
        raise HTTPException(status_code=404, detail="Meal plan not found")

    if plan.date is not None:
        db_plan.date = plan.date
    if plan.meal_type is not None:
        db_plan.meal_type = plan.meal_type
    if plan.plan is not None:
        db_plan.plan = plan.plan
    if plan.notes is not UNSET:
        db_plan.notes = _clean_notes(plan.notes)
    if plan.attendee_ids is not UNSET:
        db_plan.attendee_ids = plan.attendee_ids
    if plan.cook_id is not UNSET:
        db_plan.cook_id = plan.cook_id
    if plan.recipe is not None:
        draft = recipes_router.new_recipe(db, plan.recipe, origin_meal_plan_id=db_plan.id)
        db_plan.recipe_id = draft.id
    if plan.recipe_id is not UNSET and plan.recipe_id != db_plan.recipe_id:
        # Sending back the id it has is no change, so a meal whose recipe is
        # gone can still be edited.
        _find_recipe(plan.recipe_id, db)
        db_plan.recipe_id = plan.recipe_id

    # A rating/review only makes sense for a past meal. If the date is moved onto
    # the Meal Planner (today or later, out of Previous Meals), discard any existing
    # rating and review. The client warns and confirms before sending such a
    # change; enforcing it here keeps the invariant regardless of the caller.
    if plan.date is not None and db_plan.date >= today_local_str(db):
        db_plan.rating = None
        db_plan.review = None

    db.commit()
    db.refresh(db_plan)
    return _checked(db, db_plan)


@router.put("/{plan_id}/review", response_model=MealPlanResponse)
def review_meal(
    plan_id: int,
    review: MealPlanReviewUpdate,
    db: Session = Depends(get_db),
):
    """Submit or update a meal review (rating and/or text)."""
    db_plan = db.query(MealPlan).filter(MealPlan.id == plan_id).first()
    if not db_plan:
        raise HTTPException(status_code=404, detail="Meal plan not found")

    if review.rating is not None:
        if review.rating < 1 or review.rating > 5:
            raise HTTPException(status_code=422, detail="Rating must be between 1 and 5")
        db_plan.rating = review.rating
    elif review.rating is None and "rating" in review.model_fields_set:
        db_plan.rating = None

    if review.review is not None:
        db_plan.review = review.review
    elif review.review is None and "review" in review.model_fields_set:
        db_plan.review = None

    db.commit()
    db.refresh(db_plan)
    return db_plan


@router.delete("/{plan_id}", status_code=204)
def delete_meal_plan(plan_id: int, db: Session = Depends(get_db)):
    """Delete a meal plan."""
    db_plan = db.query(MealPlan).filter(MealPlan.id == plan_id).first()
    if not db_plan:
        raise HTTPException(status_code=404, detail="Meal plan not found")

    # Its draft stays, so the recipe can still be saved to the book later.
    for draft in db.query(Recipe).filter(Recipe.origin_meal_plan_id == db_plan.id).all():
        draft.origin_meal_plan_id = None
    db.delete(db_plan)
    db.commit()
    return None
