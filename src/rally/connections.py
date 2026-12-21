"""Pre-created MCP connections: who may connect, how, from where, and to which tools.

A connection (``rally.models.Connection``) is a named client a household
member sets up in advance on the Connections page: "Claude", "Voice assistant".
Every MCP request arrives on one connection's endpoint, ``/mcp/c/<id>``
(or the legacy ``/mcp``), and is checked here, twice: once by rally-mcp when
the request arrives (through ``POST /api/mcp/connections/resolve``), and again
by the audit middleware on every Rally API call the request makes. So a
compromised rally-mcp can still only do what the connection it names allows.

The checks, in order, each a denial that is logged and alerted:

1. the connection exists and is ``enabled`` (not ``disabled`` or ``revoked``);
2. the caller's public IP is in its allowlist (empty means nowhere);
3. its credential: a valid, unexpired bearer token for a ``token``
   connection whose creator still exists (#380), or, for an ``oauth`` one, a
   Cloudflare Access identity that is a household member and, once the
   connection is bound, the same member who first signed in to it;
4. on each API call, that the tool is one the connection may use and the
   route is one that tool may reach (``mcp_policy.call_denial``).

**Tokens** are generated here, shown once, and stored only as
HMAC-SHA256(key, token), the key derived from Rally's service secret
(``RALLY_MCP_SERVICE_TOKEN``) with a fixed label. Rotating that secret
therefore invalidates every token, which is the right failure: it is also
what rally-mcp authenticates with. Comparison is constant-time.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from rally.audit import alerts, identity, mcp_policy, recorder
from rally.audit import context as audit_context
from rally.models import Calendar, Connection, FamilyMember, McpConnection
from rally.utils.timezone import now_utc

LEGACY_ID = "legacy"
LEGACY_PATH = "/mcp"
ENDPOINT_PREFIX = "/mcp/c/"

AUTH_METHODS = ("oauth", "token")
STATUSES = ("enabled", "disabled", "revoked")

PRESETS = {
    "full": "Full access",
    "read_only": "Read-only",
    "busy": "Busy-only",
    "custom": "Custom",
}

# Provider address ranges the Connections page can add to an allowlist in one
# click. Each records where the ranges come from and when they were checked.
IP_PRESETS = {
    "anthropic": {
        "label": "Anthropic (Claude)",
        # Anthropic's published *outbound* ranges: the addresses Claude's MCP
        # connectors call from. Source:
        # https://platform.claude.com/docs/en/api/ip-addresses (checked 2026-11-05).
        "ranges": ["160.79.104.0/21", "153.61.208.0/20"],
        "source": "https://platform.claude.com/docs/en/api/ip-addresses",
        "checked": "2026-11-05",
    },
    "elevenlabs": {
        "label": "ElevenLabs (US)",
        # ElevenLabs' published static egress addresses for US workspaces (the
        # default api.elevenlabs.io), which cover MCP requests, webhooks and
        # tools. Other regions have their own pair on the same page.
        "ranges": ["34.67.146.145/32", "34.59.11.47/32"],
        "source": "https://elevenlabs.io/docs/eleven-api/resources/ip-allowlisting",
        "checked": "2026-11-05",
    },
}

LAST_SEEN_RESOLUTION = timedelta(minutes=1)
TOKEN_PREFIX = "rly_"
_KEY_LABEL = b"rally connection token v1"


# --- Tokens ------------------------------------------------------------------


class TokenKeyMissing(RuntimeError):
    """No service secret to derive the token key from."""


def _token_key() -> bytes:
    secret = identity.service_token()
    if not secret:
        raise TokenKeyMissing("RALLY_MCP_SERVICE_TOKEN is not set")
    return hmac.new(secret.encode(), _KEY_LABEL, hashlib.sha256).digest()


def hash_token(token: str) -> str:
    return hmac.new(_token_key(), token.encode(), hashlib.sha256).hexdigest()


def new_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def token_matches(conn: Connection, presented: str | None) -> bool:
    if not presented or not conn.token_hash:
        return False
    try:
        expected = hash_token(presented)
    except TokenKeyMissing:
        return False
    return hmac.compare_digest(expected, conn.token_hash)


def new_connection_id() -> str:
    return secrets.token_hex(8)


# --- Permissions -------------------------------------------------------------


def preset_tools(preset: str, catalog: dict[str, mcp_policy.ToolInfo]) -> set[str]:
    if preset == "full":
        return set(catalog)
    if preset == "read_only":
        # Household context and allergies are private household data: a
        # read-only connection gets them only by a custom list that names them.
        return {
            n
            for n, t in catalog.items()
            if t.scope.endswith(":read") and t.scope not in mcp_policy.OPT_IN_SCOPES
        }
    if preset == "busy":
        return {n for n, t in catalog.items() if t.scope == mcp_policy.BUSY_SCOPE}
    return set()


def may_use(db: Session, tool: str) -> bool:
    """Whether the current request may see what ``tool`` shows.

    True outside MCP (the Rally UI, jobs). Over MCP, whether the calling
    connection has the tool: Full access has every tool, a custom connection
    its list, and Read-only and Busy-only never have the opt-in household
    tools (``mcp_policy.OPT_IN_SCOPES``). Used to keep allergies and the
    family context out of responses a connection was not given them in.
    """
    ctx = audit_context.current()
    if ctx.source != audit_context.SOURCE_MCP:
        return True
    conn = _acting_connection(db)
    if conn is None:
        return False
    if conn.preset == "full":
        return True
    if conn.preset == "custom":
        return tool in (conn.tools or [])
    return False


def permitted_tools(conn: Connection, catalog: dict[str, mcp_policy.ToolInfo]) -> set[str]:
    """The tool names a connection may use, today.

    A named preset is resolved against the current catalog, so a Full access
    connection gets a tool Rally adds later; ``custom`` is exactly its list.
    """
    if conn.preset == "custom":
        return set(conn.tools or []) & set(catalog)
    return preset_tools(conn.preset, catalog)


# --- IP allowlists -------------------------------------------------------------


def parse_allowlist(entries: list[str]) -> list[str]:
    """Normalized CIDRs; raises ValueError naming the first bad entry."""
    out: list[str] = []
    for raw in entries:
        entry = (raw or "").strip()
        if not entry:
            continue
        try:
            net = ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise ValueError(f"{entry!r} is not an IP address or CIDR range") from exc
        if str(net) not in out:
            out.append(str(net))
    return out


def ip_allowed(allowlist: list[str] | None, client_ip: str | None) -> bool:
    if not allowlist or not client_ip:
        return False
    try:
        addr = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return False
    for entry in allowlist:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


# --- Authorization -------------------------------------------------------------


@dataclass(frozen=True)
class Denial:
    status: int
    action: str
    reason: str
    title: str = "Rally: MCP request denied"


@dataclass
class Authorized:
    connection: Connection
    member: FamilyMember | None


def endpoint_path(conn: Connection) -> str:
    return LEGACY_PATH if conn.legacy else f"{ENDPOINT_PREFIX}{conn.id}"


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def member_by_email(db: Session, email: str | None) -> FamilyMember | None:
    if not email:
        return None
    return (
        db.query(FamilyMember)
        .filter(FamilyMember.email.isnot(None))
        .filter(FamilyMember.email.ilike(email.strip()))
        .first()
    )


def authorize(
    db: Session,
    *,
    connection_id: str | None,
    email: str | None,
    token: str | None,
    client_ip: str | None,
) -> Authorized | Denial:
    """Check a request against its connection. Writes nothing on a denial.

    On success it notes the first use of a token (an event and an alert),
    binds an OAuth connection to the member who first signed in to it, and
    keeps ``last_seen_at`` / ``last_ip`` current (at most once a minute).
    """
    conn_id = connection_id or LEGACY_ID
    conn = db.get(Connection, conn_id)
    if conn is None:
        return Denial(
            403,
            "mcp.connection_unknown",
            f"No connection {conn_id!r} has been set up in Rally"
            if conn_id != LEGACY_ID
            else "The legacy /mcp path has no connection; use a connection's own endpoint",
        )
    if conn.status == "revoked":
        return Denial(403, "mcp.connection_revoked", f"Connection {conn.name!r} was revoked")
    if conn.status != "enabled":
        return Denial(403, "mcp.connection_disabled", f"Connection {conn.name!r} is disabled")
    if not ip_allowed(conn.ip_allowlist, client_ip):
        return Denial(
            403,
            "mcp.ip_rejected",
            f"{client_ip or 'An unknown address'} is not on connection {conn.name!r}'s "
            "IP allowlist",
            title="Rally: MCP connection from an address not allowed",
        )

    now = now_utc()
    if conn.auth_method == "token":
        if not token_matches(conn, token):
            return Denial(
                401,
                "connection.token_rejected",
                f"Missing or invalid token for connection {conn.name!r}",
                title="Rally: connection token rejected",
            )
        if conn.expires_at is not None and _naive(conn.expires_at) <= _naive(now):
            return Denial(
                401,
                "connection.token_rejected",
                f"The token for connection {conn.name!r} has expired",
                title="Rally: connection token rejected",
            )
        member = db.get(FamilyMember, conn.authorized_by) if conn.authorized_by else None
        if member is None:
            # Deleting the creator disables the connection and clears
            # ``authorized_by``, and it can't be re-enabled (#380); this is the
            # second guard, in case one ever is.
            return Denial(
                403,
                "mcp.connection_disabled",
                f"Connection {conn.name!r} can't be used: its creator was deleted",
            )
        if conn.first_used_at is None:
            conn.first_used_at = now
            db.flush()
            recorder.record(
                db,
                commit=False,
                action="connection.token_first_used",
                entity_type="connections",
                entity_id=conn.id,
                after={"connection": conn.name, "client_ip": client_ip},
            )
            alerts.send(
                db,
                title="Rally: connection token used for the first time",
                message=(
                    f"The token for {conn.name!r} was used for the first time.\n"
                    f"IP: {client_ip or 'unknown'}\nTime: {now.isoformat(timespec='seconds')}"
                ),
                request_id=audit_context.current().request_id,
            )
    else:
        if not email:
            return Denial(
                403,
                "mcp.identity_unresolved",
                f"Connection {conn.name!r} needs a Cloudflare Access sign-in",
            )
        member = member_by_email(db, email)
        if member is None:
            return Denial(
                403, "mcp.identity_unresolved", f"No household member has the email {email!r}"
            )
        if not conn.legacy and conn.authorized_by is not None and conn.authorized_by != member.id:
            return Denial(
                403,
                "mcp.connection_mismatch",
                f"Connection {conn.name!r} belongs to another household member",
            )
        if not conn.legacy and conn.authorized_by is None:
            conn.authorized_by = member.id

    stale = conn.last_seen_at is None or _naive(now) - _naive(conn.last_seen_at) >= (
        LAST_SEEN_RESOLUTION
    )
    if stale or conn.last_ip != client_ip:
        conn.last_seen_at = now
        conn.last_ip = client_ip
    db.commit()
    return Authorized(connection=conn, member=member)


def track_grant(
    db: Session,
    *,
    conn: Connection,
    member: FamilyMember,
    grant_id: str | None,
    email: str | None,
    jwt_subject: str | None,
    client: str | None,
    client_ip: str | None,
) -> None:
    """Record one person's OAuth sign-in on a connection; alert on the first."""
    grant_id = grant_id or f"{email}:{jwt_subject}"
    grant = db.get(McpConnection, grant_id)
    now = now_utc()
    if grant is not None:
        stale = _naive(now) - _naive(grant.last_seen_at) >= LAST_SEEN_RESOLUTION
        if stale or grant.last_ip != client_ip or grant.connection_id != conn.id:
            grant.last_seen_at = now
            grant.last_ip = client_ip
            grant.connection_id = conn.id
            db.commit()
        return
    db.add(
        McpConnection(
            id=grant_id,
            family_member_id=member.id,
            email=email,
            jwt_subject=jwt_subject,
            client=client,
            first_ip=client_ip,
            last_ip=client_ip,
            first_seen_at=now,
            last_seen_at=now,
            connection_id=conn.id,
        )
    )
    recorder.record(
        db,
        action="mcp.connection_authorized",
        entity_type="mcp_connections",
        entity_id=grant_id,
        after={
            "member": member.name,
            "email": email,
            "client": client,
            "client_ip": client_ip,
            "connection": conn.name,
            "connection_id": conn.id,
        },
    )
    alerts.send(
        db,
        title="Rally: new MCP connection",
        message=(
            f"{member.name} ({email}) signed in to the MCP connection {conn.name!r}.\n"
            f"Client: {client or 'unknown'}\nIP: {client_ip or 'unknown'}\n"
            f"Time: {now.isoformat(timespec='seconds')}"
        ),
        request_id=audit_context.current().request_id,
    )


