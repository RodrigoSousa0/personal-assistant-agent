"""Workflow memory: approved workflows as retrievable procedures (D5.6b; AD-26 item 3, AWM).

An approved workflow is indexed in corpus `workflow` of the shared chunk index as one short
document: the task family and its everyday words, the site, the typed inputs it sends, and a
summary of its steps by operation. Everything in that text is something code owns (the family
lexicon below, the registered site and host, field names, operation names). No page text, locator
value or literal from a URL ever enters it, so nothing a site says can make a workflow easier or
harder to find, and the corpus holds a procedure, never evidence.

A request finds a workflow by retrieval over those documents, not by name. The index only
nominates: the ladder then loads each nominee from the store and runs only an approved version
owned by the same owner, so a stale index row can never replay a retired workflow. Retiring a
workflow removes it from the index through the index's own expiry (`index_texts` with an expiry
that has passed, then `purge_expired`), because `memory/` offers no delete and is not edited here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.memory.chunk_index import MAX_QUERY_TERMS, ChunkIndex, ChunkQuery, TextItem
from pa.memory.chunks import Corpus, Structure
from pa.workflows.model import (
    ClickStep,
    ExtractListStep,
    FillStep,
    GotoStep,
    Workflow,
    WorkflowRole,
    WorkflowState,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

SOURCE_PREFIX = "workflow:"
SOURCE_KIND = "workflow"
HIT_LIMIT = 8
# What owners call each family, in plain words. Code-owned and finite: a new family adds a row.
FAMILY_WORDS = {
    "flight_search": (
        "flight flights plane airplane airfare ticket tickets airline fare fares trip travel "
        "price prices cheapest compare search find"
    ),
}
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "from",
        "with",
        "that",
        "this",
        "you",
        "your",
        "please",
        "can",
        "could",
        "would",
        "should",
        "what",
        "when",
        "where",
        "which",
        "have",
        "has",
        "had",
        "are",
        "was",
        "were",
        "not",
        "any",
        "all",
        "some",
        "into",
        "onto",
        "about",
        "over",
        "under",
        "then",
        "than",
        "its",
        "our",
        "out",
        "get",
        "got",
        "let",
        "lets",
        "need",
        "want",
        "like",
        "just",
    }
)
_WORD = re.compile(r"[a-z0-9]+")


def _plain(name: str) -> str:
    return name.replace("_", " ")


def task_text(workflow: Workflow) -> str:
    """The indexed description: family words, site, inputs and a step summary by operation."""
    route = any(isinstance(step, GotoStep) for step in workflow.steps) and not any(
        isinstance(step, FillStep | ClickStep) for step in workflow.steps
    )
    method = (
        "opens the search results page from a route over the typed inputs"
        if route
        else "fills the search form clicks search and waits for the results"
    )
    reads = sum(1 for step in workflow.steps if isinstance(step, ExtractListStep))
    return "\n".join(
        [
            f"Task {_plain(workflow.task_family)}: {FAMILY_WORDS.get(workflow.task_family, '')}.",
            f"Site {_plain(workflow.site_key)} at {' '.join(workflow.approved_hosts)}.",
            "Inputs " + " ".join(_plain(name) for name in workflow.outbound_fields) + ".",
            f"Steps: {len(workflow.steps)} in total; it {method}; "
            f"then reads {reads} list of flight offers as typed records.",
        ]
    )


def build_query(task_family: str, site_key: str | None, phrase: str) -> str:
    """At most eight distinct words, family first, then the site, then the owner's own words."""
    words: list[str] = []

    def add(text: str, *, keep_short: bool = False) -> None:
        for word in _WORD.findall(text.lower()):
            if word in _STOPWORDS or (len(word) < 3 and not keep_short):
                continue
            if word not in words and len(words) < MAX_QUERY_TERMS:
                words.append(word)

    add(_plain(task_family))
    if site_key is not None:
        add(_plain(site_key), keep_short=True)  # `site a` and `site b` differ in one letter
    add(phrase)
    return " ".join(words)


@dataclass(frozen=True, slots=True)
class WorkflowHit:
    workflow_id: str
    rank: int
    score: float


class WorkflowMemory:
    def __init__(self, store: Store, workflows: WorkflowStore, clock: Clock) -> None:
        self._index = ChunkIndex(store)
        self._workflows = workflows
        self._clock = clock

    def _item(self, stored: StoredWorkflow, *, expires_at: datetime | None = None) -> TextItem:
        workflow = stored.workflow
        return TextItem(
            source_kind=SOURCE_KIND,
            source_ref=SOURCE_PREFIX + workflow.workflow_id,
            text=task_text(workflow),
            structure=Structure.DOCUMENT,
            label=workflow.task_family,
            title=f"{workflow.task_family} on {workflow.site_key}",
            at=stored.created_at,
            expires_at=expires_at,
        )

    def refresh(self, ctx: TrustedContext, workflow_id: str) -> None:
        """Make the index agree with the store for one workflow: its approved version is indexed
        (replacing an older version's text), and a workflow with none is removed."""
        versions = self._workflows.versions(ctx, workflow_id)
        approved = [
            stored
            for stored in versions
            if stored.state is WorkflowState.APPROVED
            and stored.workflow.role is WorkflowRole.WORKFLOW
        ]
        if approved:
            self._index.index_texts(ctx, Corpus.WORKFLOW, [self._item(approved[-1])])
            return
        if not versions:
            return
        last = versions[-1]
        expires = max(self._clock.now(), last.created_at + timedelta(microseconds=1))
        self._index.index_texts(ctx, Corpus.WORKFLOW, [self._item(last, expires_at=expires)])
        self._index.purge_expired(ctx, expires)

    def sync(self, ctx: TrustedContext) -> None:
        """Reconcile the whole corpus with the store, for recovery after a crash between an
        approval and its indexing. Idempotent; the ladder does not call it per request."""
        for workflow_id in sorted(
            {v.workflow.workflow_id for v in self._workflows.list_versions(ctx)}
        ):
            self.refresh(ctx, workflow_id)

    def search(
        self,
        ctx: TrustedContext,
        *,
        task_family: str,
        site_key: str | None,
        phrase: str,
    ) -> tuple[WorkflowHit, ...]:
        """Nominees for a request, best first. Typed family and site come from trusted routing;
        the phrase is the owner's own words."""
        now = self._clock.now()
        result = self._index.search(
            ctx,
            ChunkQuery(
                corpora=(Corpus.WORKFLOW,),
                query=build_query(task_family, site_key, phrase),
                cutoff=now,
                now=now,
                limit=HIT_LIMIT,
            ),
        )
        seen: set[str] = set()
        hits: list[WorkflowHit] = []
        for hit in result.hits:
            if hit.source_ref.startswith(SOURCE_PREFIX) and hit.source_ref not in seen:
                seen.add(hit.source_ref)
                hits.append(
                    WorkflowHit(
                        hit.source_ref.removeprefix(SOURCE_PREFIX), len(hits) + 1, hit.score
                    )
                )
        return tuple(hits)
