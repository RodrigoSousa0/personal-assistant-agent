"""The trace side of the call-site hooks (D7.6b).

`hooks.py` delegates here, so the chat path and the supervisor never change. Rules (AD-35 sections
3.2 and 11.5):

* only an authenticated owner turn is traced (`TurnLimits.writes`), from any of the three
  interfaces; a `lan` turn never is;
* the hook runs after the turn, never inside a model call, and a fault in it must never change what
  the turn answered (`hooks._safely` catches the synchronous part; the stored part logs its class);
* the turn's own `confirmations` and `edits` say whether a change was held: the `category` of
  `TurnState.trace` is `None` for a success and for a held change alike, so `record_call` reads the
  code-written result line instead.

The store write goes through the process's `blocking` runner as a task on the running loop, not on
the event loop itself; a caller without a loop (a test, a script) runs it inline. `drain` waits for
the writes still in flight.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from pa.action_workflows import tracing
from pa.action_workflows.admission import CORRECTION_WAIT, AdmitStatus, admit
from pa.action_workflows.distil import DraftSpec, distil, draft_of
from pa.core.action_workflows import ActionWorkflow, TraceStatus
from pa.core.models import TrustedContext
from pa.core.results import PaError
from pa.memory.conversation import interface_of

if TYPE_CHECKING:
    from pa.action_workflows.traces import SqliteActionTraceStore
    from pa.agents.chat import ChatOutcome
    from pa.agents.chat_state import TurnLimits, TurnState
    from pa.agents.chat_tools import ChatEnv, ToolDeps

_LOG = logging.getLogger(__name__)
_IN_FLIGHT: set[asyncio.Task[None]] = set()  # a task is only weakly held by its loop
TURN_PREFIX = "turn_"


def record_call(
    deps: ToolDeps,
    tool: str,
    args: Mapping[str, object],
    result: str,
    category: str | None,
) -> None:
    """One tool call finished inside `guarded`. `args` are under the keys `guarded` received (some
    are one letter): `pa.core.action_workflows.GUARDED_ARG_NAMES` maps them to argument names."""
    tracing.record_call(deps, tool, args, result, category)


def after_turn(
    env: ChatEnv,
    ctx: TrustedContext,
    state: TurnState,
    outcome: ChatOutcome,
    limits: TurnLimits | None,
) -> None:
    """The turn is over and its plan is built: store its `ActionTrace` (`state.calls`)."""
    services = env.action_workflows
    if services is None or not env.edits_enabled or (limits is not None and not limits.writes):
        return
    calls = tracing.turn_calls(state)
    seq = state.turn_id.removeprefix(TURN_PREFIX)
    if not calls or not seq.isdecimal() or not state.turn_id.startswith(TURN_PREFIX):
        return
    answered = outcome.value == "answered"
    # Earlier owner messages the pack or a tool showed: a value may be copied from any of them.
    extra = tuple(r for r in state.supplied if r.startswith("event:"))

    def store() -> None:
        # The turn's event and its place come from the stored owner turn, never from the message.
        with env.store.db.reader() as conn:
            row = conn.execute(
                "SELECT t.event_id AS event_id, e.resource_id AS resource_id"
                " FROM conversation_turns t JOIN source_events e ON e.owner_id = t.owner_id"
                " AND e.event_id = t.event_id WHERE t.owner_id = ? AND t.seq = ?"
                " AND t.role = 'owner'",
                (ctx.owner_id, int(seq)),
            ).fetchone()
        if row is None:
            return
        trace = tracing.build_trace(
            ctx.owner_id,
            state,
            calls,
            message_event=row["event_id"],
            interface=interface_of(row["resource_id"]),
            resource_id=row["resource_id"],
            answered=answered,
        )
        services.traces.record(ctx, trace, extra)

    _dispatch(env, store)


def _dispatch(env: ChatEnv, work: Callable[[], None]) -> None:
    def run_safely() -> None:
        try:
            work()
        except Exception as exc:  # a trace is a convenience: never the turn's fault
            _LOG.warning("storing an action trace failed (%s)", type(exc).__name__)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        run_safely()
        return

    async def go() -> None:
        await env.blocking(run_safely)

    task = loop.create_task(go())
    _IN_FLIGHT.add(task)
    task.add_done_callback(_IN_FLIGHT.discard)


async def drain() -> None:
    """Wait for the trace writes still running (tests, and a clean shutdown)."""
    pending: list[Any] = list(_IN_FLIGHT)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def redistil(
    ctx: TrustedContext, trace_id: str, traces: SqliteActionTraceStore
) -> ActionWorkflow | None:
    """The model-free distiller on a stored trace: the workflow code would draft from it now, or
    None. D7.6e's review uses it to make a fix version. `traces` is the one place a trace is read:
    the hooks hold no global state. The workflow has version 1 and a code-made name; the caller
    gives it the ID and the version it replaces. A settled trace keeps no argument values, so a
    constant of the source run is gone and a workflow that needs one comes back as None."""
    trace = traces.get(ctx, trace_id)
    if trace is None:
        return None
    # A settled trace has been admitted once; its status is not asked again, only its calls.
    probe = trace.model_copy(update={"status": TraceStatus.PENDING})
    admission = admit(probe, probe.at + CORRECTION_WAIT)
    if admission.status is not AdmitStatus.ADMITTED:
        return None
    try:
        spec = distil(trace, admission.prefix_end)
        return draft_of(spec, trace.trace_id) if isinstance(spec, DraftSpec) else None
    except (PaError, ValueError):  # an unbuildable trace has no workflow
        return None
