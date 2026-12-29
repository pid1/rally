<p align="center"><img src="assets/banner.png" alt="Rally: your family's command center" width="880"></p>

<p align="center">
  <a href="LICENSE"><img alt="license: BSD 3-Clause" src="https://img.shields.io/badge/license-BSD%203--Clause-15191f"></a>
  <a href="https://github.com/pid1/rally/actions/workflows/tests.yml"><img alt="tests" src="https://img.shields.io/github/actions/workflow/status/pid1/rally/tests.yml?branch=main&label=tests&color=15191f"></a>
  <a href="https://github.com/pid1/rally/pkgs/container/rally"><img alt="container: ghcr.io/pid1/rally" src="https://img.shields.io/badge/container-ghcr.io%2Fpid1%2Frally-15191f"></a>
  <a href="docs/mcp.md"><img alt="works with Claude" src="https://img.shields.io/badge/works%20with-Claude-15191f"></a>
</p>

<p align="center">
  <a href="docs/features.md">Tour</a> •
  <a href="docs/installation.md">Install</a> •
  <a href="docs/configuration.md">Configure</a> •
  <a href="docs/mcp.md">Claude (MCP)</a> •
  <a href="docs/audit-log.md">Audit log</a> •
  <a href="docs/development.md">Develop</a>
</p>

<p align="center"><em>One shared plan for the day, on every screen in the house.</em></p>

## What is Rally?

Rally is the family command center you host yourself. It keeps one calendar, one task list, one shopping list, tonight's dinner, the family's recipes, the packing lists and the emergency kit for the whole household. Every morning it turns all of that, plus the weather, into a short plain-language briefing.

It runs on your own hardware, and your family's schedule stays in the house. Ask Claude about your day and it answers from Rally, under your own sign-in, and every call is on the record.

