"""Rally Pydantic schemas."""

import calendar
import re
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from rally import (
    allergens,
    dose,
    markdown,
    member_colors,
    member_prefs,
    notification_prefs,
    rich_text,
    widget,
)
from rally.utils import display

# Sentinel value to distinguish "field not provided" from "field set to None"
UNSET = object()


class ArchivePage[T](BaseModel):
    """One page of an archive: completed tasks, previous notes, previous meals,
    purchased items.

    Every archive pages the same way, so they share one shape. ``total`` counts
    matches across every page, which is what the results count reports — a
    per-page count would say "50 matching" no matter how many there are.
    """

    items: list[T]
    has_more: bool  # True when another page exists beyond this one
    total: int  # Total matches across all pages for the current query (search + filters)


# Family Members


def _check_member_color(value: str | None) -> str | None:
    """Reject any color outside the closed palette.

    A format check is not enough here: ``#ffffff`` is well-formed and invisible
    against the page. The palette's promise is that any two members are
    distinguishable on any display Rally runs on, and that only holds while the
    set is closed — so the enum lives at the API boundary rather than in the UI,
    which is not the only writer.
    """
    if value is None:
        return value
    if not member_colors.is_palette_color(value):
        known = ", ".join(member_colors.MEMBER_COLORS)
        raise ValueError(f"Unknown member color: {value}. Known: {known}")
    return value


def _refuse_blank(message: str):
    """A validator refusing a text field that is only spaces, with ``message``;
    ``required`` in the form lets one through. Put it on the schemas that
    write (create, update) only, so a row already stored with one still reads.
    The value is kept as typed."""

    def check(value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError(message)
        return value

    return check


_refuse_blank_name = _refuse_blank("A name can't be empty.")
_refuse_blank_label = _refuse_blank("A label can't be empty.")


class AllergyItem(BaseModel):
    """One food allergy of a family member.

    ``allergen`` is a key of the vocabulary, or ``other`` for an allergy
    outside it, named in ``name`` ("Kiwi"). An ``other`` whose name is one of
    the vocabulary's ("Peanuts") is read as that allergen.
    """

    allergen: str = Field(
        description="A key of the allergen vocabulary, e.g. milk, cashew; or 'other' with a name."
    )
    name: str | None = Field(
        None, description="For allergen 'other': what the person is allergic to, e.g. kiwi."
    )
    criticality: Literal["high", "low", "unknown"] = "unknown"
    verified: bool = Field(False, description="Confirmed by testing, not just suspected.")
    notes: str | None = None

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode="before")
    @classmethod
    def read_stored_other(cls, data):
        # A stored Other allergy's key is "other:<name>"; it reads as "other".
        stored = getattr(data, "allergen", None)
        if not isinstance(data, dict) and allergens.is_other(stored):
            return {
                "allergen": allergens.OTHER,
                "name": data.name or stored[len(allergens.OTHER_PREFIX) :],
                "criticality": data.criticality,
                "verified": data.verified,
                "notes": data.notes,
            }
        return data

    @field_validator("allergen")
    @classmethod
    def check_allergen(cls, value):
        key = (value or "").strip().lower().replace(" ", "_")
        if key != allergens.OTHER and key not in allergens.ALLERGENS:
            known = ", ".join([*allergens.ALLERGENS, allergens.OTHER])
            raise ValueError(f"Unknown allergen {value!r}. Known: {known}")
        return key

    @model_validator(mode="after")
    def check_name(self):
        if self.allergen != allergens.OTHER:
            self.name = None
            return self
        name = allergens.clean_other_name(self.name)
        if not name:
            raise ValueError("An 'other' allergy needs a name.")
        if "," in name:
            raise ValueError("Name one allergy at a time, without commas.")
        if len(name) > allergens.OTHER_NAME_MAX:
            raise ValueError(
                f"Keep an allergy's name to {allergens.OTHER_NAME_MAX} characters or fewer."
            )
        key = allergens.vocabulary_key(name)
        if key:
            self.allergen, self.name = key, None
        else:
            self.name = name
        return self

    @property
    def key(self) -> str:
        """The key this allergy is stored and compared under."""
        return allergens.storage_key(self.allergen, self.name)


def _one_per_allergen(values: list[AllergyItem] | None):
    if values:
        keys = [a.key for a in values]
        if len(keys) != len(set(keys)):
            raise ValueError("Each allergen may be listed once.")
    return values


class AllergenWarning(BaseModel):
    """A word in a meal, recipe or item that signals a member's allergen."""

    member_id: int
    member: str
    allergen: str
    label: str
    criticality: str
    verified: bool
    matched: str  # The word that matched, e.g. "alfredo"


class AllergenCheck(BaseModel):
    """Fields a meal, recipe or shopping item carries when Rally checked it for allergens.

    Both stay null when nobody's allergies were checked: a connection without
    the household allergies permission, or a recipe read with no ``for_member``.
    """

    allergen_warnings: list[AllergenWarning] | None = None
    allergen_note: str | None = None  # Present whenever a check ran: warnings are not a guarantee


class FamilyMemberBase(BaseModel):
    name: str
    # Validated on the way *in* (see FamilyMemberCreate / FamilyMemberUpdate),
    # never on the way out. FamilyMemberResponse inherits this, and a response
    # schema that rejected stored data would make one legacy row take down the
    # whole endpoint — including the Settings page that is the only way to
    # repair it. Migration 029 is what moves stored values onto the palette;
    # reads report whatever is actually there.
    color: str = member_colors.DEFAULT_COLOR
    # Pushover profile. A member without a key is simply never notified — that
    # is the default, not an error state.
    pushover_user_key: str | None = None
    pushover_device: str | None = None
    # Sign-in email (Cloudflare Access / GitHub primary, Tailscale login): how
    # MCP calls and tailnet requests are attributed to this person.
    email: str | None = None
    # Free text on how this person eats ("vegetarian"); allergies go in ``allergies``.
    dietary_notes: str | None = None


def _check_notification_kinds(values: dict[str, bool] | None) -> dict[str, bool] | None:
    """Reject a preference for a kind Rally does not send.

    A typo'd key would otherwise be stored forever and read by nothing, which
    looks exactly like a preference that quietly stopped working. Raising here
    makes it a 422 at the door instead.
    """
    if not values:
        return values
    unknown = sorted(set(values) - set(notification_prefs.KIND_KEYS))
    if unknown:
        known = ", ".join(notification_prefs.KIND_KEYS)
        raise ValueError(f"Unknown notification kind(s): {', '.join(unknown)}. Known: {known}")
    return values


class FamilyMemberCreate(FamilyMemberBase):
    # Omitted means "the defaults" — everything on except shopping additions.
    notifications: dict[str, bool] | None = None
    allergies: list[AllergyItem] | None = None

    _allergies = field_validator("allergies")(_one_per_allergen)

    _name = field_validator("name")(_refuse_blank_name)

    @field_validator("color")
    @classmethod
    def check_color(cls, value):
        return _check_member_color(value)

    @field_validator("notifications")
    @classmethod
    def check_notification_kinds(cls, values):
        return _check_notification_kinds(values)


class FamilyMemberUpdate(BaseModel):
    name: str | None = None
    color: str | None = None
    pushover_user_key: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    pushover_device: str | None = UNSET
    email: str | None = UNSET
    # A *partial* map: kinds left out keep whatever they resolve to today.
    # UNSET means "not provided", the same distinction the fields above draw.
    notifications: dict[str, bool] | None = UNSET
    dietary_notes: str | None = UNSET
    # The whole list: what is left out is removed. UNSET leaves them as they are.
    allergies: list[AllergyItem] | None = UNSET

    _name = field_validator("name")(_refuse_blank_name)
    _allergies = field_validator("allergies")(_one_per_allergen)

    @field_validator("color")
    @classmethod
    def check_color(cls, value):
        return _check_member_color(value)

    @field_validator("notifications")
    @classmethod
    def check_notification_kinds(cls, values):
        return _check_notification_kinds(values)


class FamilyMemberResponse(FamilyMemberBase):
    id: int
    created_at: datetime
    updated_at: datetime
    # Resolved values with the defaults already filled in, so no client has to
    # know what the defaults are. This is the preference alone: somebody with
    # no Pushover key still has one, and it takes effect the moment a key is
    # added rather than needing a second trip through Settings.
    notifications: dict[str, bool] = {}
    # Empty for an MCP connection without the household allergies permission.
    allergies: list[AllergyItem] = []

    model_config = ConfigDict(from_attributes=True)


class HouseholdMemberDiet(BaseModel):
    member_id: int
    member: str
    allergies: list[AllergyItem]
    dietary_notes: str | None = None


class MemberDietUpdate(BaseModel):
    allergies: list[AllergyItem] | None = UNSET  # The whole list; UNSET leaves them as they are
    dietary_notes: str | None = UNSET

    _allergies = field_validator("allergies")(_one_per_allergen)


class HouseholdAllergies(BaseModel):
    """Every member's allergies and dietary notes, for checking food against."""

    members: list[HouseholdMemberDiet]  # Only members with an allergy or a note
    note: str


class FamilyContext(BaseModel):
    """The household context the daily briefing reads, for any client to read too."""

    text: str | None  # The family_context AI setting, as written; null when never set
    history_id: int | None
    changed_at: datetime | None
    # Present only when the connection may also read allergies.
    allergies: HouseholdAllergies | None = None


# Calendars


class CalendarBase(BaseModel):
    label: str
    url: str = ""  # Empty for a native calendar, which has nothing to fetch
    family_member_id: int
    owner_email: str | None = None
    cal_type: str = "ics"  # native, ics, caldav_google, caldav_apple
    username: str | None = None  # Email for CalDAV auth
    password: str | None = None  # App-specific password for CalDAV


class CalendarCreate(CalendarBase):
    _label = field_validator("label")(_refuse_blank_label)


class CalendarUpdate(BaseModel):
    label: str | None = None
    url: str | None = None
    family_member_id: int | None = None
    owner_email: str | None = None
    cal_type: str | None = None
    username: str | None = None
    password: str | None = None

    _label = field_validator("label")(_refuse_blank_label)


