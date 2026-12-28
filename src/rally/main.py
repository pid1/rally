import datetime
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from markupsafe import Markup
from sqlalchemy.orm import Session
from starlette.responses import Response

from rally import allergens, dose, markdown, member_colors, member_prefs
from rally.audit.middleware import AuditMiddleware
from rally.database import get_db, init_db
from rally.models import Recipe
from rally.routers import (
    audit,
    busy,
    connections,
    dashboard,
    devices,
    events,
    family,
    household,
    mcp,
    meal_planner,
    medications,
    notes,
    packing_lists,
    preparedness,
    recipes,
    recurring_todos,
    settings,
    shopping,
    todos,
    widget,
)
from rally.templating import templates
from rally.utils.settings import local_timezone_name

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class NoCacheStaticFiles(StaticFiles):
    """Serve static files with Cache-Control: no-cache.

    Browsers must revalidate (cheap 304 via ETag) instead of heuristically
    caching assets and serving stale CSS after a deploy.
    """

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Rally",
    description="Your family command center",
    version="0.1.0",
    lifespan=lifespan,
)

# Every request gets an actor and an audit event; MCP identity is checked here,
# before any handler runs. See rally/audit/middleware.py.
app.add_middleware(AuditMiddleware, fastapi_app=app)

# Static files
static_dir = BASE_DIR / "static"
if static_dir.is_dir():
    app.mount("/static", NoCacheStaticFiles(directory=str(static_dir)), name="static")

# Include routers
app.include_router(dashboard.router)
app.include_router(audit.router)
app.include_router(mcp.router)
app.include_router(connections.router)
app.include_router(events.router)
app.include_router(busy.router)
app.include_router(todos.router)
app.include_router(meal_planner.router)
app.include_router(recipes.router)
app.include_router(family.router)
app.include_router(household.router)
app.include_router(devices.router)
app.include_router(recurring_todos.router)
app.include_router(settings.router)
app.include_router(shopping.router)
app.include_router(notes.router)
app.include_router(preparedness.router)
app.include_router(medications.router)
app.include_router(packing_lists.templates_router)
app.include_router(packing_lists.days_router)
app.include_router(packing_lists.template_schedules_router)
app.include_router(packing_lists.bags_router)
app.include_router(packing_lists.items_router)
app.include_router(widget.router)


@app.get("/", response_class=RedirectResponse)
def index():
    """Redirect root to dashboard."""
    return RedirectResponse(url="/dashboard")


@app.get("/todo", response_class=HTMLResponse)
def todo_page(request: Request):
    """Serve the todo management page."""
    return templates.TemplateResponse(request, "todo.html")


@app.get("/todos/{todo_id}", response_class=HTMLResponse)
def todo_deep_link(request: Request, todo_id: int):
    """One to-do: the To-dos page, scrolled to it and highlighted.

    The address widgets and other links open (``RALLY_PUBLIC_URL`` +
    ``/todos/<id>``). A completed or deleted to-do lands on the page with a
    note instead.
    """
    return templates.TemplateResponse(request, "todo.html", {"focus_id": todo_id})


@app.get("/todo/completed", response_class=HTMLResponse)
def todo_completed_page(request: Request):
    """Serve the read-only page of previously completed tasks."""
    return templates.TemplateResponse(request, "todo_completed.html")


@app.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request, date: str | None = None):
    """Serve the calendar page (month and agenda views).

    The behavioral catalog is rendered into the page for the same reason the
    color palette is rendered into Settings: it is configuration rather than
    state, and the landing view has to be decided before the first paint. A
    page that drew the month grid and then swapped it for somebody's agenda
    would be a visible flicker on a screen and a full repaint on e-ink.
    """
    return templates.TemplateResponse(
        request,
        "calendar.html",
        # ``?date=YYYY-MM-DD`` opens on that day (an external event's deep link).
        {"behavior_catalog": member_prefs.catalog(), "focus_date": _valid_date(date)},
    )


@app.get("/calendar/events/{event_id}", response_class=HTMLResponse)
def calendar_event_deep_link(request: Request, event_id: int, date: str | None = None):
    """One Rally event: the calendar on its day (``?date=``), with it open."""
    return templates.TemplateResponse(
        request,
        "calendar.html",
        {
            "behavior_catalog": member_prefs.catalog(),
            "focus_event_id": event_id,
            "focus_date": _valid_date(date),
        },
    )