def record_denial(db: Session, denial: Denial) -> None:
    """The denied event and its alert, under the current request."""
    ctx = audit_context.current()
    recorder.record(db, action=denial.action, outcome="denied", error=denial.reason)
    alerts.send(
        db,
        title=denial.title,
        message=(
            f"{denial.reason}\nActor: {ctx.actor_id}\n"
            f"Connection: {ctx.connection_name or ctx.client_info.get('connection_id') or '?'}\n"
            f"Client: {ctx.client_info.get('mcp_client') or 'unknown'}\n"
            f"IP: {ctx.client_info.get('client_ip') or ctx.client_info.get('ip')}\n"
            f"Request: {ctx.client_info.get('method')} "
            f"{ctx.client_info.get('upstream_path') or ctx.client_info.get('path')}"
        ),
        request_id=ctx.request_id,
    )


# --- Alerts ------------------------------------------------------------------

CHANGED_TITLE = "Rally: MCP connection changed"


def alert(db: Session, title: str, message: str) -> None:
    """An access alert under the current request. Send it after the commit."""
    alerts.send(db, title=title, message=message, request_id=audit_context.current().request_id)


def alert_changed(db: Session, conn: Connection, lines: list[str]) -> None:
    """``Rally: MCP connection changed``, one sentence per change."""
    alert(db, CHANGED_TITLE, f"Connection {conn.name!r}: " + " ".join(lines))


