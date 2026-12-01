"""D7.6e acceptance 6 to 9: `/workflows` lists, shows and switches, and a `changes` workflow is
only ever offered, never switched on, by the command."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.action_workflows.commands_service import (
    NO_ASK_HERE,
    REFUSED,
    UNAVAILABLE_HERE,
    WorkflowCommands,
    WorkflowsReply,
)
from pa.action_workflows.curator import curate
from pa.action_workflows.lifecycle import NullWorkflowIndex, StoreLifecycle
from pa.action_workflows.offers import OfferStatus
from pa.core.action_workflows import (
    ActionWorkflow,
    ActionWorkflowState,
    ActivationVia,
    HistoryActor,
    SignalKind,
)
from pa.core.models import OwnerInterface
from pa.core.results import PaError
from tests.action_upkeep_support import UpkeepWorld
from tests.action_workflow_support import OTHER, changes_workflow, ctx_of, reads_workflow

S = ActionWorkflowState


@pytest.fixture
def world(tmp_path: Path) -> Iterator[UpkeepWorld]:
    w = UpkeepWorld(tmp_path)
    yield w
    w.store.close()


def service(w: UpkeepWorld) -> WorkflowCommands:
    return WorkflowCommands(w.workflows, StoreLifecycle(w.workflows, NullWorkflowIndex()), w.offers)


def say(w: UpkeepWorld, action: str, name: str = "", *, writes: bool = True) -> WorkflowsReply:
    return service(w).handle(
        w.ctx,
        action,
        name,
        interface=OwnerInterface.TERMINAL,
        resource_id="chat_1",
        writes=writes,
    )


def row(w: UpkeepWorld, workflow_id: str):
    found = w.workflows.get(w.ctx, workflow_id)
    assert found is not None
    return found


def named(wf: ActionWorkflow, name: str) -> ActionWorkflow:
    return wf.model_copy(update={"name": name})


def test_the_list_and_the_detail_are_written_by_code_from_the_record(
    world: UpkeepWorld,
) -> None:
    reads = named(reads_workflow(), "what-is-on")
    changes = named(changes_workflow(), "move-the-event")
    world.active(reads)
    world.draft(changes, "evt_2")
    world.workflows.set_state(world.ctx, "aw_two", 1, S.CHECKED, world.hash_of(changes))
    world.workflows.set_pinned(world.ctx, "aw_one", True)
    world.workflows.touch_used(world.ctx, "aw_one", 1)
    for turn in ("a", "b", "c"):
        world.signal(reads, SignalKind.PICK_AMBIGUOUS, turn)
    world.workflows.open_review(world.ctx, "aw_one")

    listing = say(world, "list")
    assert not listing.refused
    lines = {line.split(" · ")[0].strip(): line for line in listing.text.splitlines()}
    assert "reads" in lines["what-is-on"] and "active" in lines["what-is-on"]
    assert "pinned" in lines["what-is-on"] and "1 uses" in lines["what-is-on"]
    assert "asks often" in lines["what-is-on"]
    assert "changes" in lines["move-the-event"] and "checked" in lines["move-the-event"]
    assert "needs your confirmation" in lines["move-the-event"]

    detail = say(world, "detail", "move-the-event").text
    assert "calendar_move(event=<picked in step 1>, start=<when>)" in detail
    assert "calendar_read(day=`2026-11-30`)" in detail  # a constant is a code span
    assert "```\nthe owner asks to move an event\n```" in detail  # the model's line is data


def test_a_model_written_line_cannot_close_the_fence(world: UpkeepWorld) -> None:
    wf = named(reads_workflow(), "what-is-on").model_copy(update={"use_when": "a ``` b"})
    world.active(wf)
    detail = say(world, "detail", "what-is-on").text
    assert detail.count("```") == 2  # only the code's own fence; the model's backticks are gone


def test_off_on_pin_unpin_and_delete(world: UpkeepWorld) -> None:
    wf = named(reads_workflow(), "what-is-on")
    world.active(wf)
    assert not say(world, "off", "what-is-on").refused
    assert world.state(wf) is S.OFF
    assert not say(world, "on", "what-is-on").refused
    assert world.state(wf) is S.ACTIVE
    assert row(world, "aw_one").activated_via is ActivationVia.OWNER_COMMAND
    say(world, "pin", "what-is-on")
    assert row(world, "aw_one").pinned
    say(world, "unpin", "what-is-on")
    assert not row(world, "aw_one").pinned
    assert not say(world, "delete", "what-is-on").refused
    assert world.state(wf) is S.REMOVED
    history = world.workflows.history(world.ctx, "aw_one")
    assert history[-1].op.value == "remove" and history[-1].actor is HistoryActor.OWNER_COMMAND
    assert world.count("action_workflows") == 1  # the row and its history stay
    assert say(world, "list").text.count("what-is-on") == 0  # gone from the list


def test_stale_not_listed(world: UpkeepWorld) -> None:
    stale, archived = (
        named(reads_workflow(f"aw_{n}", f"atr_{n}", shape=n), f"flow-{n}") for n in "sa"
    )
    world.active(stale, "evt_s")
    world.active(archived, "evt_a")
    world.clock.advance(timedelta(days=31))
    curate(world.deps())
    assert world.state(stale) is S.STALE and world.state(archived) is S.STALE
    assert world.workflows.list_active(world.ctx) == ()  # the pack lists only active ones
    assert "stale" in say(world, "list").text  # but the owner still sees it

    world.clock.advance(timedelta(days=60))
    curate(world.deps())
    assert world.state(stale) is S.ARCHIVED

    # `on` brings back a stale `reads` one directly.
    other = named(reads_workflow("aw_t", "atr_t", shape="t"), "flow-t")
    world.active(other, "evt_t")
    world.clock.advance(timedelta(days=31))
    curate(world.deps())
    assert world.state(other) is S.STALE
    assert not say(world, "on", "flow-t").refused
    assert world.state(other) is S.ACTIVE
    # An archived `reads` one is restored through `checked` and then switched on, as any other.
    assert not say(world, "on", "flow-s").refused
    assert world.state(stale) is S.ACTIVE


def test_an_archived_changes_workflow_is_restored_and_offered_its_code_item(
    world: UpkeepWorld,
) -> None:
    wf = named(changes_workflow(), "move-the-event")
    world.active(wf)
    world.lifecycle.deactivate(world.ctx, wf.workflow_id, 1, HistoryActor.OWNER)
    stored = row(world, wf.workflow_id)
    world.workflows.set_state(world.ctx, wf.workflow_id, 1, S.ARCHIVED, stored.payload_hash)

    reply = say(world, "on", "move-the-event")

    assert not reply.refused and "Confirm in the list" in reply.text
    assert world.offers.asked == [("aw_two", 1, OwnerInterface.TERMINAL, "chat_1")]
    assert world.state(wf) is S.CHECKED  # only the spent code can switch it on


def test_on_changes_needs_code(world: UpkeepWorld) -> None:
    wf = named(changes_workflow(), "move-the-event")
    world.active(wf)
    world.lifecycle.deactivate(world.ctx, wf.workflow_id, 1, HistoryActor.OWNER)
    reply = say(world, "on", "move-the-event")
    assert not reply.refused and "Confirm in the list" in reply.text
    assert world.offers.asked == [("aw_two", 1, OwnerInterface.TERMINAL, "chat_1")]
    assert world.state(wf) is S.OFF  # the command activated nothing
    # A tap proof is no code: the store itself refuses every way but the spent code.
    stored = world.workflows.get(world.ctx, "aw_two", 1)
    assert stored is not None
    for via in (ActivationVia.OWNER_COMMAND, ActivationVia.AUTO_READS, None):
        with pytest.raises(PaError):
            world.workflows.set_state(world.ctx, "aw_two", 1, S.ACTIVE, stored.payload_hash, via)
    assert world.state(wf) is S.OFF


def test_on_changes_where_no_item_can_be_held_says_so_and_changes_nothing(
    world: UpkeepWorld,
) -> None:
    wf = named(changes_workflow(), "move-the-event")
    world.active(wf)
    world.lifecycle.deactivate(world.ctx, wf.workflow_id, 1, HistoryActor.OWNER)
    world.offers.status = OfferStatus.UNAVAILABLE
    reply = say(world, "on", "move-the-event")
    assert reply == WorkflowsReply(NO_ASK_HERE, refused=True)
    assert world.state(wf) is S.OFF


def test_commands_wrong_owner_and_state(world: UpkeepWorld) -> None:
    mine = named(reads_workflow(), "what-is-on")
    world.active(mine)
    foreign = named(reads_workflow("aw_f", "atr_f", shape="f"), "their-flow")
    theirs = ctx_of(OTHER)
    world.event(OTHER, "evt_other")
    world.workflows.create_draft(theirs, foreign, "atr_f", ["event:evt_other"])
    twin_a = named(reads_workflow("aw_x", "atr_x", shape="x"), "twin")
    twin_b = named(reads_workflow("aw_y", "atr_y", shape="y"), "twin")
    world.active(twin_a, "evt_x")
    world.active(twin_b, "evt_y")
    draft = named(reads_workflow("aw_d", "atr_d", shape="d"), "just-a-draft")
    world.draft(draft, "evt_d")

    refusals = [
        say(world, "off", "their-flow"),  # another owner's workflow never resolves
        say(world, "pin", "their-flow"),
        say(world, "delete", "aw_f"),
        say(world, "off", "what-is-onn"),  # a misspelt name: no fuzzy match
        say(world, "on", "what-is-on"),  # already on: a wrong state
        say(world, "delete", "just-a-draft"),  # a draft cannot be deleted
        say(world, "off", "twin"),  # two of one name: the owner must use the ID
        say(world, "detail", "their-flow"),
    ]
    assert all(r == WorkflowsReply(REFUSED, refused=True) for r in refusals)
    assert world.state(mine) is S.ACTIVE and world.state(draft) is S.DRAFT
    foreign_row = world.workflows.get(theirs, "aw_f", 1)
    assert foreign_row is not None and foreign_row.state is S.DRAFT and not foreign_row.pinned
    assert "their-flow" not in say(world, "list").text  # and it is not listed to this owner


def test_lan_is_read_only(world: UpkeepWorld) -> None:
    wf = named(reads_workflow(), "what-is-on")
    world.active(wf)
    assert not say(world, "list", writes=False).refused
    assert not say(world, "detail", "what-is-on", writes=False).refused
    for verb in ("off", "on", "delete", "pin", "unpin"):
        for name in ("what-is-on", "no-such-flow"):  # refused before the name is even looked up
            assert say(world, verb, name, writes=False) == WorkflowsReply(
                UNAVAILABLE_HERE, refused=True
            )
    assert world.state(wf) is S.ACTIVE
    assert not row(world, "aw_one").pinned
    assert world.offers.asked == []


def test_an_unknown_verb_is_a_typed_error_not_a_guess(world: UpkeepWorld) -> None:
    with pytest.raises(PaError):
        say(world, "eval", "run")


def test_the_list_is_bounded_and_all_adds_the_archived(world: UpkeepWorld) -> None:
    from pa.action_workflows.commands_service import MAX_LISTED

    flows = world.many(MAX_LISTED + 5)
    for i, wf in enumerate(flows):
        world.active(wf, event=f"evt_{i}")
    old = flows[0]
    world.lifecycle.deactivate(world.ctx, old.workflow_id, 1, HistoryActor.OWNER)
    world.lifecycle.archive(world.ctx, old.workflow_id, 1, HistoryActor.OWNER)

    def entries(text: str) -> list[str]:
        return [line for line in text.splitlines() if line.strip().startswith("flow-")]

    default = say(world, "list").text
    assert len(entries(default)) == MAX_LISTED  # capped
    assert "and 4 more" in default  # 24 live ones, 20 shown
    assert "1 archived: /workflows all lists them" in default
    assert "flow-0 " not in default  # the archived one is not listed by default
    everything = say(world, "all").text
    assert len(entries(everything)) == MAX_LISTED  # still capped
    assert "and 5 more" in everything and "archived:" not in everything
    assert say(world, "detail", "flow-0").text.startswith("flow-0")  # but it can be shown
