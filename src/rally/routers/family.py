"""Family members router for Rally."""

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from rally import (
    connections,
    medications,
    member_colors,
    member_removal,
    notification_prefs,
    packing_lists,
)
from rally.audit import context as audit_context
from rally.audit import mcp_policy
from rally.database import get_db
from rally.models import Calendar, FamilyMember, MemberAllergy
from rally.schemas import UNSET, FamilyMemberCreate, FamilyMemberResponse, FamilyMemberUpdate
from rally.utils.settings import local_timezone_name
from rally.utils.timezone import today_local

router = APIRouter(prefix="/api/family", tags=["family"])


def _response(db: Session, member: FamilyMember) -> FamilyMemberResponse:
    """A member plus their resolved notification preferences.

    Resolved rather than raw: an absent row means the kind's default, and
    making every client work that out for itself is how two of them end up
    disagreeing about what "not set" means.

    Behavioral preferences deliberately do **not** travel here. They belong to
    a person *on a device*, so a member record cannot carry one without also
    carrying every device the household has ever used. They live under
    ``/api/devices/{id}/preferences`` instead, where the id in the path is the
    other half of the key.
    """
    body = FamilyMemberResponse.model_validate(member)
    body.notifications = notification_prefs.preferences(db, member.id)
    if audit_context.current().source == audit_context.SOURCE_MCP:
        # Claude gets names and colors, not the keys that would let anyone
        # push to a family member's phone.
        body.pushover_user_key = None
        body.pushover_device = None
    if not connections.may_use(db, mcp_policy.ALLERGIES_TOOL):
        # Allergies are health data: a connection sees them only when it was
        # given the household allergies permission.
        body.allergies = []
        body.dietary_notes = None
    return body


def _set_allergies(db: Session, member: FamilyMember, items) -> None:
    """Make the member's allergies exactly ``items``, keeping rows that stay.

    Edited in place rather than replaced, so the audit log shows one change
    per allergy that changed rather than every row deleted and re-added.
    """
    wanted = {item.key: item for item in items or []}
    for row in list(member.allergies):
        if row.allergen not in wanted:
            member.allergies.remove(row)
            if row.id is not None:
                # Deleted by name, not only orphaned, so the audit hooks see it.
                db.delete(row)
    have = {row.allergen: row for row in member.allergies}
    for key, item in wanted.items():
        row = have.get(key)
        if row is None:
            row = MemberAllergy(allergen=key)
            member.allergies.append(row)
        row.name = item.name
        row.criticality = item.criticality
        row.verified = item.verified
        row.notes = (item.notes or "").strip() or None


def _clean_notes(value: str | None) -> str | None:
    return (value or "").strip() or None


@router.get("", response_model=list[FamilyMemberResponse])
def list_family_members(db: Session = Depends(get_db)):
    """List all family members."""
    members = db.query(FamilyMember).order_by(FamilyMember.name.asc()).all()
    return [_response(db, member) for member in members]


@router.post("", response_model=FamilyMemberResponse, status_code=201)
def create_family_member(member: FamilyMemberCreate, db: Session = Depends(get_db)):
    """Create a new family member.

    A caller who says nothing about color gets the first palette entry nobody
    is using. The schema has a default, so "omitted" and "sent the default" are
    only distinguishable through ``model_fields_set`` — and they mean different
    things here: a family should never have to think about color to end up with
    distinct dots, which is the failure this whole feature exists to prevent.
    """
    if "color" in member.model_fields_set:
        color = member.color
    else:
        taken = [value for (value,) in db.query(FamilyMember.color).all()]
        color = member_colors.next_unused(taken)

    db_member = FamilyMember(
        name=member.name,
        color=color,
        pushover_user_key=(member.pushover_user_key or None),
        pushover_device=(member.pushover_device or None),
        email=_clean_email(member.email),
        dietary_notes=_clean_notes(member.dietary_notes),
    )
    _set_allergies(db, db_member, member.allergies)
    db.add(db_member)
    db.commit()
    db.refresh(db_member)

    # Every family member gets somewhere to put an event. The migration seeds
    # one per existing member; this is the same guarantee for new ones.
    db.add(
        Calendar(
            label=f"{db_member.name}'s Calendar",
            url="",
            family_member_id=db_member.id,
            cal_type="native",
        )
    )
    db.commit()

    # Nothing is written when the caller says nothing: a new member starts on
    # the catalog's defaults, which is everything on except shopping
    # additions.
    if member.notifications:
        notification_prefs.set_preferences(db, db_member.id, member.notifications)
    return _response(db, db_member)