def _valid_date(value: str | None) -> str | None:
    """``value`` when it is a YYYY-MM-DD date, else None (never echoed raw)."""
    try:
        return datetime.date.fromisoformat(value).isoformat() if value else None
    except ValueError:
        return None


@app.get("/calendar/search", response_class=HTMLResponse)
def calendar_search_page(request: Request):
    """Calendar Search (#358): past and upcoming events matching a phrase.

    The term arrives as ``?q=`` and is read by the page, which asks
    ``GET /api/events/search`` for the results.
    """
    return templates.TemplateResponse(request, "calendar_search.html", {})


@app.get("/shopping", response_class=HTMLResponse)
def shopping_page(request: Request):
    """Serve the shopping list page."""
    return templates.TemplateResponse(request, "shopping.html")


@app.get("/shopping/items/{item_id}", response_class=HTMLResponse)
def shopping_item_deep_link(request: Request, item_id: int):
    """One shopping item: the list, scrolled to it and highlighted."""
    return templates.TemplateResponse(request, "shopping.html", {"focus_id": item_id})


@app.get("/shopping/purchased", response_class=HTMLResponse)
def shopping_purchased_page(request: Request):
    """Serve the read-only page of previously purchased shopping items."""
    return templates.TemplateResponse(request, "shopping_purchased.html")


@app.get("/notes", response_class=HTMLResponse)
def notes_page(request: Request, db: Session = Depends(get_db)):
    """Serve the Notes page: one Daily Note per day, from today onward."""
    return templates.TemplateResponse(
        request, "notes.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/notes/previous", response_class=HTMLResponse)
def notes_previous_page(request: Request, db: Session = Depends(get_db)):
    """Serve the read-only page of notes for days that have passed."""
    return templates.TemplateResponse(
        request, "notes_previous.html", {"local_timezone": local_timezone_name(db)}
    )


def _has_recipes(db: Session) -> bool:
    """Whether the recipe book holds anything, decided before the first paint:
    an empty book has nothing to search, filter or link a meal to."""
    return db.query(Recipe.id).filter(Recipe.status == "book").first() is not None


@app.get("/meal-planner", response_class=HTMLResponse)
def meal_planner_page(request: Request, db: Session = Depends(get_db)):
    """Serve the meal planner page."""
    return templates.TemplateResponse(
        request,
        "meal_planner.html",
        {"local_timezone": local_timezone_name(db), "has_recipes": _has_recipes(db)},
    )


@app.get("/meal-planner/previous", response_class=HTMLResponse)
def meal_planner_previous_page(request: Request, db: Session = Depends(get_db)):
    """Serve the page of meals from days that have passed, with their reviews."""
    return templates.TemplateResponse(
        request,
        "meal_planner_previous.html",
        {"local_timezone": local_timezone_name(db), "has_recipes": _has_recipes(db)},
    )


@app.get("/recipes", response_class=HTMLResponse)
def recipes_page(request: Request, db: Session = Depends(get_db)):
    """Serve the recipe book: search, course filters and every recipe."""
    has_drafts = db.query(Recipe.id).filter(Recipe.status == "draft").first() is not None
    return templates.TemplateResponse(
        request,
        "recipes.html",
        {
            "local_timezone": local_timezone_name(db),
            "has_recipes": _has_recipes(db),
            "has_drafts": has_drafts,
        },
    )


def _find_recipe_by_slug(slug: str, db: Session) -> Recipe:
    recipe = db.query(Recipe).filter(Recipe.slug == slug).first()
    if not recipe:
        raise HTTPException(status_code=404, detail="Recipe not found")
    return recipe


# Before /recipes/{slug}: `recipes.unique_slug()` never gives a recipe "new".
@app.get("/recipes/new", response_class=HTMLResponse)
def recipe_new_page(request: Request, db: Session = Depends(get_db)):
    """Serve the form that adds a recipe to the book."""
    return templates.TemplateResponse(
        request, "recipe_form.html", {"recipe": None, "courses": recipes.course_names(db)}
    )


@app.get("/recipes/{slug}/edit", response_class=HTMLResponse)
def recipe_edit_page(slug: str, request: Request, db: Session = Depends(get_db)):
    """Serve the same form, filled with one recipe, in the book or a draft."""
    recipe = _find_recipe_by_slug(slug, db)
    return templates.TemplateResponse(
        request,
        "recipe_form.html",
        {
            "recipe": recipes.to_response(recipe).model_dump(mode="json"),
            "courses": recipes.course_names(db),
        },
    )


