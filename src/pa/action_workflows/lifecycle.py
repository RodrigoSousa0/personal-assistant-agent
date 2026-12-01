"""Moving a workflow between states, with the retrieval index kept in step (AD-35; D7.6c).

The state move goes through the store first (its rules decide), the index second: a stale index row
is harmless because a run loads the workflow from the store and checks its state, so an index
fault is logged by class and never undoes the move. The index holds corpus `workflow` chunks with
`source_ref = 'awf:<workflow_id>'`, which migration 042's erasure triggers delete.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.core.action_workflows import (
    ActionWorkflowState,
    ActivationVia,
    HistoryActor,
    StoredActionWorkflow,
)
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory, PaError

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IndexHit:
    workflow_id: str
    score: float


class WorkflowIndex(Protocol):
    def index(self, ctx: TrustedContext, stored: StoredActionWorkflow) -> None: ...

    def remove(self, ctx: TrustedContext, workflow_id: str) -> None: ...

    def search(self, ctx: TrustedContext, message: str, limit: int = 3) -> Sequence[IndexHit]: ...


class NullWorkflowIndex:
    """No index (a fixture run, or before D7.6c): nothing is nominated."""

    def index(self, ctx: TrustedContext, stored: StoredActionWorkflow) -> None:
        return None

    def remove(self, ctx: TrustedContext, workflow_id: str) -> None:
        return None

    def search(self, ctx: TrustedContext, message: str, limit: int = 3) -> Sequence[IndexHit]:
        return ()


class ActionWorkflowLifecycle(Protocol):
    def activate(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        via: ActivationVia,
        *,
        expected_hash: str,
    ) -> StoredActionWorkflow: ...

    def deactivate(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow: ...

    def archive(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow: ...

    def remove(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow: ...


class StoreLifecycle:
    def __init__(self, store: SqliteActionWorkflowStore, index: WorkflowIndex) -> None:
        self._store = store
        self._index = index

    def activate(
        self,
        ctx: TrustedContext,
        stored: StoredActionWorkflow,
        via: ActivationVia,
        *,
        expected_hash: str,
    ) -> StoredActionWorkflow:
        done = self._store.set_state(
            ctx,
            stored.workflow_id,
            stored.version,
            ActionWorkflowState.ACTIVE,
            expected_hash,
            via,
            "switched_on",
        )
        self._safely(lambda: self._index.index(ctx, done))
        return done

    def deactivate(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow:
        return self._leave(ctx, workflow_id, version, ActionWorkflowState.OFF, actor)

    def archive(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow:
        return self._leave(ctx, workflow_id, version, ActionWorkflowState.ARCHIVED, actor)

    def remove(
        self, ctx: TrustedContext, workflow_id: str, version: int, actor: HistoryActor
    ) -> StoredActionWorkflow:
        return self._leave(ctx, workflow_id, version, ActionWorkflowState.REMOVED, actor)

    def _leave(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        to: ActionWorkflowState,
        actor: HistoryActor,
    ) -> StoredActionWorkflow:
        current = self._store.get(ctx, workflow_id, version)
        if current is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown action workflow version")
        done = self._store.set_state(
            ctx, workflow_id, version, to, current.payload_hash, None, to.value, actor=actor
        )
        self._safely(lambda: self._index.remove(ctx, workflow_id))
        return done

    @staticmethod
    def _safely(work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as exc:
            _LOG.warning("action workflow index not updated (%s)", type(exc).__name__)
