"""The owner's MCP operations, composed from the launch gate, the read gate, the runner and the
registry (AD-29 5.2). The shell commands (`pa.mcp_client.commands`) and, in phase 1b, the chat
agent's tool call go through here, so the rules are written once.

Order of every start: the pins are checked first (a changed program or script marks the server
`changed` and nothing starts), the secrets are read from the keyring, the program runs with no MCP
I/O inside a database transaction, and only then is the outcome written. A tool call is checked
against the read gate on the pinned descriptor every time, not only when the tool was turned on.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.mcp_client.args_check import finite_number
from pa.mcp_client.errors import McpError
from pa.mcp_client.gate import gate_descriptor
from pa.mcp_client.launch import (
    RESERVED_NAMES,
    LaunchPlan,
    check_env_name,
    check_server_name,
    child_environment,
    forbidden_env_name,
    pins_match,
    plan_launch,
)
from pa.mcp_client.registry import (
    ForgetReport,
    McpRegistry,
    ServerRecord,
    ToolRecord,
    ensure_folder,
    erase_folder,
    secret_key,
    server_folder,
)
from pa.mcp_client.runner import CallResult, Discovery, LaunchSpec, McpRunner, run_sync
from pa.ops.logging import log_activity
from pa.ops.secrets import SecretStore

__all__ = [
    "CALLS_PER_HOUR",
    "AddRefusal",
    "McpService",
    "PreparedAdd",
    "PreparedCall",
    "canonical_arguments",
]

CALLS_PER_HOUR = 30
MAX_ARGUMENT_CHARS = 80
SECRET_LOOKING_PARTS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "KEY",
    "AUTH",
    "CRED",
    "PASSWD",
    "COOKIE",
    "BEARER",
)


class AddRefusal(Exception):
    """An `add` that is refused before anything starts. `code` is one of: `bad_name`, `reserved`,
    `taken`, `bad_env`, `secret_in_env`, `forbidden_env`, `no_keyring`. `word` is what the owner
    typed."""

    def __init__(self, code: str, word: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.word = word


@dataclass(frozen=True, slots=True)
class PreparedAdd:
    """A judged, pinned `add` waiting for the owner's yes. Nothing is stored or started yet."""

    name: str
    plan: LaunchPlan
    env: Mapping[str, str]
    secret_env: tuple[str, ...]
    folder: Path


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """A call that passed every check and has not started yet."""

    ctx: TrustedContext
    server: str
    tool: str
    arguments: dict[str, object]
    spec: LaunchSpec
    verify: Callable[[Discovery], None]
    at: datetime
    record_call: bool