# --- Who a connection acts for (#378) ---------------------------------------------

EVERYONE = "Everyone"


def request_connection_id() -> str | None:
    """The MCP connection making the current request, or None outside MCP.

    Set by the audit middleware once the connection is authorized, so it has
    already been checked: enabled, allowed from this address, holding the tool.
    """
    ctx = audit_context.current()
    if ctx.source != audit_context.SOURCE_MCP or ctx.actor_type != audit_context.ACTOR_MCP:
        return None
    return ctx.connection_id


def _acting_connection(db: Session) -> Connection | None:
    conn_id = request_connection_id()
    return db.get(Connection, conn_id) if conn_id else None


def member_of(db: Session, conn: Connection) -> FamilyMember | None:
    """The member a connection acts for; None for ``Everyone``."""
    return db.get(FamilyMember, conn.acts_for) if conn.acts_for is not None else None


def acts_for_name(db: Session, conn: Connection) -> str:
    member = member_of(db, conn)
    return member.name if member else EVERYONE


def chosen_calendar(db: Session, conn: Connection) -> Calendar | None:
    """The connection's ``calendar_id``, while it is still a Rally calendar."""
    if conn.calendar_id is None:
        return None
    calendar = db.get(Calendar, conn.calendar_id)
    return calendar if calendar is not None and calendar.cal_type == "native" else None


