"""D7.6c acceptance 11 and 12 and the D7.6a review fix F8: how a checked workflow comes on, and how
the Undo removes one. A `reads` workflow switches itself on and holds an Undo; a `changes` workflow
comes on only when the desk spends a typed app code, never for a tap; an Undo that was replayed,
foreign, expired, altered or for an old version changes nothing. Synthetic data only."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from pa.action_workflows.held import ActionWorkflowOffer, ActionWorkflowUndo
from pa.action_workflows.offers import OfferStatus
from pa.actions.approvals import InterfaceCodeProof, ProofVia
from pa.channel.action_workflow_notices import undo_action_workflow
from pa.channel.held_changes import Answered, ConfirmationKind, ConfirmWith, Outcome, Refusal
from pa.core.action_workflows import (
    ActionWorkflowState,
    ActivationVia,
    SignalKind,
    payload_hash_of,
)
from pa.core.models import OwnerInterface
from pa.core.results import ErrorCategory, PaError
from pa.skills.registry import SkillRegistry
from pa.web.confirm import Binding
from tests.action_workflow_support import OTHER, changes_workflow, ctx_of, reads_workflow
from tests.integration.action_run_support import Lab, make_lab
from tests.integration.d6_support import OWNER

APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
CHAT = "chat_1"
S = ActionWorkflowState


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return make_lab(tmp_path)


def checked(lab: Lab, workflow):
    ctx = lab.rig.ctx
    draft = lab.workflows.create_draft(
        ctx, workflow, workflow.source_trace_id, [f"event:{lab.source}"]
    )
    return lab.workflows.set_state(ctx, workflow.workflow_id, 1, S.CHECKED, draft.payload_hash)


def proof(item_id: str, digest: str, via: ProofVia, interface: OwnerInterface = APP):
    return InterfaceCodeProof(item_id, digest, interface, via)


def answer(lab: Lab, item_id: str, digest: str, *, via: ProofVia | None, approve: bool = True):
    return lab.desk().answer(
        lab.cli_ctx,
        item_id,
        digest=digest,
        approve=approve,
        interface=APP,
        proof=None if via is None else proof(item_id, digest, via),
        now=lab.rig.clock.now(),
    )


def state_of(lab: Lab, workflow_id: str) -> S:
    found = lab.workflows.get(lab.rig.ctx, workflow_id)
    assert found is not None
    return found.state


def active_reads(lab: Lab):
    """A reads workflow that the check switched on, with its Undo held for Telegram."""
    stored = lab.activate(reads_workflow())
    held = lab.services.offers.offer_undo(lab.rig.ctx, stored, OwnerInterface.TELEGRAM, CHAT)
    assert held.status is OfferStatus.HELD and held.item_id
    (item,) = lab.desk().items(lab.cli_ctx, lab.rig.clock.now())
    return stored, item


def test_activation_a_reads_workflow_holds_an_undo_for_the_interface_that_asked(lab: Lab) -> None:
    stored, item = active_reads(lab)

    assert state_of(lab, stored.workflow_id) is S.ACTIVE
    assert stored.activated_via is ActivationVia.AUTO_READS
    assert (item.kind, item.confirm_with, item.asked_in) == (
        ConfirmationKind.SKILL_UNDO,
        ConfirmWith.TAP,
        OwnerInterface.TELEGRAM,
    )
    assert "".join(p.text for p in item.preview).startswith("Undo workflow: what-is-on")
    assert lab.notices == [("what-is-on", "telegram", lab.notices[0][2])] and lab.notices[0][2]


def test_activation_the_terminal_holds_no_item_and_the_notice_names_the_command(lab: Lab) -> None:
    stored = lab.activate(reads_workflow())

    result = lab.services.offers.offer_undo(lab.rig.ctx, stored, TERMINAL, CHAT)

    assert result.status is OfferStatus.UNAVAILABLE
    assert lab.desk().items(lab.cli_ctx, lab.rig.clock.now()) == ()
    assert lab.notices == [("what-is-on", "terminal", None)]


def test_activation_a_changes_workflow_is_offered_and_comes_on_only_for_a_spent_code(
    lab: Lab,
) -> None:
    wf = changes_workflow()
    stored = checked(lab, wf)
    offered = lab.services.offers.offer_switch_on(lab.rig.ctx, stored, APP, CHAT)
    assert offered.item_id
    (item,) = lab.desk().items(lab.cli_ctx, lab.rig.clock.now())
    assert (item.kind, item.confirm_with) == (ConfirmationKind.WORKFLOW_ON, ConfirmWith.CODE)
    assert "Switch on workflow move-the-event" in "".join(p.text for p in item.preview)
    assert lab.notices[-1][2] is None  # no button carries a code for it

    for via in (None, ProofVia.TAP):  # no proof, and a tap proof: both are `needs_code`
        assert answer(lab, item.id, item.digest, via=via) is Refusal.NEEDS_CODE
        assert state_of(lab, wf.workflow_id) is S.CHECKED

    done = answer(lab, item.id, item.digest, via=ProofVia.CODE)

    assert isinstance(done, Answered) and done.outcome is Outcome.DONE
    assert "Workflow on" in done.line
    on = lab.workflows.get(lab.rig.ctx, wf.workflow_id)
    assert on is not None and on.state is S.ACTIVE and on.activated_via is ActivationVia.OWNER_CODE
    assert wf.workflow_id in lab.services.index.indexed(lab.rig.ctx)  # type: ignore[attr-defined]


@pytest.mark.parametrize("parked", [S.OFF, S.STALE])
def test_activation_an_off_or_stale_changes_workflow_comes_on_for_a_spent_code_not_a_tap(
    lab: Lab, parked: S
) -> None:
    """`/workflows on` offers the code item for an off or stale workflow; spending it must work."""
    wf = changes_workflow()
    stored = lab.activate(wf)
    stored = lab.workflows.set_state(lab.rig.ctx, wf.workflow_id, 1, parked, stored.payload_hash)
    lab.services.offers.offer_switch_on(lab.rig.ctx, stored, APP, CHAT)
    (item,) = lab.desk().items(lab.cli_ctx, lab.rig.clock.now())

    assert answer(lab, item.id, item.digest, via=ProofVia.TAP) is Refusal.NEEDS_CODE
    assert state_of(lab, wf.workflow_id) is parked

    done = answer(lab, item.id, item.digest, via=ProofVia.CODE)

    assert isinstance(done, Answered) and done.outcome is Outcome.DONE
    assert state_of(lab, wf.workflow_id) is S.ACTIVE


def test_activation_a_no_to_the_switch_on_leaves_it_checked(lab: Lab) -> None:
    wf = changes_workflow()
    lab.services.offers.offer_switch_on(lab.rig.ctx, checked(lab, wf), APP, CHAT)
    (item,) = lab.desk().items(lab.cli_ctx, lab.rig.clock.now())

    declined = answer(lab, item.id, item.digest, via=None, approve=False)

    assert isinstance(declined, Answered) and declined.outcome is Outcome.DECLINED
    assert state_of(lab, wf.workflow_id) is S.CHECKED


def test_activation_a_telegram_tap_never_switches_on_a_changes_workflow(lab: Lab) -> None:
    """The offer sits in the book the Telegram `wy` button redeems from. Even with the code in
    hand, that path switches nothing on: only the desk's spent app code does."""
    wf = changes_workflow()
    stored = checked(lab, wf)
    offer = ActionWorkflowOffer(
        stored.workflow_id, 1, stored.payload_hash, stored.workflow.effect_class
    )
    issued = lab.undos.workflows.offer_action(
        str(OWNER), "telegram", CHAT, offer, asked_in=OwnerInterface.TELEGRAM
    )

    answered = lab.undos.workflows.switch_on(
        lab.rig.ctx, lab.rig.world.store, Binding(str(OWNER), "telegram", CHAT), issued.code
    )

    assert answered.switched is False
    assert state_of(lab, wf.workflow_id) is S.CHECKED


