"""The bundle of action-workflow services, built once per process (AD-35, D7.6a).

`pa.app` builds it once and hands the same object to the chat environment (for the hooks) and to the
supervisor's idle step. Later slices replace the stubs in it (`runner`, `lifecycle`, `offers`,
`index`) by passing real ones to `build_action_workflow_services`; nothing else changes.
"""

from __future__ import annotations

from dataclasses import dataclass

from pa.action_workflows.lifecycle import (
    ActionWorkflowLifecycle,
    NullWorkflowIndex,
    StoreLifecycle,
    WorkflowIndex,
)
from pa.action_workflows.offers import UnbuiltOffers, WorkflowOffers
from pa.action_workflows.runner import ActionRunner, UnbuiltRunner
from pa.action_workflows.store import ActionWorkflowStore, SqliteActionWorkflowStore
from pa.action_workflows.traces import ActionTraceStore, SqliteActionTraceStore
from pa.core.clock import Clock
from pa.db.store import Store


@dataclass(frozen=True, slots=True)
class ActionWorkflowServices:
    store: ActionWorkflowStore
    traces: ActionTraceStore
    lifecycle: ActionWorkflowLifecycle
    offers: WorkflowOffers
    index: WorkflowIndex
    runner: ActionRunner


def build_action_workflow_services(
    store: Store,
    clock: Clock,
    *,
    index: WorkflowIndex | None = None,
    offers: WorkflowOffers | None = None,
    runner: ActionRunner | None = None,
    lifecycle: ActionWorkflowLifecycle | None = None,
) -> ActionWorkflowServices:
    workflows = SqliteActionWorkflowStore(store, clock)
    the_index = index if index is not None else NullWorkflowIndex()
    return ActionWorkflowServices(
        store=workflows,
        traces=SqliteActionTraceStore(store, clock),
        lifecycle=lifecycle if lifecycle is not None else StoreLifecycle(workflows, the_index),
        offers=offers if offers is not None else UnbuiltOffers(),
        index=the_index,
        runner=runner if runner is not None else UnbuiltRunner(),
    )
