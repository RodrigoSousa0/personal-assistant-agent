"""The idle pass of action workflows (AD-35 sections 3.2, 3.3, 3.7; D7.6a).

One supervisor step calls `action_workflow_pass` in idle time, under the model lock and after a
waiting owner question. It runs three passes in order, each a no-op until its slice fills its own
module: `draft_pass` (D7.6b, `draft.py`), `check_pass` (D7.6c, `check.py`) and `upkeep_pass`
(D7.6e, `upkeep.py`). `IdleDeps` is everything a pass may use; a pass never builds its own.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pa.action_workflows.check import check_pass
from pa.action_workflows.draft import draft_pass
from pa.action_workflows.report import PassReport
from pa.action_workflows.services import ActionWorkflowServices
from pa.action_workflows.upkeep import upkeep_pass
from pa.core.clock import Clock
from pa.core.models import TrustedContext

if TYPE_CHECKING:
    import anyio
    from pydantic_ai.models import Model

    from pa.action_workflows.lifecycle import ActionWorkflowLifecycle, WorkflowIndex
    from pa.action_workflows.offers import WorkflowOffers
    from pa.action_workflows.store import SqliteActionWorkflowStore
    from pa.action_workflows.traces import SqliteActionTraceStore
    from pa.channel.skill_confirm import SkillUndos
    from pa.ops.runtime import OwnerChannelPort


@dataclass(frozen=True, slots=True)
class IdlePass:
    draft: PassReport = field(default_factory=PassReport)
    check: PassReport = field(default_factory=PassReport)
    upkeep: PassReport = field(default_factory=PassReport)

    @property
    def worked(self) -> bool:
        return any(r.count or r.model_calls for r in (self.draft, self.check, self.upkeep))

    @property
    def model_calls(self) -> int:
        return self.draft.model_calls + self.check.model_calls + self.upkeep.model_calls

    @property
    def unavailable(self) -> bool:
        return any(r.unavailable for r in (self.draft, self.check, self.upkeep))


@dataclass(frozen=True, slots=True)
class IdleDeps:
    store: SqliteActionWorkflowStore
    traces: SqliteActionTraceStore
    lifecycle: ActionWorkflowLifecycle
    offers: WorkflowOffers
    index: WorkflowIndex
    model: Model
    model_lock: anyio.Lock
    blocking: Callable[[Callable[[], Any]], Any]  # the supervisor's `blocking` runner
    ctx: TrustedContext  # the owner's own context (never taken from a message)
    channel: OwnerChannelPort | None  # the open Telegram channel, or None
    undos: SkillUndos | None  # the book the Telegram tap handler holds (and so the desk's books)
    clock: Clock


async def action_workflow_pass(
    services: ActionWorkflowServices,
    *,
    model: Model,
    model_lock: anyio.Lock,
    blocking: Callable[[Callable[[], Any]], Any],
    ctx: TrustedContext,
    channel: OwnerChannelPort | None,
    undos: SkillUndos | None,
    clock: Clock,
) -> IdlePass:
    deps = IdleDeps(
        store=services.store,
        traces=services.traces,
        lifecycle=services.lifecycle,
        offers=services.offers,
        index=services.index,
        model=model,
        model_lock=model_lock,
        blocking=blocking,
        ctx=ctx,
        channel=channel,
        undos=undos,
        clock=clock,
    )
    drafted = await draft_pass(deps)
    checked = await check_pass(deps)
    upkept = await upkeep_pass(deps)
    return IdlePass(drafted, checked, upkept)
