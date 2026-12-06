"""The registry of MCP servers the owner added, their tools and their calls (AD-29 5.2.1 to 5.2.4).

Storage is the three tables of migration 033. The registry never starts a program and never does
network or process I/O inside a transaction: `service` runs the program first, then hands the
`Discovery` here to be recorded. It holds the rules for the tool states:

- a tool found at `add` is `off`, or `refused` when the read gate says no;
- a tool that the server lists with a different descriptor hash than the pinned one becomes
  `changed` (off) and keeps the old descriptor pinned beside the new one, until the owner reviews;
- a tool the server no longer lists is `gone`;
- only the owner turns a tool `on`, one at a time, with their own "use it for" words, and only if
  the pinned descriptor passes the read gate again.

Erasure (`forget`) deletes the rows (the foreign keys and a trigger of the migration also erase
stored replies that cited a call), the server's keyring secrets and its folder, and refuses a
folder outside `<data dir>/mcp/`.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pa.core.ids import new_id
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, opt_from_text, to_text
from pa.db.store import Store
from pa.mcp_client.gate import (
    GateResult,
    descriptor_hash,
    descriptor_json,
    gate_all,
    gate_descriptor,
    sanitise,
    tool_key,
)
from pa.mcp_client.launch import LaunchPlan, check_server_name
from pa.ops.secrets import SecretStore

if TYPE_CHECKING:  # annotations only: the runner pulls in the MCP libraries
    from pa.mcp_client.runner import Discovery

__all__ = [
    "MCP_DIR",
    "ForgetReport",
    "McpRegistry",
    "ReviewItem",
    "ServerRecord",
    "ToolRecord",
    "erase_folder",
    "secret_key",
    "server_folder",
]

MCP_DIR = "mcp"
LABEL_MAX = 120
MAX_TOOLS = 64
MAX_ARGS_CHARS = 8000
MAX_ENV_CHARS = 4000
CALL_OUTCOMES = frozenset({"answered", "error", "timeout", "refused", "too_large"})


@dataclass(frozen=True, slots=True)
class ServerRecord:
    name: str
    program: str
    args: tuple[str, ...]
    program_sha256: str
    script_path: str | None
    script_sha256: str | None
    env: Mapping[str, str]
    secret_env: tuple[str, ...]
    protocol_version: str | None
    server_name: str | None
    server_version: str | None
    state: str  # ready | changed
    enabled: bool
    added_at: datetime
    off_since: datetime | None
    last_start_at: datetime | None
    last_start_ms: int | None


@dataclass(frozen=True, slots=True)
class ToolRecord:
    server: str
    name: str
    descriptor_hash: str
    state: str  # off | on | changed | refused | gone
    looks_like: str  # reads | changes
    refusal: str | None
    refusal_token: str | None
    hint_missing: bool
    label: str | None
    descriptor: Mapping[str, Any]
    enabled_at: datetime | None
    pending_hash: str | None
    pending: Mapping[str, Any] | None

    @property
    def description(self) -> str:
        return sanitise(str(self.descriptor.get("description") or ""), 400)


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """One tool whose descriptor changed: the owner sees both texts."""

    tool: str
    before: str
    after: str


@dataclass(frozen=True, slots=True)
class ForgetReport:
    calls: int
    replies: int


def secret_key(server: str, env_name: str) -> str:
    """The keyring name of one of a server's secrets."""
    return f"{MCP_DIR}/{server}/{env_name}"


def server_folder(data_dir: Path, name: str) -> Path:
    """The server's own working folder, `<data dir>/mcp/<name>/`."""
    if not check_server_name(name):
        raise PaError(ErrorCategory.INVALID_INPUT, "not a valid server name")
    return data_dir / MCP_DIR / name