class CalendarResponse(CalendarBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_calendar(cls, cal) -> CalendarResponse:
        """Build response from a Calendar model, never exposing the password."""
        return cls(
            id=cal.id,
            label=cal.label,
            url=cal.url,
            family_member_id=cal.family_member_id,
            owner_email=cal.owner_email,
            cal_type=cal.cal_type or "ics",
            username=cal.username,
            password=None,
            created_at=cal.created_at,
            updated_at=cal.updated_at,
        )


# Settings


class SettingsUpdate(BaseModel):
    """Bulk settings update — key/value pairs."""

    settings: dict[str, str]


class SettingsResponse(BaseModel):
    """All settings as a flat dict."""

    settings: dict[str, str]


# AI Settings (versioned agent_voice / family_context)

AI_SETTINGS_FIELDS = ("agent_voice", "family_context")


class AISettingValueUpdate(BaseModel):
    """Explicit save of an AI settings field — creates a new history snapshot."""

    value: str


class AISettingRollback(BaseModel):
    """Roll an AI settings field back to an existing history snapshot."""

    history_id: int


class AISettingState(BaseModel):
    """Currently active value of an AI settings field."""

    field_name: str
    value: str
    history_id: int | None = None  # None when no snapshot exists yet


class AISettingHistoryEntry(BaseModel):
    """One snapshot row from ai_settings_history."""

    id: int
    field_name: str
    value: str
    created_at: datetime
    last_used_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AISettingHistoryResponse(BaseModel):
    """Version history for one AI settings field, newest first."""

    field_name: str
    current_history_id: int | None = None
    history: list[AISettingHistoryEntry]


# LLM Config (versioned provider + model, coupled as a single snapshot)

LLM_CONFIG_FIELD = "llm_config"


class LLMConfigUpdate(BaseModel):
    """Explicit save of the LLM provider + model pair — creates a new history snapshot.

    There is no output token budget to configure: Anthropic requests always use
    the model's own maximum and local requests send no limit at all. Older
    clients that still send ``max_tokens`` / ``max_tokens_mode`` are not
    rejected — unknown fields are ignored (pydantic's default), so they're
    simply dropped.
    """

    provider: str
    model: str


class LLMConfigState(BaseModel):
    """Currently active LLM provider + model configuration."""

    provider: str
    model: str
    history_id: int | None = None  # None when no snapshot exists yet


class LLMConfigHistoryEntry(BaseModel):
    """One snapshot row from llm_settings_history, with the coupled value unpacked.

    Snapshots saved before token limits were removed also carry ``max_tokens``
    / ``max_tokens_mode`` in their JSON; those keys are ignored.
    """

    id: int
    provider: str
    model: str
    created_at: datetime
    last_used_at: datetime


class LLMConfigHistoryResponse(BaseModel):
    """Version history for the LLM configuration, newest first."""

    current_history_id: int | None = None
    history: list[LLMConfigHistoryEntry]


# Todos


_refuse_blank_title = _refuse_blank("A title can't be empty.")


class TodoBase(BaseModel):
    title: str
    description: str | None = None
    due_date: str | None = None  # YYYY-MM-DD format
    assigned_to: int | None = None  # family_members.id
    remind_days_before: int | None = None  # Days before due_date to start LLM reminders


class TodoCreate(TodoBase):
    _title = field_validator("title")(_refuse_blank_title)


class TodoUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    due_date: str | None = (
        UNSET  # YYYY-MM-DD format; None means "clear"; UNSET means "not provided"
    )
    assigned_to: int | None = UNSET  # family_members.id; None means "Everyone"
    remind_days_before: int | None = UNSET  # Days before due_date; None means "always"
    completed: bool | None = None

    _title = field_validator("title")(_refuse_blank_title)


class NextOccurrence(BaseModel):
    """The open to-do a recurring series moved on to when one was completed.

    ``id`` is null when the series has no next instance yet (it was paused, or
    its start date is still ahead); ``due_date`` is null when it has no dates.
    """

    id: int | None = None
    due_date: str | None = None


class TodoResponse(TodoBase):
    id: int
    recurring_todo_id: int | None = None
    remind_days_before: int | None = None
    completed: bool
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    # Whole days past due in the household's zone (0 when not late), null when
    # undated. Filled in by the listing; null on other responses.
    days_late: int | None = None
    # Set by an update that completed a recurring to-do: the series' next one.
    next_occurrence: NextOccurrence | None = None

    model_config = ConfigDict(from_attributes=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str | None:
        """Opens this to-do in Rally, when ``RALLY_PUBLIC_URL`` is set."""
        return widget.todo_url(self.id)


# Recurring Todos


class RecurringTodoBase(BaseModel):
    title: str
    description: str | None = None
    recurrence_type: str  # daily, weekly, monthly, custom
    recurrence_day: int | None = None  # 0-6 for weekly, 1-31 for monthly
    assigned_to: int | None = None
    has_due_date: bool = False
    remind_days_before: int | None = None  # Days before due_date to start LLM reminders
    custom_rule: dict | None = None  # JSON rule for custom recurrence type
    start_date: str | None = None  # YYYY-MM-DD: earliest date the series may fire


class RecurringTodoCreate(RecurringTodoBase):
    _title = field_validator("title")(_refuse_blank_title)


class RecurringTodoUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    recurrence_type: str | None = None
    recurrence_day: int | None = None
    assigned_to: int | None = UNSET
    has_due_date: bool | None = None
    remind_days_before: int | None = UNSET  # Days before due_date; None means "always"
    active: bool | None = None
    custom_rule: dict | None = UNSET  # UNSET means not changing; None means clear
    start_date: str | None = UNSET  # UNSET means not changing; None means clear

    _title = field_validator("title")(_refuse_blank_title)


class RecurringTodoResponse(RecurringTodoBase):
    id: int
    active: bool
    last_generated_date: str | None = None
    last_completed_date: str | None = None
    last_completed_at: datetime | None = None
    last_completed_display: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class RecurrencePreviewRequest(BaseModel):
    """An unsaved recurrence rule, asked what dates it would produce."""

    recurrence_type: str  # daily, weekly, monthly, custom
    recurrence_day: int | None = None
    custom_rule: dict | None = None
    start_date: str | None = None  # YYYY-MM-DD


class RecurrencePreviewResponse(BaseModel):
    """The next few dates that rule lands on, earliest first."""

    occurrences: list[str]  # YYYY-MM-DD


# Shopping List


class ShoppingStoreCreate(BaseModel):
    name: str


class ShoppingStoreUpdate(BaseModel):
    name: str


class ShoppingStoreResponse(BaseModel):
    id: int
    name: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ShoppingItemCreate(BaseModel):
    name: str
    note: str | None = None
    store_id: int | None = None  # NULL / omitted means the "Anywhere" catch-all
    store: str | None = None  # Store *name*, for clients that know names but not ids

    @model_validator(mode="after")
    def check_single_store_reference(self):
        """``store_id`` and ``store`` are two spellings of one field, not both."""
        if self.store_id is not None and self.store is not None:
            raise ValueError("Provide either store_id or store, not both")
        return self


class ShoppingItemUpdate(BaseModel):
    name: str | None = None
    note: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    store_id: int | None = UNSET  # None means "Anywhere"; UNSET means "not provided"
    completed: bool | None = None


class ShoppingItemResponse(AllergenCheck):
    id: int
    name: str
    note: str | None = None
    store_id: int | None = None
    # The store's name, so a client needs no second call; null is "Anywhere".
    store_name: str | None = None
    completed: bool
    completed_at: datetime | None = None
    sort_order: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str | None:
        """Opens this item in Rally, when ``RALLY_PUBLIC_URL`` is set."""
        return widget.shopping_item_url(self.id)


class PurchasedPage(ArchivePage[ShoppingItemResponse]):
    """One page of purchased items, plus the stores the Store chips offer.

    ``stores`` holds chip values — store ids as strings, and ``"anywhere"`` for
    the catch-all — for every store with a purchase matching the current search,
    *ignoring* the store filter. That is what the chips showed when they were
    built from the whole archive in the browser, and answering it here keeps the
    chips from depending on how many pages have been loaded.
    """

    stores: list[str]


class ShoppingReorder(BaseModel):
    """The new contents of one store group, in the order they should read.

    A drag expresses both halves of a move at once — which store the item now
    belongs to, and where it sits among that store's items — so one request
    carries both rather than making the client issue a PUT and a reorder and
    hope neither half fails on its own. ``store_id`` is the *destination*;
    dragging across groups is just a reorder whose payload happens to include an
    item that used to live somewhere else.
    """

    store_id: int | None = None  # None is the "Anywhere" catch-all
    item_ids: list[int]


class ShoppingSuggestion(BaseModel):
    """One autocomplete match from the permanent item history."""

    id: int
    name: str
    store_id: int | None = None
    times_added: int

    model_config = ConfigDict(from_attributes=True)


# Meal Plans (stored in dinner_plans table)

MEAL_TYPES = ("Breakfast", "Lunch", "Dinner", "Snacks")


class RecipeRef(BaseModel):
    """The recipe a meal came from, enough to name it and link to it."""

    id: int
    slug: str
    name: str
    # "book" is in the recipe book; "draft" was written for a meal and not saved yet.
    status: Literal["book", "draft"] = "book"

    model_config = ConfigDict(from_attributes=True)


class IngredientGroup(BaseModel):
    heading: str | None = None  # "For the fish"; None when the recipe has one plain list
    items: list[str]


def _clean_lines(values: list[str]) -> list[str]:
    return [line.strip() for line in values if line and line.strip()]


class StartAheadText(BaseModel):
    """The text on the recipe form that Start ahead suggestions are found in."""

    ingredients: list[str] = []
    steps: list[str] = []


class RecipeFields(BaseModel):
    """What a recipe is made of, as get_recipe returns it."""

    description: str | None = Field(None, description="The words under its name.")
    yield_text: str | None = Field(None, description='How much it makes, e.g. "Serves 6".')
    tags: list[str] | None = None
    notes: str | None = Field(
        None, description="Special equipment and the like: what holds every time it is made."
    )
    course: str | None = Field(
        None,
        description="Its course in the recipe book, e.g. Mains. Needed to put it in the book; "
        "use one of list_recipes' courses where one fits.",
    )


class RecipeCreate(RecipeFields):
    """A new recipe: a draft unless ``status`` is ``book``.

    Put the reusable how-to here. A meal's ``notes`` keep only that night's
    specifics: thaw timing, leftovers to save, one person's changes.
    """

    name: str
    ingredients: list[IngredientGroup] = Field(
        description='Groups of ingredient lines, as written: [{"heading": null, "items": '
        '["2 cups flour"]}]. A heading names a group ("For the sauce").'
    )
    steps: list[str] = Field(description="The method, one step per item, in order.")
    start_ahead: list[str] | None = Field(
        None,
        description="What has to start early, one short line each, for the Start ahead box and "
        'the daily summary: "Marinate overnight.", "Thaw the shrimp the night before." Leave '
        "it out and Rally fills it from the text (overnight, an hour or more, something "
        "thawed); an empty list means nothing.",
    )
    status: Literal["book", "draft"] = Field(
        "draft",
        description="draft (the default) keeps it out of the recipe book until saved with "
        "save_recipe_to_book; book needs a course.",
    )

    _name = field_validator("name")(_refuse_blank_name)

    @field_validator("steps")
    @classmethod
    def _steps(cls, value):
        value = _clean_lines(value)
        if not value:
            raise ValueError("A recipe needs at least one step.")
        return value

    @field_validator("ingredients")
    @classmethod
    def _ingredients(cls, groups):
        for group in groups:
            group.items = _clean_lines(group.items)
        groups = [g for g in groups if g.items]
        if not groups:
            raise ValueError("A recipe needs at least one ingredient.")
        return groups

    @model_validator(mode="after")
    def _book_needs_a_course(self):
        if self.status == "book" and not (self.course or "").strip():
            raise ValueError("A recipe in the book needs a course.")
        return self


class RecipeUpdate(BaseModel):
    """Only the fields sent change. Null clears a text field."""

    name: str | None = None
    ingredients: list[IngredientGroup] | None = None
    steps: list[str] | None = None
    start_ahead: list[str] | None = Field(
        None,
        description="The whole Start ahead list; an empty one clears it. Left out, it is kept, "
        "except that lines quoting text you change are brought up to date.",
    )
    description: str | None = UNSET
    yield_text: str | None = UNSET
    tags: list[str] | None = None
    notes: str | None = UNSET
    course: str | None = UNSET

    _name = field_validator("name")(_refuse_blank_name)

    @field_validator("steps")
    @classmethod
    def _steps(cls, value):
        if value is None:
            return value
        value = _clean_lines(value)
        if not value:
            raise ValueError("A recipe needs at least one step.")
        return value

    @field_validator("ingredients")
    @classmethod
    def _ingredients(cls, groups):
        if groups is None:
            return groups
        return RecipeCreate._ingredients(groups)


class RecipeSaveToBook(BaseModel):
    course: str = Field(description="Its course in the book, e.g. Mains.")
    name: str | None = Field(None, description="A new name for it in the book, if wanted.")
    description: str | None = None
    tags: list[str] | None = None

    _name = field_validator("name")(_refuse_blank_name)

    @field_validator("course")
    @classmethod
    def _course(cls, value):
        value = (value or "").strip()
        if not value:
            raise ValueError("A recipe in the book needs a course.")
        return value


class MealPlanBase(BaseModel):
    date: str  # YYYY-MM-DD format
    meal_type: str = "Dinner"  # Breakfast, Lunch, Dinner, Snacks
    plan: str  # The meal's name ("Meal Name" in the UI)
    notes: str | None = None  # Optional detail on the meal; who wants what, substitutions
    attendee_ids: list[int] | None = None  # family_member IDs (who's eating); None = everyone
    cook_id: int | None = None  # family_member ID (who's cooking)
    rating: int | None = None  # 1-5 star rating; null = not yet reviewed
    review: str | None = None  # Free-text review
    recipe_id: int | None = None  # The recipe book entry it came from; None = a free-text meal


class MealPlanCreate(MealPlanBase):
    # A meal from the recipe book may leave its name out and take the recipe's.
    plan: str | None = Field(
        None,
        description="The meal's name. Needed unless recipe_id is given; then leave it out to "
        "use the recipe's name.",
    )
    recipe_id: int | None = Field(
        None,
        description="The recipe to cook (an id from list_recipes), so its ingredients, steps "
        "and timing go with the meal. Leave out for a meal that is not in the recipe book.",
    )
    recipe: RecipeCreate | None = Field(
        None,
        description="A new recipe for this meal, written in full (the fields of "
        "create_recipe). It is saved as a draft, linked to the meal in the same call, and "
        "kept out of the recipe book until saved with save_recipe_to_book. Not with recipe_id.",
    )
    notes: str | None = Field(
        None,
        description="That night's specifics only: thaw timing, leftovers to save, one "
        "person's changes. The recipe itself goes in recipe or recipe_id, never here.",
    )

    _plan = field_validator("plan")(_refuse_blank_name)

    @model_validator(mode="after")
    def _needs_a_name_or_a_recipe(self):
        if self.recipe is not None and self.recipe_id is not None:
            raise ValueError("Give recipe_id or recipe, not both.")
        if self.plan is None and self.recipe_id is None and self.recipe is None:
            raise ValueError("A meal needs a name or a recipe.")
        return self


class MealPlanUpdate(BaseModel):
    date: str | None = None
    meal_type: str | None = None
    plan: str | None = None
    notes: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    attendee_ids: list[int] | None = UNSET  # None means "clear"; UNSET means "not provided"
    cook_id: int | None = UNSET  # None means "clear"; UNSET means "not provided"
    recipe_id: int | None = Field(  # None means "unlink"; UNSET means "not provided"
        UNSET,
        description="Link the meal to this recipe (an id from list_recipes). Null unlinks it; "
        "leave it out to keep the meal's recipe as it is.",
    )
    recipe: RecipeCreate | None = Field(
        None,
        description="A new recipe for this meal: saved as a draft and linked in its place. "
        "To change the recipe a meal already has, use update_recipe. Not with recipe_id.",
    )

    _plan = field_validator("plan")(_refuse_blank_name)

    @model_validator(mode="after")
    def _one_recipe(self):
        if self.recipe is not None and self.recipe_id is not UNSET:
            raise ValueError("Give recipe_id or recipe, not both.")
        return self


class MealPlanReviewUpdate(BaseModel):
    """Lightweight schema for submitting/editing a meal review."""

    rating: int | None = None  # 1-5; None means "clear rating"
    review: str | None = None  # Free-text; None means "clear review"


class MealPlanResponse(AllergenCheck, MealPlanBase):
    id: int
    recipe: RecipeRef | None = None  # None for a free-text meal, or when its recipe is gone
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Recipes


class PlanAheadItem(BaseModel):
    """A Start ahead line: something that decides when to start."""

    kind: Literal["overnight", "long", "thaw", "note"]
    text: str
    step: int | None = None  # The step it quotes, 1-based; None for anything else
    minutes: int | None = None  # The longest duration it names, high end of a range


class RecipeSummary(AllergenCheck, RecipeRef):
    course: str | None = None
    description: str | None = None
    yield_text: str | None = None
    tags: list[str] = []
    ingredient_count: int
    step_count: int
    plan_ahead: list[PlanAheadItem]
    saved_to_book_at: datetime | None = None
    # A draft's meal: the one it was written for, and the latest date any meal used it.
    origin_meal_plan_id: int | None = None
    last_meal_date: str | None = None


class RecipeResponse(RecipeSummary):
    ingredients: list[IngredientGroup]
    steps: list[str]
    notes: str | None = None  # Special equipment and the like
    created_at: datetime
    updated_at: datetime


class CourseCount(BaseModel):
    name: str
    count: int


class RecipePage(ArchivePage[RecipeSummary]):
    courses: list[CourseCount]  # Every course in the book, in its order, whatever is filtered


# Notes

# A `<` that is followed by an optional slash and then an ASCII letter. That is
# what a tag looks like; a comparison is not. Rejecting on the `<` character
# alone would eat "wear layers if temp < 40" and "the 5<6 rule", which is the
# corruption this check exists to prevent rather than cause.
_MARKUP_RE = re.compile(r"<\s*/?[a-zA-Z]")


def _reject_markup(value: str) -> str:
    """Refuse a note containing HTML tags, rather than stripping them.

    Stripping would silently alter what the family wrote and could not be
    undone; refusing costs them one reworded line. The renderer escapes tags
    anyway (``rally.markdown``), so this is the first of two independent
    controls, not the only one.
    """
    if _MARKUP_RE.search(value):
        raise ValueError(
            'Notes can\'t contain HTML tags. Try rewording the part that starts with "<".'
        )
    return value


def _require_body(value: str) -> str:
    """A note with nothing in it is not a note.

    Rejecting it here is what lets the dashboard treat "no row" and "an empty
    row" as one absent state, so its render-or-omit rule has a single condition
    to test.
    """
    if not value or not value.strip():
        raise ValueError("A note needs some text.")
    return value


class NoteBase(BaseModel):
    date: str  # YYYY-MM-DD format
    body: str  # Markdown source as the family typed it

    @field_validator("body")
    @classmethod
    def _validate_body(cls, value: str) -> str:
        return _reject_markup(_require_body(value))


class NoteCreate(NoteBase):
    pass


class NoteUpdate(BaseModel):
    date: str | None = None
    body: str | None = None

    @field_validator("body")
    @classmethod
    def _validate_body(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return _reject_markup(_require_body(value))


class NoteResponse(NoteBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def body_html(self) -> str:
        """The rendered note, built server-side so no page needs a renderer.

        Both shapes travel together on purpose: the edit modal loads ``body``
        into its textarea, and the page inserts ``body_html`` directly.
        """
        return markdown.render(self.body)


class FollowedTeamBase(BaseModel):
    provider: str = "espn"  # espn | mlb
    league: str  # e.g. hockey/nhl, racing/nascar-premier
    team_key: str | None = None  # None for a racing series, which has no team
    label: str
    radio_station: str | None = None
    active: bool = True


class FollowedTeamCreate(FollowedTeamBase):
    _label = field_validator("label")(_refuse_blank_label)


class FollowedTeamUpdate(BaseModel):
    provider: str | None = None
    league: str | None = None
    team_key: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    label: str | None = None
    radio_station: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    active: bool | None = None

    _label = field_validator("label")(_refuse_blank_label)


class FollowedTeamResponse(FollowedTeamBase):
    id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Calendar events


class EventPackingListSpec(BaseModel):
    """A packing list an event brings (#281): its own name and the templates
    it includes, read live. A bare template is ``{packing_list_template_ids:
    [id]}``: the name defaults to the first template's. A list with no name
    and no template is a ``422``."""

    name: str | None = None
    packing_list_template_ids: list[int] = []
    # The list's identity on the event, as the event sent it back (``key``):
    # keeps a list the event already has the same list when its day was
    # renamed. Left out, a list's key is its name.
    key: str | None = None

    @field_validator("name", "key")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class EventPackingListResponse(BaseModel):
    """One of the series' own packing lists. ``key`` is its identity on the
    event (its name, casefolded, when first added)."""

    key: str
    name: str
    packing_list_template_ids: list[int] = []


class OccurrencePackingList(BaseModel):
    """One packing list an occurrence brings, and the days it sits on. The
    name is the list's on its day when it is on one, since it can be renamed
    there."""

    key: str
    name: str
    packing_list_template_ids: list[int] = []
    day_ids: list[int] = []


class ReminderSpec(BaseModel):
    """One reminder a write sends (#336).

    A timed event's is ``minutes_before`` its start, ``0`` to 35 days' worth;
    an all-day event's is ``days_before`` its first day (``0`` to ``35``) at
    ``at_time`` (``HH:MM``, local). The other fields stay empty. The router
    checks the list against the event's kind, since that can change in the
    same write.
    """

    minutes_before: int | None = None
    days_before: int | None = None
    at_time: str | None = None


class ReminderResponse(ReminderSpec):
    """A reminder as stored, with its ``key`` and the ``label`` Rally words it
    as (``1 hour before``, ``1 day before at 9:00 AM``), so no client words one."""

    key: str
    label: str


class EventBase(BaseModel):
    """The shape a form submits.

    Times are **local wall times plus a zone name**, never UTC instants: the
    browser should not be doing timezone arithmetic, and a client that guesses
    wrong produces an event that is quietly an hour out. ``start``/``end`` are
    ``YYYY-MM-DD`` for an all-day event and ``YYYY-MM-DDTHH:MM`` otherwise, and
    an all-day ``end`` is the **inclusive** last day, matching what the field
    is labeled.
    """

    title: str
    description: str | None = None
    location: str | None = None
    all_day: bool = False
    start: str
    end: str | None = None
    tzid: str | None = None  # Defaults to the family's configured zone
    rrule: str | None = None  # RFC 5545 RRULE body; None means a single event
    reminders: list[ReminderSpec] = []  # Up to 5; see ReminderSpec
    attendee_ids: list[int] = []  # Nobody named puts the calendar's owner on it (#360)
    calendar_id: int | None = None  # Defaults to the family's first native calendar
    # The packing lists every occurrence brings, on its first day (#281).
    # ``packing_list_template_ids`` is the #270 shorthand: each template a
    # list of its own, named after it. Send one or the other.
    packing_lists: list[EventPackingListSpec] | None = None
    packing_list_template_ids: list[int] = []


class EventCreate(EventBase):
    _title = field_validator("title")(_refuse_blank_title)


class EventUpdate(BaseModel):
    """Partial update. ``UNSET`` distinguishes "leave alone" from "clear"."""

    title: str | None = None
    description: str | None = UNSET
    location: str | None = UNSET
    all_day: bool | None = None
    start: str | None = None
    end: str | None = UNSET
    tzid: str | None = None
    rrule: str | None = UNSET  # None clears the recurrence, making it a single event
    # The list at the scope saved: the series' for `all` and `following`, the
    # occurrence's own for `this`. None leaves it alone, as attendees do.
    reminders: list[ReminderSpec] | None = None
    # The list at the scope saved, as reminders (#360). An empty list is a
    # ``422``: every event needs at least one attendee.
    attendee_ids: list[int] | None = None
    calendar_id: int | None = None
    # The lists at the scope saved: the series' for `all` and `following`, the
    # occurrence's own for `this`. None leaves them alone, as attendees do.
    # ``packing_list_template_ids`` is the #270 shorthand (a list per template,
    # named after it); ``packing_lists`` wins when both are sent.
    packing_lists: list[EventPackingListSpec] | None = None
    packing_list_template_ids: list[int] | None = None

    _title = field_validator("title")(_refuse_blank_title)


class EventOverrideResponse(BaseModel):
    occurrence_date: str
    cancelled: bool
    title: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    calendar_id: int | None = None  # None inherits the series' calendar
    own_reminders: bool = False  # Keeps a reminder list of its own (#336)
    own_attendees: bool = False  # Keeps an attendee list of its own (#360)

    model_config = ConfigDict(from_attributes=True)


class EventResponse(BaseModel):
    """The stored series row, which is what the edit form reads.

    Deliberately *not* the same shape as an occurrence: one is the rule, the
    other is a dated instance of it, and collapsing them is how an edit ends up
    applied to the wrong thing.
    """

    id: int
    calendar_id: int
    uid: str
    title: str
    description: str | None = None
    location: str | None = None
    all_day: bool
    start: str  # Local, in the event's own zone
    end: str
    start_date: str
    end_date: str
    tzid: str
    rrule: str | None = None
    series_end_date: str | None = None
    reminders: list[ReminderResponse] = []  # The series' own, shortest first
    attendee_ids: list[int] = []
    overrides: list[EventOverrideResponse] = []
    packing_lists: list[EventPackingListResponse] = []  # The series' own
    booked_by_connection: bool = False
    pending_confirmation: bool = False
    contact_name: str | None = None
    contact_phone: str | None = None
    created_at: datetime
    updated_at: datetime


class OccurrenceResponse(BaseModel):
    """One dated instance, which is what every view renders."""

    uid: str
    source: str
    title: str
    description: str = ""
    location: str = ""
    all_day: bool
    start: datetime  # UTC instant
    end: datetime  # UTC instant, exclusive
    start_date: str  # Local, inclusive
    end_date: str  # Local, inclusive
    time_label: str
    end_time_label: str
    # What the edit form shows when this occurrence is opened. Distinct from
    # `start_date` (a date alone) and from the event's own values, which name
    # the series and so are wrong for every occurrence after the first.
    start_form: str
    end_form: str
    dates: list[str]  # Every local date this occurrence covers
    calendar_id: int | None = None
    calendar_label: str = ""
    member: str | None = None
    member_color: str | None = None
    attendees: list[str] = []
    # The same people by member id, which the edit form checks, and whether
    # they are this occurrence's own list rather than the series' (#360).
    # Empty for an external occurrence.
    attendee_ids: list[int] = []
    attendees_own: bool = False
    event_id: int | None = None
    occurrence_date: str | None = None
    recurring: bool = False
    rrule: str | None = None  # The series' rule, for reading back — never edited here
    # The rule in words, rendered here so the page never has to own a second
    # copy of the vocabulary. Empty when there is no rule, or none Rally can see.
    recurrence_text: str = ""
    editable: bool = False
    # The reminders this occurrence sends, shortest first, and whether they are
    # its own list rather than the series' (#336). Empty for an external one.
    reminders: list[ReminderResponse] = []
    reminders_own: bool = False
    # This occurrence's packing lists, A-Z. Always empty for an external one.
    packing_lists: list[OccurrencePackingList] = []
    # What this occurrence holds differently from its series (#362), by the
    # detail view's rows in its order (``RESET_PARTS``): the rows it marks
    # ``(changed)`` and what ``Reset`` can put back. Empty for an occurrence
    # that reads as its series, and for an external one.
    changed: list[str] = []
    # Booked through the busy-only tools: title, description and
    # contact are the caller's words. Pending until the family confirms it.
    booked_by_connection: bool = False
    pending_confirmation: bool = False
    contact_name: str = ""
    contact_phone: str = ""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def start_ms(self) -> int:
        """``start`` as epoch milliseconds."""
        return widget.epoch_ms(self.start)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def end_ms(self) -> int:
        """``end`` (exclusive) as epoch milliseconds."""
        return widget.epoch_ms(self.end)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def url(self) -> str | None:
        """Opens this occurrence's day in Rally, when ``RALLY_PUBLIC_URL`` is set."""
        return widget.event_url(self.event_id, self.start_date)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def description_html(self) -> str:
        """The description as paragraphs, line breaks and links, built server-side.

        Travels beside ``description`` rather than replacing it: the edit form
        loads the raw text into its textarea, and the detail view inserts this
        directly. Computed here, on the way out, so a description already sitting
        in ``calendar_cache`` is formatted without a resync.
        """
        return rich_text.render_description(self.description, source=self.source)

    # The three labels below are the dates and lead time as the page shows
    # them. Like ``description_html`` they are computed on the way out, so a row
    # already in ``calendar_cache`` has them without a resync, and the browser
    # does no date formatting of its own for these places: the rule lives once,
    # in ``rally.utils.display``, which the Pushover notices use too. Every date
    # is read from ``start_date`` / ``end_date`` — the occurrence's own local
    # dates — never from the UTC instants.

    @computed_field  # type: ignore[prop-decorator]
    @property
    def when_display(self) -> str:
        """The detail view's ``When`` row, without a zone.

        ``Friday, Oct 30, 2026 · 4:00 – 4:30 PM`` for a timed event within
        one day (``display_time_range``); ``Friday, Oct 30 – Sunday, Nov 1,
        2026 · All day`` for an all-day one; and a date on each end for a timed
        one that crosses midnight, ``Friday, Oct 30 10:30 PM – Saturday, Oct
        31, 2026 6:15 AM``.
        The notice's ``When:`` line (``notifications.when_label``) has the same
        shapes and names its zone; this row never has.
        """
        if self.all_day:
            return f"{display.display_date_range(self.start_date, self.end_date)} · All day"
        if self.start_date != self.end_date:
            return display.display_dated_times(
                self.start_date, self.time_label, self.end_date, self.end_time_label
            )
        # ``start_form`` / ``end_form`` are this occurrence's own local times in
        # the install's zone, so the range is worded from them rather than from
        # the labels, which already carry a meridiem each.
        times = display.display_time_range(
            datetime.fromisoformat(self.start_form), datetime.fromisoformat(self.end_form)
        )
        return f"{display.display_date(self.start_date)} · {times}"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def moved_from_display(self) -> str:
        """The day a moved occurrence of a repeating event belongs on,
        ``Thursday, Dec 10, 2026``, or empty when it starts there (#362).

        The detail view's ``Repeats`` row names the series' cadence, which a
        moved occurrence no longer keeps, so the row says where it moved from.
        A time moved within its own day is not a move.
        """
        if not self.recurring or not self.occurrence_date:
            return ""
        if self.start_date == self.occurrence_date:
            return ""
        return display.display_date(self.occurrence_date)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def start_date_display(self) -> str:
        """The first local date, ``Saturday, Oct 31, 2026``.

        The day a one-time event's packing lists come off, as the ``Delete
        event`` dialog names it.
        """
        return display.display_date(self.start_date)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reminders_display(self) -> list[str]:
        """Each reminder's label, shortest first: ``["1 hour before", "1 day
        before"]``. Empty when the occurrence has none."""
        return [reminder.label for reminder in self.reminders]


class OccurrencePage(BaseModel):
    """Occurrences plus the sources that failed, so a view can say so."""

    occurrences: list[OccurrenceResponse]
    failures: list[str] = []


class EventSearchPage(ArchivePage[OccurrenceResponse]):
    """One page of Calendar Search results (#358), oldest first.

    ``failures`` names the external calendars whose last sync failed, as
    ``OccurrencePage`` does, so the page can say why a result may be missing.
    """

    failures: list[str] = []


class RecurrenceDescribeRequest(BaseModel):
    """An unsaved rule the form wants read back to it."""

    rrule: str | None = None


class RecurrenceDescribeResponse(BaseModel):
    """The rule in words. Empty when there is no rule to describe."""

    description: str


# The parts of one occurrence that can differ from its series (#362), by the
# detail view's row names and in its order: Title, When, Where, Who, Packing
# lists, Calendar, Notes and Reminders.
RESET_PARTS = (
    "title",
    "when",
    "where",
    "who",
    "packing_lists",
    "calendar",
    "notes",
    "reminders",
)
ResetPart = Literal[
    "title", "when", "where", "who", "packing_lists", "calendar", "notes", "reminders"
]


class EventResetRequest(BaseModel):
    """The parts of one occurrence to put back the way its series has them."""

    fields: list[ResetPart] = Field(min_length=1)


class EventNotifyRequest(BaseModel):
    occurrence_date: str | None = None  # Defaults to the next upcoming occurrence
    message: str | None = None


class EventNotifyResponse(BaseModel):
    """Per-recipient outcome.

    "It worked" and "four phones buzzed" are different claims, and only this
    shape can tell them apart — an attendee with no Pushover key is reported as
    skipped rather than silently dropped, and one who turned event reminders
    off is reported as muted. The manual notify button is filtered like every
    other push, so it has to be able to say *"sent to Jon · Emma has event
    reminders turned off"*.
    """

    sent: list[str] = []
    skipped: list[str] = []  # no Pushover key
    muted: list[str] = []  # has a key, turned this kind off
    failed: list[str] = []
    error: str | None = None


# Notifications — what Rally sends, and who hears it


class NotificationKindOverview(BaseModel):
    """One row of the read-only *What Rally sends* list.

    ``audience`` is carried rather than derived client-side because it is the
    answer to *"why didn't Jake get that?"*, and that answer belongs on the
    same screen as the question. The three name lists are the state, split the
    way a silent phone actually splits: hearing it, muted it, has no key.
    """

    kind: str
    label: str
    audience: str
    default_on: bool
    settings_key: str | None = None  # The install-wide switch, where it has one
    enabled: bool  # Whether that switch is on; True for a kind with none
    receiving: list[str] = []
    muted: list[str] = []
    no_key: list[str] = []


class NotificationOverviewResponse(BaseModel):
    """Every kind Rally sends, in catalog order.

    ``token_configured`` sits at the top because it is the first of the five
    gates: with no application token nothing sends at all, and a list of
    carefully configured recipients would otherwise read as working.
    """

    token_configured: bool
    kinds: list[NotificationKindOverview]


# Devices, and the behavioral settings answered on one


class DeviceBase(BaseModel):
    """What a browser says about itself.

    ``label`` is the browser's own coarse guess on first contact ("iPhone",
    "Mac") and is there to be corrected. Nothing depends on it being right —
    it exists so the device list answers "which one is that?" instead of
    showing a column of tokens.
    """

    label: str | None = None


class DeviceAnnounce(DeviceBase):
    """A device saying hello, and optionally naming itself.

    The id is in the path rather than the body: the browser minted it and is
    addressing its own record, which is a PUT to a known URL rather than a
    create. Omitting ``label`` leaves a stored name alone, so a page that
    merely says hello cannot overwrite one somebody typed.
    """


class DeviceResponse(DeviceBase):
    id: str
    created_at: datetime
    last_seen_at: datetime
    # How many stored answers this device carries, so "forget this device"
    # can say what it is about to throw away rather than asking somebody to
    # guess.
    answer_count: int = 0

    model_config = ConfigDict(from_attributes=True)


class BehaviorChoice(BaseModel):
    """One answer a behavioral setting accepts."""

    value: str
    label: str


class BehaviorSettingCatalogEntry(BaseModel):
    """One setting, its choices, and what an unanswered device falls back to.

    ``default`` is always ``auto`` — Rally's own rule, the behavior that
    predates this table — and it is carried so a client can mark a dropdown as
    chosen or inherited without holding a second copy of the catalog.
    """

    key: str
    label: str
    description: str
    choices: list[BehaviorChoice]
    default: str


class BehaviorCatalogResponse(BaseModel):
    """Every behavioral setting Rally offers."""

    settings: list[BehaviorSettingCatalogEntry]


class DevicePreferencesResponse(BaseModel):
    """Every member's answers on one device, keyed by family member id.

    Resolved, with the defaults filled in, for the same reason the notification
    preferences are: a client that has to know the defaults to render a
    dropdown is a second place for the defaults to live, and the two will
    disagree. Keys are strings because JSON object keys always are.
    """

    device_id: str
    members: dict[str, dict[str, str]]


class MemberPreferencesUpdate(BaseModel):
    """A partial set of answers for one member on one device.

    Partial: a setting left out keeps its answer, so Settings saves one
    dropdown without sending the others back. An unknown setting or value is a
    422 rather than a stored preference nothing will ever read.
    """

    values: dict[str, str]

    @field_validator("values")
    @classmethod
    def check_values(cls, values):
        """Reject a setting or a value the catalog does not offer.

        Both ways of being wrong are silent if stored: a typo'd key is read by
        nothing and a value outside the choices resolves back to the default.
        Each looks exactly like a preference that quietly stopped working.
        """
        if not values:
            return values

        unknown_keys = sorted(set(values) - set(member_prefs.SETTING_KEYS))
        if unknown_keys:
            known = ", ".join(member_prefs.SETTING_KEYS)
            raise ValueError(f"Unknown setting(s): {', '.join(unknown_keys)}. Known: {known}")

        for key, value in values.items():
            if not member_prefs.is_valid(key, value):
                known = ", ".join(c.value for c in member_prefs.CATALOG_BY_KEY[key].choices)
                raise ValueError(f"Unknown value for {key}: {value}. Known: {known}")
        return values


class MemberPreferencesResponse(BaseModel):
    """One member's resolved answers on one device."""

    device_id: str
    family_member_id: int
    values: dict[str, str]


# Preparedness — locations


PrepCategory = Annotated[
    Literal["medicine", "sealed", "gear"],
    Field(
        description=(
            "medicine: medicine, ointment, gel, wipes, electrolytes. "
            "sealed: sterile or sealed supplies. gear: tools, bandages, tape, gloves"
        )
    ),
]
RefreshMonths = Annotated[
    list[Annotated[int, Field(ge=1, le=12)]],
    AfterValidator(lambda months: sorted(set(months))),
    Field(description="For 'annual': months of every year, 1 to 12"),
]


class PrepRule(BaseModel):
    """How a location refreshes one category, for the items that follow it.

    ``annual`` is the 1st of ``months`` every year, ``printed`` is the date on
    the package, and ``none`` is no date.
    """

    category: PrepCategory
    mode: Literal["annual", "printed", "none"]
    months: RefreshMonths | None = None

    @model_validator(mode="after")
    def check_months(self):
        if self.mode == "annual" and not self.months:
            raise ValueError("an 'annual' rule requires months")
        if self.mode != "annual" and self.months:
            raise ValueError(f"a '{self.mode}' rule cannot carry months")
        return self


class PrepRuleResponse(PrepRule):
    label: str  # what it says: "April and October", "printed date", "no date"


def _one_rule_each(rules: list[PrepRule]) -> list[PrepRule]:
    if len({rule.category for rule in rules}) != len(rules):
        raise ValueError("a location has one rule for each category")
    return rules


PrepRules = Annotated[list[PrepRule], AfterValidator(_one_rule_each)]


class PrepLocationBase(BaseModel):
    name: str
    sort_order: int = 0
    guidance: str | None = None


class PrepLocationCreate(PrepLocationBase):
    rules: PrepRules = []


class PrepLocationUpdate(BaseModel):
    """Partial update. ``rules``, when sent, is the location's whole list."""

    name: str | None = None
    sort_order: int | None = None
    guidance: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    rules: PrepRules | None = None


class PrepRulesPreviewRequest(BaseModel):
    """The whole list of rules a location would have."""

    rules: PrepRules


class PrepRuleChange(BaseModel):
    item_id: int
    name: str
    current_date: str | None
    new_date: str | None


class PrepRulesPreviewResponse(BaseModel):
    changes: list[PrepRuleChange]  # items whose next refresh date would move
    released: int  # items whose rule goes away, and which keep their dates as their own


class PrepLocationResponse(PrepLocationBase):
    id: int
    rules: list[PrepRuleResponse] = []
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Preparedness — items

PrepRefreshMode = Literal["none", "date", "interval", "annual", "inherit"]


def _printed_date(value: str | None) -> str | None:
    """A date as packaging prints it. A month alone is good until its last day."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}", value):
            first = date.fromisoformat(f"{value}-01")
            last_day = calendar.monthrange(first.year, first.month)[1]
            return first.replace(day=last_day).isoformat()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    raise ValueError("expires_on must be YYYY-MM-DD or YYYY-MM")


PrintedDate = Annotated[
    str | None,
    BeforeValidator(_printed_date),
    Field(description="Printed expiration date, YYYY-MM-DD, or YYYY-MM for a month alone"),
]


def validate_prep_schedule(
    mode: str | None,
    interval: int | None,
    next_date: str | None,
    months: list[int] | None = None,
) -> None:
    """Enforce the refresh mode/field triangle.

    These are the combinations that would otherwise produce an item which
    silently never notifies — the one failure this feature cannot have.
    """
    if mode is None:
        return
    if mode == "none":
        if next_date or interval:
            raise ValueError(
                "refresh_mode 'none' cannot carry next_refresh_date or refresh_interval_months"
            )
    elif mode == "date":
        if not next_date:
            raise ValueError("refresh_mode 'date' requires next_refresh_date")
        if interval:
            raise ValueError("refresh_mode 'date' cannot carry refresh_interval_months")
    elif mode == "interval":
        if not interval or interval < 1:
            raise ValueError("refresh_mode 'interval' requires refresh_interval_months >= 1")
    elif mode == "annual":
        if not months:
            raise ValueError("refresh_mode 'annual' requires refresh_months")
        if interval:
            raise ValueError("refresh_mode 'annual' cannot carry refresh_interval_months")
        if next_date:
            raise ValueError("refresh_mode 'annual' works out next_refresh_date from its months")
    elif mode == "inherit" and (interval or next_date):
        raise ValueError("refresh_mode 'inherit' takes its schedule from the location's rule")
    if months and mode != "annual":
        raise ValueError(f"refresh_mode '{mode}' cannot carry refresh_months")


class PrepItemBase(BaseModel):
    name: str
    quantity: str | None = None
    location_id: int | None = None
    category: PrepCategory | None = None
    notes: str | None = None
    refresh_mode: PrepRefreshMode = "none"
    refresh_interval_months: int | None = None
    refresh_months: RefreshMonths | None = None
    next_refresh_date: str | None = None  # YYYY-MM-DD
    expires_on: PrintedDate = None
    remind_days_before: int | None = None


class PrepItemCreate(PrepItemBase):
    @model_validator(mode="after")
    def check_schedule(self):
        validate_prep_schedule(
            self.refresh_mode,
            self.refresh_interval_months,
            self.next_refresh_date,
            self.refresh_months,
        )
        return self


class PrepItemUpdate(BaseModel):
    """Partial update. Nullable fields use the UNSET sentinel, so an explicit
    ``null`` clears the value while omission leaves it alone."""

    name: str | None = None
    quantity: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    location_id: int | None = UNSET  # None means "Unassigned"
    category: PrepCategory | None = UNSET
    notes: str | None = UNSET
    refresh_mode: PrepRefreshMode | None = None
    refresh_interval_months: int | None = UNSET
    refresh_months: RefreshMonths | None = UNSET
    next_refresh_date: str | None = UNSET  # YYYY-MM-DD
    expires_on: PrintedDate = UNSET
    remind_days_before: int | None = UNSET


class PrepItemResponse(PrepItemBase):
    id: int
    last_refreshed_on: str | None = None
    # What the schedule alone says. `next_refresh_date` is the earlier of this
    # and `expires_on`, and `refresh_reason` says which one it came from.
    schedule_date: str | None = None
    refresh_reason: str | None = None
    # What the location's rule for this category says ("October"), whether the
    # item follows it (`refresh_mode` is `inherit`) or has its own schedule.
    location_rule: str | None = None
    # The rule goes by the printed date and the item has none yet.
    needs_printed_date: bool = False
    location_guidance: str | None = None
    created_at: datetime
    updated_at: datetime

    # Derived at render time from today's date; never stored.
    status: str = "ok"
    days_until: int | None = None
    location_name: str | None = None

    model_config = ConfigDict(from_attributes=True)


class PrepItemRefresh(BaseModel):
    """Mark an item refreshed. Defaults to today in the family's timezone.

    ``expires_on`` is the date printed on the **new** stock. Left out, the item
    has no printed date: the old one went out with the old stock.
    """

    on: str | None = None  # YYYY-MM-DD
    expires_on: PrintedDate = None


class PrepSchedulePreviewRequest(BaseModel):
    """An unsaved schedule. With ``item_id``, fields left out are the item's own."""

    item_id: int | None = None
    location_id: int | None = None
    category: PrepCategory | None = None
    refresh_mode: PrepRefreshMode | None = None
    refresh_interval_months: int | None = None
    refresh_months: RefreshMonths | None = None
    next_refresh_date: str | None = None
    expires_on: PrintedDate = None


class PrepSchedulePreviewResponse(BaseModel):
    next_refresh_date: str | None
    refresh_reason: str | None
    needs_printed_date: bool = False


# Preparedness — go list


class GoListGroup(BaseModel):
    location_id: int | None
    location_name: str
    items: list[PrepItemResponse]


class GoListResponse(BaseModel):
    generated_on: str
    total_items: int
    groups: list[GoListGroup]


# Preparedness — digest


class PrepDigestItem(BaseModel):
    id: int
    name: str
    location_name: str
    next_refresh_date: str | None
    status: str


class PrepDigestResponse(BaseModel):
    ran_on: str
    dry_run: bool
    sent: bool
    count: int
    items: list[PrepDigestItem]
    sent_to: list[str] = []
    skipped: list[str] = []  # no Pushover key
    muted: list[str] = []  # has a key, turned the digest off
    failed: list[str] = []
    skipped_reason: str | None = None


class PrepNoticeResponse(BaseModel):
    id: int
    item_id: int
    item_name: str | None = None
    refresh_date: str
    sent_on: str
    recipients: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# Preparedness — LLM review


class PrepReviewGap(BaseModel):
    item: str
    category: str = ""
    why: str = ""
    priority: str = "medium"


class PrepReviewData(BaseModel):
    assessment: str = ""
    gaps: list[PrepReviewGap] = []
    strengths: list[str] = []
    assumptions: list[str] = []
    notes: str = ""


class PrepReviewResponse(BaseModel):
    id: int
    review: PrepReviewData
    model: str | None = None
    item_count: int
    current_item_count: int
    stale: bool
    created_at: datetime


# --- Packing Lists ------------------------------------------------------------------

# How many days ahead a day's packing list is packed: 0 is the day itself. Only
# the daily summary and the pack line act on it; nothing is hidden or locked.
PackDaysBefore = Annotated[int, Field(ge=0)]


def _require_name(value: str) -> str:
    """Trim a name and refuse one that is empty once trimmed."""
    value = (value or "").strip()
    if not value:
        raise ValueError("A name can't be empty.")
    return value


def _require_iso_date(value: str) -> str:
    """Accept exactly ``YYYY-MM-DD``, the shape every date column compares on.

    ``date.fromisoformat`` alone also accepts ``20261003``, which would then
    compare wrongly against every stored string.
    """
    from datetime import date as _date

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        raise ValueError("Dates are YYYY-MM-DD.")
    _date.fromisoformat(value)
    return value


def _blank_to_none(value: str | None) -> str | None:
    if value is None or value is UNSET:
        return value
    value = value.strip()
    return value or None


class PackingListTemplateCreate(BaseModel):
    """A new template. ``copy_from_template_id`` starts it with a copy of that
    template's items (name, note, owner, bag, in order) and nothing else: the
    name, description and lead time are this body's own. Copying happens only
    here, at creation."""

    name: str
    description: str | None = None
    pack_days_before: PackDaysBefore = 0
    copy_from_template_id: int | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _require_name(value)

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class PackingListTemplateUpdate(BaseModel):
    name: str | None = None
    description: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    pack_days_before: PackDaysBefore | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_name(value)

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class PackingListBagCreate(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _require_name(value)


class PackingListBagUpdate(BaseModel):
    """A partial edit of a bag's household defaults. ``owner_id`` and
    ``parent_bag_id`` use ``UNSET``: left out, they stay; ``null`` clears
    (Everyone, goes in nothing)."""

    name: str | None = None
    owner_id: int | None = UNSET
    parent_bag_id: int | None = UNSET

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_name(value)


class PackingListBagResponse(BaseModel):
    id: int
    name: str
    owner_id: int | None = None  # The household's; None is Everyone
    parent_bag_id: int | None = None  # The bag it goes in, by default
    item_count: int = 0  # Template items in it, across every packing list

    model_config = ConfigDict(from_attributes=True)


class PackingListBagReadingUpdate(BaseModel):
    """One list's reading of a bag: whose it is and what it goes in there.
    Both fields, since a reading is whole; ``null`` is Everyone, and goes in
    nothing."""

    owner_id: int | None
    parent_bag_id: int | None


class PackingListDayBagUpdate(BaseModel):
    """Grab a bag on one day, or read it differently there. Partial:
    ``owner_id`` and ``parent_bag_id`` use ``UNSET``, and setting either
    writes the day's reading, copying the other from how the bag reads now."""

    checked: bool | None = None
    owner_id: int | None = UNSET
    parent_bag_id: int | None = UNSET


class PackingListBagOnListResponse(BaseModel):
    """A bag as one template or one day reads it, in reading order: outermost
    first, then the bags inside each. ``parent_bag_id`` is always a bag on the
    same list. ``changed`` says this list reads it differently from the level
    above (``Reset`` shows). ``checked`` is grabbed, on a day."""

    id: int
    name: str
    owner_id: int | None = None
    parent_bag_id: int | None = None
    changed: bool = False
    checked: bool = False


class PackingListItemCreate(BaseModel):
    """An item, on a template or on one day.

    The bag comes as a name (``bag``), typed on the item: a name already in
    the household's list, in any case, is that bag, and a new one joins the
    list. ``bag_id`` names one that exists; sending both is a ``422``.
    ``owner_id`` is a family member; ``None`` is Everyone.
    """

    name: str
    note: str | None = None
    owner_id: int | None = None
    bag: str | None = None
    bag_id: int | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _require_name(value)

    @field_validator("note", "bag")
    @classmethod
    def _validate_blank(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _one_bag(self):
        if self.bag is not None and self.bag_id is not None:
            raise ValueError("Send a bag by name or by id, not both.")
        return self


class PackingListItemUpdate(BaseModel):
    """A partial edit. ``note``, ``owner_id``, ``bag`` and ``bag_id`` use
    ``UNSET``: left out, they stay; ``null`` clears (Everyone, No bag)."""

    name: str | None = None
    note: str | None = UNSET
    owner_id: int | None = UNSET
    bag: str | None = UNSET
    bag_id: int | None = UNSET

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_name(value)

    @field_validator("note", "bag")
    @classmethod
    def _validate_blank(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _one_bag(self):
        if self.bag is not UNSET and self.bag_id is not UNSET:
            raise ValueError("Send a bag by name or by id, not both.")
        return self


class PackingListTemplateItemResponse(BaseModel):
    id: int
    owner_id: int | None = None
    bag_id: int | None = None
    name: str
    note: str | None = None
    sort_order: int

    model_config = ConfigDict(from_attributes=True)


class PackingListTemplateReorder(BaseModel):
    """One group of a template, in one view, as it should now read.

    ``view`` says what the groups are — owners or bags — and ``key`` which one
    the items were dropped in (``None`` is Everyone, or No bag). Every listed
    item takes that owner or bag, so dragging into another group is a reorder
    whose payload names an item that used to live elsewhere: the
    ``ShoppingReorder`` contract, one level up.
    """

    view: Literal["owner", "bag"]
    key: int | None = None
    item_ids: list[int]


class PackingListDayItemRef(BaseModel):
    """One item on a day: a template item (``template``) or one the day has
    of its own (``day``). The two kinds come from different tables, so an id
    alone does not say which."""

    source: Literal["template", "day"]
    id: int


class PackingListDayReorder(BaseModel):
    """One group of a day's packing list, in one view, as it should now read.

    ``PackingListTemplateReorder`` for a day: every listed item takes the
    group's owner or bag, on this day only, and the items are dealt back into
    the places they held between them. Duplicates keep their first mention.
    """

    view: Literal["owner", "bag"]
    key: int | None = None
    items: list[PackingListDayItemRef]


class PackingListDayResync(BaseModel):
    """How much of a list to bring back in line with every template it
    includes.

    ``items`` undoes the list's edits and removals of template items (and puts
    a bag back inside a bag the list took off, once that bag is back); ``all``
    also undoes its order, its bag readings, its checks, its label and its
    lead time. The list's own items stay either way.
    """

    scope: Literal["items", "all"]


class PackingListSuggestion(BaseModel):
    """An item name from history, with the owner and bag it last had.

    ``times_added`` is how many past days it was on a packing list."""

    id: int
    name: str
    owner_id: int | None = None
    bag_id: int | None = None
    bag_name: str | None = None
    times_added: int


class PackingListTemplateSummary(BaseModel):
    """A template's row on the Packing Lists page."""

    id: int
    name: str
    description: str | None = None
    pack_days_before: int
    item_count: int
    day_count: int  # Every list that includes it, past included — what a delete would convert
    upcoming_days: int  # Days from today on


class PackingListTemplateResponse(PackingListTemplateSummary):
    """A template with its items, in order, and the schedule it repeats on
    (``None`` when it does not)."""

    items: list[PackingListTemplateItemResponse]
    bags: list[PackingListBagOnListResponse] = []
    schedule: PackingListTemplateScheduleResponse | None = None


class PackingListDayCreate(BaseModel):
    """A packing list on a day (#281): its own name, its own items, and any
    number of templates it includes, read live.

    * ``packing_list_template_ids``: the templates it includes, in order. The
      name defaults to the first one's, so ``{packing_list_template_ids: [id],
      date}`` is a template on a day, named after it.
    * ``packing_list_template_id``: shorthand for one included template.
    * ``copy_from_template_id``: start its own items as a copy of that
      template's, with no link back. The name defaults to the template's.
    * ``pack_days_before``: its own lead time. Left out (or ``None``) it
      follows the longest of its templates', and is required when it includes
      none.

    A list with no name and nothing to name it after is a ``422``.
    """

    name: str | None = None
    packing_list_template_ids: list[int] = []
    packing_list_template_id: int | None = None
    copy_from_template_id: int | None = None
    date: str  # YYYY-MM-DD
    label: str | None = None
    pack_days_before: PackDaysBefore | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_name(value)

    @field_validator("date")
    @classmethod
    def _validate_date(cls, value: str) -> str:
        return _require_iso_date(value)

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _one_form(self):
        if self.packing_list_template_id is not None:
            if self.packing_list_template_id not in self.packing_list_template_ids:
                self.packing_list_template_ids = [
                    self.packing_list_template_id,
                    *self.packing_list_template_ids,
                ]
        self.packing_list_template_ids = list(dict.fromkeys(self.packing_list_template_ids))
        if self.name is None and not self.included and self.copy_from_template_id is None:
            raise ValueError("A packing list needs a name.")
        if not self.included and self.pack_days_before is None:
            raise ValueError("A packing list that includes no template needs its own lead time.")
        return self

    @property
    def included(self) -> list[int]:
        return self.packing_list_template_ids


class PackingListDayUpdate(BaseModel):
    name: str | None = None
    date: str | None = None
    label: str | None = UNSET  # None means "clear"; UNSET means "not provided"
    # This list's own lead time. None follows its templates again (a 422 on a
    # list that includes none); UNSET leaves it as it is.
    pack_days_before: PackDaysBefore | None = UNSET
    # The templates it includes, whole and in order: one left out comes off
    # with its checks and this list's changes to it, a new one comes on with
    # nothing checked. None leaves them as they are.
    packing_list_template_ids: list[int] | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _require_name(value)

    @field_validator("date")
    @classmethod
    def _validate_date(cls, value: str | None) -> str | None:
        return None if value is None else _require_iso_date(value)

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class PackingListDayTemplateResponse(BaseModel):
    """A template a list includes, as the page names it."""

    id: int
    name: str
    pack_days_before: int


class PackingListDayEventLink(BaseModel):
    """A calendar event a day belongs to: the occurrence's own title."""

    event_id: int
    title: str
    occurrence_date: str


class PackingListDaySummary(BaseModel):
    """A packing list on a day as a row: what it is, when, and how far along.

    ``name`` is the list's own. ``templates`` are the templates it includes,
    in the order it reads them, each read live; empty for a list of only its
    own items. ``description`` is the list's own, or its one template's.
    """

    id: int
    name: str
    description: str | None = None
    templates: list[PackingListDayTemplateResponse] = []
    date: str
    label: str | None = None
    pack_days_before: int  # In effect: its own, or the longest of its templates'
    # Its own lead time; None while it follows its templates'.
    pack_days_before_own: int | None = None
    pack_date: str  # The day it should be packed: the date itself, or that many days before
    schedule_id: int | None = None  # The schedule that put it there; None when added by hand
    total: int
    checked: int
    bags_total: int = 0  # Bags on this day: every bag an item is in, and the bags those go in
    bags_checked: int = 0  # Of those, grabbed
    # Template items this list differs from its templates on: edited or
    # removed. Its own items are not changes. Always 0 with no template.
    changed_count: int = 0
    # The calendar events this day moves and goes with; empty for most days.
    events: list[PackingListDayEventLink] = []


class PackingListDayItemResponse(BaseModel):
    """One item as it reads on one list, after the list's own changes.

    ``source`` says which endpoint edits it: ``template`` is a template item
    (``/template-items/{id}``, ``id`` is the template item's), ``day`` is one
    of the list's own items (``/day-items/{id}``). ``packing_list_template_id``
    is the template a template item comes from. ``changed`` marks a template
    item this list has edited, which a later edit to the template no longer
    reaches.
    """

    id: int
    source: Literal["template", "day"]
    packing_list_template_id: int | None = None
    owner_id: int | None = None
    bag_id: int | None = None
    name: str
    note: str | None = None
    sort_order: int
    checked: bool
    changed: bool = False


class PackingListDayResponse(PackingListDaySummary):
    """The day's packing list itself: its items as this day has them, with
    checks, and its bags with whether each was grabbed."""

    items: list[PackingListDayItemResponse]
    bags: list[PackingListBagOnListResponse] = []


class PackingListDayItemCreate(PackingListItemCreate):
    """An item only one day has: a name, and optionally a note, owner and bag."""


class PackingListDayItemUpdate(PackingListItemUpdate):
    """Check, edit, or both, for an item on one day — a template item or one
    the day added. Partial, like an item update. An edit changes the item on
    this day only; the template keeps its own."""

    checked: bool | None = None


# The rule shapes ``rally.recurrence`` understands. Validated here rather than
# trusted, because a rule nothing can read would make a schedule that silently
# never puts anything on a day.
RecurrenceType = Literal["daily", "weekly", "monthly", "custom"]


def check_recurrence_rule(
    recurrence_type: str, recurrence_day: int | None, custom_rule: dict | None
):
    if recurrence_type == "weekly" and not (
        recurrence_day is not None and 0 <= recurrence_day <= 6
    ):
        raise ValueError("A weekly schedule needs a day of the week.")
    if recurrence_type == "monthly" and not (
        recurrence_day is not None and 1 <= recurrence_day <= 31
    ):
        raise ValueError("A monthly schedule needs a day of the month.")
    if recurrence_type == "custom":
        freq = (custom_rule or {}).get("freq")
        if freq not in ("daily", "weekly", "monthly"):
            raise ValueError("A custom schedule needs a rule.")
        if freq == "weekly" and not custom_rule.get("weekdays"):
            raise ValueError("A custom weekly schedule needs at least one day of the week.")
        if freq == "monthly" and not (
            (custom_rule.get("mode", "day") == "day" and custom_rule.get("day"))
            or (custom_rule.get("ordinal") and custom_rule.get("weekday") is not None)
        ):
            raise ValueError("A custom monthly schedule needs a day of the month or a weekday.")


def check_date_range(start_date: str | None, end_date: str | None):
    if start_date and end_date and end_date < start_date:
        raise ValueError("The end date can't be before the start date.")


class PackingListTemplateScheduleCreate(BaseModel):
    packing_list_template_id: int
    recurrence_type: RecurrenceType
    recurrence_day: int | None = None  # 0-6 (Monday first) for weekly, 1-31 for monthly
    custom_rule: dict | None = None
    start_date: str | None = None  # YYYY-MM-DD; None means "from today"
    end_date: str | None = None  # YYYY-MM-DD, inclusive; None means "no end"
    label: str | None = None

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_dates(cls, value: str | None) -> str | None:
        return _require_iso_date(value) if value else None

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _validate_rule(self):
        check_recurrence_rule(self.recurrence_type, self.recurrence_day, self.custom_rule)
        check_date_range(self.start_date, self.end_date)
        return self


class PackingListTemplateScheduleUpdate(BaseModel):
    """A partial edit. The rule is re-checked against the merged schedule."""

    packing_list_template_id: int | None = None
    recurrence_type: RecurrenceType | None = None
    recurrence_day: int | None = UNSET  # None means "clear"; UNSET means "not provided"
    custom_rule: dict | None = UNSET
    start_date: str | None = UNSET
    end_date: str | None = UNSET
    label: str | None = UNSET
    active: bool | None = None

    @field_validator("start_date", "end_date")
    @classmethod
    def _validate_dates(cls, value: str | None) -> str | None:
        if value is UNSET:
            return value
        return _require_iso_date(value) if value else None

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class PackingListTemplateScheduleResponse(BaseModel):
    id: int
    packing_list_template_id: int
    template_name: str
    recurrence_type: str
    recurrence_day: int | None = None
    custom_rule: dict | None = None
    start_date: str | None = None
    end_date: str | None = None
    label: str | None = None
    active: bool
    last_generated_date: str | None = None


# PackingListTemplateResponse names the schedule before it is defined.
PackingListTemplateResponse.model_rebuild()


# Medications

MedicationSchedule = Literal["scheduled", "as_needed"]
MAX_MEDICATION_TIMES = 12


def _check_medication_times(values: list[str]) -> list[str]:
    """Distinct local ``HH:MM`` times, earliest first."""
    for value in values:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value or ""):
            raise ValueError("Times are HH:MM, on a 24-hour clock.")
    times = sorted(set(values))
    if len(times) > MAX_MEDICATION_TIMES:
        raise ValueError(f"A medication can have at most {MAX_MEDICATION_TIMES} times a day.")
    return times


def _check_weekdays(values: list[int] | None) -> list[int] | None:
    """Weekdays, Monday (0) first; None is every day, which all seven also mean."""
    if values is None:
        return None
    if any(day < 0 or day > 6 for day in values):
        raise ValueError("Weekdays are 0 (Monday) to 6 (Sunday).")
    days = sorted(set(values))
    if not days:
        raise ValueError("Pick at least one day.")
    return None if len(days) == 7 else days


# Named in full: Claude has no dropdown to read them from.
UNIT_KEYS = ", ".join(unit.key for unit in dose.UNITS)


class MedicationFields(BaseModel):
    """A medication as it is stored. An update is checked as a whole through
    this too, merged over what is there."""

    member_ids: list[int] = Field(
        [],
        description="Who takes it: one family member, several, or none for Anyone. "
        "Several or none is as needed only",
    )
    name: str = Field(max_length=200)
    dose_amount: str = Field(
        max_length=20,
        description='How much: a number or a fraction, e.g. "1", "7.5", "1/2", "1 1/2"',
    )
    dose_unit: str = Field(description=f"One of: {UNIT_KEYS}")
    instructions: str | None = Field(None, max_length=1000)
    schedule: MedicationSchedule = "scheduled"
    times: list[str] = Field([], description="Local HH:MM times; needed when scheduled")
    weekdays: list[int] | None = Field(None, description="0-6, Monday first; null is every day")
    start_date: str | None = Field(None, description="YYYY-MM-DD, the first day")
    end_date: str | None = Field(None, description="YYYY-MM-DD, the last day, inclusive")
    min_hours_between: float | None = Field(
        None, gt=0, le=168, description="As needed only: the least time between doses"
    )
    remind: bool = True
    follow_up_minutes: int | None = Field(
        None, ge=5, le=240, description="Remind once more if it still isn't marked; null is never"
    )
    recipient_ids: list[int] | None = Field(
        None, description="Members to remind. Left out on create: the person taking it"
    )
    active: bool = True

    _name = field_validator("name")(_require_name)
    _text = field_validator("instructions")(_blank_to_none)

    @field_validator("dose_amount", mode="before")
    @classmethod
    def _amount(cls, value: str | None) -> str:
        return dose.clean_amount(value)

    @field_validator("dose_unit", mode="before")
    @classmethod
    def _unit(cls, value: str | None) -> str:
        return dose.check_unit(value)

    _times = field_validator("times")(_check_medication_times)
    _weekdays = field_validator("weekdays")(_check_weekdays)

    @field_validator("start_date", "end_date")
    @classmethod
    def _dates(cls, value: str | None) -> str | None:
        return _require_iso_date(value) if value else None

    @model_validator(mode="after")
    def _whole(self):
        check_date_range(self.start_date, self.end_date)
        self.member_ids = sorted(set(self.member_ids))
        if len(self.member_ids) != 1 and self.schedule != "as_needed":
            raise ValueError("Only a medication for one person can be at set times.")
        if self.schedule == "as_needed":
            self.times, self.weekdays, self.follow_up_minutes = [], None, None
        else:
            if not self.times:
                raise ValueError("Add at least one time, or make it as needed.")
            self.min_hours_between = None
        if self.recipient_ids is not None:
            self.recipient_ids = list(dict.fromkeys(self.recipient_ids))
        return self


class MedicationCreate(MedicationFields):
    pass


class MedicationUpdate(BaseModel):
    """Partial update: only the fields sent change, and null clears one that can be empty."""

    member_ids: list[int] | None = None
    name: str | None = None
    dose_amount: str | None = None
    dose_unit: str | None = Field(None, description=f"One of: {UNIT_KEYS}")
    instructions: str | None = None
    schedule: MedicationSchedule | None = None
    times: list[str] | None = None
    weekdays: list[int] | None = None
    start_date: str | None = None
    end_date: str | None = None
    min_hours_between: float | None = None
    remind: bool | None = None
    follow_up_minutes: int | None = None
    recipient_ids: list[int] | None = None
    active: bool | None = None


class MedicationTaker(BaseModel):
    """One person's use of a shared medication (several people, or Anyone)."""

    member_id: int
    member_name: str
    last_taken_at: datetime
    last_taken_label: str  # "today at 2:10 PM"
    next_ok_at: datetime | None = None  # while their gap is still running
    next_ok_label: str | None = None


class MedicationResponse(BaseModel):
    id: int
    member_ids: list[int]  # empty is Anyone
    member_name: str  # "Emma", "Mom and Dad", "Anyone"
    name: str
    dose_amount: str | None = None
    dose_unit: str | None = None
    dose_unit_label: str | None = None  # the dropdown's form: "tablet(s)"
    dose: str | None = None  # how it reads: "1½ tablets"
    instructions: str | None = None
    schedule: MedicationSchedule
    times: list[str]
    weekdays: list[int] | None = None
    start_date: str | None = None
    end_date: str | None = None
    min_hours_between: float | None = None
    remind: bool
    follow_up_minutes: int | None = None
    recipient_ids: list[int]
    active: bool
    created_at: datetime
    updated_at: datetime

    # Worked out for the reader; never stored.
    schedule_label: str  # "Every day at 8:00 AM and 8:00 PM"
    ended: bool = False  # past its last day
    reminds: list[str] = []  # whose phone a reminder reaches
    not_reached: list[str] = []  # to be reminded, but no Pushover key, or turned off
    last_taken_at: datetime | None = None
    last_taken_label: str | None = None  # "today 2:10 PM"
    next_ok_at: datetime | None = None  # as needed, while the gap is still running
    next_ok_label: str | None = None
    # Shared: each person who has taken it, with their own gap. The fields
    # above are then null, since no single person's last dose applies.
    takers: list[MedicationTaker] = []


class MedicationDoseResponse(BaseModel):
    """One dose. ``id`` is null while nobody has answered for it."""

    id: int | None = None
    medication_id: int
    member_id: int  # who took it
    member_name: str
    name: str
    dose: str | None = None  # how it reads: "1½ tablets"
    # A recorded dose reads as the medication was when it was written: its
    # name, amount given and unit. One still to come reads the medication now.
    dose_amount: str | None = None
    dose_unit_label: str | None = None  # its unit as the dropdown reads it: "tablet(s)"
    instructions: str | None = None
    date: str
    time: str | None = None  # null for an as-needed dose
    time_label: str | None = None
    extra: bool = False  # taken outside its medication's schedule
    # upcoming | due | late | taken | skipped | missed
    status: str
    taken_at: datetime | None = None
    taken_label: str | None = None  # "8:04 AM"
    taken_time: str | None = None  # local "HH:MM", for a time field
    note: str | None = None


class MedicationDay(BaseModel):
    date: str
    doses: list[MedicationDoseResponse]  # every dose scheduled today, plus as-needed ones taken
    as_needed: list[MedicationResponse]


class MedicationDosePlan(BaseModel):
    """Set today's amount or note on a scheduled dose nobody has marked yet
    ("give 2 today", "with food"). It stays unmarked; Taken or Skip later
    records it with these. Only the fields sent change."""

    time: str = Field(description="The scheduled HH:MM, today")
    dose_amount: str | None = Field(
        None, description="The amount to give, in the medication's unit; null is the medication's"
    )
    note: str | None = Field(None, max_length=200, description="Null clears it")

    _note = field_validator("note")(_blank_to_none)

    @field_validator("dose_amount", mode="before")
    @classmethod
    def _amount(cls, value: str | None) -> str | None:
        return dose.clean_amount(value) if value not in (None, "") else None


class MedicationDoseUpdate(BaseModel):
    """Correct an answer given today; only the fields sent change. A skipped
    dose takes only its amount and note."""

    member_id: int | None = Field(
        None, description="Who took it; only for a medication several people or Anyone take"
    )
    dose_amount: str | None = Field(
        None,
        description="The amount given, in the unit the dose was recorded with; null is the "
        "medication's amount",
    )
    taken_at: datetime | None = Field(
        None, description="When it was taken, today. With no offset, the family's local time"
    )
    note: str | None = Field(None, max_length=200, description="Null clears it")
    early: bool = Field(
        False, description="Save a time inside the minimum gap anyway. Ask the person first"
    )

    _note = field_validator("note")(_blank_to_none)

    @field_validator("dose_amount", mode="before")
    @classmethod
    def _amount(cls, value: str | None) -> str | None:
        return dose.clean_amount(value) if value not in (None, "") else None


class MedicationDoseCreate(BaseModel):
    """Answer for a dose. A scheduled one is named by ``date`` and ``time``."""

    status: Literal["taken", "skipped"] = "taken"
    date: str | None = Field(None, description="YYYY-MM-DD; left out is today")
    time: str | None = Field(
        None, description="The scheduled HH:MM; left out for as needed, or with extra"
    )
    extra: bool = Field(
        False,
        description="A scheduled medication taken outside its schedule (an extra Zyrtec on a bad "
        "allergy day): logged like an as-needed dose, with no time",
    )
    taken_at: datetime | None = Field(
        None, description="When it was taken, if not now. With no offset, the family's local time"
    )
    note: str | None = Field(None, max_length=200)
    member_id: int | None = Field(
        None,
        description="Who took it; required when the medication is for several people or Anyone",
    )
    dose_amount: str | None = Field(
        None, description="The amount given, when not the medication's; in its unit"
    )
    early: bool = Field(
        False, description="Log an as-needed dose sooner than its minimum gap. Ask the person first"
    )

    _note = field_validator("note")(_blank_to_none)

    @field_validator("dose_amount", mode="before")
    @classmethod
    def _amount(cls, value: str | None) -> str | None:
        return dose.clean_amount(value) if value not in (None, "") else None

    @field_validator("date")
    @classmethod
    def _date(cls, value: str | None) -> str | None:
        return _require_iso_date(value) if value else None
