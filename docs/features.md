# A tour of Rally

## One briefing, every morning

At 4 AM Rally gathers the day's events, the forecast, the tasks that are due and tonight's dinner, then asks the AI model of your choosing to write the family a short plan in plain language. The page is served from a cache, so the kitchen display never sits waiting on an API.

You can fold in more if you want it: your open shopping list, the packing lists you need to pack this week, anything overdue in your emergency stock, tonight's games for the teams you follow, a STEM idea for the kids. Each one is a toggle in Settings.

## A calendar the whole family shares

Rally holds your family's own events and shows them beside the calendars you already use, whether that's Google, iCloud, or any ICS feed. There are day, week, month and agenda views, color-coded by person, with recurring events and per-occurrence edits (just this Tuesday, or every Tuesday from now on).

Each person can say which of those the calendar should open on, **per device** — the kitchen display and the laptop are the same width and want opposite things. Rally has no logins, so a browser simply says who is using it and remembers its own answers; a shared screen says nobody and keeps the defaults. See [Personal defaults](configuration.md#personal-defaults).

![The Rally calendar in month view, color-coded by family member](screenshots/readme-calendar.png)

When somebody adds, moves or cancels an event, the people on that event get a push notification. The household doesn't. Reminders work the same way: put a lead time on an event and only its attendees hear about it.

## Tasks and shopping

Tasks can belong to a person, carry a due date, and repeat daily, weekly or monthly. Hand one to somebody and their phone gets a push — theirs alone, once, when it becomes theirs. Completed ones stay on the page until midnight, so nobody has to wonder whether the bins went out.

![The Rally task list with assignees, due dates and recurring tasks](screenshots/readme-tasks.png)

The shopping list is built for fast entry. It autocompletes from what the family has bought before, remembers which shop each thing comes from, and groups the list by shop so one trip fits on one screen. You can add to it by voice through Siri: see **[docs/voice-shortcuts.md](voice-shortcuts.md)**.

![The Rally shopping list grouped by store](screenshots/readme-shopping.png)

## A note for the day

Some things aren't a task, an event or a meal — they're a heads-up. *Soccer practice is at 5, so the bag needs packing before school.* Write one note per day, days ahead if you like, and it appears on the dashboard that morning between the weather and the schedule. Days without a note show nothing at all.

Notes take a little formatting — **bold**, *italic* and lists — and the dashboard reads them live, so a note added at breakfast is there on the next refresh rather than tomorrow. Past days move to a searchable archive and stop being editable.

![The Rally notes page: one note per day, with the coming week planned out](screenshots/readme-notes.png)

## Dinner, and the family cookbook

Plan the week's meals days ahead, say who is cooking and who is eating, and rate each one afterwards, so the hits come round again.

Keep your own recipes beside them. The recipe book holds each one in your words, with its ingredients and steps, and finds them by name or by what's in the fridge. Put one on the planner and the meal links back to it. Rally points out what has to start early: the overnight marinade, the eight hours in the slow cooker, the corn to take out of the freezer. That list is yours to edit. Add and change them on the Recipes page, pasting in the ones you already have, or ask Claude to write one. A recipe Claude writes for a single dinner waits with the drafts until you save it to the book.

## Packing lists for the things you pack again and again

Swim at Nana's, a beach day, the school backpacks, Dad's work bag: keep each packing list once as a template and put it on a day whenever you need it. Going on a trip? Give it a list of its own, like *Dad Goes to South Carolina*, that includes the templates you always pack (Dad's overnight bag, his work kit) alongside the things only this trip needs, all on one list. Packing for something that only happens once, like a concert or a day at a theme park? Add a list just for that day, blank or started from a copy of a template. Every item can belong to someone and go in a bag, so you can read any list by who's packing what or by what goes in each bag. Bags can belong to someone too, and go inside other bags (the toiletries bag in the suitcase), so each person's part of the list starts with the bags they need to grab on the way out the door, and you can tick those off as well. Rally remembers what you've packed before so items fill themselves in, with the things you pack most suggested first. Checking things off for Saturday never touches next week's list, and anything you add to a template shows up on every list that includes it. Need something extra just this once, skipping the swimsuit this time, or packing in a different order? Change that list and the template stays as it was. Adding an event to the calendar? Bring its packing lists along right there: they go on the event's first day, move when the event moves, and come off when it's canceled, even one Tuesday of a repeating event. Before a list comes off its day, Rally asks whether to keep it there, so a list somebody added by hand or a schedule made is never lost by accident. A list you pack on a routine, like the school backpack every weekday, can also repeat on its own schedule, and past days stay in a read-only archive, even after you delete the template they came from.

The morning briefing reminds you on the packing day (as many days ahead as each list needs), names who still has what to pack and which bag it goes in, and points out what might need restocking or be hard to find at the last minute, like a nearly empty bottle of sunscreen.

![The Swim at Nana's packing list in Saturday's day box, opened with View more and grouped by owner: each person's bags to grab first, then their items with the bag each goes in, partly packed](screenshots/readme-packing-lists.png)

## Medications, and who has had what

Add what each person takes, with the dose, the times, the days and the last day of a course. A dose is an amount and a unit, like ½ tablet or 7.5 mL. When a dose is due, Rally reminds the people you chose: Dad for his own, both parents for a child's. Mark it **Taken** or **Skip**, and anyone who looks can see it's done. If two parents reach for the same bottle, the second is told it's already been given. If nobody marks it, one more reminder can follow.

**Add Dose** logs anything else: a fever reducer when it's needed, or an extra allergy pill on a bad day, which is kept apart from the regular schedule. A medication can belong to one person, to several (Mom and Dad's pain reliever, the children's own), or to anyone in the house; then Rally asks who took each dose and keeps each person's wait between doses. It asks before logging one too soon. **Edit** on any of today's doses corrects how much was given and when, or sets today's amount before it's taken.

**Manage medications** lists every medication from A to Z, with when each was last taken, a way to log a dose, and **Suspend** for a course that's done. A suspended medication keeps its history and can be resumed if it's needed again. The history keeps every dose as it was given, so *did she finish the course?* has an answer, and a dose that changes later doesn't rewrite the past.

It stays private. Medications never go in the morning briefing or to your AI provider, and a reminder doesn't name the medication unless you ask it to. Rally reminds you and keeps a record. It doesn't check doses or interactions, so follow the label and your doctor or pharmacist.

![The Medications page: today's doses grouped by person, some marked and one due now, each with Edit](screenshots/medications.png)

![Marking a dose, planning tonight's, being asked about one too soon, an extra dose, adding a bottle the children share, logging it from Manage medications, and the history](screenshots/medications-demo.gif)

## Emergency stock

Track what is in the kit, where it lives, and when it needs replacing. A replacement date can be fixed (replace this case on January 1), a rotation (swap the water every six months), or the same months every year (new medicine for the truck every October, after the summer heat). Add the expiration date printed on the package, even if it's only a month, and Rally uses whichever comes first and tells you which one it was. Give a place its own guidance and rules, like "the truck gets hot, so replace its medicine every October", and anything you add there follows them unless you say otherwise. Keep notes on anything: what's in the kit, where it's tucked, who to call. Rally pushes one digest a day covering everything due, keeps mentioning anything overdue in the morning briefing, and prints a go list grouped by location in the order you walk it.

![The Rally preparedness inventory, grouped by location with refresh status](screenshots/readme-preparedness.png)

## On a phone

Every page is built for a phone first and scales up to a wall display. The design is grayscale and typographic, so it also reads well on e-ink. A phone number written into a task, a note or an event is a link: tap it and the phone dials.

<img src="screenshots/readme-mobile.png" alt="Rally on a phone" width="320">

## Getting started

Rally ships as a Docker container:

```bash
docker run -d \
  -p 8000:8000 \
  -v $(pwd)/data:/data \
  --name rally \
  --restart unless-stopped \
  ghcr.io/pid1/rally:latest
```

Open `http://localhost:8000/settings` and fill in your timezone, your family members, an AI provider key and a weather forecast URL. Everything else is optional and can be added later.

Full instructions, including what you need before you start: **[docs/installation.md](installation.md)**.


## Claude

Ask Claude what's on today, add to the shopping list from your phone, or have it plan the week's dinners: the MCP connector gives Claude Rally's tools, under each person's own sign-in, with every call in the [audit log](audit-log.md). See [mcp.md](mcp.md).
