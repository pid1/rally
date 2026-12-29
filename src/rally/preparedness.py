"""Preparedness stock: refresh schedules and the daily refresh digest.

Rally already knows how to reach a phone — ``rally.notifications`` holds the
Pushover transport, the install's app token, and each family member's key.
This module reuses all of it rather than growing a second notifier.

What it adds is a different *shape* of notification. An event reminder is
minute-resolution and points at one occurrence for its attendees. A refresh is
day-resolution, concerns the household rather than a person, and there may be a
dozen due at once — so it is one digest, sent once per item per refresh date.

Everything here is a plain function taking the date it should act on. The
scheduler supplies it; nothing in this module reads a clock of its own, which
is what makes the whole path testable without a background task.
"""

from __future__ import annotations

import calendar as cal_module
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy.orm import Session

from rally.models import (
    FamilyMember,
    PrepItem,
    PrepLocation,
    PrepLocationRule,
    PrepRefreshNotice,
    Setting,
)
from rally.notification_prefs import PREP_REFRESH, filter_recipients
from rally.schemas import validate_prep_schedule
from rally.utils.display import MONTHS_LONG, display_date
from rally.utils.settings import local_timezone_name
from rally.utils.timezone import ensure_utc, now_utc, today_local

# The sweep only considers items whose refresh date falls inside this window.
# It bounds the query regardless of table size; a reminder window longer than a
# year is not something anybody wants.
HORIZON_DAYS = 365

MODE_NONE = "none"
MODE_DATE = "date"
MODE_INTERVAL = "interval"
MODE_ANNUAL = "annual"
MODE_INHERIT = "inherit"
MODES = (MODE_NONE, MODE_DATE, MODE_INTERVAL, MODE_ANNUAL, MODE_INHERIT)
# Modes whose date Rally works out and nobody types.
DERIVED_MODES = (MODE_ANNUAL, MODE_INHERIT)

# A location rule is `annual`, `none`, or goes by the printed date alone.
RULE_PRINTED = "printed"

# Stock swapped this close to a yearly date is fresh enough to skip it and wait
# for the next one.
FRESH_DAYS = 30

# The fields of a request that decide a refresh date; see ``apply_schedule``.
SCHEDULE_FIELDS = frozenset(
    {
        "refresh_mode",
        "refresh_interval_months",
        "refresh_months",
        "next_refresh_date",
        "expires_on",
    }
)
# Which location rule an item can follow.
PLACE_FIELDS = frozenset({"location_id", "category"})

# Settings keys. `prep_last_digest_date` is internal bookkeeping and is never
# surfaced in the UI, exactly like `shopping_last_purge_date`.
ENABLED_KEY = "prep_notify_enabled"
TIME_KEY = "prep_notify_time"
DEFAULT_LEAD_KEY = "prep_default_remind_days"
LAST_DIGEST_KEY = "prep_last_digest_date"

DEFAULT_NOTIFY_TIME = "08:00"
DEFAULT_LEAD_DAYS = 14

# Pushover's documented message ceiling. A household with eighty things due
# would otherwise get a 4xx instead of a notification.
MAX_MESSAGE_CHARS = 1024


# ── Date arithmetic ──────────────────────────────────────────────────────────


def _advance_months(year: int, month: int, interval: int) -> tuple[int, int]:
    """Advance year/month by interval months. Same helper as recurrence.py."""
    month += interval
    year += (month - 1) // 12
    month = ((month - 1) % 12) + 1
    return year, month


def add_months(anchor: date, months: int) -> date:
    """Add months to a date, clamping to the target month's length.

    Without the clamp, 31 August + 6 months raises ValueError. 2026-08-31 + 6
    becomes 2027-02-28. Lossy on purpose: the anchor is re-set from the real
    refresh date each cycle, so the drift never compounds past one boundary.
    """
    y, m = _advance_months(anchor.year, anchor.month, months)
    return date(y, m, min(anchor.day, cal_module.monthrange(y, m)[1]))


