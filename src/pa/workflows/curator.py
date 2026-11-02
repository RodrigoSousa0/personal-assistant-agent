"""The curator: archive workflows that are stale or were never used (D5.6c; AD-25 item 6).

It follows the Hermes curator pattern (MIT): a code-owned sweep with fixed thresholds and no model.
It only takes capability away and only by retiring: no row is ever deleted (the store's trigger
forbids it as well), a retired workflow leaves workflow memory so retrieval stops proposing it,
and a fresh discovery may propose it again as a new candidate. Staleness is re-judged inside the
store's transaction, so a run recorded after the sweep started keeps its version.

Not built here: merging duplicates and the read-only health checks the decision also names.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.workflows.memory import WorkflowMemory
from pa.workflows.model import WorkflowRole, WorkflowState
from pa.workflows.store import ArchiveVerdict, WorkflowStore

_ARCHIVED = frozenset(
    {
        ArchiveVerdict.ARCHIVED_UNUSED,
        ArchiveVerdict.ARCHIVED_STALE,
        ArchiveVerdict.ARCHIVED_CANDIDATE,
    }
)


@dataclass(frozen=True, slots=True)
class CuratorPolicy:
    unused_after: timedelta = timedelta(days=90)  # no run (or no run since approval) for this long
    candidate_after: timedelta = timedelta(days=30)  # an unapproved candidate this old is dropped


@dataclass(frozen=True, slots=True)
class Archived:
    workflow_id: str
    version: int
    verdict: ArchiveVerdict


@dataclass(frozen=True, slots=True)
class CuratorReport:
    archived: tuple[Archived, ...]
    kept: int


class Curator:
    def __init__(
        self,
        workflows: WorkflowStore,
        clock: Clock,
        memory: WorkflowMemory | None = None,
        policy: CuratorPolicy | None = None,
    ) -> None:
        self._workflows = workflows
        self._clock = clock
        self._memory = memory
        self._policy = policy or CuratorPolicy()

    def sweep(self, ctx: TrustedContext) -> CuratorReport:
        now = self._clock.now()
        archived: list[Archived] = []
        kept = 0
        touched: set[str] = set()
        # Workflows before fragments: a fragment whose only parent was archived just now can go too.
        versions = sorted(
            self._workflows.list_versions(ctx),
            key=lambda v: (v.workflow.role is WorkflowRole.FRAGMENT, v.workflow.workflow_id),
        )
        for stored in versions:
            if stored.state is WorkflowState.RETIRED:
                continue
            window = (
                self._policy.candidate_after
                if stored.state is WorkflowState.CANDIDATE
                else self._policy.unused_after
            )
            verdict = self._workflows.archive_idle(
                ctx, stored.workflow.workflow_id, stored.workflow.version, cutoff=now - window
            )
            if verdict in _ARCHIVED:
                archived.append(
                    Archived(stored.workflow.workflow_id, stored.workflow.version, verdict)
                )
                touched.add(stored.workflow.workflow_id)
            else:
                kept += 1
        if self._memory is not None:
            for workflow_id in sorted(touched):
                self._memory.refresh(ctx, workflow_id)
        return CuratorReport(tuple(archived), kept)
