"""Rally CLI commands."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from rally import packing_lists as packing_lists_logic
from rally.calendars import reminders as event_reminders
from rally.calendars import series_end_date
from rally.calendars.inputs import resolve_event_times
from rally.calendars.occurrence import resolve_local
from rally.database import SessionLocal, init_db
from rally.medications import instant as dose_instant
from rally.medications import record_medication, scheduled_times
from rally.models import (
    Calendar,
    DashboardSnapshot,
    Event,
    EventAttendee,
    EventPackingList,
    FamilyMember,
    MealPlan,
    Medication,
    MedicationDose,
    MedicationRecipient,
    MedicationReminder,
    MemberAllergy,
    Note,
    PackingListBag,
    PackingListDay,
    PackingListDayCheck,
    PackingListDayEvent,
    PackingListDayItem,
    PackingListDayTemplate,
    PackingListItemHistory,
    PackingListTemplate,
    PackingListTemplateItem,
    PackingListTemplateSchedule,
    PrepItem,
    PrepLocation,
    PrepLocationRule,
    Recipe,
    RecurringTodo,
    Setting,
    ShoppingItem,
    ShoppingItemHistory,
    ShoppingStore,
    Todo,
)
from rally.preparedness import next_month_start, settle
from rally.utils.timezone import now_utc, today_local


def seed():
    """Seed the database with sample data for development."""
    init_db()
    db = SessionLocal()

    try:
        # Clear existing data
        db.query(MealPlan).delete()
        db.query(Recipe).delete()
        db.query(Note).delete()
        for model in (
            EventPackingList,
            PackingListDayEvent,
            PackingListDayCheck,
            PackingListDayItem,
            PackingListDayTemplate,
            PackingListDay,
            PackingListTemplateSchedule,
            PackingListTemplateItem,
            PackingListItemHistory,
            PackingListBag,
            PackingListTemplate,
        ):
            db.query(model).delete()
        db.query(EventAttendee).delete()
        db.query(Event).delete()
        db.query(Calendar).delete()
        db.query(Setting).delete()
        db.query(DashboardSnapshot).delete()
        db.query(Todo).delete()
        db.query(RecurringTodo).delete()
        db.query(ShoppingItem).delete()
        db.query(ShoppingItemHistory).delete()
        db.query(ShoppingStore).delete()
        db.query(PrepItem).delete()
        db.query(PrepLocationRule).delete()
        db.query(PrepLocation).delete()
        for model in (MedicationReminder, MedicationDose, MedicationRecipient, Medication):
            db.query(model).delete()
        db.query(MemberAllergy).delete()
        db.query(FamilyMember).delete()
        db.commit()

        # Everything dated below counts from today where the family is, the
        # zone this seed configures, so a seed run late in the evening does not
        # land a day ahead of the app.
        seed_tz = "America/Chicago"
        today_date = today_local(seed_tz)

        # Create sample dashboard snapshot
        today = today_date.strftime("%Y-%m-%d")
        sample_data = {
            "greeting": "Good morning, family! It's a beautiful day to get things done.",
            "weather_summary": "Partly cloudy with highs around 68°F. Light jacket recommended for morning activities, but you can shed it by afternoon. No rain expected today.",
            "schedule": [
                {
                    "time": "7:30 AM",
                    "title": "Breakfast Together",
                    "notes": "Quick meal before everyone heads out",
                },
                {
                    "time": "9:00 AM",
                    "title": "School Drop-off",
                    "notes": "Kids have early release today - pickup at 2:00 PM instead of 3:00 PM",
                },
                {
                    "time": "10:00 AM - 12:00 PM",
                    "title": "Free Time",
                    "notes": "Good opportunity to tackle some high-priority todos",
                },
                {
                    "time": "12:30 PM",
                    "title": "Lunch with Sarah",
                    "notes": "Cafe on Main Street - she mentioned wanting to discuss summer plans",
                },
                {
                    "time": "2:00 PM",
                    "title": "School Pickup",
                    "notes": "Remember - early release today!",
                },
                {
                    "time": "3:00 PM",
                    "title": "Soccer Practice (Kids)",
                    "notes": "At the community field - practice runs until 4:30 PM",
                },
                {
                    "time": "5:30 PM",
                    "title": "Family Dinner",
                    "notes": "Taco Tuesday! Everyone's favorite.",
                },
                {
                    "time": "7:00 PM",
                    "title": "Homework Time",
                    "notes": "Kids have a math worksheet and reading assignment",
                },
            ],
            "briefing": "Don't forget: early release today at 2:00 PM. Also, soccer practice equipment needs to be packed before lunch.",
        }

        snapshot = DashboardSnapshot(date=today, data=sample_data, is_active=True)
        db.add(snapshot)

        # Create sample family members
        # Palette entries, not free hex: the seed has to produce rows the API
        # would accept, or a fresh `demo` instance is born failing validation.
        mom = FamilyMember(name="Mom", color="#3b8c61")
        dad = FamilyMember(name="Dad", color="#8859b1")
        emma = FamilyMember(name="Emma", color="#af2c3d")
        jake = FamilyMember(name="Jake", color="#315277")
        for member in [mom, dad, emma, jake]:
            db.add(member)
        db.flush()  # Get IDs assigned

        # Food allergies, so the Allergies badge on the Meal Planner, the
        # Family modal on Settings and the household allergy tools all have
        # something to show. Today's Brinner (pancakes and eggs, with Emma
        # eating) is what the meal check warns about.
        jake.dietary_notes = "No spicy food"
        db.add_all(
            [
                MemberAllergy(
                    member_id=jake.id,
                    allergen="peanut",
                    criticality="high",
                    verified=True,
                    notes="Carries an EpiPen in his backpack.",
                ),
                MemberAllergy(
                    member_id=emma.id,
                    allergen="egg",
                    criticality="low",
                    verified=False,
                    notes="Mild reaction to scrambled eggs; baked goods seem fine.",
                ),
                MemberAllergy(
                    member_id=emma.id,
                    allergen="cashew",
                    criticality="high",
                    verified=True,
                ),
            ]
        )

        # No sample *external* calendars. The three that used to be seeded
        # pointed at `example` URLs that can never resolve, so every seeded
        # install rendered a permanent "Could not reach: Google Family, iCloud
        # Dad, School Calendar" banner across the calendar page — sample data
        # that demonstrates a failure. Connecting a real feed is a Settings
        # task with credentials behind it, not something a seed can fake.

        # Every family member gets a Rally-owned calendar to put events on.
        native_calendars = {
            member.id: Calendar(
                label=f"{member.name}'s Calendar",
                url="",
                family_member_id=member.id,
                cal_type="native",
            )
            for member in (mom, dad, emma, jake)
        }
        for cal in native_calendars.values():
            db.add(cal)
        db.commit()

        # Create sample events, including a recurring one, an all-day one, a
        # multi-day span, one across noon, one across midnight, one running for
        # days and one with no length, so /calendar has something honest to render.
        # Offsets count from today, so the coming week is full whatever day
        # the seed runs. The dentist and the piano lesson are behind us so Prev
        # has something to show, and Scouts began on a Tuesday two weeks or more
        # ago (an RRULE's first date has to match its BYDAY), so a series has
        # past occurrences as well as one in the next week.
        scouts = -14 - (today_date.weekday() - 1) % 7
        # Reminders (#336): Scouts one, the dentist two, and the camping trip
        # an all-day one, so every shape the event form reads is in the seed.
        Reminder = event_reminders.Reminder
        event_specs = [
            (dad, "Work conference", 1, "08:00", 57, None, "Convention center", [dad], []),
            (
                mom,
                "Scouts",
                scouts,
                "19:00",
                1,
                "FREQ=WEEKLY;BYDAY=TU",
                "Church hall",
                [mom, jake],
                [Reminder(minutes_before=60)],
            ),
            (
                dad,
                "Dentist — Emma",
                -7,
                "09:00",
                1,
                None,
                "Dr. Kim",
                [dad, emma],
                [Reminder(minutes_before=30), Reminder(minutes_before=1440)],
            ),
            (mom, "Book fair", 3, "11:30", 2, None, "School library", [mom, emma], []),
            (dad, "Call the plumber", 4, "10:00", 0, None, "", [dad], []),
            (emma, "Piano lesson", -5, "16:00", 1, None, "Studio B", [emma], []),
            (jake, "Soccer practice", 5, "17:30", 2, None, "Field 4", [jake, dad], []),
            (emma, "Sleepover", 5, "19:00", 14, None, "Olivia's house", [emma], []),
            (
                dad,
                "Camping trip",
                6,
                None,
                3,
                None,
                "Beavers Bend",
                [mom, dad, emma, jake],
                [Reminder(days_before=1, at_time="09:00")],
            ),
        ]

        events = []
        for (
            owner,
            title,
            offset,
            start_time,
            span,
            rrule,
            location,
            attendees,
            reminders,
        ) in event_specs:
            day = today_date + timedelta(days=offset)
            if start_time is None:
                times = resolve_event_times(
                    start=day.isoformat(),
                    end=(day + timedelta(days=span - 1)).isoformat(),
                    all_day=True,
                    tzid=seed_tz,
                )
            else:
                start = datetime.fromisoformat(f"{day.isoformat()}T{start_time}")
                end = start + timedelta(hours=span)
                times = resolve_event_times(
                    start=start.strftime("%Y-%m-%dT%H:%M"),
                    end=end.strftime("%Y-%m-%dT%H:%M"),
                    all_day=False,
                    tzid=seed_tz,
                )
            event = Event(
                calendar_id=native_calendars[owner.id].id,
                uid=f"rally-seed-{title.lower().replace(' ', '-')}@rally.local",
                title=title,
                location=location,
                rrule=rrule,
                series_end_date=series_end_date(rrule),
                **times,
            )
            db.add(event)
            events.append((event, attendees, reminders))
        db.commit()

        for event, attendees, reminders in events:
            for member in attendees:
                db.add(EventAttendee(event_id=event.id, family_member_id=member.id))
            event_reminders.set_reminders(db, event.id, None, reminders)

        # Create sample settings
        sample_settings = [
            Setting(key="local_timezone", value=seed_tz),
            Setting(
                key="weather_nws_url",
                value="https://forecast.weather.gov/MapClick.php?lat=33.085&lon=-97.0542&unit=0&lg=english&FcstType=dwml",
            ),
            Setting(key="llm_provider", value="local"),
            Setting(key="llm_local_base_url", value="http://localhost:1234/v1"),
            Setting(key="llm_local_model", value="your-model-name"),
        ]
        for s in sample_settings:
            db.add(s)

        # Create sample todos (some assigned, some family-wide)
        todos = [
            Todo(
                title="Schedule dentist appointments",
                description="Need to book checkups for the whole family. Dr. Ruiz: 206-555-0147",
                completed=False,
            ),
            Todo(
                title="Plan weekend hike",
                description="Research trails and check weather forecast",
                assigned_to=dad.id,
                completed=False,
            ),
            Todo(
                title="Return library books",
                description="Due this Friday - in the bag by the door",
                assigned_to=emma.id,
                completed=False,
            ),
            Todo(
                title="Review budget spreadsheet",
                description="Monthly review of spending and savings goals",
                assigned_to=mom.id,
                completed=False,
            ),
            Todo(
                title="Call mom",
                description="Haven't talked in a while - give her a call this week",
                assigned_to=dad.id,
                completed=False,
            ),
            Todo(
                title="Finish reading chapter 3",
                description="Book club meets next week",
                assigned_to=jake.id,
                completed=False,
            ),
            # Long enough to fold behind `View more` on /todo
            # (static/long_text.js), so the demo shows it.
            Todo(
                title="Return the library books",
                description=(
                    "The library is open Monday through Thursday from 9am to 6pm, "
                    "Friday from 9am to noon, and the first Saturday of the month "
                    "from 10am to 2pm. Books can be renewed online up to three times "
                    "before they are due. Bring the library card, not a photo of it. "
                    "Ask at the desk for Dana if the hold shelf is empty. Parking "
                    "is behind the building, off Elm Street."
                ),
                assigned_to=mom.id,
                completed=False,
            ),
            # Its first sentence runs past the fold, so it folds at a word
            # and ends in "…" rather than at a sentence end.
            Todo(
                title="Drop off Jake's school things",
                description=(
                    "Drop off the permission slip, the field trip money in the "
                    "labeled envelope, the spare inhaler with the pharmacy label "
                    "still on it, the signed reading log for October, and the box "
                    "of tissues the teacher asked every family to send in before "
                    "the end of the month, then check whether the lost and found "
                    "has Jake's blue jacket. The office closes at 3:30 on Fridays."
                ),
                assigned_to=dad.id,
                completed=False,
            ),
        ]

        for todo in todos:
            db.add(todo)

        # Recurring templates, so /todo's Recurring section is not an empty
        # state on a fresh install. `last_generated_date` is left unset: the
        # first page load generates today's instances, which is the behavior
        # worth seeing rather than a row that looks inert.
        recurring_todos = [
            RecurringTodo(
                title="Take the bins out",
                description="Kerbside collection is Thursday morning",
                recurrence_type="weekly",
                recurrence_day=2,  # Wednesday, the night before
                assigned_to=jake.id,
                has_due_date=True,
            ),
            RecurringTodo(
                title="Change the furnace filter",
                description="20x25x1, spares are on the garage shelf",
                recurrence_type="monthly",
                recurrence_day=1,
                assigned_to=dad.id,
                has_due_date=True,
                remind_days_before=3,
            ),
            RecurringTodo(
                title="Water the plants",
                recurrence_type="daily",
                active=False,  # Deactivated rather than deleted, which is the point of the flag
            ),
        ]
        for recurring in recurring_todos:
            db.add(recurring)

        # Create a sample shopping list: two named stores plus catch-all items,
        # one already purchased today so the dimmed-until-midnight styling shows.
        costco = ShoppingStore(name="Costco")
        trader_joes = ShoppingStore(name="Trader Joe's")
        db.add_all([costco, trader_joes])
        db.flush()

        # `sort_order` is explicit because it is per-store and every row here
        # shares a created_at to the second: without it the seeded list would
        # have no defined order to demonstrate rearranging.
        shopping_items = [
            ShoppingItem(name="Paper towels", store_id=costco.id, sort_order=0),
            ShoppingItem(
                name="Rotisserie chicken",
                note="2 if they have them",
                store_id=costco.id,
                sort_order=1,
            ),
            ShoppingItem(
                name="Coffee beans",
                store_id=costco.id,
                completed=True,
                completed_at=now_utc(),
                sort_order=2,
            ),
            ShoppingItem(name="Almond milk", store_id=trader_joes.id, sort_order=0),
            ShoppingItem(name="Frozen dumplings", store_id=trader_joes.id, sort_order=1),
            ShoppingItem(name="Stamps", sort_order=0),
            ShoppingItem(name="Batteries", note="AA", sort_order=1),
        ]
        for item in shopping_items:
            db.add(item)

        # Seed the autocomplete vocabulary so suggestions have something to rank.
        history = [
            ("Milk", trader_joes.id, 24),
            ("Paper towels", costco.id, 12),
            ("Almond milk", trader_joes.id, 9),
            ("Coffee beans", costco.id, 7),
            ("Eggs", trader_joes.id, 6),
            ("Stamps", None, 2),
        ]
        for name, store_id, times_added in history:
            db.add(
                ShoppingItemHistory(
                    name_key=name.strip().casefold(),
                    name=name,
                    store_id=store_id,
                    times_added=times_added,
                )
            )

        # Create sample meal plans (multiple per date to showcase the feature)

        # Preparedness stock. Locations carry an explicit `sort_order` because
        # a go list is walked in physical order — the truck on the driveway,
        # then the garage, then the basement — and the dates below are relative
        # to today so the page shows an overdue item, one inside its reminder
        # window and several simply scheduled, rather than one flat state.
        def in_days(days: int) -> str:
            return (today_date + timedelta(days=days)).strftime("%Y-%m-%d")

        truck, garage, basement = (
            PrepLocation(
                name="Truck",
                sort_order=1,
                guidance=(
                    "Parked in the sun all summer, so medicine never lasts to its printed date.\n"
                    "Liquids go in a zip bag, upright, on the driver's side.\n"
                    "Check the tools and bandages when the clocks change. "
                    "They have no date of their own, but the tape dries out and gloves split."
                ),
            ),
            PrepLocation(name="Garage shelf", sort_order=2),
            PrepLocation(name="Basement", sort_order=3),
        )
        db.add_all([truck, garage, basement])
        db.flush()

        # Next year's date for stock replaced in one month of every year.
        yearly = next_month_start([(today_date.month + 5) % 12 + 1], today_date)

        db.add_all(
            [
                PrepLocationRule(
                    location_id=truck.id,
                    category="medicine",
                    mode="annual",
                    months=[yearly.month],
                ),
                PrepLocationRule(location_id=truck.id, category="sealed", mode="printed"),
                PrepLocationRule(location_id=truck.id, category="gear", mode="none"),
            ]
        )

        prep_items = [
            PrepItem(
                name="Bottled water",
                quantity="6 cases",
                location_id=basement.id,
                notes="Rotate through the kitchen so nothing is ever thrown away",
                refresh_mode="interval",
                refresh_interval_months=6,
                next_refresh_date=in_days(-9),  # Overdue, and says so on the page
                last_refreshed_on=in_days(-192),
            ),
            PrepItem(
                name="First-aid kit",
                quantity="1",
                location_id=truck.id,
                category="medicine",  # With its own schedule, not the truck's rule
                notes=(
                    "Check the burn gel and the children's paracetamol\n"
                    "Gauze and tape are in the lid\n"
                    "Pharmacy: 555-555-0142"
                ),
                refresh_mode="interval",
                refresh_interval_months=12,
                next_refresh_date=in_days(6),  # Inside the reminder window
                remind_days_before=14,
                last_refreshed_on=in_days(-359),
            ),
            PrepItem(
                name="Canned food",
                quantity="~40 tins",
                location_id=basement.id,
                notes="Stamped 2027-01-01; soup, beans, tuna",
                refresh_mode="date",
                next_refresh_date=in_days(45),
            ),
            PrepItem(
                name="Propane",
                quantity="2 tanks",
                location_id=garage.id,
                refresh_mode="interval",
                refresh_interval_months=3,
                next_refresh_date=in_days(21),
                last_refreshed_on=in_days(-70),
            ),
            PrepItem(
                name="Hand-crank radio",
                quantity="1",
                location_id=garage.id,
                notes="NOAA weather band; crank it once a season so the cell stays healthy",
                refresh_mode="none",
            ),
            PrepItem(
                name="Batteries",
                quantity="AA ×24, AAA ×12, D ×8",
                location_id=garage.id,
                refresh_mode="interval",
                refresh_interval_months=12,
                next_refresh_date=in_days(120),
                last_refreshed_on=in_days(-245),
            ),
            PrepItem(
                name="Antihistamine tablets",
                quantity="1 box",
                location_id=truck.id,
                notes="A hot truck spoils these long before the printed date",
                category="medicine",
                refresh_mode="inherit",  # The truck's rule comes first
                schedule_date=yearly.isoformat(),
                expires_on=in_days(700),
            ),
            PrepItem(
                name="Saline eyewash",
                quantity="2 bottles",
                location_id=truck.id,
                category="sealed",
                refresh_mode="inherit",  # Goes by its printed date
                expires_on=in_days(75),
            ),
            PrepItem(
                name="Wool blankets",
                quantity="4",
                location_id=truck.id,
                category="gear",
                refresh_mode="inherit",
            ),
            PrepItem(
                name="Spare phone cable",
                quantity="2",
                # No location: the "Unassigned" group is a real state, and the
                # go list puts it last.
                refresh_mode="none",
            ),
        ]
        for prep_item in prep_items:
            prep_item.schedule_date = prep_item.schedule_date or prep_item.next_refresh_date
            settle(prep_item)
            db.add(prep_item)

        # Medications, one of each kind: every day, twice a day for a course
        # that ends, weekdays only, as needed, and one that is suspended. The last
        # week is answered with a miss and a skip in it. Today's doses are
        # answered only where their time has passed, and Emma's never is, so
        # the page shows one waiting whenever the demo is opened after 8 AM.
        week_ago = resolve_local(
            datetime.combine(today_date - timedelta(days=7), time.min), ZoneInfo(seed_tz)
        ).astimezone(UTC)
        emma_allergy = Medication(
            member_ids=[emma.id],
            name="Cetirizine",
            dose_amount="5",
            dose_unit="mL",
            instructions="Use the oral syringe in the kitchen drawer",
            times=["08:00"],
            follow_up_minutes=30,
        )
        jake_course = Medication(
            member_ids=[jake.id],
            name="Amoxicillin",
            dose_amount="7.5",
            dose_unit="mL",
            instructions="With food. Keep it in the fridge.",
            times=["08:00", "20:00"],
            start_date=in_days(-7),
            end_date=in_days(2),
            follow_up_minutes=30,
        )
        mom_vitamin = Medication(
            member_ids=[mom.id],
            name="Vitamin D",
            dose_amount="1/2",
            dose_unit="tablet",
            times=["07:30"],
            weekdays=[0, 1, 2, 3, 4],
        )
        dad_evening = Medication(
            member_ids=[dad.id],
            name="Magnesium",
            dose_amount="2",
            dose_unit="capsule",
            times=["21:00"],
        )
        jake_fever = Medication(
            member_ids=[jake.id],
            name="Children's ibuprofen",
            dose_amount="5",
            dose_unit="mL",
            instructions="For a fever or sore throat",
            schedule="as_needed",
            min_hours_between=6,
        )
        emma_suspended = Medication(
            member_ids=[emma.id],
            name="Saline nasal spray",
            dose_amount="1",
            dose_unit="spray",
            instructions="In each side",
            times=["19:30"],
            active=False,
        )
        # Shared bottles: each person who takes it has their own gap.
        adult_pain = Medication(
            member_ids=sorted([mom.id, dad.id]),
            name="Acetaminophen",
            dose_amount="2",
            dose_unit="tablet",
            schedule="as_needed",
            min_hours_between=6,
        )
        child_pain = Medication(
            member_ids=sorted([emma.id, jake.id]),
            name="Children's acetaminophen",
            dose_amount="5",
            dose_unit="mL",
            instructions="Use the cup that comes with it",
            schedule="as_needed",
            min_hours_between=6,
        )
        # Nobody checked: anyone in the house.
        anyone_antacid = Medication(
            member_ids=[],
            name="Antacid",
            dose_amount="2",
            dose_unit="chewable",
            schedule="as_needed",
        )
        medications = [
            emma_allergy, jake_course, mom_vitamin, dad_evening, jake_fever, emma_suspended,
            adult_pain, child_pain, anyone_antacid,
        ]  # fmt: skip
        for med in medications:
            med.settled_at = week_ago
        db.add_all(medications)
        db.flush()
        for med in medications:
            if med.person_id is None:
                continue  # a shared medication reminds nobody
            # The children's reminders go to both parents.
            people = [mom.id, dad.id] if med.person_id in (emma.id, jake.id) else [med.person_id]
            for person_id in people:
                db.add(MedicationRecipient(medication_id=med.id, member_id=person_id))
        seeded_now = now_utc()
        for med in (emma_allergy, jake_course, mom_vitamin, dad_evening):
            for days_ago in range(7, -1, -1):
                day = today_date - timedelta(days=days_ago)
                for hhmm in scheduled_times(med, day):
                    due = dose_instant(day, hhmm, ZoneInfo(seed_tz))
                    answered_at = due + timedelta(minutes=4 + days_ago * 3)
                    if answered_at > seeded_now or (med is emma_allergy and days_ago == 0):
                        continue
                    status = "taken"
                    if med is jake_course and (days_ago, hhmm) == (4, "20:00"):
                        status = "missed"
                    elif med is dad_evening and days_ago == 2:
                        status = "skipped"
                    row = MedicationDose(
                        medication_id=med.id,
                        member_id=med.person_id,
                        dose_date=day.isoformat(),
                        dose_time=hhmm,
                        status=status,
                        taken_at=answered_at if status == "taken" else None,
                    )
                    # Mom's vitamin D was a whole tablet until four days ago:
                    # those doses keep reading "1 tablet" in history.
                    record_medication(
                        row, med, "1" if med is mom_vitamin and days_ago > 3 else None
                    )
                    db.add(row)
        ibuprofen_at = seeded_now - timedelta(hours=2)
        ibuprofen = MedicationDose(
            medication_id=jake_fever.id,
            member_id=jake.id,
            dose_date=ibuprofen_at.astimezone(ZoneInfo(seed_tz)).date().isoformat(),
            status="taken",
            taken_at=ibuprofen_at,
            note="Sore throat",
        )
        record_medication(ibuprofen, jake_fever)
        db.add(ibuprofen)
        # Mom took 1 tablet, not the usual 2: a dose's own amount.
        shared_doses = (
            (adult_pain, mom, 3, "1"),
            (adult_pain, dad, 26, None),
            (child_pain, emma, 4, None),
        )
        for med, member, hours_ago, amount in shared_doses:
            taken = seeded_now - timedelta(hours=hours_ago)
            row = MedicationDose(
                medication_id=med.id,
                member_id=member.id,
                dose_date=taken.astimezone(ZoneInfo(seed_tz)).date().isoformat(),
                status="taken",
                taken_at=taken,
            )
            record_medication(row, med, amount)
            db.add(row)

        # Past meals across all meal types with a range of ratings (and some
        # unrated) so the Previous Meals page and its meal-type/rating filters
        # have realistic data to act on.
        past_meals = [
            MealPlan(
                date=(today_date - timedelta(days=2)).strftime("%Y-%m-%d"),
                meal_type="Breakfast",
                plan="Veggie omelettes and toast",
                cook_id=mom.id,
                rating=5,
                review="Fluffy and filling — a keeper for weekend mornings.",
            ),
            MealPlan(
                date=(today_date - timedelta(days=3)).strftime("%Y-%m-%d"),
                meal_type="Lunch",
                plan="Turkey and avocado sandwiches",
                attendee_ids=[emma.id, jake.id],
                rating=3,
            ),
            MealPlan(
                date=(today_date - timedelta(days=4)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Meatloaf with mashed potatoes",
                notes="Extra gravy on the side for Jake.",
                cook_id=dad.id,
                rating=4,
                review="Comfort food done right.",
            ),
            MealPlan(
                date=(today_date - timedelta(days=5)).strftime("%Y-%m-%d"),
                meal_type="Snacks",
                plan="Fruit and cheese board",
                rating=2,
                review="Fine, but the crackers were stale.",
            ),
            MealPlan(
                date=(today_date - timedelta(days=6)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Taco night",
                cook_id=mom.id,
                rating=5,
                review="Everyone's favorite — always a hit.",
            ),
            MealPlan(
                date=(today_date - timedelta(days=7)).strftime("%Y-%m-%d"),
                meal_type="Breakfast",
                plan="Oatmeal with berries",
                # Not yet rated
            ),
            MealPlan(
                date=(today_date - timedelta(days=9)).strftime("%Y-%m-%d"),
                meal_type="Lunch",
                plan="Grilled cheese and tomato soup",
                rating=4,
            ),
            MealPlan(
                date=(today_date - timedelta(days=10)).strftime("%Y-%m-%d"),
                meal_type="Snacks",
                plan="Popcorn and smoothies",
                # Not yet rated
            ),
            MealPlan(
                date=(today_date - timedelta(days=12)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Roast chicken with vegetables",
                cook_id=dad.id,
                rating=5,
                review="Crispy skin, juicy inside. Restaurant quality.",
            ),
            MealPlan(
                date=(today_date - timedelta(days=14)).strftime("%Y-%m-%d"),
                meal_type="Breakfast",
                plan="French toast",
                attendee_ids=[emma.id, jake.id],
                rating=3,
            ),
        ]
        for dp in past_meals:
            db.add(dp)

        # The recipe book: one recipe per course and timing worth showing, so
        # search, the course filter and what to start ahead all have something
        # to act on.
        recipes = [
            Recipe(
                slug="buttermilk-pancakes",
                name="Buttermilk Pancakes",
                course="Breakfast",
                description="Good with blueberries stirred in.",
                yield_text="Makes about 12 pancakes",
                ingredients=[
                    {
                        "heading": None,
                        "items": [
                            "2 cups flour",
                            "2 tablespoons sugar",
                            "2 teaspoons baking powder",
                            "1/2 teaspoon salt",
                            "2 cups buttermilk",
                            "2 eggs",
                        ],
                    }
                ],
                steps=[
                    "Whisk the dry ingredients together.",
                    "Stir in the buttermilk and eggs until just combined. Lumps are fine.",
                    "Cook on a medium griddle for 2 minutes per side.",
                ],
                tags=["quick"],
                position=1,
            ),
            Recipe(
                slug="slow-cooker-white-bean-chili",
                name="Slow Cooker White Bean Chili",
                course="Mains",
                description="Set it going before work and it is ready at dinner.",
                yield_text="Serves 6",
                ingredients=[
                    {
                        "heading": None,
                        "items": [
                            "1 1/2 pounds boneless chicken thighs",
                            "2 cans white beans, drained",
                            "1 cup thawed frozen corn",
                            "1 can diced green chiles",
                            "3 cups chicken broth",
                            "2 teaspoons cumin",
                        ],
                    }
                ],
                steps=[
                    "Put everything in the slow cooker and stir.",
                    "Cover and cook on LOW for 8 hours.",
                    "Shred the chicken with two forks and stir it back in.",
                ],
                notes="Special equipment: 6-quart slow cooker",
                tags=["slow cooker"],
                position=2,
            ),
            Recipe(
                slug="lemon-herb-grilled-chicken",
                name="Lemon Herb Grilled Chicken",
                course="Mains",
                yield_text="Serves 4",
                ingredients=[
                    {
                        "heading": "For the marinade",
                        "items": [
                            "1/3 cup olive oil",
                            "Juice of 2 lemons",
                            "3 cloves garlic, minced",
                            "1 tablespoon dried oregano",
                        ],
                    },
                    {
                        "heading": "For the chicken",
                        "items": ["4 chicken breasts", "Salt and pepper"],
                    },
                ],
                steps=[
                    "Whisk the marinade together and pour it over the chicken in a dish.",
                    "Cover and marinate in the fridge overnight.",
                    "Grill over medium-high heat for 6 minutes per side.",
                ],
                tags=["grill"],
                position=3,
            ),
            Recipe(
                slug="ten-minute-tomato-pasta",
                name="Ten-Minute Tomato Pasta",
                course="Mains",
                description="For a night when nobody planned anything.",
                yield_text="Serves 4",
                ingredients=[
                    {
                        "heading": None,
                        "items": [
                            "1 pound spaghetti",
                            "1 can crushed tomatoes",
                            "2 cloves garlic",
                            "1/4 cup grated parmesan",
                        ],
                    }
                ],
                steps=[
                    "Boil the spaghetti.",
                    "Simmer the garlic and tomatoes for 8 minutes.",
                    "Toss together and top with the parmesan.",
                ],
                tags=["quick", "vegetarian"],
                position=4,
            ),
            Recipe(
                slug="sauteed-green-beans",
                name="Sautéed Green Beans",
                course="Sides",
                yield_text="Serves 4",
                ingredients=[
                    {
                        "heading": None,
                        "items": ["1 pound green beans", "1 tablespoon butter", "1 shallot"],
                    }
                ],
                steps=[
                    "Blanch the beans for 3 minutes, then drain.",
                    "Cook the shallot in the butter until soft, add the beans and toss.",
                ],
                tags=["quick", "vegetarian"],
                position=5,
            ),
            Recipe(
                slug="oatmeal-raisin-cookies",
                name="Oatmeal Raisin Cookies",
                course="Desserts",
                yield_text="Makes 24 cookies",
                ingredients=[
                    {
                        "heading": None,
                        "items": [
                            "1 cup butter, softened",
                            "1 cup brown sugar",
                            "2 eggs",
                            "1 1/2 cups flour",
                            "3 cups rolled oats",
                            "1 cup raisins",
                        ],
                    }
                ],
                steps=[
                    "Cream the butter and sugar, then beat in the eggs.",
                    "Stir in the flour, oats and raisins.",
                    "Chill the dough for 1 hour.",
                    "Bake at 350 degrees for 11 minutes.",
                ],
                tags=["baking"],
                position=6,
            ),
            # Written for one upcoming dinner and not saved to the book, so the
            # Recipes page has a draft to show.
            Recipe(
                slug="grilled-burgers-and-corn-on-the-cob",
                name="Grilled burgers and corn on the cob",
                yield_text="Serves 4",
                ingredients=[
                    {
                        "heading": None,
                        "items": ["1 1/2 pounds ground beef", "4 burger buns", "4 ears corn"],
                    }
                ],
                steps=[
                    "Shape the beef into 4 patties and season them.",
                    "Grill the corn for 10 minutes, turning it often.",
                    "Grill the burgers for 4 minutes a side.",
                ],
                tags=[],
                status="draft",
            ),
        ]
        db.add_all(recipes)
        db.flush()  # The linked dinner below needs its recipe's id
        chili = next(recipe for recipe in recipes if "chili" in recipe.slug)
        burgers = next(recipe for recipe in recipes if recipe.status == "draft")

        meal_plans = [
            # Today: breakfast and dinner for different groups
            MealPlan(
                date=today_date.strftime("%Y-%m-%d"),
                meal_type="Breakfast",
                plan="Brinner",
                notes="Sausages, eggs, and pancakes.",
                attendee_ids=[dad.id, jake.id, emma.id],
                cook_id=dad.id,
            ),
            MealPlan(
                date=today_date.strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Chicken pot pie",
                attendee_ids=[dad.id, jake.id],
                cook_id=dad.id,
            ),
            MealPlan(
                date=today_date.strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Texas Roadhouse",
                attendee_ids=[mom.id, emma.id],
            ),
            # Tomorrow: whole family dinner
            MealPlan(
                date=(today_date + timedelta(days=1)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan="Spaghetti and meatballs with garlic bread",
                cook_id=mom.id,
            ),
            # A dinner from the recipe book
            MealPlan(
                date=(today_date + timedelta(days=2)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan=chili.name,
                recipe_id=chili.id,
                cook_id=mom.id,
            ),
            # Day after: lunch and dinner
            MealPlan(
                date=(today_date + timedelta(days=3)).strftime("%Y-%m-%d"),
                meal_type="Lunch",
                plan="Leftovers",
            ),
            MealPlan(
                date=(today_date + timedelta(days=3)).strftime("%Y-%m-%d"),
                meal_type="Dinner",
                plan=burgers.name,
                recipe_id=burgers.id,
                cook_id=dad.id,
            ),
        ]
        for dp in meal_plans:
            db.add(dp)
        db.flush()
        burgers.origin_meal_plan_id = meal_plans[-1].id

        # Daily Notes. Today and one upcoming day so the Notes page and the
        # dashboard card both have something in them, plus a couple of weeks of
        # past notes so Previous Notes is worth opening.
        #
        # The past notes deliberately do not share a vocabulary: searching
        # "soccer", "Emma", "dentist" or "garage" each has to return a
        # different, non-empty subset, which is what makes the search bar
        # testable against seeded data rather than only against a real family's.
        # Markdown is spread across them for the same reason — bold, italics and
        # both list kinds all appear somewhere.
        note_bodies = {
            0: (
                "Soccer practice at 5 — **pack the soccer bag before school**.\n"
                "\n"
                "- Cleats are in the garage\n"
                "- Shin guards are in the dryer\n"
                "- Water bottle"
            ),
            1: (
                "Late pickup — **Mom has a 4:30 call**, so Dad collects the kids.\n"
                "Jake has chess club until 4:15."
            ),
            2: "Early start — *leave by 7:15* for the dentist.\nJake needs his retainer.",
            3: (
                "Library books are due back.\n\n- Two on the hall table\n- One still in Emma's room"
            ),
            4: "Picture day. *Collared shirts*, and the order form goes in with Jake.",
            6: (
                "Grocery run before the game.\n"
                "Kickoff is at 1, so **leave the house by noon** at the latest."
            ),
            -1: (
                "Emma's science fair board is due Friday.\n"
                "The poster tubes are on the shelf in the **garage**."
            ),
            -2: "Half day at school — pickup moves to *12:30*, not 3:00.",
            -3: "Trash out tonight. Recycling is **every other week** — this week it goes.",
            -4: (
                "Jake's dentist appointment moved to next Tuesday.\n"
                "\n"
                "1. Call the office to confirm\n"
                "2. Ask about the retainer\n"
                "3. Put it on the shared calendar"
            ),
            -5: "Grandma arrives Saturday around noon. **Spare room needs sheets.**",
            -7: (
                "Soccer photos today — *clean uniform*, hair brushed.\n"
                "Order form and check go in Emma's backpack."
            ),
            -8: "Plumber coming between 8 and 10. Someone needs to be home.",
            -10: (
                "Field trip money is due.\n"
                "\n"
                "- Jake: $12 for the aquarium\n"
                "- Emma: $8 for the museum"
            ),
            -12: "Book fair all week. Emma wants the dragon one — **$15 cash**, not card.",
            -14: "Car is in the shop. Carpool with the Hendersons for school runs this week.",
        }
        notes = [
            Note(date=(today_date + timedelta(days=offset)).strftime("%Y-%m-%d"), body=body)
            for offset, body in note_bodies.items()
        ]
        for note in notes:
            db.add(note)

        # Packing Lists: reusable packing lists, put on days. Each item names its
        # owner (or None for Everyone) and its bag by its key in `bag_specs`
        # below (or None for No bag), so both views — who owns what, what goes
        # in each bag — have something to show: Swim at Nana's splits by child
        # into Mom's pool bag, which rides in Dad's car; each child has a
        # Backpack of their own; the beach day is the family's.
        # The first day added is the coming Saturday's swim.
        packing_list_specs = [
            (
                "Swim at Nana's",
                "Saturdays at Nana's pool, a couple of times a month.",
                1,
                [
                    ("Emma", "Pool bag", "Swimsuit", None),
                    ("Emma", "Pool bag", "Goggles", "The blue pair. The green ones leak."),
                    ("Emma", "Pool bag", "Towel", None),
                    ("Emma", None, "Hair ties", None),
                    ("Jake", "Pool bag", "Swimsuit", None),
                    ("Jake", "Pool bag", "Rash guard", None),
                    ("Jake", "Pool bag", "Towel", None),
                    ("Jake", "Car", "Water wings", None),
                    (None, "Pool bag", "Sunscreen", "SPF 50. The bottle is nearly empty."),
                    (None, "Car", "Snacks for the drive", None),
                    (None, "Car", "Water bottles", None),
                    (None, "Pool bag", "Change of clothes", "One for each kid"),
                    (None, "Pool bag", "Wet bag for suits", None),
                ],
            ),
            (
                "School backpacks",
                None,
                1,
                [
                    ("Emma", "Emma's backpack", "Homework folder", None),
                    ("Emma", "Emma's backpack", "Library book", "Due back Friday"),
                    ("Emma", "Emma's backpack", "PE shoes", None),
                    ("Jake", "Jake's backpack", "Lunchbox", None),
                    ("Jake", "Jake's backpack", "Take-home folder", None),
                    ("Jake", None, "Jacket", None),
                ],
            ),
            (
                "Beach day",
                "Lake beach with the kids.",
                0,
                [
                    (None, "Beach tote", "Beach towels", None),
                    (None, "Beach tote", "Sunscreen", None),
                    ("Dad", None, "Umbrella", None),
                    (None, "Beach tote", "Sand toys", None),
                    ("Mom", "Cooler", "Cooler with lunch", "Ice packs are in the garage freezer"),
                ],
            ),
            (
                "Dad's work bag",
                None,
                0,
                [
                    ("Dad", "Work bag", "Laptop and charger", None),
                    ("Dad", "Work bag", "Badge", None),
                    ("Dad", "Work bag", "Headphones", None),
                ],
            ),
            # A week away shows bags inside bags, three deep: the pouch in
            # Emma's toiletries bag, which goes in Dad's suitcase, and items
            # owned by one person in another person's bag.
            (
                "Family vacation",
                "A week at the coast. Pack it the weekend before.",
                2,
                [
                    ("Dad", "Suitcase", "Swim trunks", None),
                    ("Dad", "Suitcase", "Sandals", None),
                    ("Mom", "Suitcase", "Sun hat", None),
                    ("Mom", "Suitcase", "Beach cover-up", None),
                    ("Emma", "Toiletries bag", "Toothbrush", None),
                    ("Jake", "Toiletries bag", "Toothbrush", None),
                    (None, "Toiletries bag", "Toothpaste", None),
                    ("Emma", "Pouch", "Hair ties", None),
                    ("Emma", "Pouch", "Retainer case", "Not on the hotel tray this time"),
                    ("Emma", "Emma's backpack", "Sketchbook", None),
                    ("Jake", "Jake's backpack", "Books", "For the drive"),
                    (None, "Car", "Snacks for the drive", None),
                    (None, None, "Phone chargers", None),
                ],
            ),
        ]
        members_by_name = {m.name: m for m in (mom, dad, emma, jake)}
        # The household's bags, under the key the specs above use: each one's
        # name, owner and the bag it goes in (by key). A bag is unique by name
        # and owner, so Emma and Jake each have a "Backpack". Listed parents
        # first, so a bag's parent exists before it does.
        bag_specs = {
            "Car": ("Car", "Dad", None),
            "Pool bag": ("Pool bag", "Mom", "Car"),
            "Beach tote": ("Beach tote", "Mom", None),
            "Cooler": ("Cooler", None, None),
            "Work bag": ("Work bag", "Dad", None),
            "Emma's backpack": ("Backpack", "Emma", None),
            "Jake's backpack": ("Backpack", "Jake", None),
            "Suitcase": ("Suitcase", "Dad", None),
            "Toiletries bag": ("Toiletries bag", "Emma", "Suitcase"),
            "Pouch": ("Pouch", "Emma", "Toiletries bag"),
        }
        bags: dict[str, PackingListBag] = {}
        for key, (bag_name, owner_name, parent_key) in bag_specs.items():
            bags[key] = PackingListBag(
                name=bag_name,
                owner_id=members_by_name[owner_name].id if owner_name else None,
                parent_bag_id=bags[parent_key].id if parent_key else None,
            )
            db.add(bags[key])
            db.flush()
        packing_list_items: dict[tuple[str, str, str | None], PackingListTemplateItem] = {}
        seeded_packing_lists: dict[str, PackingListTemplate] = {}
        for name, description, timing, entries in packing_list_specs:
            packing_list = PackingListTemplate(
                name=name, description=description, pack_days_before=timing
            )
            db.add(packing_list)
            db.flush()
            seeded_packing_lists[name] = packing_list
            for position, (owner_name, bag_key, item_name, item_note) in enumerate(entries):
                owner = members_by_name[owner_name].id if owner_name else None
                bag = bags[bag_key].id if bag_key else None
                item = PackingListTemplateItem(
                    packing_list_template_id=packing_list.id,
                    owner_id=owner,
                    bag_id=bag,
                    name=item_name,
                    note=item_note,
                    sort_order=position,
                )
                db.add(item)
                db.flush()
                packing_lists_logic.record_item_history(db, item_name, owner, bag)
                db.flush()
                packing_list_items[(name, item_name, owner_name)] = item
        db.flush()

        # The coming Saturday — a week out when today already is one, so the
        # swim is always upcoming with a packing day before it.
        saturday = (5 - today_date.weekday()) % 7 or 7

        def put_on_day(name, offset, label=None, checked=()):
            day = PackingListDay(name=name, date=in_days(offset), label=label)
            db.add(day)
            db.flush()
            db.add(
                PackingListDayTemplate(
                    day_id=day.id, packing_list_template_id=seeded_packing_lists[name].id
                )
            )
            for item_name, owner_name in checked:
                item = packing_list_items[(name, item_name, owner_name)]
                db.add(PackingListDayCheck(day_id=day.id, template_item_id=item.id))
            return day

        nana_items = [(i, o) for o, _, i, _ in packing_list_specs[0][3]]
        work_bag_items = [(i, o) for o, _, i, _ in packing_list_specs[3][3]]
        packing_list_days = [
            put_on_day(
                "Swim at Nana's",
                saturday,
                label="Cousins are coming too",
                checked=[("Swimsuit", "Emma"), ("Goggles", "Emma"), ("Towel", "Emma")],
            ),
            put_on_day("Beach day", 6),
            # Two weeks out: the nested bags, in Coming Up, with nothing
            # packed yet.
            put_on_day("Family vacation", saturday + 14),
            # Tomorrow's box is split across Due Now and Coming Up whatever
            # day the seed runs: Family vacation packs two days ahead, so it is
            # due now, while Beach day packs the day of and is still coming up.
            # Neither template is on tomorrow otherwise (the swim and the
            # concert are on a Saturday, the schedules on weekdays).
            put_on_day("Family vacation", 1),
            put_on_day("Beach day", 1),
            put_on_day("Swim at Nana's", saturday - 14, checked=nana_items),
            put_on_day("Swim at Nana's", saturday - 28, checked=nana_items),
            # The archive needs days with more than one packing list and a list
            # that was not finished: a beach trip the same day as a swim, left
            # half packed; the work bag beside the older swim; and the work bag
            # alone on a weekday, missing the headphones.
            put_on_day(
                "Beach day",
                saturday - 14,
                checked=[("Beach towels", None), ("Sunscreen", None)],
            ),
            put_on_day("Dad's work bag", saturday - 28, checked=work_bag_items),
            put_on_day(
                "Dad's work bag",
                saturday - 10,
                checked=[("Laptop and charger", "Dad"), ("Badge", "Dad")],
            ),
        ]

        # The swim is on the calendar too, as an all-day event on Dad's
        # calendar that brings the swim's packing list. Its link adopts the
        # Saturday day above, label and checks and all, so the demo shows ⚭
        # and "For: Swim at Nana's" there, and the event lists it.
        swim_day = packing_list_days[0]
        swim = Event(
            calendar_id=native_calendars[dad.id].id,
            uid="rally-seed-swim-at-nanas@rally.local",
            title="Swim at Nana's",
            location="Nana's house",
            **resolve_event_times(
                start=swim_day.date, end=swim_day.date, all_day=True, tzid=seed_tz
            ),
        )
        db.add(swim)
        db.flush()
        for member in (dad, emma, jake):
            db.add(EventAttendee(event_id=swim.id, family_member_id=member.id))
        swim_key = packing_lists_logic.list_key("Swim at Nana's")
        db.add(
            EventPackingList(
                event_id=swim.id,
                list_key=swim_key,
                name="Swim at Nana's",
                template_ids=[seeded_packing_lists["Swim at Nana's"].id],
            )
        )
        db.add(
            PackingListDayEvent(
                day_id=swim_day.id,
                event_id=swim.id,
                occurrence_date=swim_day.date,
                list_key=swim_key,
                date=swim_day.date,
            )
        )

        # A one-off on the swim's Saturday: a list with no template behind it,
        # so the demo shows one beside a template's day (which carries ⧉).
        concert = PackingListDay(
            name="Fall concert",
            date=in_days(saturday),
            label="Lawn seats",
            pack_days_before=1,
        )
        db.add(concert)
        db.flush()
        for position, (owner_name, item_name) in enumerate(
            (("Mom", "Tickets"), (None, "Ear plugs"), ("Dad", "Phone charger"), (None, "Ponchos"))
        ):
            owner = members_by_name[owner_name].id if owner_name else None
            db.add(
                PackingListDayItem(
                    day_id=concert.id,
                    owner_id=owner,
                    name=item_name,
                    sort_order=position,
                )
            )
            packing_lists_logic.record_item_history(db, item_name, owner, None)
        packing_list_days.append(concert)

        # The backpack goes every school day, so it is a schedule rather than
        # days added by hand. Its days appear the first time the Packing Lists
        # page is loaded, a week ahead.
        db.add(
            PackingListTemplateSchedule(
                packing_list_template_id=seeded_packing_lists["School backpacks"].id,
                recurrence_type="custom",
                custom_rule={"freq": "weekly", "interval": 1, "weekdays": [0, 1, 2, 3, 4]},
            )
        )
        # Dad's work bag repeats every weekday too, as Daily with weekends
        # skipped rather than a custom weekly rule, so a school day shows two
        # templated lists sharing one day box, and the demo shows both ways of
        # saying "weekdays".
        db.add(
            PackingListTemplateSchedule(
                packing_list_template_id=seeded_packing_lists["Dad's work bag"].id,
                recurrence_type="daily",
                custom_rule={"weekdays_only": True},
            )
        )

        db.commit()
        print("✅ Database seeded with sample data")
        print(f"   - 1 dashboard snapshot for {today}")
        print("   - 4 family members")
        print(f"   - {len(native_calendars)} Rally calendars with {len(events)} events")
        print(f"   - {len(sample_settings)} settings")
        print(f"   - {len(todos)} sample todos")
        print(f"   - {len(recurring_todos)} recurring task templates")
        print(f"   - {len(notes)} daily notes")
        print(f"   - {len(shopping_items)} shopping items across 2 stores")
        print(f"   - {len(history)} shopping history entries")
        print(f"   - {len(recipes)} recipes")
        print(f"   - {len(meal_plans)} upcoming meal plans")
        print(f"   - {len(past_meals)} past meal plans")
        print(f"   - {len(prep_items)} preparedness items across 3 locations")
        print(f"   - {len(medications)} medications with a week of doses")
        print(
            f"   - {len(seeded_packing_lists)} packing lists with {len(packing_list_items)} items,"
            f" on {len(packing_list_days)} days (one a one-off), plus two weekday schedules"
        )

    except Exception as e:
        db.rollback()
        print(f"❌ Error seeding database: {e}")
    finally:
        db.close()


if __name__ == "__main__":
    seed()