def next_month_start(months: list[int], not_before: date) -> date:
    """The first of the earliest listed month that is on or after a date."""
    for ahead in range(14):
        first = date(*_advance_months(not_before.year, not_before.month, ahead), 1)
        if first.month in months and first >= not_before:
            return first
    raise ValueError("refresh_months must hold a month from 1 to 12")


def parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def lead_days(item: PrepItem, default_lead: int) -> int:
    """This item's reminder lead time in days.

    A blank per-item value inherits the household default from settings; an
    explicit ``0`` means "announce it on the day" and is preserved. That
    distinction is why this is an ``is None`` check and not ``or`` — `or` reads
    a deliberate 0 as "unset" and quietly replaces it with 14.
    """
    return default_lead if item.remind_days_before is None else item.remind_days_before


def notify_on(item: PrepItem, default_lead: int) -> date | None:
    """The first date this item should be announced on.

    ``default_lead`` is required rather than defaulted. The setting behind it
    existed from the start, was shown in Settings as 14 days, and was applied
    nowhere: `notify_on` took the item alone and fell back to `or 0`. A
    parameter with a safe-looking default is what let that go unnoticed, so
    there isn't one — every caller has to say which lead it means.
    """
    target = parse_date(item.next_refresh_date)
    if target is None:
        return None
    return target - timedelta(days=lead_days(item, default_lead))


def is_due(item: PrepItem, on_date: date, default_lead: int) -> bool:
    """True once the item's reminder window has opened."""
    start = notify_on(item, default_lead)
    return start is not None and on_date >= start


def status_of(item: PrepItem, on_date: date, default_lead: int) -> str:
    """Derived display state — never stored. ``ok`` | ``due`` | ``overdue``."""
    target = parse_date(item.next_refresh_date)
    if target is None:
        return "ok"
    if on_date > target:
        return "overdue"
    if is_due(item, on_date, default_lead):
        return "due"
    return "ok"


def days_until(item: PrepItem, on_date: date) -> int | None:
    target = parse_date(item.next_refresh_date)
    if target is None:
        return None
    return (target - on_date).days


def today_for(db: Session) -> date:
    """Today in the family's configured timezone."""
    return today_local(local_timezone_name(db))


# ── Location rules ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Rulebook:
    """Every location and its refresh rules, read once for a request."""

    locations: dict[int, PrepLocation]
    rules: dict[tuple[int, str], PrepLocationRule]

    @classmethod
    def load(cls, db: Session) -> Rulebook:
        return cls(
            {loc.id: loc for loc in db.query(PrepLocation).all()},
            {(rule.location_id, rule.category): rule for rule in db.query(PrepLocationRule).all()},
        )

    def name(self, location_id: int | None) -> str:
        location = self.locations.get(location_id)
        return location.name if location else "Unassigned"

    def rule(self, item: PrepItem) -> PrepLocationRule | None:
        """The rule for this item's place and category, whether it follows it or not."""
        return self.rules.get((item.location_id, item.category))

    def followed(self, item: PrepItem) -> PrepLocationRule | None:
        return self.rule(item) if item.refresh_mode == MODE_INHERIT else None

    def plan(self, item: PrepItem) -> tuple[str, list[int] | None]:
        """The mode and months the item really goes by."""
        if item.refresh_mode != MODE_INHERIT:
            return item.refresh_mode or MODE_NONE, item.refresh_months
        rule = self.rule(item)
        return (rule.mode, rule.months) if rule else (MODE_NONE, None)


def rule_label(rule: PrepLocationRule | None) -> str | None:
    """What a rule says, to read after ``Truck rule:``."""
    if rule is None:
        return None
    if rule.mode == MODE_ANNUAL:
        return month_list(rule.months)
    return "printed date" if rule.mode == RULE_PRINTED else "no date"


