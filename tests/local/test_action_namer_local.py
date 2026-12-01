"""The real local model as the namer and the labeller of drafted action workflows (AD-35, D7.6b).

Never offline CI. The integration owner runs it, one at a time (single GPU), three times:
`uv run pytest -m local_model tests/local/test_action_namer_local.py`.
Written, not run: the namer must return a valid name and use-when line (not the code-made fallback)
and the labeller must pick `input` or `const` for the one offered argument, 3 of 3 runs.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import anyio
import pytest
from pydantic_ai import models
from tests.action_workflow_support import OWNER, World

from pa.action_workflows.draft import draft_pass
from pa.action_workflows.idle import IdleDeps
from pa.action_workflows.services import build_action_workflow_services
from pa.agents.llm import build_agent_model
from pa.core.action_workflows import (
    ActionTrace,
    BindingClass,
    ResultKind,
    TracedArg,
    TracedCall,
    TraceStatus,
)
from pa.core.models import OwnerInterface
from pa.ops.config import Settings

pytestmark = [pytest.mark.local_model, pytest.mark.anyio]


async def inline(fn):  # type: ignore[no-untyped-def]  # the supervisor's runner, run in place
    return fn()


def local_deps(world: World, monkeypatch: pytest.MonkeyPatch) -> IdleDeps:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    # BaseSettings supports _env_file; its synthesized signature omits that private option.
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue] - runtime-only argument
    services = build_action_workflow_services(world.store, world.clock)
    return IdleDeps(
        store=services.store,
        traces=world.traces,
        lifecycle=services.lifecycle,
        offers=services.offers,
        index=services.index,
        model=build_agent_model(settings),
        model_lock=anyio.Lock(),
        blocking=inline,
        ctx=world.ctx,
        channel=None,
        undos=None,
        clock=world.clock,
    )


def put(world: World, bound: BindingClass, value: str) -> ActionTrace:
    call = TracedCall(
        index=0,
        tool="calendar_read",
        args=(TracedArg(name="day", binding_class=bound, value=value),),
        result_kind=ResultKind.ITEMS,
    )
    trace = ActionTrace(
        trace_id="atr_local",
        turn_id="turn_local",
        message_event=world.event(OWNER, "evt_local"),
        interface=OwnerInterface.TELEGRAM,
        resource_id="chat_1",
        at=world.clock.now(),
        answered=True,
        calls=(call,),
    )
    assert world.traces.record(world.ctx, trace)
    return trace


async def test_the_real_namer_names_a_workflow_with_a_valid_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path)
    put(world, BindingClass.INPUT_DATE, "2026-12-01")
    world.clock.advance(timedelta(minutes=11))
    report = await draft_pass(local_deps(world, monkeypatch))
    (stored,) = world.workflows.list(world.ctx)
    assert (report.count, report.model_calls) == (1, 1)
    assert not stored.workflow.name.startswith("calendar-read-calendar-read-")  # the model's own
    world.store.close()


async def test_the_real_labeller_picks_an_offered_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path)
    put(world, BindingClass.UNCLASSIFIED, "2026-12-01")
    world.clock.advance(timedelta(minutes=11))
    report = await draft_pass(local_deps(world, monkeypatch))
    settled = world.traces.get(world.ctx, "atr_local")
    assert settled is not None and settled.status in (TraceStatus.DRAFTED, TraceStatus.SKIPPED)
    assert report.model_calls == 2 or settled.status is TraceStatus.SKIPPED  # a labeller was asked
    world.store.close()
