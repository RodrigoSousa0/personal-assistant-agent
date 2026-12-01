"""D7.6a acceptance 3, 4 and 5: the store's state machine, owner scoping and duplicate turns."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from itertools import product
from pathlib import Path

import pytest

from pa.action_workflows.store import ShapeRefused, ShapeStatus
from pa.core.action_workflows import (
    LEGAL_TRANSITIONS,
    ActionWorkflowState,
    ActivationVia,
    TraceStatus,
)
from pa.core.models import TrustedChannel
from pa.core.results import ErrorCategory, PaError
from tests.action_workflow_support import (
    OTHER,
    World,
    changes_workflow,
    ctx_of,
    reads_workflow,
    trace_of,
)

S = ActionWorkflowState


@pytest.fixture
def world(tmp_path: Path):
    w = World(tmp_path)
    yield w
    w.store.close()


def move(w: World, wf, to: S, via: ActivationVia | None = None):
    return w.workflows.set_state(w.ctx, wf.workflow_id, 1, to, w.hash_of(wf), via)


def test_store_refuses_an_illegal_move_and_a_stale_hash(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    with pytest.raises(PaError) as illegal:
        move(world, wf, S.ACTIVE, ActivationVia.OWNER_COMMAND)  # a draft is not checked yet
    assert illegal.value.category is ErrorCategory.STALE_REVISION
    with pytest.raises(PaError) as stale:
        world.workflows.set_state(world.ctx, wf.workflow_id, 1, S.CHECKED, "sha256:" + "0" * 64)
    assert stale.value.category is ErrorCategory.STALE_REVISION
    assert move(world, wf, S.CHECKED).state is S.CHECKED


def test_store_activation_rules_for_changes_and_reads(world: World) -> None:
    reads, changes = reads_workflow(), changes_workflow()
    world.draft(reads)
    world.draft(changes, event="evt_2")
    for wf in (reads, changes):
        move(world, wf, S.CHECKED)
    with pytest.raises(PaError) as denied:
        move(world, changes, S.ACTIVE, ActivationVia.AUTO_READS)
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        move(world, changes, S.ACTIVE, ActivationVia.OWNER_COMMAND)
    with pytest.raises(PaError):
        move(world, changes, S.ACTIVE, None)
    assert move(world, changes, S.ACTIVE, ActivationVia.OWNER_CODE).state is S.ACTIVE
    assert move(world, reads, S.ACTIVE, ActivationVia.AUTO_READS).activated_via is not None
    with pytest.raises(PaError):  # a way is named only to switch on
        move(world, reads, S.OFF, ActivationVia.OWNER_CODE)


def test_the_database_also_refuses_a_changes_workflow_switched_on_without_the_code(
    world: World,
) -> None:
    wf = changes_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    with world.store.writer.transaction() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE action_workflows SET state = 'active', activated_via = 'owner_command'"
            " WHERE workflow_id = ?",
            (wf.workflow_id,),
        )


def test_the_sql_state_table_equals_the_python_table(world: World) -> None:
    """Every pair of states is tried against the trigger and must agree with LEGAL_TRANSITIONS."""
    wf = reads_workflow()
    world.draft(wf)
    for n, (old, new) in enumerate(p for p in product(S, S) if p[0] is not p[1]):
        with world.store.writer.transaction() as conn:
            conn.execute("PRAGMA ignore_check_constraints = ON")  # only the trigger is under test
            # The trigger guards updates, so each pair starts from a row inserted in `old`.
            conn.execute(
                "INSERT INTO action_workflows SELECT owner_id, ?, version, ?, ?, effect_class,"
                " name, use_when, definition_json, payload_hash, parent_version, source_trace_id,"
                " pinned, created_at, NULL, NULL, NULL, 0, NULL FROM action_workflows"
                " WHERE workflow_id = ?",
                (f"aw_pair{n}", old.value, f"sha256:{n:064x}", wf.workflow_id),
            )
            try:
                conn.execute(
                    "UPDATE action_workflows SET state = ? WHERE workflow_id = ?",
                    (new.value, f"aw_pair{n}"),
                )
                legal = True
            except sqlite3.DatabaseError:  # RAISE(ABORT) from the trigger
                legal = False
            conn.execute("PRAGMA ignore_check_constraints = OFF")
        assert legal == (new in LEGAL_TRANSITIONS[old]), (old, new)


def test_store_refuses_a_second_draft_of_a_shape_while_it_is_live_or_just_rejected(
    world: World,
) -> None:
    wf = reads_workflow()
    world.draft(wf)
    again = reads_workflow(workflow_id="aw_again", trace_id="atr_again")
    with pytest.raises(ShapeRefused) as live:
        world.draft(again)  # a draft is a live row: the shape exists
    assert live.value.status is ShapeStatus.EXISTS
    move(world, wf, S.REJECTED)
    with pytest.raises(ShapeRefused) as rejected:
        world.draft(again)  # a rejected one holds the shape for 30 days, like a removed one
    assert rejected.value.status is ShapeStatus.REMOVED_RECENTLY


def test_a_draft_the_curator_rejected_can_be_drafted_again_after_30_days(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    world.workflows.set_state(
        world.ctx, wf.workflow_id, 1, S.REJECTED, world.hash_of(wf), reason="unchecked"
    )
    again = reads_workflow(workflow_id="aw_again", trace_id="atr_again")
    world.clock.advance(timedelta(days=29))
    assert world.workflows.shape_status(world.ctx, again.shape_hash) is ShapeStatus.REMOVED_RECENTLY
    world.clock.advance(timedelta(days=2))
    assert world.workflows.shape_status(world.ctx, again.shape_hash) is ShapeStatus.NEW
    assert world.draft(again, event="evt_2").state is S.DRAFT


def test_a_superseded_shape_is_taken_for_30_days_only(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    move(world, wf, S.ACTIVE, ActivationVia.AUTO_READS)
    fix = wf.model_copy(
        update={"version": 2, "parent_version": 1, "shape_hash": "sha256:" + "7" * 64}
    )
    stored = world.workflows.new_version(world.ctx, fix, 1, ["event:evt_1"])
    world.workflows.set_state(world.ctx, "aw_one", 2, S.CHECKED, stored.payload_hash)
    world.workflows.set_state(
        world.ctx, "aw_one", 2, S.ACTIVE, stored.payload_hash, ActivationVia.AUTO_READS
    )
    assert world.workflows.shape_status(world.ctx, wf.shape_hash) is ShapeStatus.REMOVED_RECENTLY
    world.clock.advance(timedelta(days=31))
    assert world.workflows.shape_status(world.ctx, wf.shape_hash) is ShapeStatus.NEW


def test_store_refuses_a_shape_removed_under_30_days_ago_and_allows_it_later(
    world: World,
) -> None:
    wf = reads_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    move(world, wf, S.REMOVED)
    again = reads_workflow(workflow_id="aw_again", trace_id="atr_again")
    with pytest.raises(ShapeRefused) as refused:
        world.draft(again)
    assert refused.value.status is ShapeStatus.REMOVED_RECENTLY
    world.clock.advance(timedelta(days=31))
    assert world.workflows.shape_status(world.ctx, again.shape_hash) is ShapeStatus.NEW
    assert world.draft(again).state is S.DRAFT


def test_a_new_version_supersedes_the_active_one_and_needs_the_parent(world: World) -> None:
    from pa.core.action_workflows import ActionWorkflow

    wf = reads_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    move(world, wf, S.ACTIVE, ActivationVia.AUTO_READS)
    v2 = ActionWorkflow.model_validate(
        {**wf.model_dump(), "version": 2, "parent_version": 1, "use_when": "a better line"}
    )
    world.workflows.new_version(world.ctx, v2, 1, ["event:evt_1"])
    with pytest.raises(PaError):  # no branching: v3 must follow v2
        world.workflows.new_version(
            world.ctx,
            ActionWorkflow.model_validate({**v2.model_dump(), "version": 2}),
            1,
            ["event:evt_1"],
        )
    world.workflows.set_state(world.ctx, wf.workflow_id, 2, S.CHECKED, world.hash_of(v2))
    world.workflows.set_state(
        world.ctx, wf.workflow_id, 2, S.ACTIVE, world.hash_of(v2), ActivationVia.OWNER_COMMAND
    )
    assert world.workflows.get(world.ctx, wf.workflow_id, 1).state is S.SUPERSEDED  # type: ignore[union-attr]
    assert [s.version for s in world.workflows.list_active(world.ctx)] == [2]


def test_store_is_owner_scoped(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    other = ctx_of(OTHER)
    assert world.workflows.get(other, wf.workflow_id) is None
    assert world.workflows.list(other) == ()
    assert world.workflows.shape_status(other, wf.shape_hash) is ShapeStatus.NEW
    with pytest.raises(PaError) as unknown:
        world.workflows.set_state(other, wf.workflow_id, 1, S.REMOVED, world.hash_of(wf))
    assert unknown.value.category is ErrorCategory.INVALID_INPUT
    assert world.workflows.get(world.ctx, wf.workflow_id) is not None


def test_a_worker_cannot_switch_on_for_the_owner(world: World) -> None:
    wf = reads_workflow()
    world.draft(wf)
    move(world, wf, S.CHECKED)
    worker = ctx_of(channel=TrustedChannel.WORKER)
    with pytest.raises(PaError) as denied:
        world.workflows.set_state(
            worker, wf.workflow_id, 1, S.ACTIVE, world.hash_of(wf), ActivationVia.OWNER_COMMAND
        )
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED


def test_signals_and_reviews_merge_and_a_repeat_is_one_row(world: World) -> None:
    from pa.action_workflows.store import WorkflowSignal
    from pa.core.action_workflows import SignalKind

    wf = reads_workflow()
    world.draft(wf)
    signal = WorkflowSignal(
        workflow_id=wf.workflow_id, version=1, kind=SignalKind.STEP_FAILED, at=world.clock.now()
    )
    assert world.workflows.record_signal(world.ctx, signal) is True
    assert world.workflows.record_signal(world.ctx, signal) is False
    first = world.workflows.open_review(world.ctx, wf.workflow_id)
    again = world.workflows.open_review(world.ctx, wf.workflow_id)
    assert first.opened_at == again.opened_at and again.signal_count == 1
    assert world.workflows.close_review(world.ctx, wf.workflow_id) is True


def test_model_calls_persist_per_role_and_window(world: World) -> None:
    from pa.core.action_workflows import ModelRole

    world.workflows.record_model_call(world.ctx, ModelRole.NAMER, "ok")
    day = world.clock.now() - timedelta(days=1)
    assert world.workflows.model_calls_since(world.ctx, ModelRole.NAMER, day) == 1
    assert world.workflows.model_calls_since(world.ctx, ModelRole.CHOOSER, day) == 0
    assert world.workflows.model_calls_since(ctx_of(OTHER), ModelRole.NAMER, day) == 0


def test_duplicate_turn_is_one_trace(world: World) -> None:
    trace = trace_of()
    assert world.traces.record(world.ctx, trace) is True
    again = trace_of(trace_id="atr_other")  # the same turn delivered again
    assert world.traces.record(world.ctx, again) is False
    assert [t.trace_id for t in world.traces.pending(world.ctx)] == ["atr_one"]
    assert world.traces.mark(world.ctx, "atr_one", TraceStatus.SKIPPED, _reason()) is True
    assert world.traces.mark(world.ctx, "atr_one", TraceStatus.REJECTED) is False  # settled once
    assert world.traces.pending(world.ctx) == ()
    assert world.traces.get(ctx_of(OTHER), "atr_one") is None


def _reason():
    from pa.core.action_workflows import SkipReason

    return SkipReason.NOT_ANSWERED