def needs_printed_date(item: PrepItem, book: Rulebook) -> bool:
    """The item goes by its printed date and has none, so nothing will remind anybody."""
    rule = book.followed(item)
    return rule is not None and rule.mode == RULE_PRINTED and not item.expires_on


def unsaved_copy(item: PrepItem) -> PrepItem:
    """A copy that never joins the session, to try a change on."""
    return PrepItem(**{c.key: getattr(item, c.key) for c in PrepItem.__table__.columns})


@dataclass
class RuleEffect:
    """What new rules would do to one item that follows them."""

    item: PrepItem
    after: PrepItem
    released: bool  # its rule went away, so it keeps its schedule as its own

    @property
    def moves(self) -> bool:
        return self.item.next_refresh_date != self.after.next_refresh_date


def rule_effects(db: Session, location: PrepLocation, rules: list) -> list[RuleEffect]:
    """What replacing a location's rules would do. Changes nothing.

    Only items that follow a rule are here. Stock that is already due stays due
    when its months change: a new rule says when to replace things, not that
    somebody has.
    """
    book, today, tz_name = Rulebook.load(db), today_for(db), local_timezone_name(db)
    new = {rule.category: rule for rule in rules}
    effects = []
    for item in (
        db.query(PrepItem)
        .filter(PrepItem.location_id == location.id, PrepItem.refresh_mode == MODE_INHERIT)
        .order_by(PrepItem.name)
    ):
        mode, months = book.plan(item)
        after, rule = unsaved_copy(item), new.get(item.category)
        if rule is None:
            after.refresh_mode = MODE_ANNUAL if mode == MODE_ANNUAL else MODE_NONE
            after.refresh_months = months
        elif (rule.mode, rule.months) != (mode, months):
            already_due = item.schedule_date and item.schedule_date <= today.isoformat()
            if rule.mode != MODE_ANNUAL:
                after.schedule_date = None
            elif not already_due:
                after.schedule_date = _yearly_date(item, rule.months, today, tz_name)
        settle(after)
        effects.append(RuleEffect(item, after, released=rule is None))
    return effects


def replace_rules(db: Session, location: PrepLocation, rules: list) -> None:
    """Give a location these rules and no others, and move the items that follow them."""
    for effect in rule_effects(db, location, rules):
        for name in ("refresh_mode", "refresh_months", "schedule_date", "next_refresh_date"):
            setattr(effect.item, name, getattr(effect.after, name))
    old = {
        rule.category: rule
        for rule in db.query(PrepLocationRule).filter(PrepLocationRule.location_id == location.id)
    }
    for rule in rules:
        row = old.pop(rule.category, None)
        if row is None:
            row = PrepLocationRule(location_id=location.id, category=rule.category)
            db.add(row)
        row.mode, row.months = rule.mode, rule.months
    for row in old.values():
        db.delete(row)


# ── Working out the next refresh date ────────────────────────────────────────


def settle(item: PrepItem) -> None:
    """Store the date that counts: the schedule's or the printed one, whichever is first.

    A printed date counts under every mode, ``none`` included. Stock that
    expires without anybody hearing about it is the one failure this feature
    cannot have.
    """
    item.next_refresh_date = min(filter(None, (item.schedule_date, item.expires_on)), default=None)


def _in_stock_since(item: PrepItem, today: date, tz_name: str) -> date:
    """When the stock on the shelf went on it, as near as Rally knows."""
    refreshed = parse_date(item.last_refreshed_on)
    if refreshed:
        return refreshed
    if item.created_at is None:  # not saved yet
        return today
    return ensure_utc(item.created_at).astimezone(_zone(tz_name)).date()


def _yearly_date(item: PrepItem, months: list[int], today: date, tz_name: str) -> str:
    fresh_until = _in_stock_since(item, today, tz_name) + timedelta(days=FRESH_DAYS)
    return next_month_start(months, max(fresh_until, today)).isoformat()


