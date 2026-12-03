"""An event's attendees: the series' list, and an occurrence's own (#360).

Attendees decide who a reminder reaches, who hears about a change, and which
member filter an occurrence shows under. The series' attendees are
``event_attendees`` rows with no ``occurrence_date``. An occurrence whose
override has ``own_attendees`` reads only the rows on its own original date
instead: a whole list of its own, which a later change to the series' list does
not reach. This is the arrangement ``rally.calendars.reminders`` keeps for
reminders, and the functions here mirror its.

Every list is in the order its people were put on it (``event_attendees.id``),
which is the order the change notice names them in.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from sqlalchemy.orm import Session

from rally.models import EventAttendee, EventOverride, FamilyMember

AT_LEAST_ONE = "Events need at least one attendee."


def _rows(db: Session, event_id: int, occurrence_date: str | None):
    query = db.query(EventAttendee).filter(EventAttendee.event_id == event_id)
    if occurrence_date is None:
        return query.filter(EventAttendee.occurrence_date.is_(None))
    return query.filter(EventAttendee.occurrence_date == occurrence_date)


# --- Reading ---------------------------------------------------------------


def series_ids(db: Session, event_id: int) -> list[int]:
    """The series' attendees, by member id."""
    return [
        row.family_member_id
        for row in _rows(db, event_id, None).order_by(EventAttendee.id.asc()).all()
    ]


def has_own(db: Session, event_id: int, occurrence_date: str | None) -> bool:
    """Whether this occurrence keeps an attendee list of its own."""
    if not occurrence_date:
        return False
    return (
        db.query(EventOverride.id)
        .filter(
            EventOverride.event_id == event_id,
            EventOverride.occurrence_date == occurrence_date,
            EventOverride.own_attendees.is_(True),
        )
        .first()
        is not None
    )


def member_ids(db: Session, event_id: int, occurrence_date: str | None = None) -> list[int]:
    """The attendees one occurrence reads, by member id: its own when it keeps
    a list, else the series'. ``occurrence_date`` None is the series'."""
    if has_own(db, event_id, occurrence_date):
        return [
            row.family_member_id
            for row in _rows(db, event_id, occurrence_date).order_by(EventAttendee.id.asc()).all()
        ]
    return series_ids(db, event_id)


def for_occurrences(
    db: Session, event_ids: Iterable[int]
) -> tuple[dict[int, list[int]], dict[tuple[int, str], list[int]], set[tuple[int, str]]]:
    """Everything needed to say which attendees each occurrence of these events has.

    Returns the series' lists by event, each occurrence's own list by
    ``(event_id, original date)``, and the occurrences that keep one. One pass
    for a whole page or a whole scan, rather than a query per occurrence.
    """
    ids = list(set(event_ids))
    series: dict[int, list[int]] = {event_id: [] for event_id in ids}
    own: dict[tuple[int, str], list[int]] = {}
    if not ids:
        return series, own, set()

    rows = (
        db.query(EventAttendee)
        .filter(EventAttendee.event_id.in_(ids))
        .order_by(EventAttendee.id.asc())
        .all()
    )
    for row in rows:
        if row.occurrence_date is None:
            series[row.event_id].append(row.family_member_id)
        else:
            own.setdefault((row.event_id, row.occurrence_date), []).append(row.family_member_id)

    owning = {
        (override.event_id, override.occurrence_date)
        for override in db.query(EventOverride)
        .filter(EventOverride.event_id.in_(ids), EventOverride.own_attendees.is_(True))
        .all()
    }
    return series, own, owning


def resolve(
    series: dict[int, list[int]],
    own: dict[tuple[int, str], list[int]],
    owning: set[tuple[int, str]],
    event_id: int,
    occurrence_date: str | None,
) -> tuple[list[int], bool]:
    """One occurrence's attendees and whether they are its own, from ``for_occurrences``."""
    pair = (event_id, occurrence_date or "")
    is_own = pair in owning
    return (own.get(pair, []) if is_own else series.get(event_id, [])), is_own


# --- Writing ---------------------------------------------------------------


def valid_ids(db: Session, ids: Sequence[int] | None) -> list[int]:
    """The ids that are family members, in the order sent, each once.

    SQLite does not enforce foreign keys here, so a bad id would otherwise
    become a permanently invisible attendee.
    """
    wanted = list(dict.fromkeys(ids or []))
    if not wanted:
        return []
    found = {member.id for member in db.query(FamilyMember).filter(FamilyMember.id.in_(wanted))}
    return [member_id for member_id in wanted if member_id in found]


def set_attendees(
    db: Session, event_id: int, occurrence_date: str | None, member_ids: Sequence[int]
) -> None:
    """Replace the series' list (``occurrence_date`` None) or one occurrence's.

    Ids that are not family members are dropped (``valid_ids``).
    """
    _rows(db, event_id, occurrence_date).delete(synchronize_session=False)
    for member_id in valid_ids(db, member_ids):
        db.add(
            EventAttendee(
                event_id=event_id, occurrence_date=occurrence_date, family_member_id=member_id
            )
        )


def split(
    db: Session,
    event_id: int,
    tail_id: int,
    split_date: str,
    tail_ids: Sequence[int] | None = None,
) -> None:
    """Give a ``following`` split's tail the series' attendees, or ``tail_ids``
    when the edit names its own, and the occurrences on or after the split
    their own lists, as their overrides move."""
    set_attendees(db, tail_id, None, series_ids(db, event_id) if tail_ids is None else tail_ids)
    db.query(EventAttendee).filter(
        EventAttendee.event_id == event_id,
        EventAttendee.occurrence_date.isnot(None),
        EventAttendee.occurrence_date >= split_date,
    ).update({EventAttendee.event_id: tail_id}, synchronize_session=False)


def delete(db: Session, event_id: int, *, from_date: str | None = None) -> None:
    """Delete an event's attendee rows: all of them, or the occurrences' own
    lists on or after ``from_date`` (a ``following`` delete)."""
    query = db.query(EventAttendee).filter(EventAttendee.event_id == event_id)
    if from_date is not None:
        query = query.filter(
            EventAttendee.occurrence_date.isnot(None), EventAttendee.occurrence_date >= from_date
        )
    query.delete(synchronize_session=False)
