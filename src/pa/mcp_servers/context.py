"""First-party read tools bound to one trusted snapshot, never model-selected owners or URLs."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastmcp import FastMCP
from fastmcp.client.transports.memory import FastMCPTransport
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError
from pydantic_ai import ModelRetry
from pydantic_ai.mcp import MCPToolset

from pa.core.canonical import canonical_json
from pa.core.clock import OWNER_TIMEZONE, to_owner_local
from pa.core.control_text import strip_special
from pa.core.models import ContextSelection, ScheduleRepairResult
from pa.core.results import ErrorCategory, PaError
from pa.memory.calendar_projection import BusyReport
from pa.memory.evidence import OBSERVED_LABEL, is_observed

SERVER_NAME = "pa-context-v1"
DESCRIPTIONS = {
    "current_context": "Read the pinned context snapshot. No external effects.",
    "schedule_candidates": "Read the code-validated schedule candidate. No Calendar write.",
    "calendar_busy": (
        "Read the owner's busy and tentative calendar time between start and end (RFC 3339 with"
        " an offset, at most 31 days). Times only, no titles. No Calendar write."
    ),
}
# Tools with arguments: the exact argument names the owner-bound call may carry. Everything else
# takes none, and the owner is never an argument.
_TOOL_ARGS = {"calendar_busy": ("start", "end")}
CalendarLookup = Callable[[datetime, datetime], BusyReport]
# What the specialist reads in one call: the bytes of its canonical JSON.
PAYLOAD_LIMIT = 3072
# Repairs a read tool's own bad arguments may get back before the run ends typed (AGENTS.md).
MAX_REPAIRS = 2


def specialist_payload(
    domain: str,
    selection: ContextSelection,
    *,
    report_retrieval: bool,
    degraded: bool = False,
    source_flags: Mapping[str, Sequence[str]] | None = None,
    limit: int | None = None,
    owner_notes: str | None = None,
) -> dict[str, Any]:
    """The pinned snapshot the specialist reads, fitted to `limit` bytes.

    The payload is `domain`, `sources` (the trigger messages, then the history evidence) and
    `facts`. When it does not fit, the builder's own drop order applies (D4.13): the history
    evidence goes first, last hit first, then the fact slots, last first; the trigger never does.
    That used to be a hard `budget_exhausted` error at the server, so a rich context failed a
    preparation. Whatever is dropped is said so: `truncated` is true.

    `history_status`, `truncated` and `degraded` tell the specialist how far to trust the history
    it was given (a stopped embedder, an index that has not caught up, a cut list). They are always
    present when `report_retrieval` is set (the hybrid profile). Under the lexical profile they
    appear only when this function itself had to trim something, so every lexical run that fits
    keeps its request exactly as it was before they existed, even when an excerpt was clipped or
    the builder cut its list (`selection.truncated` is still reported under hybrid).

    `source_flags` are the ingestion-scan labels of the sources (D4.14b): a flagged source carries
    a `flags` list of them next to its text, so the specialist sees that this text looks like an
    instruction. A clean source has no such key, so a context without flags is exactly as before.

    `owner_notes` (D6.8) are the owner's own profile and notes, bounded text the owner wrote or
    approved. They add one `owner_notes` key and are the first thing dropped when the payload does
    not fit, without marking it trimmed, so evidence never gives way to them and a payload that
    had to drop them is byte for byte the payload without them."""
    limit = PAYLOAD_LIMIT if limit is None else limit
    status = selection.history_index_status
    flagged = source_flags or {}
    sources = [
        {
            "id": e.evidence.source_event_id,
            # The day the source was written: a relative date ("Christmas") needs a year.
            "at": to_owner_local(e.evidence.observed_at).isoformat(timespec="minutes"),
            "text": strip_special(e.text),
        }
        | ({"origin": OBSERVED_LABEL} if is_observed(e.evidence.provider_id) else {})
        | (
            {"flags": list(flagged[e.evidence.source_event_id])}
            if e.evidence.source_event_id in flagged
            else {}
        )
        for e in (*selection.trigger, *selection.history)
    ]
    facts = [
        {
            "predicate": f.predicate,
            "status": f.status.value,
            "values": [a.value for a in f.assertions],
            "sources": [r.source_event_id for a in f.assertions for r in a.evidence],
        }
        for f in selection.facts
    ]
    keep_sources, keep_facts, trimmed = len(sources), len(facts), False
    notes = owner_notes if owner_notes else None
    while True:
        payload: dict[str, Any] = {
            "domain": domain,
            "sources": sources[:keep_sources],
            "facts": facts[:keep_facts],
        }
        if report_retrieval or trimmed:
            payload["history_status"] = "none" if status is None else status.value
            payload["truncated"] = selection.truncated or trimmed
            payload["degraded"] = degraded
        if notes is not None:
            payload["owner_notes"] = notes
        if len(canonical_json(payload)) <= limit:
            return payload
        if notes is not None:
            notes = None
            continue
        if keep_sources > len(selection.trigger):
            keep_sources -= 1
        elif keep_facts:
            keep_facts -= 1
        else:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "specialist context exceeds read bound")
        trimmed = True


def _aware(value: str) -> datetime:
    """A window bound the model wrote. Two shapes the local model writes are read by structure, not
    refused (measured: `2025-12-27T00:00Z+01:00` three times in a row): a `Z` before an explicit
    offset is dropped, since the offset says the same thing; a wall time with no offset is the
    owner's own (Europe/Brussels). The calendar read is read-only, so a lenient bound reads a
    window and never writes anything."""
    text = value.strip().replace("Z+", "+").replace("Z-", "-")
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise PaError(ErrorCategory.INVALID_INPUT, "window bounds must be RFC 3339") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(OWNER_TIMEZONE))
    return parsed


class ContextServer(FastMCP):
    """The first-party server, plus the typed failure its last tool call raised.

    A tool runs behind the MCP protocol, which hands the client a plain tool error: the failure's
    category (`stale_revision` from the fence, say) is lost on the way. Server and client are one
    process here, so the tool leaves its `PaError` in `raised` and `PinnedContextToolset` raises
    it again on the client side, where the callers handle typed failures."""

    raised: PaError | None = None


def make_context_server(
    payload: dict[str, Any],
    repair: ScheduleRepairResult | None,
    allowed: tuple[str, ...],
    fence: Callable[[], None] = lambda: None,
    calendar: CalendarLookup | None = None,
) -> ContextServer:
    encoded = canonical_json(payload).decode("utf-8")
    # `specialist_payload` fits what the runtime builds; this guards any other caller.
    if len(encoded.encode("utf-8")) > PAYLOAD_LIMIT:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "specialist context exceeds read bound")
    server = ContextServer(SERVER_NAME)

    def typed(read: Callable[[], str]) -> str:
        try:
            return read()
        except PaError as exc:
            # A typed failure is a result the caller records (a stale context is the designed
            # retry), so it leaves as the protocol's own tool error at debug level, with the same
            # code-written text as before. Any other exception keeps FastMCP's traceback.
            server.raised = exc
            raise ToolError(str(exc), log_level=logging.DEBUG) from None

    if "current_context" in allowed:

        @server.tool(description=DESCRIPTIONS["current_context"])
        async def current_context() -> str:
            def read() -> str:
                fence()
                return encoded

            return typed(read)

    if "schedule_candidates" in allowed:

        @server.tool(description=DESCRIPTIONS["schedule_candidates"])
        async def schedule_candidates() -> str:
            def read() -> str:
                fence()
                if repair is None:
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "schedule inputs are missing")
                return canonical_json(repair).decode("utf-8")

            return typed(read)

    if "calendar_busy" in allowed:

        @server.tool(description=DESCRIPTIONS["calendar_busy"])
        async def calendar_busy(start: str, end: str) -> str:
            def read() -> str:
                fence()
                if calendar is None:
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE, "calendar projection is missing"
                    )
                # `calendar` is bound to the trusted owner by the caller; the window is the only
                # input.
                return canonical_json(calendar(_aware(start), _aware(end))).decode("utf-8")

            return typed(read)

    return server


def _input_schema(name: str) -> dict[str, Any]:
    arguments = _TOOL_ARGS.get(name, ())
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {a: {"type": "string"} for a in arguments},
        **({"required": list(arguments)} if arguments else {}),
    }


def _descriptor(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "title": name.replace("_", " ").title(),
        "description": DESCRIPTIONS[name],
        "inputSchema": _input_schema(name),
        "execution": None,
        "outputSchema": {
            "properties": {"result": {"type": "string"}},
            "required": ["result"],
            "type": "object",
            "x-fastmcp-wrap-result": True,
        },
        "icons": None,
        "annotations": None,
        "_meta": {"fastmcp": {"tags": []}},
    }


class PinnedContextToolset(MCPToolset):
    """Static descriptors and in-process transport are checked before discovery and each call."""

    def __init__(self, server: FastMCP, allowed: tuple[str, ...]) -> None:
        if (
            not allowed
            or len(set(allowed)) != len(allowed)
            or not set(allowed) <= DESCRIPTIONS.keys()
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid specialist read-tool scope")
        super().__init__(
            server,
            id=SERVER_NAME,
            # The framework must allow the ModelRetry of a repair; `repairs` below is the real cap.
            max_retries=MAX_REPAIRS,
            tool_error_behavior="error",
            prefer_tasks=False,
            cache_tools=False,
            include_instructions=False,
            include_return_schema=False,
            init_timeout=5,
            read_timeout=5,
        )
        self._bound_server = server
        self._allowed = tuple(sorted(allowed))
        self.discovered_tools: tuple[str, ...] = ()
        self.called_tools: list[str] = []
        self.repairs = 0
        self.attempts = 0  # every call, failed or not: the cap of 4 counts these

    @property
    def protocol_version(self) -> str:
        return str(self.client.protocol_version)

    def _transport_pin(self) -> None:
        transport = self.client.transport
        if (
            not isinstance(transport, FastMCPTransport)
            or transport.server is not self._bound_server
            or self._bound_server.name != SERVER_NAME
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "first-party MCP transport changed")

    async def list_tools(self) -> list[Any]:
        self._transport_pin()
        tools = await super().list_tools()
        actual = sorted(
            (t.model_dump(mode="json", by_alias=True, exclude_none=False) for t in tools),
            key=lambda t: t["name"],
        )
        if actual != [_descriptor(name) for name in self._allowed]:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "first-party MCP descriptor changed")
        self.discovered_tools = self._allowed
        return tools

    async def direct_call_tool(self, name: str, args: dict[str, Any], **kwargs: Any) -> Any:
        await self.list_tools()
        if name not in self._allowed or set(args) != set(_TOOL_ARGS.get(name, ())):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "specialist tool scope denied")
        if self.attempts >= 4:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "specialist tool-call cap reached")
        self.attempts += 1
        server = self._bound_server
        if isinstance(server, ContextServer):
            server.raised = None
        try:
            result = await super().direct_call_tool(name, args, **kwargs)
            # Only a read that returned counts as done: the runtime's required-reads check and
            # the evaluation's mcp_calls both read this list.
            self.called_tools.append(name)
            return result
        except ToolError:
            # The tool's own typed failure when it left one (the fence, a missing input, a bad
            # window); any other fault inside a read tool is bad input, never an untyped escape.
            raised = server.raised if isinstance(server, ContextServer) else None
            if (
                raised is not None
                and raised.category is ErrorCategory.INVALID_INPUT
                and name in _TOOL_ARGS
                and self.repairs < MAX_REPAIRS
            ):
                # The model's own bad arguments: say what was wrong (fixed code-written text, no
                # source text) and let it call again. Other failures stay terminal.
                self.repairs += 1
                raise ModelRetry(
                    f"{raised.failure.message}. Call {name} again with start and end as "
                    "RFC 3339 date-times with an offset (YYYY-MM-DDTHH:MM:SS+HH:MM)."
                ) from None
            if raised is not None:
                raise PaError(raised.category, raised.failure.message) from None
            raise PaError(
                ErrorCategory.INVALID_INPUT, "a first-party read tool could not answer"
            ) from None
        except MCPError:
            # No answer within the read timeout: a hung tool, not a result.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "a first-party read tool did not answer in time"
            ) from None