def apply_schedule(
    item: PrepItem, changes: dict, today: date, tz_name: str, book: Rulebook
) -> None:
    """Merge a request's schedule fields into an item and work out its dates.

    ``changes`` holds only what the request named. The merged result is what is
    validated, so a patch that flips the mode alone still has to leave a
    coherent item behind. Raises ``ValueError`` when it would not.

    A yearly date is worked out when the item starts being yearly or its months
    change, and otherwise left alone: editing the notes of an item that is a
    week overdue must not send it to next year. The same goes for following a
    location's rule, and for a move to a place with the same rule.
    """
    old_plan = book.plan(item)
    old_mode, old_months = item.refresh_mode or MODE_NONE, item.refresh_months
    for name in PLACE_FIELDS & changes.keys():
        setattr(item, name, changes[name])
    if old_mode != MODE_INHERIT and changes.keys() <= PLACE_FIELDS:
        return  # its schedule is its own, wherever it goes

    mode = changes.get("refresh_mode") or old_mode
    interval = changes.get("refresh_interval_months", item.refresh_interval_months)
    months = changes.get("refresh_months", old_months)
    chosen = changes.get("next_refresh_date", item.schedule_date)

    # What Rally worked out goes with the schedule that worked it out, without
    # the request having to clear it by hand.
    if mode in DERIVED_MODES or old_mode in DERIVED_MODES:
        if "next_refresh_date" not in changes:
            chosen = None
        if "refresh_interval_months" not in changes:
            interval = None
    if mode != MODE_ANNUAL and "refresh_months" not in changes:
        months = None
    # An item read and sent back whole carries the date it was read with, which
    # may be the printed one. That is not somebody choosing a date.
    if mode == old_mode and chosen and chosen == item.next_refresh_date:
        chosen = None if mode in DERIVED_MODES else item.schedule_date

    if chosen and parse_date(chosen) is None:
        raise ValueError("next_refresh_date must be YYYY-MM-DD")
    validate_prep_schedule(mode, interval, chosen, months)
    plan_mode, plan_months = mode, months
    if mode == MODE_INHERIT:
        rule = book.rule(item)
        if rule is None:
            raise ValueError(
                "refresh_mode 'inherit' needs a location with a rule for the item's category"
            )
        plan_mode, plan_months = rule.mode, rule.months

    if mode == MODE_INTERVAL and not chosen:
        # No date given: the stock is assumed fresh today.
        chosen = add_months(today, interval).isoformat()
    elif plan_mode == MODE_ANNUAL:
        if old_plan == (plan_mode, plan_months) and item.schedule_date:
            chosen = item.schedule_date
        else:
            chosen = _yearly_date(item, plan_months, today, tz_name)

    item.refresh_mode = mode
    item.refresh_interval_months = interval
    item.refresh_months = months
    item.schedule_date = chosen
    if "expires_on" in changes:
        item.expires_on = changes["expires_on"]
    settle(item)


def refresh_reason(item: PrepItem, book: Rulebook | None = None) -> str | None:
    """Where the next refresh date came from, as people read it."""
    if item.next_refresh_date and item.expires_on == item.next_refresh_date != item.schedule_date:
        return "Printed date"
    rule = book.followed(item) if book else None
    if rule:
        missing = " needed" if needs_printed_date(item, book) else ""
        return f"{book.name(item.location_id)} rule: {rule_label(rule)}{missing}"
    if not item.next_refresh_date:
        return None
    if item.refresh_mode == MODE_ANNUAL:
        return f"Every {month_list(item.refresh_months)}"
    if item.refresh_mode == MODE_INTERVAL:
        n = item.refresh_interval_months
        return "Every month" if n == 1 else f"Every {n} months"
    return "Chosen date"


def month_list(months: list[int]) -> str:
    """``October``, ``April and October``, ``January, May and September``."""
    names = [MONTHS_LONG[m - 1] for m in months]
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