@app.get("/recipes/{slug}", response_class=HTMLResponse)
def recipe_page(slug: str, request: Request, db: Session = Depends(get_db)):
    """Serve one recipe to cook from, rendered whole on the server.

    Its text goes through ``rally.markdown``, which escapes any tag: block by
    block for the description and notes, line by line for the rest.
    """
    recipe = _find_recipe_by_slug(slug, db)
    return templates.TemplateResponse(
        request,
        "recipe.html",
        {
            "recipe": recipes.to_response(recipe),
            "allergy_note": recipes.allergy_note(db, recipe),
            "courses": recipes.course_names(db),
            "rich": lambda text: Markup(markdown.render(text)),
            # A step may open with the subheading it was written under
            # ("### Sauce"); the renderer has no headings, so drop the marks.
            "inline": lambda text: Markup(
                markdown.render_inline(re.sub(r"^#+\s+", "", text, flags=re.MULTILINE))
            ),
        },
    )


@app.get("/packing-lists", response_class=HTMLResponse)
def packing_lists_page(request: Request, db: Session = Depends(get_db)):
    """Serve the Packing Lists page: days coming up, and the packing list templates.

    The family's timezone is rendered in so the Schedule modal can default its
    date to the family's today rather than the browser's, before any fetch.
    """
    return templates.TemplateResponse(
        request, "packing_lists.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/packing-lists/previous", response_class=HTMLResponse)
def packing_lists_previous_page(request: Request, db: Session = Depends(get_db)):
    """Serve the read-only archive of packing lists on days that have passed."""
    return templates.TemplateResponse(
        request, "packing_lists_previous.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/preparedness", response_class=HTMLResponse)
def preparedness_page(request: Request, db: Session = Depends(get_db)):
    """Serve the preparedness inventory page."""
    return templates.TemplateResponse(
        request, "preparedness.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/medications", response_class=HTMLResponse)
def medications_page(request: Request):
    """Serve the Medications page: today's doses, then every medication."""
    return templates.TemplateResponse(request, "medications.html")


@app.get("/medications/manage", response_class=HTMLResponse)
def medications_manage_page(request: Request, db: Session = Depends(get_db)):
    """Serve Manage Medications: every medication, A to Z, to log a dose of,
    add, edit, pause or resume."""
    return templates.TemplateResponse(
        request,
        "medications_manage.html",
        {"dose_unit_groups": dose.groups(), "local_timezone": local_timezone_name(db)},
    )


@app.get("/medications/history", response_class=HTMLResponse)
def medications_history_page(request: Request, db: Session = Depends(get_db)):
    """Serve the doses from days that have passed, read-only."""
    return templates.TemplateResponse(
        request, "medications_history.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/go-list", response_class=HTMLResponse)
def go_list_page(request: Request, db: Session = Depends(get_db)):
    """Serve the go list — the printable packing list, grouped by location."""
    return templates.TemplateResponse(
        request, "go_list.html", {"local_timezone": local_timezone_name(db)}
    )


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    """Serve the settings page.

    The member color palette is rendered into the page rather than fetched:
    it is static configuration rather than state, and server-rendering it means
    the swatches are in the first paint. That matters on a display that repaints
    as slowly as e-ink.
    """
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "member_palette": member_colors.PALETTE,
            "allergen_vocabulary": [{"key": k, "label": v} for k, v in allergens.ALLERGENS.items()],
            # The per-person behavioral settings and their choices.
            # Server-rendered for the same reason as the palette, and it is the
            # same catalog `/api/preferences/catalog` serves.
            "behavior_catalog": member_prefs.catalog(),
        },
    )


@app.get("/styleguide", response_class=HTMLResponse)
def styleguide_page(request: Request):
    """Serve the design system reference.

    Renders every component and state from the real stylesheet, so the
    documentation cannot drift from the code the way a written spec would. It
    is unlinked from the nav — a reference for whoever is changing the CSS, not
    a page the family visits — but it ships, because a styleguide that only
    exists in development stops matching what production actually looks like.
    """
    return templates.TemplateResponse(
        request, "styleguide.html", {"member_palette": member_colors.PALETTE}
    )