def acting_member(db: Session) -> FamilyMember | None:
    """The member the MCP connection making this request acts for.

    None outside MCP (the Rally UI) and for a connection that acts for
    ``Everyone``, the legacy ``/mcp`` one included, so every default that
    goes through here leaves those requests exactly as they were.
    """
    conn = _acting_connection(db)
    return member_of(db, conn) if conn is not None else None


def acting_calendar(db: Session) -> Calendar | None:
    """Where a new event or booking goes when the MCP caller named no calendar.

    For a connection that acts for a member: its ``calendar_id`` while that
    calendar still exists and is still theirs, else their lowest-id Rally
    calendar, else a new one for them (flushed, not committed: it is kept
    with the event that needed it). For an ``Everyone`` connection: its
    ``calendar_id`` while it still exists, else None. None outside MCP, so
    the caller falls back to ``_default_native_calendar()`` as before.
    """
    conn = _acting_connection(db)
    if conn is None:
        return None
    chosen = chosen_calendar(db, conn)
    member = member_of(db, conn)
    if member is None:
        return chosen
    if chosen is not None and chosen.family_member_id == member.id:
        return chosen
    owned = (
        db.query(Calendar)
        .filter(Calendar.cal_type == "native", Calendar.family_member_id == member.id)
        .order_by(Calendar.id.asc())
        .first()
    )
    if owned is not None:
        return owned
    calendar = Calendar(
        label=f"{member.name}'s Calendar", url="", family_member_id=member.id, cal_type="native"
    )
    db.add(calendar)
    db.flush()
    return calendar


# --- Deleting a member (#380, #378) ------------------------------------------------


def authorized_by_member(db: Session, member_id: int) -> list[Connection]:
    """Every connection the member authorized that isn't revoked."""
    return (
        db.query(Connection)
        .filter(Connection.authorized_by == member_id, Connection.status != "revoked")
        .order_by(Connection.created_at, Connection.id)
        .all()
    )