# ── Settings helpers ─────────────────────────────────────────────────────────


def _setting(db: Session, key: str, default: str) -> str:
    row = db.query(Setting).filter(Setting.key == key).first()
    value = (row.value or "").strip() if row else ""
    return value or default


def notifications_enabled(db: Session) -> bool:
    return _setting(db, ENABLED_KEY, "true").lower() == "true"


def default_lead_days(db: Session) -> int:
    try:
        return int(_setting(db, DEFAULT_LEAD_KEY, str(DEFAULT_LEAD_DAYS)))
    except ValueError:
        return DEFAULT_LEAD_DAYS


def notify_time(db: Session) -> tuple[int, int]:
    raw = _setting(db, TIME_KEY, DEFAULT_NOTIFY_TIME)
    try:
        hh, mm = (int(part) for part in raw.split(":", 1))
        return hh, mm
    except ValueError, TypeError:
        return 8, 0


# ── Marking an item refreshed ────────────────────────────────────────────────


def mark_refreshed(
    db: Session, item: PrepItem, on: date, expires_on: str | None = None
) -> PrepItem:
    """Record a refresh and recompute the next one.

    An ``interval`` item re-anchors on the *actual* refresh date: for physical
    stock the clock starts when you swap it, so a case rotated three weeks late
    expires three weeks later. This is the recurring-todo
    ``custom_rule["next_due_from"] == "completion_date"`` anchor, applied here
    as the only sensible default.

    A spent ``date`` item becomes unscheduled rather than inventing a new date.
    Rally has no idea when the *next* case expires — that number is stamped on
    the packaging and is not derivable — and guessing would put a confidently
    wrong date in the one feature whose whole job is being right about dates.

    An ``annual`` item goes to its next month that is at least ``FRESH_DAYS``
    away, and always past the date it was just refreshed for: with a long
    reminder, a swap made the week the reminder arrived would otherwise be due
    again on the date it was made for.

    ``expires_on`` is the new stock's printed date. The old one is always
    dropped, because it was printed on what just went in the bin.

    Notices are deliberately untouched: the new date yields a new notice key,
    which is what re-arms the item.
    """
    item.last_refreshed_on = on.isoformat()
    plan_mode, plan_months = Rulebook.load(db).plan(item)

    if item.refresh_mode == MODE_INTERVAL and item.refresh_interval_months:
        item.schedule_date = add_months(on, item.refresh_interval_months).isoformat()
    elif plan_mode == MODE_ANNUAL:
        start = on + timedelta(days=FRESH_DAYS)
        answered = parse_date(item.schedule_date)
        lead = timedelta(days=lead_days(item, default_lead_days(db)))
        if answered and on >= answered - lead:
            start = max(start, answered + timedelta(days=1))
        item.schedule_date = next_month_start(plan_months, start).isoformat()
    else:
        item.schedule_date = None
        if item.refresh_mode != MODE_INHERIT:
            item.refresh_mode = MODE_NONE
    item.expires_on = expires_on
    settle(item)

    db.commit()
    db.refresh(item)
    return item


# ── The sweep ────────────────────────────────────────────────────────────────


@dataclass
class DigestResult:
    """What a digest pass did, or would have done under ``dry_run``."""

    due_items: list[PrepItem] = field(default_factory=list)
    sent_to: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # no Pushover key
    muted: list[str] = field(default_factory=list)  # asked not to hear the digest
    failed: list[str] = field(default_factory=list)
    dry_run: bool = False
    skipped_reason: str | None = None

    @property
    def count(self) -> int:
        return len(self.due_items)

    @property
    def sent(self) -> bool:
        return bool(self.sent_to)


def notice_key(item_id: int, refresh_date: str) -> str:
    return f"{item_id}:{refresh_date}"