def _clean_email(value: str | None) -> str | None:
    return (value or "").strip().lower() or None


@router.get("/{member_id}", response_model=FamilyMemberResponse)
def get_family_member(member_id: int, db: Session = Depends(get_db)):
    """Get a specific family member by ID."""
    member = db.query(FamilyMember).filter(FamilyMember.id == member_id).first()
    if not member:
        raise HTTPException(status_code=404, detail="Family member not found")
    return _response(db, member)


@router.put("/{member_id}", response_model=FamilyMemberResponse)
def update_family_member(
    member_id: int,
    member: FamilyMemberUpdate,
    db: Session = Depends(get_db),
):
    """Update a family member."""
    db_member = db.query(FamilyMember).filter(FamilyMember.id == member_id).first()
    if not db_member:
        raise HTTPException(status_code=404, detail="Family member not found")

    if member.name is not None:
        db_member.name = member.name
    if member.color is not None:
        db_member.color = member.color
    if member.pushover_user_key is not UNSET:
        db_member.pushover_user_key = (member.pushover_user_key or "").strip() or None
    if member.pushover_device is not UNSET:
        db_member.pushover_device = (member.pushover_device or "").strip() or None
    if member.email is not UNSET:
        db_member.email = _clean_email(member.email)
    if member.dietary_notes is not UNSET:
        db_member.dietary_notes = _clean_notes(member.dietary_notes)
    if member.allergies is not UNSET:
        _set_allergies(db, db_member, member.allergies)

    db.commit()
    db.refresh(db_member)

    # A partial map: kinds the caller left out are left where they are. An
    # unknown kind never reaches here — the schema rejects it with a 422 rather
    # than storing a preference nothing will ever read.
    if member.notifications is not UNSET and member.notifications:
        notification_prefs.set_preferences(db, db_member.id, member.notifications)
    return _response(db, db_member)


CALENDAR_QUERY = Query(
    [],
    description=(
        "One answer per calendar the member owns: <calendar id>:delete, "
        "<calendar id>:move:<calendar id> or <calendar id>:give:<member id>"
    ),
)
SOLO_QUERY = Query(None, pattern="^delete$", description="Delete the events only they are on")
RELEASE_QUERY = Query(
    None,
    pattern="^(keep|remove)$",
    description="Whether the packing lists deleted events take off days stay (keep) or go",
)


def _load_member(db: Session, member_id: int) -> FamilyMember:
    db_member = db.query(FamilyMember).filter(FamilyMember.id == member_id).first()
    if not db_member:
        raise HTTPException(status_code=404, detail="Family member not found")
    return db_member


def _answers(raw: list[str]) -> dict[int, member_removal.CalendarAnswer]:
    try:
        return member_removal.parse_answers(raw)
    except member_removal.Refused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{member_id}/delete-question")
