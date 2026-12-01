"""D7.6a acceptance 6: erasing the message a trace and a workflow came from deletes both, with the
workflow's index chunk and vector, blanks its history text, and the preview counts and reads back
each of them."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.action_workflows.store import SqliteActionWorkflowStore
from pa.action_workflows.traces import SqliteActionTraceStore
from pa.core.action_workflows import ActionWorkflowState
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.erasure_reach import ErasureStore, reach_of_events, read_back
from pa.db.store import open_store
from tests.action_workflow_support import changes_workflow, reads_workflow, trace_of
from tests.integration.skill_support import NOW, OWNER_A, OWNER_B, World, fixture_ctx


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "awf.db") as store:
        built = World(store, VirtualClock(NOW))
        built.add_owner(OWNER_A)
        built.add_owner(OWNER_B)
        yield built


def seeded(world: World, owner: str = OWNER_A):
    """A trace and a workflow derived from one message, with an index chunk and a vector."""
    ctx = fixture_ctx(owner)  # type: ignore[arg-type]
    event = world.event(ctx.owner_id, "awf_src").source_event_id
    workflows = SqliteActionWorkflowStore(world.store, world.clock)
    traces = SqliteActionTraceStore(world.store, world.clock)
    wf = reads_workflow()
    assert traces.record(ctx, trace_of(event=event))
    workflows.create_draft(ctx, wf, wf.source_trace_id, [f"event:{event}"])
    with world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO action_workflow_history (owner_id, workflow_id, version, op, actor,"
            " reason_code, at, detail_text) VALUES (?, ?, 1, 'check', 'check', 'x', ?, 'a line')",
            (ctx.owner_id, wf.workflow_id, to_text(NOW)),
        )
        conn.execute(
            "INSERT INTO retrieval_chunks (chunk_id, owner_id, corpus, source_kind, source_ref,"
            " ordinal, span_start, span_end, header, text, content_hash, lexical_length,"
            " chunker_version, created_at) VALUES ('chk_awf', ?, 'workflow', 'workflow', ?, 0, 0,"
            " 4, 'h', 'text', ?, 1, 1, ?)",
            (ctx.owner_id, f"awf:{wf.workflow_id}", content_hash("text"), to_text(NOW)),
        )
        conn.execute(
            "INSERT INTO vector_generations (owner_id, model, model_digest, dimension,"
            " prefix_scheme, chunker_version, state, created_at, completed_at)"
            " VALUES (?, 'm', 'd', 1, 'p', 1, 'complete', ?, ?)",
            (ctx.owner_id, to_text(NOW), to_text(NOW)),
        )
        conn.execute(
            "INSERT INTO chunk_vectors (generation_id, chunk_id, owner_id, content_hash, vector)"
            " VALUES (last_insert_rowid(), 'chk_awf', ?, ?, x'0000803f')",
            (ctx.owner_id, content_hash("text")),
        )
    return ctx, event, wf, workflows, traces


def count(world: World, sql: str) -> int:
    with world.store.db.reader() as conn:
        return conn.execute(sql).fetchone()[0]


def test_action_workflow_erasure(world: World) -> None:
    ctx, event, wf, workflows, traces = seeded(world)
    with world.store.db.reader() as conn:
        reach = reach_of_events(conn, ctx, [event])
    assert reach.count(ErasureStore.ACTION_TRACES) == 1
    assert reach.count(ErasureStore.ACTION_WORKFLOWS) == 1
    assert reach.count(ErasureStore.ACTION_WORKFLOW_HISTORY) == 1  # the one that holds text
    assert reach.count(ErasureStore.ACTION_WORKFLOW_CHUNKS) == 1
    assert reach.count(ErasureStore.VECTORS) == 1

    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event,))

    assert traces.get(ctx, "atr_one") is None and workflows.get(ctx, wf.workflow_id) is None
    assert count(world, "SELECT count(*) FROM retrieval_chunks WHERE corpus = 'workflow'") == 0
    assert count(world, "SELECT count(*) FROM chunk_vectors") == 0
    assert count(world, "SELECT count(*) FROM action_workflow_derivations") == 0
    history = workflows.history(ctx, wf.workflow_id)
    assert [h.op.value for h in history] == ["create", "check", "erase"]
    assert (
        count(world, "SELECT count(*) FROM action_workflow_history WHERE detail_text IS NOT NULL")
        == 0
    )
    with world.store.db.reader() as conn:
        left = read_back(conn, ctx, reach).left
        # The body text stays because this test marks the event by SQL, not `erase_event_body`.
        assert set(left) <= {ErasureStore.MESSAGE_TEXTS}, left


def test_a_retraction_erases_the_same_things(world: World) -> None:
    ctx, event, wf, workflows, traces = seeded(world)
    later = world.event(ctx.owner_id, "awf_later").source_event_id
    with world.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_retractions (owner_id, event_id, retracted_by_event_id,"
            " retracted_at) VALUES (?, ?, ?, ?)",
            (ctx.owner_id, event, later, to_text(NOW)),
        )
    assert traces.get(ctx, "atr_one") is None and workflows.get(ctx, wf.workflow_id) is None
    assert count(world, "SELECT count(*) FROM retrieval_chunks WHERE corpus = 'workflow'") == 0


def test_another_owners_workflow_and_an_unrelated_workflow_stay(world: World) -> None:
    ctx, event, _wf, workflows, _ = seeded(world)
    keep = changes_workflow()
    other_event = world.event(ctx.owner_id, "awf_keep").source_event_id
    workflows.create_draft(ctx, keep, keep.source_trace_id, [f"event:{other_event}"])
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event,))
    assert workflows.get(ctx, keep.workflow_id) is not None
    assert workflows.get(fixture_ctx(OWNER_B), keep.workflow_id) is None
    assert workflows.get(ctx, keep.workflow_id).state is ActionWorkflowState.DRAFT  # type: ignore[union-attr]


def test_a_draft_or_trace_from_an_erased_message_is_refused(world: World) -> None:
    ctx, event, _wf, workflows, traces = seeded(world)
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (event,))
    with pytest.raises(PaError) as late_trace:
        traces.record(ctx, trace_of(trace_id="atr_late", turn="turn_late", event=event))
    assert late_trace.value.category is ErrorCategory.STALE_REVISION
    other = reads_workflow(workflow_id="aw_late", trace_id="atr_x", shape="z")
    with pytest.raises(PaError):
        workflows.create_draft(ctx, other, "atr_x", [f"event:{event}"])