![The Rally dashboard: a morning briefing, the weather, and today's schedule](docs/screenshots/readme-dashboard.png)

## A day with Rally

1. **4 AM.** Rally reads every calendar, the forecast, what's due and what's for dinner, and writes the family's briefing.
2. **Breakfast.** The kitchen display shows it. A note for the day ("bag packed before school") sits between the weather and the schedule.
3. **During the day.** Hand a task to someone and only their phone buzzes. Move the dentist and only the people going hear about it.
4. **On the way home.** "Hey Siri, add milk to Rally." Or ask Claude what's left on the list.
5. **Evening.** Tomorrow's packing lists are already on tomorrow, sorted by who packs what and which bag it goes in.

## What it does

- **Writes the morning briefing** from your calendars, forecast, tasks, dinner and anything overdue, with the AI provider you choose.
- **Shares one calendar** beside Google, iCloud and any ICS feed: color-coded by person, with recurring events and per-occurrence edits.
- **Notifies only the people involved**, by Pushover. Assignees hear about their tasks, attendees about their events.
- **Runs the shopping list**, grouped by shop, autocompleted from what you've bought before, and addable by voice.
- **Plans dinners** and remembers how they went.
- **Keeps your recipes**, searchable by ingredient, with what to start early called out and a link from the meal planner.
- **Packs for you**: templates, bags inside bags, items per person, and lists that ride along with calendar events.
- **Reminds you about medications**: who takes what and when, a push to the right people, and a record of every dose. It never goes to the AI.
- **Tracks the emergency kit**: what's where, what expires when, a daily digest, and a printable go list.
- **Works with Claude** through a remote MCP connector behind Cloudflare Access, so the whole household can use Rally from claude.ai and Claude Code.
- **Can make phone calls for you, if you want it to.** Add the separate [onhold](https://github.com/pid1/onhold) project and Claude can turn a to-do into a call: an AI voice agent rings the office, asks your questions and reports back. It isn't part of Rally, and onhold itself never sees Rally's data.
- **Records everything.** Every read and write, from the web, the API, Claude or a background job, goes in an append-only audit log with who did it.

| | |
|---|---|
| ![Calendar in month view, color-coded by family member](docs/screenshots/readme-calendar.png) | ![Task list with assignees, due dates and recurring tasks](docs/screenshots/readme-tasks.png) |
| ![Shopping list grouped by store](docs/screenshots/readme-shopping.png) | ![Packing list grouped by owner, bags first](docs/screenshots/readme-packing-lists.png) |
| ![Notes: one per day, the week planned out](docs/screenshots/readme-notes.png) | ![Emergency stock by location, with refresh status](docs/screenshots/readme-preparedness.png) |

The full tour, feature by feature: **[docs/features.md](docs/features.md)**.

## Watch the tour

A ten-minute walk through the whole app, recorded against a seeded demo instance.

<video src="https://github.com/user-attachments/assets/5c63ade2-e276-4239-afb2-73626440a270" controls muted playsinline>
  <a href="https://github.com/pid1/rally/releases/download/demo-2026-08-17/rally-demo.mp4"><img src="docs/screenshots/demo-poster.png" alt="Watch the Rally walkthrough"></a>
</video>

You can run the same demo yourself in about a minute: see [docs/development.md](docs/development.md#the-demo-instance).

## Works with Claude

Connect Rally to Claude once, and anyone in the household can ask "what's on today?", "add sunscreen to the beach-day list", "what in the emergency kit expires this month?" or "plan dinners for next week". Claude can do nearly everything you can in Rally. That works from claude.ai on the web, the desktop and mobile apps, voice, and Claude Code. Each person signs in with their own GitHub account through Cloudflare Access. Only the people you list get in, Rally itself never leaves your network, and each call is in the audit log under the person who made it.

<!-- Hidden until docs/screenshots/readme-claude.png exists. Restore the image, then delete this note.
![Claude answering "what's on today?" from Rally, with the Rally connector's tool call shown](docs/screenshots/readme-claude.png)

> [!IMPORTANT]
> **Asset to create: `docs/screenshots/readme-claude.png`.** 1600×1000 PNG of claude.ai (light theme) with the Rally connector enabled. Show a short exchange: "What's on for the family today?", with the expanded Rally tool call (`list_events` and `list_todos`), and Claude's answer listing two or three events and a to-do. Use the seeded demo data (`demo`), never the real household. Crop to the conversation and blur the account name. Delete this callout once it's in.
-->

Setup takes about half an hour and is done once. **[docs/mcp.md](docs/mcp.md)** has the step-by-step guide, troubleshooting, and a prompt you can hand to an agent to do it for you.

### Phone calls, if you want them

Rally doesn't make phone calls, and it doesn't include anything that can. If you want Claude to make calls based on what's in Rally, add **[onhold](https://github.com/pid1/onhold)**, a separate project that runs on Cloudflare's free tier. Then you can say "call the dentist about my cleaning to-do and ask when they have an opening", and Claude reads the to-do from Rally, writes a brief for the call and shows it to you. Nothing dials until you say yes. An ElevenLabs voice agent makes the call, says it's an AI calling on your behalf, and asks your questions. When it hangs up, the report (who answered, each answer, what you need to do next) is waiting for Claude, which can update the to-do.

It's kept out of Rally on purpose. onhold's code has no connection to Rally and never sees the family's data. It knows only what the brief for one call says, and only its owner can use it. Claude, holding both connectors, reads from one and writes to the other. If you want the voice agent to offer times or hold an appointment while it's on the line, you can give it a Rally connection with only the busy-only tools: it sees free and busy times, never what's on the calendar, and anything it books waits on the calendar as pending until someone in the family confirms it. Setup is in [Phone calls with onhold](docs/mcp.md#phone-calls-with-onhold-optional).

## Install

Rally ships as a Docker container:

```bash
docker run -d \
  -p 8000:8000 \
  -v $(pwd)/data:/data \
  --name rally \
  --restart unless-stopped \
  ghcr.io/pid1/rally:latest
```

Open `http://localhost:8000/settings` and add your timezone, your family, an AI provider key and a weather forecast URL. Everything else can wait.

Requirements, upgrades, environment variables and remote access are in **[docs/installation.md](docs/installation.md)**. Backups (scheduled, client-side encrypted, offsite) are in [docs/backup.md](docs/backup.md).

## Who did what

![The Audit Log: a reverse-chronological feed with filters, and a tool call expanded to show who, which client, and what changed](docs/screenshots/readme-audit-log.png)

Rally has no logins, but it still knows who did what. Every read and write is recorded with the person, device or Claude connection behind it, append-only, with secrets redacted. You can filter it, see a request's every effect, follow one to-do's history, or export it. See [docs/audit-log.md](docs/audit-log.md).

## Design principles

- **The house is the boundary.** Self-hosted, on your LAN or tailnet. Nothing leaves except what you send your AI provider, and what Claude asks for on your behalf.
- **No logins, still accountable.** A shared kitchen screen shouldn't need a password. Every action is still attributed and kept.
- **Tell only who it concerns.** Notifications go to the assignee or the attendees, never the whole family.
- **One screen, many sizes.** Phone first, up to a wall display, and grayscale and typographic so it reads on e-ink.
- **Off until you turn it on.** Optional features, the Claude connector included, are switches in Settings that start off.
- **Encouraging, not nagging.** The briefing frames a full day as a good one.

## Documentation

| Guide | What's in it |
|---|---|
| [A tour of Rally](docs/features.md) | Every feature, with screenshots |
| [Installation](docs/installation.md) | Requirements, Docker deployment, upgrades, environment variables |
| [Configuration](docs/configuration.md) | Settings UI, AI providers, weather, calendars, Pushover notifications |
| [Claude (MCP)](docs/mcp.md) | Connecting Claude through Cloudflare Access: setup, tools, alerts, troubleshooting |
| [Audit log](docs/audit-log.md) | Every read and write, who made it, and how to investigate |
| [Voice shortcuts](docs/voice-shortcuts.md) | Adding shopping items with Siri and Apple Shortcuts |
| [Backups](docs/backup.md) | Scheduled, client-side-encrypted offsite backup |
| [Development](docs/development.md) | Local setup, commands, tests, database migrations, the demo instance |
| [Design system](docs/visual-design-system.md) | Typography, spacing, components and how they are enforced |

## Contributing

Pull requests are welcome. Run `check` and the test suite before submitting, as described in [docs/development.md](docs/development.md). If you are an AI agent working in this repository, read **[AGENTS.md](AGENTS.md)** first.

## License

BSD 3-Clause. See [LICENSE](LICENSE).