def test_activation_the_store_refuses_a_changes_workflow_without_the_code(lab: Lab) -> None:
    wf = changes_workflow()
    stored = checked(lab, wf)

    for via in (ActivationVia.AUTO_READS, ActivationVia.OWNER_COMMAND):
        with pytest.raises(PaError) as refused:
            lab.services.lifecycle.activate(
                lab.rig.ctx, stored, via, expected_hash=stored.payload_hash
            )
        assert refused.value.category is ErrorCategory.PERMISSION_DENIED
    assert state_of(lab, wf.workflow_id) is S.CHECKED


def test_activation_f8_a_stale_hash_refuses_with_stale_revision_and_activates_nothing(
    lab: Lab,
) -> None:
    wf = reads_workflow()
    stored = checked(lab, wf)

    with pytest.raises(PaError) as refused:
        lab.services.lifecycle.activate(
            lab.rig.ctx, stored, ActivationVia.AUTO_READS, expected_hash="sha256:" + "0" * 64
        )

    assert refused.value.category is ErrorCategory.STALE_REVISION
    assert state_of(lab, wf.workflow_id) is S.CHECKED
    assert lab.services.index.indexed(lab.rig.ctx) == set()  # type: ignore[attr-defined]


def test_activation_f8_the_desk_passes_the_hash_the_owner_approved(lab: Lab) -> None:
    """A version that moved on since the offer is `stale`, and nothing comes on."""
    wf = changes_workflow()
    lab.services.offers.offer_switch_on(lab.rig.ctx, checked(lab, wf), APP, CHAT)
    (item,) = lab.desk().items(lab.cli_ctx, lab.rig.clock.now())
    lab.workflows.set_state(
        lab.rig.ctx, wf.workflow_id, 1, S.REMOVED, payload_hash_of(wf)
    )  # the owner removed it meanwhile

    result = answer(lab, item.id, item.digest, via=ProofVia.CODE)

    assert result in (Refusal.STALE, Refusal.UNKNOWN, Refusal.NOT_APPLIED)
    assert state_of(lab, wf.workflow_id) is S.REMOVED


