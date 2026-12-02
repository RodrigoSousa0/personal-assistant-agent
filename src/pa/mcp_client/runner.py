"""Start a pinned MCP server, talk to it for one operation, and stop it (AD-29 5.2.3, 5.2.8).

One operation is one process: `discover` (initialize and `tools/list`) or `call` (initialize and one
`tools/call`). The process is started with `fastmcp.Client` over `StdioTransport(keep_alive=False)`
and the SDK stops its whole process tree when the client closes, also when a timeout cancels us.

What this module guarantees:

- The client advertises nothing: no sampling, elicitation or roots handler is passed, so a server
  that asks for one gets an error from the SDK and can learn nothing from us (tested with a server
  that tries all three).
- Limits: start 10 s, `tools/list` 10 s, a call 20 s, a wait for the per-server lock 5 s. A server
  that does not answer in time is `source_unavailable`, never retried here.
- stderr is never read for content. It goes to a private temporary file inside the server folder
  whose size is the only thing kept (`stderr_bytes`); the file is removed with the process.
- Output is capped: more than 64 KB of text is `too_large`, and at most 16 KB is kept either way.
  The SDK parses a whole reply before we see it, so the cap bounds what is kept and stored, not the
  memory a hostile reply costs while it is parsed (the 20 s call limit bounds that).
- One server runs at a time: an exclusive non-blocking OS lock on a file in the server folder,
  tried for 5 s, then `<name> is busy`.
- No database access happens here, so no MCP I/O ever sits inside a transaction.

Nothing in this module decides what may be called: the gates and the pins are `launch` and `gate`,
the states are `registry`, and `service` composes them.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO, TypeVar, cast

import anyio
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from pa.core.results import ErrorCategory, PaError
from pa.mcp_client.errors import McpError
from pa.mcp_client.gate import normalise_descriptor, sanitise
from pa.ops.backup import instance_lock

__all__ = [
    "KEEP_BYTES",
    "READ_CAP_BYTES",
    "CallResult",
    "Discovery",
    "LaunchSpec",
    "Limits",
    "McpRunner",
]

READ_CAP_BYTES = 64 * 1024
KEEP_BYTES = 16 * 1024
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Limits:
    start_s: float = 10.0
    list_s: float = 10.0
    call_s: float = 20.0
    lock_wait_s: float = 5.0
    read_cap: int = READ_CAP_BYTES
    keep: int = KEEP_BYTES


@dataclass(frozen=True, slots=True)
class LaunchSpec:
    """Everything needed to start the program, already gated and pinned by the caller."""

    name: str
    program: str
    args: tuple[str, ...]
    # Added to the SDK's default inherited list. Kept out of the repr: it can hold secrets.
    env: Mapping[str, str] = field(repr=False)
    folder: Path  # the server's own folder; it is the child's working directory


@dataclass(frozen=True, slots=True)
class Discovery:
    protocol_version: str | None
    server_name: str | None  # what the program says it is: sanitised and clipped
    server_version: str | None
    tools: tuple[dict[str, Any], ...]  # normalised descriptors
    started_ms: int
    stderr_bytes: int


@dataclass(frozen=True, slots=True)
class CallResult:
    """`outcome` is one of `answered`, `error`, `too_large`. A timeout or a failure to start is a
    `PaError(SOURCE_UNAVAILABLE)` instead, which the caller records as `timeout`."""

    outcome: str
    text: str  # at most `keep` bytes, as the program sent it (untrusted)
    bytes: int  # the size of the whole text the program sent
    duration_ms: int
    output_sha256: str
    dropped_parts: int = 0  # images, audio and embedded resources, not kept
    truncated: bool = False
    stderr_bytes: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def _ms(since: float) -> int:
    return int((time.monotonic() - since) * 1000)


def _clip(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    return text if len(raw) <= limit else raw[:limit].decode("utf-8", errors="ignore")


def _busy(name: str) -> McpError:
    return McpError(ErrorCategory.SOURCE_UNAVAILABLE, "busy", name)


def _unavailable(name: str, reason: str) -> McpError:
    return McpError(ErrorCategory.SOURCE_UNAVAILABLE, reason, name)


async def _drop_log(message: Any) -> None:
    """Server log notifications are never read (AD-29: logging is not read in v1)."""
    return None


class McpRunner:
    def __init__(self, limits: Limits | None = None) -> None:
        self.limits = limits or Limits()

    # --- the lock -----------------------------------------------------------------------------

    @asynccontextmanager
    async def _hold(self, spec: LaunchSpec) -> AsyncIterator[None]:
        """The per-server lock, waited for up to `lock_wait_s`. `instance_lock` takes a
        non-blocking OS lock on `<path>.instance.lock` (a file that stays in place); we retry it
        without blocking the event loop."""
        spec.folder.mkdir(parents=True, exist_ok=True)
        marker = spec.folder / "server"
        deadline = time.monotonic() + self.limits.lock_wait_s
        with ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(instance_lock(marker))
                    break
                except PaError:
                    if time.monotonic() >= deadline:
                        raise _busy(spec.name) from None
                await anyio.sleep(0.05)
            yield

    # --- one process --------------------------------------------------------------------------

    @asynccontextmanager
    async def _session(
        self, spec: LaunchSpec
    ) -> AsyncIterator[tuple[Client[Any], Callable[[], int]]]:
        """A connected client. Timeouts and a process that cannot start become
        `source_unavailable`; the SDK stops the process tree on the way out."""
        with tempfile.TemporaryFile("w+", encoding="utf-8", dir=spec.folder) as stderr:
            transport = StdioTransport(
                spec.program,
                list(spec.args),
                env=dict(spec.env),
                cwd=str(spec.folder),
                keep_alive=False,
                log_file=cast("TextIO", stderr),  # a temporary file object on every platform
            )
            # No sampling, elicitation or roots handler, no message or log handler: the client
            # declares no capability and a server's request for one is refused by the SDK.
            # Our own `fail_after` is the limit that counts; the client's are a second more, so
            # the error the owner sees is always ours ("answer_timeout").
            client: Client[Any] = Client(
                transport,
                timeout=self.limits.call_s + 1.0,
                init_timeout=self.limits.start_s + 1.0,
                # A server's `InputRequiredResult` would make the SDK retry the call; no hidden
                # retries: zero rounds, so it is one call and an error.
                input_required_max_rounds=0,
                # A server's log text (escape sequences, a fake prompt) must not reach the
                # terminal: the SDK's default handler would forward it to Python logging.
                log_handler=_drop_log,
            )

            def stderr_bytes() -> int:
                stderr.flush()
                return stderr.tell()

            try:
                with anyio.fail_after(self.limits.start_s):
                    await client.__aenter__()
            except TimeoutError:
                await self._close(client)
                raise _unavailable(spec.name, "start_timeout") from None
            except Exception:
                await self._close(client)
                raise _unavailable(spec.name, "no_start") from None
            try:
                yield client, stderr_bytes
            finally:
                await self._close(client)

    @staticmethod
    async def _close(client: Client[Any]) -> None:
        with anyio.CancelScope(shield=True):
            try:
                await client.__aexit__(None, None, None)
            except Exception:  # the process is gone or going; nothing useful to report
                return

    async def _list(
        self,
        client: Client[Any],
        spec: LaunchSpec,
        began: float,
        stderr_bytes: Callable[[], int],
    ) -> Discovery:
        """`tools/list` on a connected client: every start lists, so a changed tool is seen
        before anything is called."""
        started = _ms(began)
        try:
            with anyio.fail_after(self.limits.list_s):
                listed = await client.list_tools()
        except TimeoutError:
            raise _unavailable(spec.name, "list_timeout") from None
        except Exception:
            raise _unavailable(spec.name, "list_failed") from None
        info = client.server_info
        tools = tuple(
            normalise_descriptor(t.model_dump(mode="json", by_alias=True, exclude_none=True))
            for t in listed
        )
        return Discovery(
            protocol_version=client.protocol_version,
            server_name=sanitise(info.name, 40) if info and info.name else None,
            server_version=sanitise(info.version, 40) if info and info.version else None,
            tools=tools,
            started_ms=started,
            stderr_bytes=stderr_bytes(),
        )

    async def discover(self, spec: LaunchSpec) -> Discovery:
        """initialize and `tools/list`. Starts the program once and stops it."""
        began = time.monotonic()
        async with self._hold(spec), self._session(spec) as (client, stderr_bytes):
            return await self._list(client, spec, began, stderr_bytes)

    async def call(
        self,
        spec: LaunchSpec,
        tool: str,
        arguments: Mapping[str, object],
        *,
        verify: Callable[[Discovery], None] | None = None,
    ) -> CallResult:
        """initialize, `tools/list` and one `tools/call`. `verify` sees the fresh tool list before
        the call and raises to stop it (the caller compares the descriptor hashes with its pins);
        the tool is not called then. A tool that reports an error gives outcome `error` with the
        text the program sent; a program that does not answer in time raises
        `source_unavailable`."""
        began = time.monotonic()
        async with self._hold(spec), self._session(spec) as (client, stderr_bytes):
            listing = await self._list(client, spec, began, stderr_bytes)
            if verify is not None:
                await anyio.to_thread.run_sync(verify, listing)  # database work, off the loop
            called = time.monotonic()
            try:
                with anyio.fail_after(self.limits.call_s):
                    result = await client.call_tool(
                        tool,
                        dict(arguments),
                        timeout=self.limits.call_s + 1.0,
                        raise_on_error=False,
                    )
            except TimeoutError:
                raise _unavailable(spec.name, "answer_timeout") from None
            except Exception:
                raise _unavailable(spec.name, "no_answer") from None
            return self._result(result, _ms(called), stderr_bytes())

    def _result(self, result: Any, duration_ms: int, stderr_bytes: int) -> CallResult:
        texts: list[str] = []
        dropped = 0
        for part in result.content or []:
            text = getattr(part, "text", None)
            if getattr(part, "type", None) == "text" and isinstance(text, str):
                texts.append(text)
            else:
                dropped += 1
        if not texts and result.structured_content is not None:
            texts.append(
                json.dumps(
                    result.structured_content,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str,
                )
            )
        whole = "\n".join(texts)
        size = len(whole.encode("utf-8"))
        kept = _clip(whole, self.limits.keep)
        outcome = (
            "error"
            if result.is_error
            else ("too_large" if size > self.limits.read_cap else "answered")
        )
        return CallResult(
            outcome=outcome,
            text=kept,
            bytes=size,
            duration_ms=duration_ms,
            output_sha256="sha256:" + hashlib.sha256(whole.encode("utf-8")).hexdigest(),
            dropped_parts=dropped,
            truncated=size > len(kept.encode("utf-8")),
            stderr_bytes=stderr_bytes,
        )


def run_sync(factory: Callable[[], Any]) -> Any:
    """Run one async runner operation from synchronous code (the shell commands)."""
    return anyio.run(factory)