def delete_question(
    member_id: int,
    calendar: list[str] = CALENDAR_QUERY,
    solo: str | None = SOLO_QUERY,
    db: Session = Depends(get_db),
):
    """What deleting this member would settle, given the answers so far (#361):
    the calendars they own (each with its events from today on), how many
    events only they are on, and the packing list question (``count`` ``0``
    when there is nothing to ask). Also how many medications of theirs go
    with them, and the connections they authorized, which
    the delete disables or leaves without a creator, and whether they are the
    last access-alert recipient (#380); an MCP caller gets ``connections`` empty
    and ``last_alert_recipient`` false. Takes the answers ``DELETE`` does, and
    an unanswered calendar counts as staying. Writes nothing."""
    db_member = _load_member(db, member_id)
    tz_name = local_timezone_name(db)
    planned = member_removal.plan(
        db,
        db_member,
        _answers(calendar),
        solo=solo is not None,
        tz=ZoneInfo(tz_name),
        today=today_local(tz_name),
    )
    # Health data: a connection hears about it only with the medications permission.
    sees_medications = connections.may_use(db, mcp_policy.MEDICATIONS_TOOL)
    body = {
        "calendars": planned.calendars,
        "medication_count": medications.count_for(db, member_id) if sees_medications else 0,
        "solo_count": len(planned.solo_event_ids),
        "packing_lists": member_removal.release_question(planned.releases),
        "connections": planned.connections,
        "last_alert_recipient": planned.last_alert_recipient,
    }
    if audit_context.current().source == audit_context.SOURCE_MCP:
        # Connections are MCP's own credentials (``/api/connections`` is
        # denied to it), and who hears about access is not Claude's business.
        body["connections"] = []
        body["last_alert_recipient"] = False
    return body


@router.delete("/{member_id}", status_code=204)
def delete_family_member(
    member_id: int,
    calendar: list[str] = CALENDAR_QUERY,
    solo: str | None = SOLO_QUERY,
    release: str | None = RELEASE_QUERY,
    db: Session = Depends(get_db),
):
    """Delete a family member, settling what they leave on the calendar (#361).

    Every calendar they own needs an answer (``calendar``), or it is a
    ``422``. ``solo=delete`` deletes the events only they are on. They come
    off every event they are on, and a list that leaves with nobody gets its
    calendar's owner. Deleting events that would take a packing list off a
    day nobody else uses is a ``409`` until ``release`` answers. No notices.

    Their medications and dose history, and their notification and device
    preferences, go with them, and what they
    owned on a packing list becomes Everyone's. Every enabled connection
    they authorized is disabled, every connection they authorized loses
    them, their sign-ins keep only their email, and they leave the
    access-alert list (#380). Every connection that acts for them is
    disabled, acts for Everyone and loses its calendar (#378). Each
    connection changed is alerted once the delete is committed.
    """
    db_member = _load_member(db, member_id)
    tz_name = local_timezone_name(db)
    try:
        removed = member_removal.delete_member(
            db,
            db_member,
            _answers(calendar),
            solo=solo is not None,
            release=release,
            tz=ZoneInfo(tz_name),
            today=today_local(tz_name),
        )
    except member_removal.Refused as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except packing_lists.ReleaseNeeded as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail=member_removal.release_question(exc.releases)
        ) from exc
    db.commit()
    connections.alert_member_deleted(db, removed.changed_connections)
    return None


@router.post("/{member_id}/test-pushover")
def test_member_pushover(member_id: int, db: Session = Depends(get_db)):
    """Send a real push to this member's Pushover profile.

    Actually delivering a message is the only honest test: a well-formed key
    that belongs to somebody else's account looks identical to a correct one
    until a phone buzzes.
    """
    from rally.notifications import PushoverError, app_token, send_pushover

    db_member = db.query(FamilyMember).filter(FamilyMember.id == member_id).first()
    if not db_member:
        raise HTTPException(status_code=404, detail="Family member not found")

    token = app_token(db)
    if not token:
        return {"success": False, "error": "No Pushover application token configured"}
    user_key = (db_member.pushover_user_key or "").strip()
    if not user_key:
        return {"success": False, "error": f"{db_member.name} has no Pushover user key"}

    try:
        send_pushover(
            token,
            user_key,
            "Rally is connected. Event reminders will arrive here.",
            title="Rally",
            device=(db_member.pushover_device or "").strip() or None,
        )
    except PushoverError as exc:
        return {"success": False, "error": str(exc)}
    return {"success": True, "message": f"Test notification sent to {db_member.name}"}