# --- the Undo ---------------------------------------------------------------------------------


def test_undo_a_valid_one_removes_the_workflow_and_keeps_its_history(lab: Lab) -> None:
    stored, item = active_reads(lab)

    done = answer(lab, item.id, item.digest, via=None)

    assert isinstance(done, Answered) and done.outcome is Outcome.DONE and "removed" in done.line
    assert state_of(lab, stored.workflow_id) is S.REMOVED
    ops = [h.op.value for h in lab.workflows.history(lab.rig.ctx, stored.workflow_id)]
    assert ops[-1] == "remove" and "activate" in ops  # history kept
    kinds = [s.kind for s in lab.workflows.signals(lab.rig.ctx, stored.workflow_id)]
    assert kinds == [SignalKind.OWNER_UNDID]
    assert lab.services.index.indexed(lab.rig.ctx) == set()  # type: ignore[attr-defined]


def test_undo_a_replayed_one_changes_nothing(lab: Lab) -> None:
    _, item = active_reads(lab)
    answer(lab, item.id, item.digest, via=None)

    again = answer(lab, item.id, item.digest, via=None)

    assert again is Refusal.ALREADY_DECIDED


def test_undo_an_altered_digest_changes_nothing(lab: Lab) -> None:
    stored, item = active_reads(lab)

    assert answer(lab, item.id, "sha256:" + "0" * 64, via=None) is Refusal.STALE
    assert state_of(lab, stored.workflow_id) is S.ACTIVE


def test_undo_an_expired_one_changes_nothing(lab: Lab) -> None:
    stored, item = active_reads(lab)
    lab.rig.clock.advance(timedelta(minutes=11))

    assert answer(lab, item.id, item.digest, via=None) is Refusal.EXPIRED
    assert state_of(lab, stored.workflow_id) is S.ACTIVE


def test_undo_another_owners_desk_never_sees_it(lab: Lab) -> None:
    stored, item = active_reads(lab)
    other_cli = ctx_of(OTHER, channel=lab.cli_ctx.channel)

    refused = lab.desk().answer(
        other_cli,
        item.id,
        digest=item.digest,
        approve=True,
        interface=APP,
        proof=None,
        now=lab.rig.clock.now(),
    )

    assert refused is Refusal.UNKNOWN and state_of(lab, stored.workflow_id) is S.ACTIVE


def test_undo_a_foreign_chat_or_interface_cannot_redeem_the_telegram_button(lab: Lab) -> None:
    stored, _ = active_reads(lab)
    token = lab.notices[0][2]
    assert token is not None
    registry = SkillRegistry(lab.rig.world.store, lab.rig.clock)

    def tap(chat: str, channel: str = "telegram") -> bool:
        return lab.undos.undo(
            lab.rig.ctx,
            registry,
            Binding(str(OWNER), channel, chat),
            token,
            turn_id="undo_x",
            remove_workflow=lambda u: undo_action_workflow(
                lab.rig.ctx, lab.rig.world.store, lab.rig.clock, u
            ),
        ).removed

    assert tap("another_chat") is False
    assert tap(CHAT, channel="app") is False
    assert state_of(lab, stored.workflow_id) is S.ACTIVE
    assert tap(CHAT) is True  # the right chat, once
    assert state_of(lab, stored.workflow_id) is S.REMOVED
    assert tap(CHAT) is False  # replayed


def test_undo_a_stale_version_is_refused(lab: Lab) -> None:
    """A newer version is on: the Undo offered for version 1 must not remove version 2."""
    stored, item = active_reads(lab)
    v2 = stored.workflow.model_copy(update={"version": 2, "parent_version": 1})
    new = lab.workflows.new_version(lab.rig.ctx, v2, 1, [f"event:{lab.source}"])
    checked2 = lab.workflows.set_state(lab.rig.ctx, new.workflow_id, 2, S.CHECKED, new.payload_hash)
    lab.services.lifecycle.activate(
        lab.rig.ctx, checked2, ActivationVia.AUTO_READS, expected_hash=checked2.payload_hash
    )

    result = answer(lab, item.id, item.digest, via=None)

    assert result in (Refusal.STALE, Refusal.UNKNOWN)
    current = lab.workflows.get(lab.rig.ctx, stored.workflow_id)
    assert current is not None and current.version == 2 and current.state is S.ACTIVE


def test_undo_payload_digest_binds_version_and_hash() -> None:
    one = ActionWorkflowUndo("aw_one", 1, "sha256:" + "1" * 64)
    assert one.digest() != ActionWorkflowUndo("aw_one", 2, one.content_hash).digest()
    assert one.digest() != ActionWorkflowUndo("aw_one", 1, "sha256:" + "2" * 64).digest()