def canonical_arguments(arguments: Mapping[str, object]) -> str:
    return json.dumps(dict(arguments), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _args_hash(arguments: Mapping[str, object]) -> str:
    return "sha256:" + hashlib.sha256(canonical_arguments(arguments).encode("utf-8")).hexdigest()


class McpService:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        data_dir: Path,
        secrets: SecretStore | None,
        runner: McpRunner | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.registry = McpRegistry(store)
        self._clock = clock
        self._data_dir = data_dir
        self._secrets = secrets
        self._runner = runner or McpRunner()
        self._which = which

    # --- add ----------------------------------------------------------------------------------

    def prepare_add(
        self,
        ctx: TrustedContext,
        name: str,
        argv: Sequence[str],
        *,
        env: Sequence[str] = (),
        secret_env: Sequence[str] = (),
    ) -> PreparedAdd:
        """Judge a typed `add`. Raises `AddRefusal` or `LaunchRefusal`; nothing starts."""
        if name in RESERVED_NAMES:
            raise AddRefusal("reserved", name)
        if not check_server_name(name):
            raise AddRefusal("bad_name", name)
        if self.registry.get(ctx, name) is not None:
            raise AddRefusal("taken", name)
        plain: dict[str, str] = {}
        for pair in env:
            key, sep, value = pair.partition("=")
            if not sep or not check_env_name(key):
                raise AddRefusal("bad_env", key or pair)
            if forbidden_env_name(key):
                raise AddRefusal("forbidden_env", key)
            if any(part in key.upper() for part in SECRET_LOOKING_PARTS):
                raise AddRefusal("secret_in_env", key)
            plain[key] = value
        for key in secret_env:
            if not check_env_name(key) or key in plain:
                raise AddRefusal("bad_env", key)
            if forbidden_env_name(key):
                raise AddRefusal("forbidden_env", key)
        if secret_env and self._secrets is None:
            raise AddRefusal("no_keyring")
        plan = plan_launch(argv, which=self._which or shutil.which)
        return PreparedAdd(
            name,
            plan,
            plain,
            tuple(dict.fromkeys(secret_env)),
            server_folder(self._data_dir, name),
        )

    def start_for_add(self, prepared: PreparedAdd, secret_values: Mapping[str, str]) -> Discovery:
        """Start the confirmed program once to read its tool list. The folder is created for the
        start and removed again if the start fails, so a refused add leaves nothing behind."""
        plan = prepared.plan
        if not pins_match(plan.program, plan.program_sha256, plan.script_path, plan.script_sha256):
            # Swapped between the owner's yes and the start: nothing starts.
            raise McpError(ErrorCategory.PERMISSION_DENIED, "changed", prepared.name)
        existed = prepared.folder.exists()
        ensure_folder(prepared.folder)
        spec = LaunchSpec(
            prepared.name,
            prepared.plan.program,
            prepared.plan.args,
            child_environment(prepared.env, secret_values),
            prepared.folder,
        )
        try:
            return run_sync(lambda: self._runner.discover(spec))
        except BaseException:
            if not existed:
                erase_folder(prepared.folder, self._data_dir)
            raise

    def finish_add(
        self,
        ctx: TrustedContext,
        prepared: PreparedAdd,
        secret_values: Mapping[str, str],
        discovery: Discovery,
    ) -> ServerRecord:
        """Keep a server the owner confirmed: its secrets go to the keyring (nowhere else), then
        the rows are written. If the rows cannot be written the secrets are removed again."""
        written: list[str] = []
        try:
            if prepared.secret_env:
                if self._secrets is None:
                    raise AddRefusal("no_keyring")
                for key in prepared.secret_env:
                    self._secrets.set(secret_key(prepared.name, key), secret_values[key])
                    written.append(key)
            record = self.registry.add(
                ctx,
                prepared.name,
                prepared.plan,
                env=prepared.env,
                secret_env=prepared.secret_env,
                discovery=discovery,
                now=self._clock.now(),
            )
        except BaseException:
            if self._secrets is not None:
                for key in written:
                    try:
                        self._secrets.delete(secret_key(prepared.name, key))
                    except PaError:
                        continue
            # Only a folder this add created: another add of the same name may have won the race.
            if self.registry.get(ctx, prepared.name) is None:
                erase_folder(prepared.folder, self._data_dir)
            raise
        log_activity("mcp", "added", source=prepared.name)
        return record

    # --- starting a stored server -------------------------------------------------------------

    def _secret_values(self, record: ServerRecord) -> dict[str, str]:
        values: dict[str, str] = {}
        for key in record.secret_env:
            if self._secrets is None:
                raise McpError(ErrorCategory.SOURCE_UNAVAILABLE, "no_keyring", record.name)
            value = self._secrets.get(secret_key(record.name, key))
            if value is None:
                raise McpError(ErrorCategory.SOURCE_UNAVAILABLE, "no_credential", record.name)
            values[key] = value
        return values

    def spec_for(self, ctx: TrustedContext, record: ServerRecord) -> LaunchSpec:
        """The launch of a stored server, after the pins: a program or script that is not the
        file the owner confirmed marks the server `changed` and nothing starts."""
        if record.state != "ready" or not pins_match(
            record.program, record.program_sha256, record.script_path, record.script_sha256
        ):
            if record.state != "changed":
                self.registry.mark_changed(ctx, record.name)
            raise McpError(ErrorCategory.PERMISSION_DENIED, "changed", record.name)
        return LaunchSpec(
            record.name,
            record.program,
            record.args,
            child_environment(record.env, self._secret_values(record)),
            ensure_folder(server_folder(self._data_dir, record.name)),
        )

    def refresh(self, ctx: TrustedContext, name: str) -> tuple[ServerRecord, Discovery]:
        """Start the server once, compare its tool list with the pins and record the result."""
        record = self._require(ctx, name)
        discovery = run_sync(lambda: self._runner.discover(self.spec_for(ctx, record)))
        self.registry.apply_discovery(ctx, name, discovery, self._clock.now())
        return self._require(ctx, name), discovery

    def restart_changed(
        self, ctx: TrustedContext, name: str
    ) -> tuple[ServerRecord, LaunchPlan, Discovery]:
        """The owner agreed to start a changed program once. The new files are pinned (every tool
        that was on goes off) and the server's tool list is compared again."""
        record = self._require(ctx, name)
        plan = plan_launch([record.program, *record.args])
        spec = LaunchSpec(
            name,
            plan.program,
            plan.args,
            child_environment(record.env, self._secret_values(record)),
            ensure_folder(server_folder(self._data_dir, name)),
        )
        discovery = run_sync(lambda: self._runner.discover(spec))
        self.registry.repin(ctx, name, plan, discovery, self._clock.now())
        return self._require(ctx, name), plan, discovery

    # --- calling a tool -----------------------------------------------------------------------

    def call(
        self,
        ctx: TrustedContext,
        server: str,
        tool: str,
        arguments: Mapping[str, object],
        *,
        record_call: bool,
    ) -> CallResult:
        """One tool call. The server must be ready and enabled, the tool pinned and passing the read
        gate (checked here again, on the pinned descriptor), the arguments only the schema's own
        properties. `record_call=False` is the owner's `try`: nothing is written and nothing is
        logged. A program that does not answer is `source_unavailable` and is not repeated."""
        prepared = self.prepare_call(ctx, server, tool, arguments, record_call=record_call)
        try:
            result = run_sync(
                lambda: self._runner.call(
                    prepared.spec, tool, prepared.arguments, verify=prepared.verify
                )
            )
        except PaError as exc:
            self.note_failed_call(prepared, exc)
            raise
        self.note_answer(prepared, result)
        return result

    # The chat agent runs inside an event loop, so it cannot use `run_sync`; it takes the three
    # steps itself: `prepare_call` and the two `note_*` writes off the loop (they touch the
    # database), `run_prepared` on it. One path, so the rules are written once.

    def prepare_call(
        self,
        ctx: TrustedContext,
        server: str,
        tool: str,
        arguments: Mapping[str, object],
        *,
        record_call: bool,
    ) -> PreparedCall:
        """Every check that comes before the program starts: server and tool states, the read gate
        on the pinned descriptor, the arguments against the schema, the hourly limit and the pins.
        Nothing starts here."""
        record = self._require(ctx, server)
        if not record.enabled and record_call:
            raise PaError(ErrorCategory.PERMISSION_DENIED, f"{server} is turned off")
        pinned = self.registry.tool(ctx, server, tool)
        if pinned is None or pinned.state not in {"on", "off"}:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "that tool cannot be called")
        if record_call and pinned.state != "on":
            raise PaError(ErrorCategory.PERMISSION_DENIED, "that tool is not turned on")
        if not gate_descriptor(pinned.descriptor).allowed:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the read gate refuses that tool")
        checked = _check_arguments(pinned, arguments)
        now = self._clock.now()
        if record_call and self.registry.calls_last_hour(ctx, now) >= CALLS_PER_HOUR:
            raise PaError(ErrorCategory.RATE_LIMITED, "too many calls to other programs this hour")
        spec = self.spec_for(ctx, record)

        def verify(listing: Discovery) -> None:
            """Compare the fresh tool list with the pins before the tool runs: a tool whose
            descriptor changed is `changed` (off) and is not called."""
            self.registry.apply_discovery(ctx, server, listing, self._clock.now())
            now_pinned = self.registry.tool(ctx, server, tool)
            # A recorded call needs the tool `on` now, not only when it was prepared; only the
            # owner's `try` may use an `off` one.
            if now_pinned is None or now_pinned.state not in (
                {"on"} if record_call else {"on", "off"}
            ):
                raise McpError(ErrorCategory.PERMISSION_DENIED, "tool_changed", server, tool)

        return PreparedCall(ctx, server, tool, checked, spec, verify, now, record_call)

    async def run_prepared(self, prepared: PreparedCall) -> CallResult:
        """Start the program and make the one call (async; no database access in it, except the
        pin comparison `verify` makes before the tool runs)."""
        return await self._runner.call(
            prepared.spec, prepared.tool, prepared.arguments, verify=prepared.verify
        )

    def note_failed_call(self, prepared: PreparedCall, exc: PaError) -> str | None:
        """Record a call that did not run to an answer. Returns the call ID, None for a `try`."""
        if not prepared.record_call:
            return None
        silent = exc.category is ErrorCategory.SOURCE_UNAVAILABLE
        call_id = self.registry.record_call(
            prepared.ctx,
            prepared.server,
            prepared.tool,
            at=prepared.at,
            outcome="timeout" if silent else "refused",
            duration_ms=0,
            size=0,
            output_sha256=None,
            args_sha256=_args_hash(prepared.arguments),
        )
        log_activity(
            "mcp",
            "no_answer" if silent else "refused",
            ref=_tool_ref(prepared.tool),
            source=prepared.server,
        )
        return call_id

    def note_answer(self, prepared: PreparedCall, result: CallResult) -> str | None:
        """Record a call the program answered (an error answer included). Returns the call ID,
        None for a `try`."""
        if not prepared.record_call:
            return None
        call_id = self.registry.record_call(
            prepared.ctx,
            prepared.server,
            prepared.tool,
            at=prepared.at,
            outcome=result.outcome,
            duration_ms=result.duration_ms,
            size=result.bytes,
            output_sha256=result.output_sha256,
            args_sha256=_args_hash(prepared.arguments),
        )
        code = "answered" if result.outcome == "answered" else "refused"
        log_activity("mcp", code, ref=_tool_ref(prepared.tool), source=prepared.server)
        return call_id

    def forget(self, ctx: TrustedContext, name: str) -> ForgetReport:
        """Erase a server: rows, stored replies that cited it, keyring secrets and folder."""
        report = self.registry.forget(ctx, name, data_dir=self._data_dir, secrets=self._secrets)
        log_activity("mcp", "forgotten", source=name)
        return report

    def _require(self, ctx: TrustedContext, name: str) -> ServerRecord:
        record = self.registry.get(ctx, name)
        if record is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no such server")
        return record