@dataclass
class MemberChange:
    """A connection deleting a member changed, and the alert's sentences."""

    connection: Connection
    lines: list[str]


def clear_member(db: Session, member: FamilyMember) -> list[MemberChange]:
    """Take a member being deleted off every connection and sign-in. Does not commit.

    A connection left pointing at them would name nobody: a token would keep
    working on behalf of no one, an OAuth connection would refuse every
    sign-in while reading as unbound, and one that acted for them would put
    its events and tasks on nobody. (Before #379 a member added later could
    also take the id, and the connections with it.) So:

    - each enabled connection the member authorized is disabled, and every
      connection they authorized loses ``authorized_by`` (#380). A disabled
      OAuth connection can be re-enabled and binds to whoever signs in first;
      a token one can't be (``PUT /api/connections/{id}`` refuses);
    - each connection that acts for them (#378) is disabled, acts for
      ``Everyone`` and loses its ``calendar_id``, so someone has to review it
      and enable it again;
    - their sign-ins lose ``family_member_id`` (each keeps its email).

    A connection both authorized by and acting for them is disabled once and
    gets one ``connection.updated`` event, with every field that changed.
    Returns each non-revoked connection whose status or ``acts_for`` changed,
    for ``alert_member_deleted`` once the delete is committed.
    """
    changes: list[MemberChange] = []
    rows = (
        db.query(Connection)
        .filter((Connection.authorized_by == member.id) | (Connection.acts_for == member.id))
        .order_by(Connection.created_at, Connection.id)
        .all()
    )
    for conn in rows:
        before: dict = {}
        after: dict = {}
        authorized = conn.authorized_by == member.id
        acted_for = conn.acts_for == member.id
        if conn.status == "enabled":
            before["status"], after["status"] = "enabled", "disabled"
            conn.status = "disabled"
        if acted_for:
            before["acts_for"], after["acts_for"] = member.name, EVERYONE
            conn.acts_for = None
            if conn.calendar_id is not None:
                before["calendar_id"], after["calendar_id"] = conn.calendar_id, None
                conn.calendar_id = None
        if authorized:
            conn.authorized_by = None
        if not after:
            continue
        db.flush()
        recorder.record(
            db,
            commit=False,
            action="connection.updated",
            entity_type="connections",
            entity_id=conn.id,
            before=before,
            after=after,
        )
        if conn.status == "revoked":
            continue
        lines = []
        if "status" in after:
            lines.append(f"Now {conn.status}.")
        if acted_for:
            lines.append(f"Acts for: {member.name} -> {EVERYONE}.")
        role = (
            "who set it up and who it acted for"
            if authorized and acted_for
            else "who it acted for"
            if acted_for
            else "who set it up"
        )
        lines.append(f"{member.name}, {role}, was deleted.")
        changes.append(MemberChange(connection=conn, lines=lines))
    db.query(McpConnection).filter(McpConnection.family_member_id == member.id).update(
        {McpConnection.family_member_id: None}, synchronize_session=False
    )
    db.flush()
    return changes


def alert_member_deleted(db: Session, changes: list[MemberChange]) -> None:
    """One ``Rally: MCP connection changed`` per connection ``clear_member`` changed."""
    for change in changes:
        alert_changed(db, change.connection, change.lines)


def describe(db: Session, conn: Connection, catalog: dict[str, mcp_policy.ToolInfo]) -> dict:
    """What rally-mcp needs to serve a connection: its tools and their scopes,
    and who it acts for and on which calendar (#378)."""
    tools = sorted(permitted_tools(conn, catalog))
    return {
        "id": conn.id,
        "name": conn.name,
        "auth_method": conn.auth_method,
        "legacy": conn.legacy,
        "tools": tools,
        "scopes": sorted({catalog[t].scope for t in tools}),
        **acts_for_view(db, conn),
    }


def acts_for_view(db: Session, conn: Connection) -> dict:
    """``acts_for`` (name, ``Everyone`` for NULL) and its id, and the chosen
    calendar's id and label (None for the default, or once it is deleted)."""
    member = member_of(db, conn)
    calendar = chosen_calendar(db, conn)
    return {
        "acts_for": member.name if member else EVERYONE,
        "acts_for_id": member.id if member else None,
        "calendar_id": calendar.id if calendar else None,
        "calendar": calendar.label if calendar else None,
    }