def find_due_items(db: Session, on_date: date) -> list[PrepItem]:
    """Items whose reminder window has opened and that are not yet announced.

    Candidates come from an indexed range query; the lead-time predicate is
    applied in Python because ``remind_days_before`` is per-row and cannot go
    into the SQL cheaply — nor does it need to at this table size.
    """
    horizon = (on_date + timedelta(days=HORIZON_DAYS)).isoformat()
    candidates = (
        db.query(PrepItem)
        .filter(PrepItem.next_refresh_date.isnot(None), PrepItem.next_refresh_date <= horizon)
        .all()
    )

    # One settings read for the whole sweep rather than one per row.
    default_lead = default_lead_days(db)
    due = [item for item in candidates if is_due(item, on_date, default_lead)]
    if not due:
        return []

    keys = {notice_key(item.id, item.next_refresh_date) for item in due}
    announced = {
        row.notice_key
        for row in db.query(PrepRefreshNotice).filter(PrepRefreshNotice.notice_key.in_(keys)).all()
    }

    unannounced = [
        item for item in due if notice_key(item.id, item.next_refresh_date) not in announced
    ]
    # Overdue sorts first because next_refresh_date is ascending and an overdue
    # date is by definition the earliest.
    unannounced.sort(key=lambda i: (i.next_refresh_date or "", i.name.lower()))
    return unannounced


def _location_names(db: Session) -> dict[int, str]:
    return {loc.id: loc.name for loc in db.query(PrepLocation).all()}


def refresh_date_label(iso: str, today: date) -> str:
    """A refresh date as people read it, ``Saturday, Nov 14``.

    The year only when it is not this one. The digest, the go list's exports and
    (through ``formatDate()``) the Preparedness page all read it this way.
    """
    return display_date(iso, year="unless_this_year", today=today)


def build_digest(db: Session, items: list[PrepItem], on_date: date) -> tuple[str, str]:
    """Render the digest title and body.

    The body carries real content rather than a teaser. Rally is only reachable
    over Tailscale, so the link is dead whenever the tunnel is down and the
    message has to stand alone — the same reasoning the event reminder follows.
    """
    names = _location_names(db)
    count = len(items)
    title = f"Rally — {count} item{'s' if count != 1 else ''} to refresh"

    lines = []
    for item in items:
        where = names.get(item.location_id, "Unassigned")
        target = parse_date(item.next_refresh_date)
        day = refresh_date_label(item.next_refresh_date, on_date)
        when = f"OVERDUE since {day}" if target and on_date > target else f"due {day}"
        parts = [item.name, where, when]
        if item.quantity:
            parts.append(item.quantity)
        lines.append(" · ".join(parts))

    body = "\n".join(lines)
    if len(body) > MAX_MESSAGE_CHARS:
        # Cut on a line boundary and say how many were dropped, rather than
        # letting Pushover reject the whole message.
        kept: list[str] = []
        used = 0
        for line in lines:
            if used + len(line) + 1 > MAX_MESSAGE_CHARS - 40:
                break
            kept.append(line)
            used += len(line) + 1
        remaining = count - len(kept)
        kept.append(f"…and {remaining} more — open Rally for the full list.")
        body = "\n".join(kept)

    return title, body


def digest_recipients(db: Session) -> tuple[list[FamilyMember], list[str]]:
    """Everyone with a Pushover key, plus the names of everyone without one.

    Event reminders go to an event's attendees, never the whole family, because
    buzzing four phones for one child's appointment is how a feature gets
    muted. A refresh digest is the opposite case: the water drums belong to the
    household, not to a person, so the household is the right audience.

    Returning the unreachable names too keeps the settings page honest — "sent
    to Emma, Jon has no Pushover key" is a different claim from "it worked".

    This is the audience rule alone. ``send_digest`` narrows it again by each
    member's own preference: the digest is daily, which is the noise profile
    somebody is most likely to want out of.
    """
    members = db.query(FamilyMember).order_by(FamilyMember.name.asc()).all()
    reachable = [m for m in members if (m.pushover_user_key or "").strip()]
    skipped = [m.name for m in members if not (m.pushover_user_key or "").strip()]
    return reachable, skipped