def _tool_ref(tool: str) -> str:
    return f"tool_{tool}"


def _check_arguments(tool: ToolRecord, arguments: Mapping[str, object]) -> dict[str, object]:
    """Only the schema's own properties, of the schema's own scalar types, with strings at most
    80 characters. The model-facing check of phase 1b builds on this one."""
    schema: Any = tool.descriptor.get("inputSchema") or {}
    properties: Mapping[str, Any] = schema.get("properties", {}) if isinstance(schema, dict) else {}
    required = set(schema.get("required", [])) if isinstance(schema, dict) else set()
    out: dict[str, object] = {}
    for key, value in arguments.items():
        prop = properties.get(key)
        if not isinstance(prop, dict):
            raise PaError(ErrorCategory.INVALID_INPUT, f"{tool.name} has no input called {key}")
        out[key] = _typed(key, prop, value)
    missing = sorted(required - out.keys())
    if missing:
        raise PaError(ErrorCategory.INVALID_INPUT, f"{tool.name} needs {', '.join(missing)}")
    return out


def _finite_bound(value: object) -> bool:
    """A schema bound is a real finite number; unlike a call value it may exceed 2**53."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _typed(key: str, prop: Mapping[str, Any], value: object) -> object:
    kind = prop.get("type")
    values = prop.get("enum")
    bad = PaError(ErrorCategory.INVALID_INPUT, f"{key} is not a valid value")
    if isinstance(values, list):
        if not any(value == v and isinstance(value, bool) == isinstance(v, bool) for v in values):
            raise bad
        return value
    if kind == "string":
        if not isinstance(value, str) or len(value) > MAX_ARGUMENT_CHARS:
            raise bad
        return value
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        raise bad
    if kind in {"integer", "number"}:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise bad
        if not finite_number(value):  # before any arithmetic: `float(10**400)` raises
            raise bad
        if kind == "integer" and not float(value).is_integer():
            raise bad
        low, high = prop.get("minimum"), prop.get("maximum")
        for bound in (low, high):
            if bound is not None and not _finite_bound(bound):
                raise bad
        if (low is not None and value < low) or (high is not None and value > high):
            raise bad
        return int(value) if kind == "integer" else value
    raise bad
