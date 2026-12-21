"""The household's context and food allergies, for any client that plans food.

``family_context`` is an AI setting the daily briefing reads; an MCP client
would only find it under ``get_ai_settings``, labeled as briefing
configuration, and a client planning meals never thinks to look there. These
routes put it, and every member's allergies, behind names a client looks for:
``get_family_context`` and ``list_family_allergies``.

Both are private household data. A connection gets them only on Full access or
by a custom list that names the tool (``mcp_policy.OPT_IN_SCOPES``), and
allergies are a permission of their own: ``get_family_context`` includes them
only when the connection also has ``list_family_allergies``.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from rally import allergens, connections
from rally.audit import mcp_policy
from rally.database import get_db
from rally.models import AISettingsHistory, FamilyMember, Setting
from rally.schemas import (
    UNSET,
    AllergyItem,
    FamilyContext,
    HouseholdAllergies,
    HouseholdMemberDiet,
    MemberDietUpdate,
)

router = APIRouter(tags=["household"])


def household_allergies(db: Session) -> HouseholdAllergies:
    members = db.query(FamilyMember).order_by(FamilyMember.name.asc()).all()
    order = {key: i for i, key in enumerate(allergens.ALLERGENS)}
    return HouseholdAllergies(
        members=[
            HouseholdMemberDiet(
                member_id=m.id,
                member=m.name,
                allergies=[
                    AllergyItem.model_validate(a)
                    for a in sorted(m.allergies, key=lambda a: order.get(a.allergen, 99))
                ],
                dietary_notes=m.dietary_notes,
            )
            for m in members
            if m.allergies or m.dietary_notes
        ],
        note=allergens.NOTE,
    )


def current_family_context(db: Session) -> AISettingsHistory | None:
    pointer = db.query(Setting).filter(Setting.key == "current_family_context_history_id").first()
    if not pointer or not (pointer.value or "").isdigit():
        return None
    return db.get(AISettingsHistory, int(pointer.value))


@router.get("/api/family-context", response_model=FamilyContext)
def get_family_context(db: Session = Depends(get_db)):
    """The household's own description of itself: who lives here, routines, health facts.

    Read this before planning meals, building a shopping list or choosing a
    recipe, or whenever the household context is not already in view. It is
    the same text the daily briefing reads (the ``family_context`` AI setting),
    with its version (``history_id``) and when it last changed. When this
    connection may also read allergies, ``allergies`` lists each member's.
    """
    row = current_family_context(db)
    return FamilyContext(
        text=row.value if row else None,
        history_id=row.id if row else None,
        changed_at=row.created_at if row else None,
        allergies=(
            household_allergies(db) if connections.may_use(db, mcp_policy.ALLERGIES_TOOL) else None
        ),
    )


@router.get("/api/family-allergies", response_model=HouseholdAllergies)
def list_family_allergies(db: Session = Depends(get_db)):
    """Every family member's food allergies and dietary notes.

    Check meals, recipes and shopping items against this. Each allergy has a
    criticality (high, low, unknown) and ``verified`` (confirmed by testing,
    not just suspected). Rally's own allergen warnings come from a word list:
    no warning does not mean a food is safe.
    """
    return household_allergies(db)


@router.put("/api/family-allergies/{member_id}", response_model=HouseholdMemberDiet)
def set_family_allergies(member_id: int, body: MemberDietUpdate, db: Session = Depends(get_db)):
    """Set one family member's food allergies and dietary notes.

    ``allergies`` is the whole list: what is left out is removed, and an empty
    list clears them. Each allergen is a key of the vocabulary (milk, egg,
    peanut, almond, cashew, walnut, pecan, pistachio, hazelnut, tree_nut,
    wheat, soy, fish, shellfish, sesame), or ``other`` with a ``name`` for one
    outside it (kiwi, mustard), with a criticality (high, low, unknown) and
    ``verified`` when testing confirmed it. Leave a field out to
    keep it. Find the member's id with list_family_members.
    """
    from rally.routers.family import _clean_notes, _set_allergies

    member = db.get(FamilyMember, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Family member not found")
    if body.allergies is not UNSET:
        _set_allergies(db, member, body.allergies)
    if body.dietary_notes is not UNSET:
        member.dietary_notes = _clean_notes(body.dietary_notes)
    db.commit()
    db.refresh(member)
    order = {key: i for i, key in enumerate(allergens.ALLERGENS)}
    return HouseholdMemberDiet(
        member_id=member.id,
        member=member.name,
        allergies=[
            AllergyItem.model_validate(a)
            for a in sorted(member.allergies, key=lambda a: order.get(a.allergen, 99))
        ],
        dietary_notes=member.dietary_notes,
    )
