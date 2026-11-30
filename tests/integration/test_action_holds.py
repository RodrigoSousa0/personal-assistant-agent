"""D7.6c acceptance 13: what erasure and a connection forget do to active workflows, their index
chunks and the items held for them. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import pytest

from pa.action_workflows.offers import OfferStatus
from pa.core.action_workflows import ActionWorkflowState
from pa.core.models import OwnerInterface
from pa.workflows.memory import WorkflowMemory
from pa.workflows.store import WorkflowStore
from tests.action_workflow_support import changes_workflow, reads_workflow
from tests.integration.action_run_support import Lab, RunScript, make_lab
from tests.integration.chat_support import Call

pytestmark = pytest.mark.anyio

DAY = "2026-11-30"
RUN_READS = Call("workflow", {"name": "what-is-on", "inputs": {"day": DAY}})


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    made = make_lab(tmp_path)
    made.rig.event("own1", "Standup", f"{DAY}T10:00:00+01:00", f"{DAY}T10:30:00+01:00")
    return made


def chunks(lab: Lab) -> int:
    return len(
        lab.rows(
            "SELECT 1 FROM retrieval_chunks WHERE corpus = 'workflow' AND source_ref LIKE 'awf:%'"
        )
    )


def test_erased_source(lab: Lab) -> None:
    """Erase the message after activation: the workflow and its chunk are gone, and the Undo and
    the switch-on that were held for it are swept from the desk."""
    ctx = lab.rig.ctx
    reads = lab.activate(reads_workflow())
    other = changes_workflow()
    second = lab.rig.message("awf-second", "move my standup when it clashes")
    draft = lab.workflows.create_draft(ctx, other, other.source_trace_id, [f"event:{second}"])
    checked = lab.workflows.set_state(
        ctx, other.workflow_id, 1, ActionWorkflowState.CHECKED, draft.payload_hash
    )
    assert lab.services.offers.offer_undo(ctx, reads, OwnerInterface.APP, "c").status is (
        OfferStatus.HELD
    )
    lab.services.offers.offer_switch_on(ctx, checked, OwnerInterface.APP, "c")
    desk = lab.desk()
    assert len(desk.items(lab.cli_ctx, lab.rig.clock.now())) == 2 and chunks(lab) == 1

    with lab.rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (lab.source,)
        )

    assert lab.workflows.get(ctx, reads.workflow_id) is None
    assert chunks(lab) == 0
    left = desk.items(lab.cli_ctx, lab.rig.clock.now())  # the sweep drops the Undo, keeps the other
    assert [i.kind.value for i in left] == ["workflow_on"]
    assert lab.services.store.list_active(ctx) == ()


async def test_a_run_after_the_erasure_refuses_because_the_workflow_is_gone(lab: Lab) -> None:
    lab.activate(reads_workflow())
    with lab.rig.world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE source_events SET retention = 'erased' WHERE event_id = ?", (lab.source,)
        )
    script = RunScript([RUN_READS, "I cannot run it."])

    await lab.turn(script, "what is on today")

    assert "workflow" not in script.tool_names[0]  # not listed, so not offered
    assert lab.rows("SELECT * FROM action_workflow_runs") == []


async def test_a_connection_forget_deletes_the_awf_chunks_and_active_workflows_stay_findable(
    lab: Lab,
) -> None:
    """A forget erases every `workflow`-corpus chunk owner-wide, the `awf:` ones too. The index
    heals before a search, so an active workflow is still listed and runs."""
    ctx = lab.rig.ctx
    stored = lab.activate(reads_workflow())
    assert chunks(lab) == 1

    erased = WorkflowMemory(
        lab.rig.world.store, WorkflowStore(lab.rig.world.store, lab.rig.clock), lab.rig.clock
    ).forget_all(ctx)

    assert erased == 1 and chunks(lab) == 0  # the web memory's forget took the chunk
    script = RunScript([RUN_READS, "Standup at ten."])

    result = await lab.turn(script, "what is on today")

    assert "workflow" in script.tool_names[0]  # healed, found, listed
    assert chunks(lab) == 1
    assert "Used workflow" in result.text and stored.workflow_id in {
        h.workflow_id for h in lab.services.index.search(ctx, "what is on today")
    }
