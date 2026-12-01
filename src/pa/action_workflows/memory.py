"""The retrieval index of action workflows: corpus `workflow`, `source_ref = 'awf:<workflow_id>'`.

It only nominates. The pack and the tool load each nominee from the store and keep only an active
one of this owner, so a stale chunk can never run a retired workflow. It never reads the web
workflows' `workflow:` chunks and they never read these.

A connection forget deletes every `workflow`-corpus chunk owner-wide, the `awf:` ones of active
workflows included (migration 042's triggers). So `search` heals the index first: an active
workflow with no chunk is indexed again, which keeps it findable after any such loss.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import timedelta

from pa.action_workflows.lifecycle import IndexHit
from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.core.action_workflows import ActionStepKind, StoredActionWorkflow
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.memory.chunk_index import MAX_QUERY_TERMS, ChunkIndex, ChunkQuery, TextItem
from pa.memory.chunks import Corpus, Structure

SOURCE_PREFIX = "awf:"
SOURCE_KIND = "workflow"
MAX_QUERY_CHARS = 256
_WORD = re.compile(r"[^\W_]{3,}")


def index_text(stored: StoredActionWorkflow) -> str:
    """What is indexed, from fields code validated: name, the use-when line, input names and the
    tools the steps call. No constant, ID or step argument."""
    wf = stored.workflow
    tools = [
        (s.tool.value if s.tool is not None else s.use.value if s.use is not None else "")
        for s in wf.steps
        if s.kind in (ActionStepKind.CALL, ActionStepKind.CHANGE, ActionStepKind.USE)
    ]
    return "\n".join(
        [
            f"Workflow {wf.name.replace('-', ' ')}: {wf.use_when}",
            "Inputs " + " ".join(slot.name.replace("_", " ") for slot in wf.inputs) + ".",
            "Tools " + " ".join(t.replace("_", " ") for t in tools) + ".",
        ]
    )


def query_of(message: str) -> str:
    """At most eight distinct words of the owner's message, as the lexical lane takes them."""
    words = dict.fromkeys(_WORD.findall(message.lower()))
    return " ".join(list(words)[:MAX_QUERY_TERMS])[:MAX_QUERY_CHARS]


class AwfIndex:
    """Satisfies `WorkflowIndex`."""

    def __init__(
        self,
        store: Store,
        workflows: SqliteActionWorkflowStore,
        clock: Clock,
        *,
        chunks: ChunkIndex | None = None,
    ) -> None:
        self._store = store
        self._workflows = workflows
        self._clock = clock
        self._chunks = chunks if chunks is not None else ChunkIndex(store)

    def _item(self, stored: StoredActionWorkflow, *, expired: bool = False) -> TextItem:
        expires = None
        if expired:
            expires = max(self._clock.now(), stored.created_at + timedelta(microseconds=1))
        return TextItem(
            source_kind=SOURCE_KIND,
            source_ref=SOURCE_PREFIX + stored.workflow_id,
            text=index_text(stored),
            structure=Structure.DOCUMENT,
            label="action_workflow",
            title=stored.workflow.name,
            at=stored.created_at,
            expires_at=expires,
        )

    def index(self, ctx: TrustedContext, stored: StoredActionWorkflow) -> None:
        self._chunks.index_texts(ctx, Corpus.WORKFLOW, [self._item(stored)])

    def remove(self, ctx: TrustedContext, workflow_id: str) -> None:
        """The past-expiry plus purge pattern: `memory/` offers no delete."""
        found = self._workflows.get(ctx, workflow_id)
        if found is None:
            return
        item = self._item(found, expired=True)
        self._chunks.index_texts(ctx, Corpus.WORKFLOW, [item])
        assert item.expires_at is not None  # noqa: S101 - set by `expired=True`
        self._chunks.purge_expired(ctx, item.expires_at, corpus=Corpus.WORKFLOW)

    def indexed(self, ctx: TrustedContext) -> set[str]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT DISTINCT source_ref FROM retrieval_chunks"
                " WHERE owner_id = ? AND corpus = ? AND source_ref LIKE ?",
                (ctx.owner_id, Corpus.WORKFLOW.value, SOURCE_PREFIX + "%"),
            ).fetchall()
        return {str(r["source_ref"]).removeprefix(SOURCE_PREFIX) for r in rows}

    def heal(self, ctx: TrustedContext) -> int:
        """Index again every active workflow whose chunk is gone; returns how many."""
        present = self.indexed(ctx)
        missing = [s for s in self._workflows.list_active(ctx) if s.workflow_id not in present]
        for stored in missing:
            self.index(ctx, stored)
        return len(missing)

    def search(self, ctx: TrustedContext, message: str, limit: int = 3) -> Sequence[IndexHit]:
        text = query_of(message)
        if not text:
            return ()
        self.heal(ctx)
        now = self._clock.now()
        found = self._chunks.search(
            ctx,
            ChunkQuery(corpora=(Corpus.WORKFLOW,), query=text, cutoff=now, now=now, limit=8),
        )
        seen: dict[str, IndexHit] = {}
        for hit in found.hits:
            if hit.source_ref.startswith(SOURCE_PREFIX):
                seen.setdefault(
                    hit.source_ref, IndexHit(hit.source_ref.removeprefix(SOURCE_PREFIX), hit.score)
                )
        return tuple(seen.values())[:limit]