def send_digest(db: Session, on_date: date, *, dry_run: bool = False) -> DigestResult:
    """Announce every due item in one push, and record what was announced.

    Notices are written **only for members that were actually reached**. A
    total failure records nothing, so the next pass retries rather than
    silently marking the digest delivered — the same discipline
    ``_record`` follows for event reminders, where a failure must not consume
    the dedupe slot.
    """
    from rally.notifications import PushoverError, app_token, send_pushover

    result = DigestResult(dry_run=dry_run)

    if not notifications_enabled(db):
        result.skipped_reason = "preparedness notifications are turned off"
        return result

    result.due_items = find_due_items(db, on_date)
    if not result.due_items:
        # Silence is the correct output for a quiet day.
        result.skipped_reason = "nothing due"
        return result

    if dry_run:
        return result

    token = app_token(db)
    if not token:
        result.skipped_reason = "no Pushover application token configured"
        return result

    reachable, skipped = digest_recipients(db)
    result.skipped = list(skipped)
    if not reachable:
        result.skipped_reason = "no family member has a Pushover key"
        return result

    # The household is the audience; each member's own preference narrows it.
    # Muted is reported separately from skipped because "asked not to hear the
    # digest" and "has no key" are different answers to a silent phone.
    reachable, result.muted = filter_recipients(db, reachable, PREP_REFRESH)
    if not reachable:
        result.skipped_reason = "everybody has the preparedness digest turned off"
        return result

    title, message = build_digest(db, result.due_items, on_date)

    for member in reachable:
        try:
            send_pushover(
                token,
                member.pushover_user_key.strip(),
                message,
                title=title,
                device=(member.pushover_device or "").strip() or None,
            )
            result.sent_to.append(member.name)
        except PushoverError as exc:
            result.failed.append(f"{member.name}: {exc}")

    if not result.sent_to:
        # Nobody got it. Record nothing so the next pass tries again.
        return result

    stamp = on_date.isoformat()
    recipients = ", ".join(result.sent_to)
    for item in result.due_items:
        db.add(
            PrepRefreshNotice(
                notice_key=notice_key(item.id, item.next_refresh_date),
                item_id=item.id,
                refresh_date=item.next_refresh_date,
                sent_on=stamp,
                recipients=recipients,
            )
        )
    db.commit()
    return result


def run_daily_digest(db: Session, now=None) -> DigestResult:
    """Send today's digest if it is time and it has not gone out yet.

    Three gates, all cheap: the feature switch, the configured local time, and
    a once-per-local-day settings marker. The marker records *"we attempted
    today"*; the notice rows record *"this item was actually announced"*. They
    are deliberately separate, so a provider outage retries tomorrow instead of
    every sixty seconds, while a genuinely undelivered item stays unannounced
    and is picked up again.
    """
    tz_name = local_timezone_name(db)
    local_now = (now or now_utc()).astimezone(_zone(tz_name))
    on_date = local_now.date()

    result = DigestResult()

    if not notifications_enabled(db):
        result.skipped_reason = "preparedness notifications are turned off"
        return result

    hh, mm = notify_time(db)
    if (local_now.hour, local_now.minute) < (hh, mm):
        result.skipped_reason = "before the configured send time"
        return result

    stamp = on_date.isoformat()
    row = db.query(Setting).filter(Setting.key == LAST_DIGEST_KEY).first()
    if row and row.value == stamp:
        result.skipped_reason = "already ran today"
        return result

    if row:
        row.value = stamp
    else:
        db.add(Setting(key=LAST_DIGEST_KEY, value=stamp))
    db.commit()

    return send_digest(db, on_date)


def _zone(tz_name: str):
    from zoneinfo import ZoneInfo

    try:
        return ZoneInfo(tz_name)
    except Exception:
        from datetime import UTC

        return UTC
