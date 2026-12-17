# Audit log

Rally records every read and every write of its data, from every source — the
web UI, the API, Claude through the MCP server, and the background jobs — in
its own database (`audit_events`). All household data is treated as
sensitive, so reads are logged too. Two things are [recorded in
brief](#recorded-in-brief): a job's repeated reads, and cached calendars.

Open it from the sidebar: **Audit Log**, under Settings.

## What gets recorded

| Event | When |
|---|---|
| `<entity>.create` / `.update` / `.delete` | A row changed. `before`/`after` hold the changed fields only. |
| `<entity>.read` | A request (or job) read rows of a table. One event per table per request, with the ids returned. A job's repeat of a read it already made that day is not recorded again. |
| `http.request` | Every request: method, path, route, status and `result_bytes` (the response's size), plus `result_items` when the route reports how many items it returned (`audit_context.note_result_size()`). A failed or refused request is `failure`/`denied` with the error. |
| `mcp.enabled` / `mcp.disabled` | Someone switched the MCP server on or off. |
| `mcp.connection_authorized` | A household member signed in to an MCP connection from a client for the first time. |
| `connection.created` / `connection.updated` / `connection.revoked` | Someone created, changed (permissions, allowlist, status, name, acts for, calendar) or revoked a connection on the Connections page. Changing who a connection acts for or its calendar records `acts_for` (a name, or `Everyone`) and `calendar_id` in its before/after (#378). Deleting a family member also records one `connection.updated` per connection it changes: `status` `enabled` → `disabled` for each enabled connection they authorized or that acts for them, and `acts_for` → `Everyone` (with `calendar_id` → null when one was set) for each that acts for them. The data layer's `connection.create` / `connection.update` diffs sit beside them, with the token hash redacted. |
| `connection.token_created` / `connection.token_first_used` | A token connection's token was created, or used for the first time. |
| `connection.token_rejected` | A token connection's request carried no token, the wrong one, or an expired one. |
| `mcp.connection_unknown`, `mcp.connection_disabled`, `mcp.connection_revoked`, `mcp.connection_mismatch` | A request named no connection Rally has, a disabled or revoked one (or a token connection whose creator was deleted), or an OAuth connection that belongs to someone else. |
| `mcp.ip_rejected` | A request came from an address not on its connection's allowlist. |
| `mcp.permission_denied` | A tool the connection may not use, or a route that tool may not reach, refused by rally-mcp or by Rally. |
| `mcp.service_auth_failed`, `mcp.identity_unresolved`, `mcp.route_not_allowed`, `mcp.disabled`, `mcp.token_validation_failed` | An MCP request was refused, at Rally or at rally-mcp. |
| `alert.sent` / `alert.failed` / `alert.skipped` | An alert was delivered, or could not be. |
| `audit.export` | The log was exported (format, filters, row count). |
| `audit.compacted` | An old log was [compacted](#compacting-an-old-log), with how many events it held, removed and shortened. |
| `busy.check_availability` / `busy.find_free_slots` | A busy-only tool answered (see [mcp.md](mcp.md#busy-only-tools)). `after.result_size` is how many blocks or slots it returned. |
| `busy.book_appointment` | A booking was requested through a connection. `after.event_id` names the event; the booking itself is also an `event.create` (with `source`, the booking connection). |

Each event also carries who acted (`actor_type`, `actor_id`, `actor_name`),
the `source` (`web`, `api`, `mcp`, `job`), a `request_id` shared by every
event from one request or tool call, and `client_info`: source IP, user agent,
path and method, plus whatever identity could be learned.

### Recorded in brief

Recording these in full grew the log by about 50 MB a day, nearly all of it
repetition:

- **A background job's reads** are recorded the first time each day (UTC) that
  the job gets a given set of rows from a table. The notification loop reads
  the same rows every minute; its repeats add no event, and a read that returns
  different rows does. So the log says which rows a job read on a day, not
  every minute it read them, and a job's write may have no read events beside
  it. Reads by people, the API and MCP are always recorded, every time.
- **Cached external calendars** (`calendar_cache.occurrences`) are rewritten
  whole when a feed changes. Every write still leaves its event, but in place
  of the full list `before` and `after` each hold `count`, `changed_count`,
  `changed` (the occurrences the other side does not have: an added one is only
  in `after`, a removed one only in `before`, an edited one in both) and
  `truncated`, set when more than 50 changed and only the first 50 are kept.

Events written before this rule keep their full form unless someone
[compacts the old log](#compacting-an-old-log).

## Who acted

- **On the tailnet** Rally still has no login; identity is *recorded, not
  enforced*. Rally asks tailscaled who owns the source address (the LocalAPI
  `whois`, through `RALLY_TAILSCALE_SOCKET`) and records the Tailscale login,
  display name, node name and ID, tailnet IP and OS. Behind Tailscale Serve it
  uses the `Tailscale-User-Login` / `Tailscale-User-Name` headers instead, but
  only from `RALLY_TRUSTED_PROXIES`. A family member whose **Sign-in email**
  (Settings → Family Members) matches the login is named on the event. A
  *tagged* node belongs to no user (Tailscale reports `tagged-devices` for all
  of them), so it is recorded by device, as `device:<node name>`.
- **Through MCP** every call is tied to its **connection** (`connection_id`,
  `connection_name`, `auth_method` in `client_info`) and to the household
  member behind it: for an OAuth connection the member who signed in (their
  Cloudflare Access email and JWT subject, and the sign-in's `grant_id`), for a
  token connection the connection itself (`actor_id` `connection:<id>`, its
  name as `actor_name`) on behalf of the member who created the token
  (`authorized_by`). Deleting that member disables the connection and clears
  `authorized_by`, and it can't be enabled again: the household revokes it
  and creates a new token. Deleting a member likewise disables the OAuth
  connections they signed in to first (re-enabled, one binds to whoever signs
  in next), keeps their sign-ins under their email only, and takes them off
  the access-alert list. Also recorded: the client (claude.ai, Claude Desktop,
  Claude Code), the public IP (`CF-Connecting-IP`, believed only from the
  tunnel) and `Cf-Ray`, the tool and its arguments, and the result's size.
  Busy-only calls are recorded the same way, so each booking or availability
  check names the connection, the IP, the tool, its arguments and how much it
  returned.
- **Jobs** (the 4 AM generator, the notification loop, the CLI) are recorded
  under the job's own name.

A request whose identity cannot be resolved is still served on the tailnet,
recorded as `unknown`, and flagged on the Audit Log page.

## Guarantees

- **Nothing writes without being logged.** The hooks live in the data layer
  (SQLAlchemy session events), not in routers, so every session Rally opens is
  audited. A change and its audit row commit together; a change that fails
  still leaves a `failure` event.
- **Append-only.** Database triggers refuse `UPDATE` and `DELETE` on
  `audit_events`, and nothing Rally does while running tries. The one
  exception is [compacting an old log](#compacting-an-old-log), which a person
  runs by hand and which writes a new file rather than editing the log.
- **No secrets.** Passwords, tokens, API keys, Access JWTs, Pushover keys and
  anything named like them are replaced with `[redacted]` before writing,
  including inside JSON values.
- **Retention:** unbounded. Nothing is pruned; [recording repeats in
  brief](#recorded-in-brief) is what keeps the table small.

## Compacting an old log

A log from before [recording in brief](#recorded-in-brief) can hold over a
gigabyte of repeats. `python -m rally.audit.compact SOURCE OUTPUT` writes a new
database in which the old events follow the same two rules:

- a job's read that repeats one it already made that UTC day is **removed**
  (the first is kept);
- a cached calendar's full before/after lists are **cut down** to the
  occurrences that changed, 50 a side at most.

Everything else is carried over as it was: every write, every read by a person,
the API or MCP, every flagged, failed or denied event, and every other table.
The command checks that against the source, along with the schema, the
append-only triggers and SQLite's own integrity check, and deletes the new file
if anything is off. The new log records what was done as an `audit.compacted`
event with the counts. `SOURCE` is never changed.

What was removed exists only in the old file afterwards, so once that file and
any backups of it are gone, it cannot be recovered.

On Unraid, with the paths of the [backup guide](backup.md). Stop Rally first,
or whatever it writes meanwhile is missing from the new file:

```bash
cd /mnt/user/appdata/rally
IMAGE=$(docker inspect rally --format '{{.Image}}')
docker stop rally
docker run --rm --entrypoint python -v "$PWD:/data" "$IMAGE" \
    -m rally.audit.compact /data/rally.db /data/backups/rally-compacted.db
```

Only if it printed its counts and no warning, swap the files and start Rally:

```bash
mv -n rally.db backups/rally-before-compaction.db
mv -n backups/rally-compacted.db rally.db
docker start rally
```

`backups/` is left out of the offsite backup. To undo, stop Rally and move the
old file back; anything written since the swap is lost. Delete the old file
once the Audit Log page and the rest of Rally look right.

## Investigating

The page is a reverse-chronological feed filterable by date range, actor,
source, action, entity, outcome and request. Its URL is the filter, so links
are shareable:

- **Entity history** — "Change history" on any to-do or event opens
  `/audit?entity_type=todos&entity_id=42&include_reads=false`.
- **Request drill-down** — click a request id to see every event from that
  request or tool call. Alerts link straight to it.
- **Export** — CSV or JSON of the current filters (up to 10,000 rows).

Viewing, searching and exporting are audited like any other read.

The API behind the page: `GET /api/audit/events`, `GET /api/audit/facets`,
`GET /api/audit/export?format=csv|json`.

## Alerts

See [mcp.md](mcp.md#alerts): connections created, changed or revoked, first
sign-ins and first token uses, and every denied MCP request (unknown or
disabled connection, IP off the allowlist, token rejected, permission denied)
send a Pushover alert to the people on the alert list.
