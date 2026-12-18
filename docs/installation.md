# Installation

Rally is a single container with a single volume. It runs on a NAS, a home server, or a spare machine on your LAN.

## Before you start

You need:

- **Docker.**
- **A timezone**, in IANA form, such as `America/Chicago` or `Europe/London`.
- **An AI provider** for the daily briefing: an Anthropic API key, or any OpenAI-compatible endpoint. A local model works; GLM 4.7 Flash is a good fit.
- **A National Weather Service forecast URL** for where you live. It is free and needs no key. The Weather section of the Settings page explains how to find yours.

Optional, and all addable later:

- **Calendar access.** ICS feed URLs, or Google/Apple CalDAV with app-specific passwords. Rally's own calendars need none of this.
- **A Pushover application token**, if you want event reminders and change notices. Each person also needs their own Pushover user key.

## Running it

Every push to `main` publishes an image to the GitHub Container Registry, so there is nothing to build:

```bash
docker run -d \
  -p 8000:8000 \
  -v $(pwd)/data:/data \
  -v $(pwd)/output:/output \
  --name rally \
  --restart unless-stopped \
  ghcr.io/pid1/rally:latest
```

To build it yourself instead:

```bash
docker build -t rally .
docker run -d -p 8000:8000 -v $(pwd)/data:/data --name rally --restart unless-stopped rally
```

Then open `http://<host>:8000/settings` and work down the page. Rally verifies each connection as you save it, so a wrong key or URL fails in front of you rather than at 4 AM.

The container runs database migrations on startup, regenerates the daily summary at 4 AM in your configured timezone, and checks once a minute for reminders that are due.

## Upgrading

Pull the new image and restart the container:

```bash
docker pull ghcr.io/pid1/rally:latest
docker stop rally && docker rm rally
docker run -d -p 8000:8000 -v $(pwd)/data:/data --name rally --restart unless-stopped ghcr.io/pid1/rally:latest
```

Migrations are idempotent and run automatically on startup, so an upgrade needs no manual database step. The container refuses to start if a migration fails. That is deliberate, because a half-migrated database is worse than a stopped one.

## Importing a cookbook

The recipe book starts empty. Recipes come from a Markdown file, with a `#` heading for each course and a `##` heading for each recipe:

```markdown
# Mains

## Slow Cooker White Bean Chili

Ready when you get home. Serves 6.
Tags: slow cooker, easy

**Ingredients**

- 1 1/2 pounds chicken thighs
- 2 cans white beans

_For the topping:_

- 1 cup sour cream

**Instructions**

1. Put everything but the topping in the slow cooker.
2. Cover and cook on LOW for 8 hours.

**Notes**

Freezes well.
```

Only the ingredients and the numbered instructions are required. Copy the file into the container's data volume and import it:

```bash
docker cp recipes.md rally:/data/recipes.md
docker exec rally python -m rally.recipe_import /data/recipes.md
```

It adds the recipes Rally doesn't have, matching them by name, and never deletes one. Then it checks every recipe against the file, word for word, and says what is missing. Run it again whenever the file grows.

| Option | What it does |
|---|---|
| *(none)* | Adds new recipes. One that differs from the file is left as it is in Rally and reported |
| `--update` | Also overwrites the ones that differ with the file's version |
| `--check` | Only compares, and changes no recipe |

The command exits with status 1 if anything differs or is missing. A file with something Rally can't keep, such as an image, a course with no recipes or steps numbered out of order, is refused with the recipe's name, and nothing is written.

Upgrading from a version without the recipe book? Start the new version once before importing, so it updates the database. If Claude is connected, see [Turning it off, revoking, updating](mcp.md#turning-it-off-revoking-updating) for the new tools.

## What lives where

| Path | Contents |
|---|---|
| `/data/rally.db` | Everything: events, tasks, lists, recipes, settings, snapshots |
| `/output` | Generated summary artifacts |

The database holds your API keys and any CalDAV app-specific passwords **in plaintext**. Treat the volume accordingly, and back it up. [backup.md](backup.md) covers a scheduled, client-side-encrypted offsite backup, worked through end to end for Unraid and Cloudflare R2.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `RALLY_ENV` | `development` | Set to `production` in Docker |
| `RALLY_DB_PATH` | Auto-detected from `RALLY_ENV` | Override the database location |
| `RALLY_MCP_SERVICE_TOKEN` | *(unset)* | Shared secret rally-mcp authenticates with. Unset means every MCP request is refused. See [mcp.md](mcp.md) |
| `RALLY_TAILSCALE_SOCKET` | `/var/run/tailscale/tailscaled.sock` | tailscaled's LocalAPI socket, used to put a name on every tailnet request in the [audit log](audit-log.md). Mount it into the container read-only |
| `RALLY_TRUSTED_PROXIES` | `127.0.0.1,::1` | Addresses whose `Tailscale-User-*` headers (Tailscale Serve) are believed |
| `RALLY_PUBLIC_URL` | unset | The `https://` address people reach Rally at, e.g. Tailscale Serve's `https://<machine>.<tailnet>.ts.net`. When set, to-dos, shopping items and events carry a `url` that opens them in Rally (Home Screen widgets link with it). Must be https; anything else is ignored |

Everything else is configured in the Settings UI and stored in the database. See [configuration.md](configuration.md).

## Remote access

Rally has no built-in authentication. Keep it on your LAN, or reach it over a private network such as Tailscale. If you expose it beyond that, put it behind a reverse proxy that terminates HTTPS and handles authentication.

The one exception is the optional MCP server, which lets Claude reach Rally from outside the tailnet through Cloudflare Access without exposing Rally itself. See [mcp.md](mcp.md).
