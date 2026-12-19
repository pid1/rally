"""Todos router for Rally."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import false, nullslast, or_
from sqlalchemy.orm import Session

from rally import connections, widget
from rally.database import get_db
from rally.models import FamilyMember, RecurringTodo, Todo
from rally.recurrence import get_next_recurrence_date, process_recurring_todos
from rally.schemas import (
    UNSET,
    ArchivePage,
    NextOccurrence,
    TodoCreate,
    TodoResponse,
    TodoUpdate,
)
from rally.todo_notifications import notify_assignment
from rally.utils.settings import local_timezone_name, today_start_utc
from rally.utils.timezone import now_utc, today_local

router = APIRouter(prefix="/api/todos", tags=["todos"])

COMPLETED_SORTS = (
    "completed-newest",
    "completed-oldest",
    "due-soonest",
    "due-furthest",
    "assignee",
    "newest",
    "oldest",
)


@router.get("", response_model=list[TodoResponse])
def list_todos(
    include_hidden: bool = Query(
        False, description="Include completed todos older than today (local time)"
    ),
    open_only: bool = Query(False, description="Only to-dos that are not done"),
    due_before: date | None = Query(
        None, description="Only to-dos due before this local date (YYYY-MM-DD)"
    ),
    sort: str = Query(
        "newest",
        pattern="^(newest|due)$",
        description="newest: newest first. due: by due date, most overdue first, undated last",
    ),
    db: Session = Depends(get_db),
):
    """List all todos with local time visibility for completed items.

    By default, completed todos prior to today's local date are hidden.
    Use include_hidden=true to show all todos. Each to-do carries
    ``days_late`` in the household's zone.
    """
    # Process any due recurring todos before listing
    process_recurring_todos(db)

    query = db.query(Todo)

    if open_only:
        query = query.filter(Todo.completed == False)  # noqa: E712
    elif not include_hidden:
        # Show incomplete todos OR completed today (local time)
        cutoff = today_start_utc(db)
        query = query.filter(
            (Todo.completed == False) | (Todo.completed_at >= cutoff)  # noqa: E712
        )
    if due_before is not None:
        query = query.filter(Todo.due_date.isnot(None), Todo.due_date < due_before.isoformat())

    if sort == "due":
        # YYYY-MM-DD sorts as text; the most overdue reads first.
        query = query.order_by(nullslast(Todo.due_date.asc()), Todo.created_at.desc())
    else:
        # Sort by created_at DESC (newest first)
        query = query.order_by(Todo.created_at.desc())
    return todo_responses(db, query.all())


def todo_responses(db: Session, todos: list[Todo]) -> list[TodoResponse]:
    """Each to-do as the API returns it, with ``days_late`` for the open ones."""
    today = today_local(local_timezone_name(db))
    responses = []
    for todo in todos:
        response = TodoResponse.model_validate(todo)
        if not todo.completed:
            response.days_late = widget.days_late(todo.due_date, today)
        responses.append(response)
    return responses


@router.get("/changes")
def todo_changes(
    since: datetime = Query(..., description="ISO 8601 instant the caller last read the list at"),
    db: Session = Depends(get_db),
):
    """Whether the to-do list may have changed since ``since``.

    ``changed: false`` means a list fetched at ``since`` is still current, so a
    widget polling every half hour need not fetch it again. Any write to a
    to-do, and a new local day, count as changes.
    """
    tz = ZoneInfo(local_timezone_name(db))
    return {
        "changed": widget.changed_since(db, ("todos", "recurring_todos"), since, tz),
        "checked_at": now_utc().isoformat(),
    }


@router.get("/completed", response_model=ArchivePage[TodoResponse])
def list_completed_todos(
    sort: str = Query("completed-newest", pattern=f"^({'|'.join(COMPLETED_SORTS)})$"),
    assignee: list[str] = Query(
        default=[],
        description='Family member IDs to filter to, and/or "unassigned". Empty means all.',
    ),
    search: str | None = Query(
        None, description="Case-insensitive keyword matched against title and description."
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    """List todos completed before today (local time), newest completion first.

    This is the exact complement of the default `GET /api/todos` listing: a todo
    completed today stays on the current tasks page and appears here only once
    the local date rolls over. Read-only — recurring processing is deliberately
    not run here.

    Sorting, searching and pagination are server-side because the client only
    ever holds one page of results.
    """
    cutoff = today_start_utc(db)

    query = db.query(Todo).filter(
        Todo.completed == True,  # noqa: E712
        # A completed todo with no completed_at (pre-migration-013 data that the
        # backfill missed) is already hidden from the current tasks page, so it
        # belongs here rather than falling through the gap between the two views.
        (Todo.completed_at < cutoff) | (Todo.completed_at.is_(None)),
    )

    # Assignee filter: multi-select OR, matching the current tasks page. Filtering
    # is server-side because the client only holds the pages it has loaded.
    if assignee:
        member_ids = [int(a) for a in assignee if a.isdigit()]
        clauses = []
        if "unassigned" in assignee:
            clauses.append(Todo.assigned_to.is_(None))
        if member_ids:
            clauses.append(Todo.assigned_to.in_(member_ids))
        query = query.filter(or_(*clauses)) if clauses else query.filter(false())

    # Keyword search: case-insensitive match against title OR description.
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.filter(or_(Todo.title.ilike(term), Todo.description.ilike(term)))

    # Total matches for the current query, computed before ordering/joining so the
    # count is unaffected by the assignee-sort outer join. Drives the search
    # results-count indicator on the client.
    total = query.count()

    newest_completed_first = (nullslast(Todo.completed_at.desc()), Todo.id.desc())

    if sort == "completed-oldest":
        query = query.order_by(nullslast(Todo.completed_at.asc()), Todo.id.asc())
    elif sort == "due-soonest":
        query = query.order_by(nullslast(Todo.due_date.asc()), *newest_completed_first)
    elif sort == "due-furthest":
        query = query.order_by(nullslast(Todo.due_date.desc()), *newest_completed_first)
    elif sort == "assignee":
        query = query.outerjoin(FamilyMember, Todo.assigned_to == FamilyMember.id).order_by(
            nullslast(FamilyMember.name.asc()), *newest_completed_first
        )
    elif sort == "newest":
        query = query.order_by(Todo.created_at.desc(), Todo.id.desc())
    elif sort == "oldest":
        query = query.order_by(Todo.created_at.asc(), Todo.id.asc())
    else:  # completed-newest (default)
        query = query.order_by(*newest_completed_first)

    # Fetch one extra row to determine whether another page exists.
    rows = query.offset(offset).limit(limit + 1).all()
    return ArchivePage[TodoResponse](items=rows[:limit], has_more=len(rows) > limit, total=total)


@router.post("", response_model=TodoResponse, status_code=201)
def create_todo(todo: TodoCreate, db: Session = Depends(get_db)):
    """Create a new todo.

    ``assigned_to`` null is Everyone. Leaving it out is Everyone too, except
    through an MCP connection that acts for a member (#378), where the task
    goes to them.
    """
    assigned_to = todo.assigned_to
    if "assigned_to" not in todo.model_fields_set:
        member = connections.acting_member(db)
        if member is not None:
            assigned_to = member.id
    db_todo = Todo(
        title=todo.title,
        description=todo.description,
        due_date=todo.due_date,
        assigned_to=assigned_to,
        remind_days_before=todo.remind_days_before,
        completed=False,
    )
    db.add(db_todo)
    db.commit()
    db.refresh(db_todo)

    # After the commit and unable to raise: the task is what the caller asked
    # for, and a Pushover outage must not fail creating it.
    notify_assignment(db, db_todo)
    return db_todo


@router.get("/{todo_id}", response_model=TodoResponse)
def get_todo(todo_id: int, db: Session = Depends(get_db)):
    """Get a specific todo by ID."""
    todo = db.query(Todo).filter(Todo.id == todo_id).first()
    if not todo:
        raise HTTPException(status_code=404, detail="Todo not found")
    return todo


@router.put("/{todo_id}", response_model=TodoResponse)
def update_todo(
    todo_id: int,
    todo: TodoUpdate,
    db: Session = Depends(get_db),
):
    """Update a todo."""
    db_todo = db.query(Todo).filter(Todo.id == todo_id).first()
    if not db_todo:
        raise HTTPException(status_code=404, detail="Todo not found")

    # Who held it before this write, so a hand-over can be told apart from an
    # edit that happens to mention the same assignee.
    previous_assignee = db_todo.assigned_to

    # Update only provided fields
    if todo.title is not None:
        db_todo.title = todo.title
    if todo.description is not None:
        db_todo.description = todo.description
    if todo.due_date is not UNSET:
        db_todo.due_date = todo.due_date
    if todo.assigned_to is not UNSET:
        db_todo.assigned_to = todo.assigned_to
    if todo.remind_days_before is not UNSET:
        db_todo.remind_days_before = todo.remind_days_before
    if todo.completed is not None:
        if todo.completed and not db_todo.completed:
            db_todo.completed_at = now_utc()
        elif not todo.completed:
            db_todo.completed_at = None
        db_todo.completed = todo.completed

    completed_recurring = (
        todo.completed is True
        and db_todo.recurring_todo_id is not None
        and db_todo.completed_at is not None
    )

    # updated_at is automatically set by SQLAlchemy via onupdate
    db.commit()
    db.refresh(db_todo)

    notify_assignment(db, db_todo, previous_assignee=previous_assignee)
    response = TodoResponse.model_validate(db_todo)
    if completed_recurring:
        response.next_occurrence = _next_occurrence(db, db_todo)
    return response


def _next_occurrence(db: Session, done: Todo) -> NextOccurrence | None:
    """The open to-do a recurring series moves on to once ``done`` is completed.

    The list would create it on its next read anyway (``process_recurring_todos``);
    creating it now lets the caller show it at once. A series that cannot fire
    yet reports only the date it next would, with no id.
    """
    process_recurring_todos(db)
    query = db.query(Todo).filter(
        Todo.recurring_todo_id == done.recurring_todo_id,
        Todo.completed == False,  # noqa: E712
        Todo.id != done.id,
    )
    if done.due_date is not None:
        # The one after this one, not an older instance still left open.
        query = query.filter((Todo.due_date.is_(None)) | (Todo.due_date > done.due_date))
    following = query.order_by(nullslast(Todo.due_date.asc()), Todo.id.desc()).first()
    if following is not None:
        return NextOccurrence(id=following.id, due_date=following.due_date)
    series = db.query(RecurringTodo).filter(RecurringTodo.id == done.recurring_todo_id).first()
    if series is None or not series.active:
        return None
    after = series.last_generated_date or done.due_date
    if not after or not series.has_due_date:
        return NextOccurrence()
    return NextOccurrence(due_date=str(get_next_recurrence_date(series, date.fromisoformat(after))))


@router.delete("/{todo_id}", status_code=204)
def delete_todo(todo_id: int, db: Session = Depends(get_db)):
    """Delete a todo."""
    db_todo = db.query(Todo).filter(Todo.id == todo_id).first()
    if not db_todo:
        raise HTTPException(status_code=404, detail="Todo not found")

    db.delete(db_todo)
    db.commit()
    return None