def ensure_folder(folder: Path) -> Path:
    """Create the folder owner-only (POSIX; Windows inherits the data directory's ACL)."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        folder.parent.chmod(0o700)
        folder.chmod(0o700)
    return folder


def erase_folder(folder: Path, data_dir: Path) -> bool:
    """Delete a server's folder, only when it is a direct child of `<data dir>/mcp/`. A link in
    its place is unlinked, never followed. True when something was removed."""
    root = (data_dir / MCP_DIR).resolve()
    if folder.parent.resolve() != root or folder.name in {"", ".", ".."}:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "refusing to erase a folder outside the MCP folder"
        )
    if folder.is_symlink():
        folder.unlink()
        return True
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    return True


@contextmanager
def _typed() -> Iterator[None]:
    """A value the tables refuse (too long, malformed) is a typed refusal, not a raw error."""
    try:
        yield
    except sqlite3.IntegrityError:
        raise PaError(ErrorCategory.INVALID_INPUT, "the server's data cannot be stored") from None


def _check_listing(discovery: Discovery) -> None:
    """A typed refusal, never a raw error, for a tool list that cannot be stored."""
    if len(discovery.tools) > MAX_TOOLS:
        raise PaError(ErrorCategory.INVALID_INPUT, "the server lists too many tools")


def _tool(row: sqlite3.Row) -> ToolRecord:
    return ToolRecord(
        server=row["server"],
        name=row["name"],
        descriptor_hash=row["descriptor_hash"],
        state=row["state"],
        looks_like=row["looks_like"],
        refusal=row["refusal"],
        refusal_token=row["refusal_token"],
        hint_missing=bool(row["hint_missing"]),
        label=row["label"],
        descriptor=json.loads(row["descriptor_json"]),
        enabled_at=opt_from_text(row["enabled_at"]),
        pending_hash=row["pending_hash"],
        pending=None if row["pending_json"] is None else json.loads(row["pending_json"]),
    )


def _server(row: sqlite3.Row) -> ServerRecord:
    return ServerRecord(
        name=row["name"],
        program=row["program"],
        args=tuple(json.loads(row["args_json"])),
        program_sha256=row["program_sha256"],
        script_path=row["script_path"],
        script_sha256=row["script_sha256"],
        env=json.loads(row["env_json"]),
        secret_env=tuple(json.loads(row["secret_env_json"])),
        protocol_version=row["protocol_version"],
        server_name=row["server_name"],
        server_version=row["server_version"],
        state=row["state"],
        enabled=bool(row["enabled"]),
        added_at=from_text(row["added_at"]),
        off_since=opt_from_text(row["off_since"]),
        last_start_at=opt_from_text(row["last_start_at"]),
        last_start_ms=row["last_start_ms"],
    )


def _stored_descriptor(descriptor: Mapping[str, Any], gated: GateResult) -> str:
    """The canonical JSON to pin. A descriptor the gate called too large is not stored whole (the
    column is capped at 8 KB): its name is enough, since a refused tool is never shown or run."""
    if gated.refusal in {"too_large", "bad_name"}:
        return json.dumps({"name": tool_key(descriptor)})
    return descriptor_json(descriptor)


def _insert_tool(
    conn: sqlite3.Connection,
    owner: str,
    server: str,
    descriptor: Mapping[str, Any],
    gated: GateResult,
) -> None:
    name = tool_key(descriptor)
    conn.execute(
        "INSERT INTO mcp_tools (owner_id, server, name, descriptor_hash, state, looks_like,"
        " refusal, refusal_token, hint_missing, descriptor_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            owner,
            server,
            name,
            descriptor_hash(descriptor),
            "off" if gated.allowed else "refused",
            gated.looks_like,
            gated.refusal,
            gated.token,
            int(gated.hint_missing),
            _stored_descriptor(descriptor, gated),
        ),
    )


class McpRegistry:
    def __init__(self, store: Store) -> None:
        self._store = store

    # --- reads --------------------------------------------------------------------------------

    def get(self, ctx: TrustedContext, name: str) -> ServerRecord | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM mcp_servers WHERE owner_id=? AND name=?", (ctx.owner_id, name)
            ).fetchone()
        return None if row is None else _server(row)

    def servers(self, ctx: TrustedContext) -> tuple[ServerRecord, ...]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM mcp_servers WHERE owner_id=? ORDER BY added_at, name",
                (ctx.owner_id,),
            ).fetchall()
        return tuple(_server(r) for r in rows)

    def tools(self, ctx: TrustedContext, server: str) -> tuple[ToolRecord, ...]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM mcp_tools WHERE owner_id=? AND server=? ORDER BY name",
                (ctx.owner_id, server),
            ).fetchall()
        return tuple(_tool(r) for r in rows)

    def tool(self, ctx: TrustedContext, server: str, name: str) -> ToolRecord | None:
        return next((t for t in self.tools(ctx, server) if t.name == name), None)

    def calls_since(self, ctx: TrustedContext, since: datetime, server: str | None = None) -> int:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM mcp_calls WHERE owner_id=? AND at>=?"
                " AND (? IS NULL OR server=?)",
                (ctx.owner_id, to_text(since), server, server),
            ).fetchone()
        return int(row[0])

    def calls_last_hour(self, ctx: TrustedContext, now: datetime) -> int:
        """Calls of every server in the last hour: the 30-an-hour limit counts them all."""
        return self.calls_since(ctx, now - timedelta(hours=1))

    def counts(self, ctx: TrustedContext, name: str) -> tuple[int, int]:
        """(call records, stored replies that cited one of the server's calls), for the forget
        card. Replies are matched by the exact prefix `mcp_call:<name>:`."""
        prefix = f"mcp_call:{name}:"
        with self._store.db.reader() as conn:
            calls = conn.execute(
                "SELECT COUNT(*) FROM mcp_calls WHERE owner_id=? AND server=?", (ctx.owner_id, name)
            ).fetchone()[0]
            replies = conn.execute(
                "SELECT COUNT(*) FROM conversation_turns t WHERE t.owner_id=?"
                " AND t.role='assistant'"
                " AND t.cited_json IS NOT NULL AND EXISTS (SELECT 1 FROM json_each(t.cited_json) j"
                " WHERE substr(j.value, 1, ?)=?)",
                (ctx.owner_id, len(prefix), prefix),
            ).fetchone()[0]
        return int(calls), int(replies)

    # --- adding -------------------------------------------------------------------------------

    def add(
        self,
        ctx: TrustedContext,
        name: str,
        plan: LaunchPlan,
        *,
        env: Mapping[str, str],
        secret_env: Sequence[str],
        discovery: Discovery,
        now: datetime,
    ) -> ServerRecord:
        """Record a confirmed server and the tools it listed, every one off (or refused). The
        duplicate check runs in the write transaction."""
        if not check_server_name(name):
            raise PaError(ErrorCategory.INVALID_INPUT, "not a valid server name")
        _check_listing(discovery)
        args_text = json.dumps(list(plan.args))
        if len(args_text) > MAX_ARGS_CHARS or len(json.dumps(dict(env))) > MAX_ENV_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "the arguments or environment are too long")
        gated = gate_all(discovery.tools)
        with _typed(), self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, to_text(now)),
            )
            if conn.execute(
                "SELECT 1 FROM mcp_servers WHERE owner_id=? AND name=?", (ctx.owner_id, name)
            ).fetchone():
                raise PaError(ErrorCategory.AMBIGUOUS, "a server with that name already exists")
            conn.execute(
                "INSERT INTO mcp_servers (owner_id, name, transport, program, args_json,"
                " program_sha256, script_path, script_sha256, env_json, secret_env_json,"
                " protocol_version, server_name, server_version, added_at, last_start_at,"
                " last_start_ms) VALUES (?,?,'stdio',?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ctx.owner_id,
                    name,
                    plan.program,
                    args_text,
                    plan.program_sha256,
                    plan.script_path,
                    plan.script_sha256,
                    json.dumps(dict(env), sort_keys=True),
                    json.dumps(list(secret_env)),
                    discovery.protocol_version,
                    discovery.server_name,
                    discovery.server_version,
                    to_text(now),
                    to_text(now),
                    discovery.started_ms,
                ),
            )
            seen: set[str] = set()
            for descriptor in discovery.tools:
                key = tool_key(descriptor)
                if key in seen:  # a server that lists one name twice keeps its first row
                    continue
                seen.add(key)
                _insert_tool(conn, ctx.owner_id, name, descriptor, gated[tool_key(descriptor)])
        record = self.get(ctx, name)
        if record is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no such server")
        return record

    # --- discovery at a later start ------------------------------------------------------------

    def apply_discovery(
        self, ctx: TrustedContext, name: str, discovery: Discovery, now: datetime
    ) -> tuple[ReviewItem, ...]:
        """Compare what the server lists now with the pinned tools. A new tool is `off` (or
        `refused`); a changed one is `changed` and off until reviewed; one the server no longer
        lists is `gone`. Returns the tools whose descriptor changed."""
        _check_listing(discovery)
        listed = {tool_key(d): d for d in discovery.tools}
        gated = gate_all(discovery.tools)
        changed: list[ReviewItem] = []
        with _typed(), self._store.writer.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM mcp_tools WHERE owner_id=? AND server=?", (ctx.owner_id, name)
            ).fetchall()
            known = {r["name"]: r for r in rows}
            for key, descriptor in listed.items():
                result = gated[tool_key(descriptor)]
                fresh = descriptor_hash(descriptor)
                row = known.get(key)
                if row is None:
                    _insert_tool(conn, ctx.owner_id, name, descriptor, result)
                    continue
                if row["state"] in {"gone", "refused"} and row["descriptor_hash"] == fresh:
                    # Back again, unchanged (or no longer a duplicate): off, or refused again,
                    # never on by itself.
                    conn.execute(
                        "UPDATE mcp_tools SET state=?, refusal=?, refusal_token=?, enabled_at=NULL"
                        " WHERE owner_id=? AND server=? AND name=?",
                        (
                            "off" if result.allowed else "refused",
                            result.refusal,
                            result.token,
                            ctx.owner_id,
                            name,
                            key,
                        ),
                    )
                    continue
                if not result.allowed and row["state"] in {"on", "off", "changed"}:
                    # Unchanged text, but the gate now refuses it (a second tool took its name):
                    # it must not stay callable or reviewable. A hash match is not a pass.
                    conn.execute(
                        "UPDATE mcp_tools SET state='refused', refusal=?, refusal_token=?,"
                        " enabled_at=NULL, pending_hash=NULL, pending_json=NULL"
                        " WHERE owner_id=? AND server=? AND name=?",
                        (result.refusal, result.token, ctx.owner_id, name, key),
                    )
                    continue
                if row["descriptor_hash"] == fresh or row["pending_hash"] == fresh:
                    continue
                if row["state"] in {"on", "off", "changed", "gone"}:
                    before = json.loads(row["descriptor_json"])
                    conn.execute(
                        "UPDATE mcp_tools SET state='changed', pending_hash=?, pending_json=?,"
                        " enabled_at=NULL WHERE owner_id=? AND server=? AND name=?",
                        (fresh, _stored_descriptor(descriptor, result), ctx.owner_id, name, key),
                    )
                    changed.append(
                        ReviewItem(
                            key,
                            sanitise(str(before.get("description") or ""), 400),
                            sanitise(str(descriptor.get("description") or ""), 400),
                        )
                    )
                else:  # refused before: the owner approved nothing, so pin what is listed now
                    conn.execute(
                        "DELETE FROM mcp_tools WHERE owner_id=? AND server=? AND name=?",
                        (ctx.owner_id, name, key),
                    )
                    _insert_tool(conn, ctx.owner_id, name, descriptor, result)
            for key, row in known.items():
                if key not in listed and row["state"] != "gone":
                    conn.execute(
                        "UPDATE mcp_tools SET state='gone', refusal=NULL, refusal_token=NULL,"
                        " enabled_at=NULL, pending_hash=NULL, pending_json=NULL"
                        " WHERE owner_id=? AND server=? AND name=?",
                        (ctx.owner_id, name, key),
                    )
            conn.execute(
                "UPDATE mcp_servers SET protocol_version=?, server_name=?, server_version=?,"
                " last_start_at=?, last_start_ms=? WHERE owner_id=? AND name=?",
                (
                    discovery.protocol_version,
                    discovery.server_name,
                    discovery.server_version,
                    to_text(now),
                    discovery.started_ms,
                    ctx.owner_id,
                    name,
                ),
            )
        return tuple(changed)

    def resolve_change(
        self,
        ctx: TrustedContext,
        server: str,
        tool: str,
        *,
        accept: bool,
        label: str | None,
        now: datetime,
    ) -> ToolRecord:
        """The owner's answer to a review. The new descriptor is pinned either way (they have
        seen it); on a yes the tool is gated again and, if it passes, turned on with `label`. On a
        no it stays off."""
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM mcp_tools WHERE owner_id=? AND server=? AND name=?",
                (ctx.owner_id, server, tool),
            ).fetchone()
            if row is None or row["state"] != "changed" or row["pending_json"] is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "that tool has nothing to review")
            pending = json.loads(row["pending_json"])
            siblings = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM mcp_tools WHERE owner_id=? AND server=? AND state<>'gone'",
                    (ctx.owner_id, server),
                )
            ]
            if sum(1 for s in siblings if s.casefold() == tool.casefold()) > 1:
                result = gate_descriptor(pending)
                if result.allowed:
                    result = GateResult(refusal="duplicate_name", hint_missing=result.hint_missing)
            else:
                result = gate_descriptor(pending)
            state = "off" if result.allowed else "refused"
            stored = _stored_descriptor(pending, result)
            use = accept and result.allowed
            kept = _clean_label(label) if use else None
            if use and kept is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "say in a few words when to use it")
            conn.execute(
                "UPDATE mcp_tools SET descriptor_hash=?, descriptor_json=?, pending_hash=NULL,"
                " pending_json=NULL, state=?, looks_like=?, refusal=?, refusal_token=?,"
                " hint_missing=?, label=?, enabled_at=? WHERE owner_id=? AND server=? AND name=?",
                (
                    row["pending_hash"],
                    stored,
                    "on" if use else state,
                    result.looks_like,
                    result.refusal,
                    result.token,
                    int(result.hint_missing),
                    kept if use else row["label"],
                    to_text(now) if use else None,
                    ctx.owner_id,
                    server,
                    tool,
                ),
            )
        found = self.tool(ctx, server, tool)
        if found is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no such tool")
        return found

    # --- the owner's switches -----------------------------------------------------------------

    def enable_tool(
        self, ctx: TrustedContext, server: str, tool: str, label: str, now: datetime
    ) -> ToolRecord:
        """Turn one tool on. It must be `off` (not changed, refused or gone), the server must be
        unchanged, and the pinned descriptor must pass the read gate once more. `label` is the
        owner's own words; they, not the program's text, are what the model will see."""
        words = _clean_label(label)
        if words is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "say in a few words when to use it")
        with self._store.writer.transaction() as conn:
            srv = conn.execute(
                "SELECT state FROM mcp_servers WHERE owner_id=? AND name=?", (ctx.owner_id, server)
            ).fetchone()
            row = conn.execute(
                "SELECT * FROM mcp_tools WHERE owner_id=? AND server=? AND name=?",
                (ctx.owner_id, server, tool),
            ).fetchone()
            if srv is None or row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "no such server or tool")
            if srv["state"] != "ready" or row["state"] != "off":
                raise PaError(ErrorCategory.PERMISSION_DENIED, "that tool cannot be turned on now")
            if not gate_descriptor(json.loads(row["descriptor_json"])).allowed:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "the read gate refuses that tool")
            conn.execute(
                "UPDATE mcp_tools SET state='on', label=?, enabled_at=? WHERE owner_id=?"
                " AND server=? AND name=?",
                (words, to_text(now), ctx.owner_id, server, tool),
            )
        found = self.tool(ctx, server, tool)
        if found is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no such tool")
        return found

    def disable_tool(self, ctx: TrustedContext, server: str, tool: str) -> bool:
        """Turn one tool off. True when it was on."""
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT state FROM mcp_tools WHERE owner_id=? AND server=? AND name=?",
                (ctx.owner_id, server, tool),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "no such server or tool")
            if row["state"] != "on":
                return False
            conn.execute(
                "UPDATE mcp_tools SET state='off', enabled_at=NULL WHERE owner_id=? AND server=?"
                " AND name=?",
                (ctx.owner_id, server, tool),
            )
        return True

    def set_enabled(self, ctx: TrustedContext, server: str, enabled: bool, now: datetime) -> bool:
        """`john mcp off|on`: stop (or resume) using every tool of a server without forgetting
        which were on. True when the setting changed."""
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT enabled FROM mcp_servers WHERE owner_id=? AND name=?",
                (ctx.owner_id, server),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "no such server")
            if bool(row["enabled"]) == enabled:
                return False
            conn.execute(
                "UPDATE mcp_servers SET enabled=?, off_since=? WHERE owner_id=? AND name=?",
                (int(enabled), None if enabled else to_text(now), ctx.owner_id, server),
            )
        return True

    # --- pins ---------------------------------------------------------------------------------

    def mark_changed(self, ctx: TrustedContext, server: str) -> None:
        """The program or its script is a different file now: nothing starts until review."""
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE mcp_servers SET state='changed' WHERE owner_id=? AND name=?",
                (ctx.owner_id, server),
            )

    def repin(
        self,
        ctx: TrustedContext,
        server: str,
        plan: LaunchPlan,
        discovery: Discovery,
        now: datetime,
    ) -> tuple[ReviewItem, ...]:
        """After the owner agreed to start the new program: pin its hashes, set the server ready
        and record what it lists. Every tool is off (or `changed`) until the owner says yes."""
        with self._store.writer.transaction() as conn:
            conn.execute(
                "UPDATE mcp_servers SET state='ready', program=?, args_json=?, program_sha256=?,"
                " script_path=?, script_sha256=? WHERE owner_id=? AND name=?",
                (
                    plan.program,
                    json.dumps(list(plan.args)),
                    plan.program_sha256,
                    plan.script_path,
                    plan.script_sha256,
                    ctx.owner_id,
                    server,
                ),
            )
            # Whatever was on stays off: the program is not the one the owner trusted.
            conn.execute(
                "UPDATE mcp_tools SET state='off', enabled_at=NULL WHERE owner_id=? AND server=?"
                " AND state='on'",
                (ctx.owner_id, server),
            )
        return self.apply_discovery(ctx, server, discovery, now)

    # --- calls --------------------------------------------------------------------------------

    def record_call(
        self,
        ctx: TrustedContext,
        server: str,
        tool: str,
        *,
        at: datetime,
        outcome: str,
        duration_ms: int,
        size: int,
        output_sha256: str | None,
        args_sha256: str,
    ) -> str:
        """One content-free record: the SHA-256 of the arguments and of the output, never either."""
        if outcome not in CALL_OUTCOMES:
            raise PaError(ErrorCategory.INVALID_INPUT, "not a call outcome")
        call_id = new_id("mcpcall")
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO mcp_calls (owner_id, call_id, server, tool, at, outcome, duration_ms,"
                " bytes, output_sha256, args_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    ctx.owner_id,
                    call_id,
                    server,
                    tool[:64],
                    to_text(at),
                    outcome,
                    max(0, duration_ms),
                    max(0, size),
                    output_sha256,
                    args_sha256,
                ),
            )
        return call_id

    # --- erasure ------------------------------------------------------------------------------

    def forget(
        self,
        ctx: TrustedContext,
        name: str,
        *,
        data_dir: Path,
        secrets: SecretStore | None,
    ) -> ForgetReport:
        """Erase a server: its rows (and, by the migration's trigger, the stored replies that cited
        its calls), its keyring secrets and its folder. A folder outside `<data dir>/mcp/` is
        refused before anything is deleted."""
        record = self.get(ctx, name)
        if record is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no such server")
        folder = server_folder(data_dir, name)
        erase_target_ok = folder.parent.resolve() == (data_dir / MCP_DIR).resolve()
        if not erase_target_ok:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "refusing to erase a folder outside the MCP folder"
            )
        if record.secret_env and secrets is None:
            # Never report success while the keyring secrets would stay behind.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the secret store is needed to erase the secrets"
            )
        report = ForgetReport(*self.counts(ctx, name))
        # Secrets first: if the keyring fails the rows are still there and the owner can retry.
        # A secret that is already gone is not an error (some backends raise on a missing key).
        if secrets is not None:
            for env_name in record.secret_env:
                key = secret_key(name, env_name)
                if secrets.get(key) is not None:
                    secrets.delete(key)
        with self._store.writer.transaction() as conn:
            _scrub_tool_traces(conn, ctx.owner_id, f"mcp_{name}_")
            conn.execute(
                "DELETE FROM mcp_servers WHERE owner_id=? AND name=?", (ctx.owner_id, name)
            )
        self._store.writer.checkpoint()  # the erased text must not linger in the WAL
        erase_folder(folder, data_dir)
        return report


def _clean_label(label: str | None) -> str | None:
    words = sanitise(label or "", LABEL_MAX)
    return words or None


def _scrub_tool_traces(conn: sqlite3.Connection, owner_id: str, prefix: str) -> None:
    """Remove the `mcp_<server>_*` entries from the `tool_trace` of stored plans. A trace holds
    only tool names and error categories, but the name says which program the owner asked about,
    and a refused call is not cited, so the erasure trigger would not reach it. Plain data edit,
    no schema change."""
    rows = conn.execute(
        "SELECT seq, plan_json FROM conversation_turns WHERE owner_id=? AND plan_json IS NOT NULL"
        " AND instr(plan_json, ?) > 0",
        (owner_id, prefix),
    ).fetchall()
    for row in rows:
        try:
            plan = json.loads(row["plan_json"])
        except ValueError:
            continue
        trace = plan.get("tool_trace") if isinstance(plan, dict) else None
        if not isinstance(trace, list):
            continue
        kept = [
            entry
            for entry in trace
            if not (isinstance(entry, list) and entry and str(entry[0]).startswith(prefix))
        ]
        if len(kept) != len(trace):
            plan["tool_trace"] = kept
            conn.execute(
                "UPDATE conversation_turns SET plan_json=? WHERE owner_id=? AND seq=?",
                (json.dumps(plan, sort_keys=True), owner_id, row["seq"]),
            )
