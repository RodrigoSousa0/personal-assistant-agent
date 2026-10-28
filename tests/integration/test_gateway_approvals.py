"""D6 acceptance 1, 2, 7 and 11: exact one-use approval, idempotent proposals, refusal memory and
erasure, over a real database. Each refusal also checks that nothing was consumed or dispatched."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.policy import POLICY_REVISION
from pa.actions.proposals import nonce_digest
from pa.core.ids import ActionId, EventId, ObligationId
from pa.core.models import (
    ActionState,
    ApprovalDecisionKind,
    EvidenceRef,
    TrustedChannel,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from tests.integration.d6_support import (
    EVENT_ID,
    NEW_END,
    OTHER,
    T0,
    World,
    action_state,
    approve,
    approved_move,
    build_world,
    bump_revision,
    count,
    ctx,
    move_payload,
    notice_payload,
    propose_move,
    rows,
)

HASH_OF_NOTHING = "sha256:" + "0" * 64


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def category(exc: pytest.ExceptionInfo[PaError]) -> ErrorCategory:
    return exc.value.category


def assert_nothing_sent(w: World) -> None:
    assert count(w.store, "dispatch_attempts") == 0
    assert w.calendar.moves == 0
    assert w.channel.log == []


# --- proposals ------------------------------------------------------------------------------


def test_a_move_is_stored_awaiting_approval_and_only_the_nonce_hash_is_kept(w: World) -> None:
    proposed = propose_move(w)

    assert proposed.state is ActionState.AWAITING_APPROVAL
    assert proposed.linked is False
    assert proposed.nonce is not None and len(proposed.nonce) >= 8
    assert proposed.proposal.expires_at == w.clock.now() + timedelta(minutes=10)
    (row,) = rows(w.store, "SELECT * FROM actions")
    assert row["nonce_hash"] == nonce_digest(proposed.nonce)
    assert proposed.nonce not in "".join(str(value) for value in tuple(row))
    assert row["payload_hash"] == proposed.proposal.payload_hash
    assert row["policy_revision"] == POLICY_REVISION and row["capability"] == "calendar_move_event"
    assert count(w.store, "approval_decisions") == 0


def test_an_automatic_notice_is_stored_ready_without_a_nonce(w: World) -> None:
    proposed = w.actions.propose(w.ctx, notice_payload(w), intent_key="notice:1", now=w.clock.now())
    assert proposed.state is ActionState.READY
    assert proposed.nonce is None
    (row,) = rows(w.store, "SELECT nonce_hash, state FROM actions")
    assert row["nonce_hash"] is None and row["state"] == "ready"
    assert proposed.proposal.expires_at == w.clock.now() + timedelta(hours=24)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"owner_id": OTHER}, ErrorCategory.PERMISSION_DENIED),
        ({"capability_version": 2}, ErrorCategory.INVALID_INPUT),
        ({"payload_schema_version": 2}, ErrorCategory.INVALID_INPUT),
        ({"policy_revision": POLICY_REVISION + 1}, ErrorCategory.INVALID_INPUT),
        ({"arguments": {"template": "t", "text": "x", "extra": "y"}}, ErrorCategory.INVALID_INPUT),
        ({"arguments": {"text": "x"}}, ErrorCategory.INVALID_INPUT),
        (
            {"obligation_id": ObligationId("obl_missing"), "obligation_revision": 1},
            ErrorCategory.INVALID_INPUT,
        ),
        ({"obligation_revision": 9}, ErrorCategory.STALE_REVISION),
    ],
)
def test_a_proposal_that_does_not_match_the_registry_or_the_ledger_is_refused(
    w: World, change: dict[str, object], expected: ErrorCategory
) -> None:
    payload = notice_payload(w, pinned=True).model_copy(update=change)
    with pytest.raises(PaError) as caught:
        w.actions.propose(w.ctx, payload, intent_key="notice:1", now=w.clock.now())
    assert category(caught) is expected
    assert count(w.store, "actions") == 0


def test_a_proposal_pinned_to_a_cancelled_obligation_is_stale(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'cancelled'")
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            w.ctx, notice_payload(w, pinned=True), intent_key="notice:1", now=w.clock.now()
        )
    assert category(caught) is ErrorCategory.STALE_REVISION


def test_a_proposal_for_another_owner_context_or_without_an_intent_key_is_refused(
    w: World,
) -> None:
    with pytest.raises(PaError) as wrong_owner:
        w.actions.propose(ctx(OTHER), notice_payload(w), intent_key="n", now=w.clock.now())
    assert category(wrong_owner) is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as no_key:
        w.actions.propose(w.ctx, notice_payload(w), intent_key="", now=w.clock.now())
    assert category(no_key) is ErrorCategory.INVALID_INPUT


def test_evidence_must_still_be_retained_and_match_its_source(w: World) -> None:
    good = EvidenceRef(
        source_event_id=EventId("evt_1"),
        revision="1",
        provider_id="msg_1",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    wrong_revision = good.model_copy(update={"revision": "9"})
    unknown = good.model_copy(update={"source_event_id": EventId("evt_nope")})
    for bad, expected in (
        (wrong_revision, ErrorCategory.INVALID_INPUT),
        (unknown, ErrorCategory.SOURCE_UNAVAILABLE),
    ):
        with pytest.raises(PaError) as caught:
            w.actions.propose(
                w.ctx,
                notice_payload(w),
                intent_key="notice:1",
                evidence=(bad,),
                now=w.clock.now(),
            )
        assert category(caught) is expected
    assert count(w.store, "actions") == 0

    stored = w.actions.propose(
        w.ctx, notice_payload(w), intent_key="notice:1", evidence=(good,), now=w.clock.now()
    )
    assert stored.proposal.evidence == (good,)
    erase_event_body(w.store, w.ctx, EventId("evt_1"))
    with pytest.raises(PaError) as erased:
        w.actions.propose(
            w.ctx,
            notice_payload(w, "another text"),
            intent_key="notice:2",
            evidence=(good,),
            now=w.clock.now(),
        )
    assert category(erased) is ErrorCategory.SOURCE_UNAVAILABLE


# --- 1. refusals: typed, nothing consumed, nothing sent -------------------------------------


def test_an_exact_approval_makes_the_action_ready_and_records_one_decision(w: World) -> None:
    proposed = propose_move(w)
    receipt = w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())

    assert receipt.decision is ApprovalDecisionKind.APPROVE
    assert receipt.state is ActionState.READY
    assert action_state(w.store, proposed.proposal.action_id) == "ready"
    (decision,) = rows(w.store, "SELECT * FROM approval_decisions")
    assert decision["decision"] == "approve" and decision["channel"] == "owner_chat"
    assert decision["payload_hash"] == proposed.proposal.payload_hash
    assert_nothing_sent(w)  # approving is not dispatching


def test_a_changed_payload_hash_is_denied_and_does_not_consume_the_approval(w: World) -> None:
    proposed = propose_move(w)
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed, payload_hash=HASH_OF_NOTHING), w.clock.now())
    assert category(caught) is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)

    # The guess consumed nothing: the exact approval still works afterwards.
    receipt = w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert receipt.state is ActionState.READY


def test_a_wrong_nonce_is_denied_with_the_same_message_as_a_wrong_hash(w: World) -> None:
    proposed = propose_move(w)
    with pytest.raises(PaError) as wrong_nonce:
        w.approvals.record(w.ctx, approve(w, proposed, nonce="not_the_nonce_0000"), w.clock.now())
    with pytest.raises(PaError) as wrong_hash:
        w.approvals.record(w.ctx, approve(w, proposed, payload_hash=HASH_OF_NOTHING), w.clock.now())
    assert category(wrong_nonce) is ErrorCategory.PERMISSION_DENIED
    assert str(wrong_nonce.value) == str(wrong_hash.value)
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)


def test_a_reused_decision_is_denied_and_changes_nothing(w: World) -> None:
    proposed = propose_move(w)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    with pytest.raises(PaError) as again:
        w.approvals.record(w.ctx, approve(w, proposed, message_id="pm_again"), w.clock.now())
    assert category(again) is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "approval_decisions") == 1
    assert action_state(w.store, proposed.proposal.action_id) == "ready"


def test_a_decision_after_a_decision_of_the_other_kind_is_denied(w: World) -> None:
    proposed = propose_move(w)
    w.approvals.record(
        w.ctx,
        approve(w, proposed, decision=ApprovalDecisionKind.DENY, payload_hash=None, nonce=None),
        w.clock.now(),
    )
    with pytest.raises(PaError) as late:
        w.approvals.record(w.ctx, approve(w, proposed, message_id="pm_late"), w.clock.now())
    assert category(late) is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, proposed.proposal.action_id) == "denied"


@pytest.mark.parametrize("elapsed", [timedelta(minutes=10), timedelta(minutes=11)])
def test_an_expired_approval_is_refused_and_the_action_expires(
    w: World, elapsed: timedelta
) -> None:
    proposed = propose_move(w)
    w.clock.advance(elapsed)  # the window is closed at exactly ten minutes
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, proposed.proposal.action_id) == "expired"  # committed
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)


def test_a_decision_for_another_owner_is_denied_and_a_foreign_id_looks_missing(w: World) -> None:
    proposed = propose_move(w)
    with pytest.raises(PaError) as wrong_owner:
        w.approvals.record(w.ctx, approve(w, proposed, owner_id=OTHER), w.clock.now())
    assert category(wrong_owner) is ErrorCategory.PERMISSION_DENIED

    # Another owner (with a trusted context of their own) cannot see this action at all.
    with pytest.raises(PaError) as foreign:
        w.approvals.record(ctx(OTHER), approve(w, proposed, owner_id=OTHER), w.clock.now())
    with pytest.raises(PaError) as missing:
        w.approvals.record(
            ctx(OTHER),
            approve(w, proposed, owner_id=OTHER, action_id=ActionId("act_missing")),
            w.clock.now(),
        )
    assert category(foreign) is ErrorCategory.INVALID_INPUT
    assert str(foreign.value) == str(missing.value)
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    assert count(w.store, "approval_decisions") == 0


def test_the_worker_channel_cannot_decide(w: World) -> None:
    proposed = propose_move(w)
    with pytest.raises(PaError) as caught:
        w.approvals.record(ctx(channel=TrustedChannel.WORKER), approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as decision_channel:
        w.approvals.record(
            w.ctx, approve(w, proposed, channel=TrustedChannel.WORKER), w.clock.now()
        )
    assert category(decision_channel) is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "approval_decisions") == 0


def test_a_revised_obligation_makes_the_approval_stale_and_cancels_the_action(w: World) -> None:
    proposed = propose_move(w)
    bump_revision(w)
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.STALE_REVISION
    assert action_state(w.store, proposed.proposal.action_id) == "cancelled"
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)


def test_a_cancelled_obligation_makes_the_approval_stale(w: World) -> None:
    proposed = propose_move(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE obligations SET state = 'cancelled'")
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.STALE_REVISION
    assert action_state(w.store, proposed.proposal.action_id) == "cancelled"


def test_a_pending_approval_from_policy_revision_one_expires_after_the_upgrade(w: World) -> None:
    """D4.15 moved the policy to revision 2: nothing approved under revision 1 may dispatch."""
    proposed = propose_move(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET policy_revision = 1")
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.APPROVAL_EXPIRED
    assert_nothing_sent(w)


def test_a_changed_policy_revision_expires_the_consent(w: World) -> None:
    proposed = propose_move(w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET policy_revision = ?", (POLICY_REVISION + 1,)
        )  # another policy
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, proposed.proposal.action_id) == "expired"
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)


def test_an_unknown_action_id_is_invalid_input(w: World) -> None:
    proposed = propose_move(w)
    with pytest.raises(PaError) as caught:
        w.approvals.record(
            w.ctx, approve(w, proposed, action_id=ActionId("act_missing")), w.clock.now()
        )
    assert category(caught) is ErrorCategory.INVALID_INPUT


# --- 2. one logical effect, one reservation -------------------------------------------------


def test_the_same_proposal_twice_links_to_the_first_action_without_a_new_nonce(w: World) -> None:
    first = propose_move(w)
    second = propose_move(w)

    assert second.linked is True
    assert second.nonce is None
    assert second.proposal.action_id == first.proposal.action_id
    assert second.state is ActionState.AWAITING_APPROVAL
    assert count(w.store, "actions") == 1

    notice_one = w.actions.propose(w.ctx, notice_payload(w), intent_key="n:1", now=w.clock.now())
    notice_two = w.actions.propose(w.ctx, notice_payload(w), intent_key="n:1", now=w.clock.now())
    assert notice_two.linked is True
    assert notice_two.proposal.action_id == notice_one.proposal.action_id
    assert count(w.store, "actions") == 2


def test_the_same_intent_with_a_different_payload_while_one_is_reserved_is_ambiguous(
    w: World,
) -> None:
    w.actions.propose(w.ctx, notice_payload(w, "first text"), intent_key="n:1", now=w.clock.now())
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            w.ctx, notice_payload(w, "second text"), intent_key="n:1", now=w.clock.now()
        )
    assert category(caught) is ErrorCategory.AMBIGUOUS
    assert count(w.store, "actions") == 1


def test_an_injected_second_row_for_one_effect_cannot_also_become_ready(w: World) -> None:
    first = propose_move(w)
    clone_id = "act_injected_clone"
    clone_nonce = "clone_nonce_000000"
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, nonce_hash, attempts, redacted, created_at, expires_at,"
            " updated_at) SELECT owner_id, ?, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, ?, attempts, redacted, created_at, expires_at,"
            " updated_at FROM actions WHERE action_id = ?",
            (clone_id, nonce_digest(clone_nonce), first.proposal.action_id),
        )
    assert count(w.store, "actions", "state = 'awaiting_approval'") == 2

    w.approvals.record(w.ctx, approve(w, first), w.clock.now())
    with pytest.raises(PaError) as second:
        w.approvals.record(
            w.ctx,
            approve(
                w,
                first,
                message_id="pm_clone",
                action_id=ActionId(clone_id),
                nonce=clone_nonce,
            ),
            w.clock.now(),
        )

    assert category(second) is ErrorCategory.AMBIGUOUS
    assert action_state(w.store, ActionId(clone_id)) == "cancelled"
    assert count(w.store, "actions", "state IN ('ready', 'dispatching', 'confirmed')") == 1
    # Only the first action can be dispatched; the clone never reached ready.
    result = w.outbox.dispatch(w.ctx, first.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome.value == "confirmed"
    with pytest.raises(PaError) as refused:
        w.outbox.dispatch(w.ctx, ActionId(clone_id), w.calendar, w.clock.now())
    assert category(refused) is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 1 and count(w.store, "dispatch_attempts") == 1


def test_an_expired_awaiting_proposal_is_replaced_by_a_fresh_one_not_linked(w: World) -> None:
    first = propose_move(w)
    w.clock.advance(timedelta(minutes=11))

    second = propose_move(w)

    assert second.linked is False
    assert second.proposal.action_id != first.proposal.action_id
    assert second.state is ActionState.AWAITING_APPROVAL
    assert second.nonce is not None and second.nonce != first.nonce
    assert action_state(w.store, first.proposal.action_id) == "expired"
    # The old nonce approves nothing any more; the fresh one does.
    with pytest.raises(PaError) as stale:
        w.approvals.record(w.ctx, approve(w, first), w.clock.now())
    assert category(stale) is ErrorCategory.PERMISSION_DENIED
    receipt = w.approvals.record(w.ctx, approve(w, second, message_id="pm_new"), w.clock.now())
    assert receipt.state is ActionState.READY


def test_an_approved_but_undispatched_move_that_expired_is_replaced_not_linked(w: World) -> None:
    old_id = approved_move(w)
    w.clock.advance(timedelta(minutes=11))

    fresh = propose_move(w)

    assert fresh.linked is False and fresh.proposal.action_id != old_id
    assert fresh.state is ActionState.AWAITING_APPROVAL and fresh.nonce is not None
    assert action_state(w.store, old_id) == "expired"
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, old_id, w.calendar, w.clock.now())
    assert category(caught) is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0 and count(w.store, "dispatch_attempts") == 0


def test_a_proposal_before_expiry_still_links(w: World) -> None:
    first = propose_move(w)
    w.clock.advance(timedelta(minutes=9, seconds=59))
    second = propose_move(w)
    assert second.linked is True and second.proposal.action_id == first.proposal.action_id


def test_a_linked_proposal_keeps_the_first_evidence_and_does_not_merge(w: World) -> None:
    first_ref = EvidenceRef(
        source_event_id=EventId("evt_1"),
        revision="1",
        provider_id="msg_1",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    second_ref = first_ref.model_copy(
        update={"source_event_id": EventId("evt_2"), "provider_id": "msg_2"}
    )
    first = w.actions.propose(
        w.ctx, notice_payload(w), intent_key="n:1", evidence=(first_ref,), now=w.clock.now()
    )

    second = w.actions.propose(
        w.ctx, notice_payload(w), intent_key="n:1", evidence=(second_ref,), now=w.clock.now()
    )

    assert second.linked is True and second.proposal.action_id == first.proposal.action_id
    assert second.proposal.evidence == (first_ref,)
    (row,) = rows(w.store, "SELECT evidence_json FROM actions")
    assert "evt_1" in row["evidence_json"] and "evt_2" not in row["evidence_json"]


# --- 7. refusal memory -----------------------------------------------------------------------


def test_a_denial_is_remembered_and_three_identical_reproposals_are_all_refused(w: World) -> None:
    proposed = propose_move(w)
    receipt = w.approvals.record(
        w.ctx,
        approve(w, proposed, decision=ApprovalDecisionKind.DENY, payload_hash=None, nonce=None),
        w.clock.now(),
    )
    assert receipt.state is ActionState.DENIED
    (rejection,) = rows(w.store, "SELECT * FROM rejection_controls")
    assert rejection["action_id"] == proposed.proposal.action_id
    assert rejection["until"] is None

    # Plan 24.7: a denial followed by three irrelevant events must not ask again.
    for _ in range(3):
        w.clock.advance(timedelta(hours=1))
        with pytest.raises(PaError) as again:
            propose_move(w)
        assert category(again) is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "actions") == 1

    # A materially changed payload hashes differently and is a new proposal for the same intent.
    changed = w.actions.propose(
        w.ctx,
        move_payload(w, end=NEW_END + timedelta(days=1)),
        intent_key=f"move:{EVENT_ID}:etag-1",
        now=w.clock.now(),
    )
    assert changed.state is ActionState.AWAITING_APPROVAL
    assert changed.proposal.action_id != proposed.proposal.action_id


def test_a_snoozed_refusal_lapses_at_its_deadline(w: World) -> None:
    proposed = propose_move(w)
    w.approvals.record(
        w.ctx,
        approve(w, proposed, decision=ApprovalDecisionKind.DENY, payload_hash=None, nonce=None),
        w.clock.now(),
    )
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE rejection_controls SET until = ?",
            (to_text(w.clock.now() + timedelta(hours=2)),),
        )
    with pytest.raises(PaError):
        propose_move(w)
    w.clock.advance(timedelta(hours=2))
    again = propose_move(w)
    assert again.state is ActionState.AWAITING_APPROVAL


# --- 11. erasure -------------------------------------------------------------------------------


def test_erasing_the_source_cancels_an_awaiting_action_and_approval_then_fails(w: World) -> None:
    proposed = propose_move(w)

    erase_event_body(w.store, w.ctx, EventId("evt_1"))

    (row,) = rows(w.store, "SELECT state, payload_json, preview, redacted FROM actions")
    assert row["state"] == "cancelled"
    assert row["payload_json"] is None and row["preview"] is None and row["redacted"] == 1
    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert category(caught) is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "approval_decisions") == 0
    assert_nothing_sent(w)


def test_erasing_the_source_cancels_a_ready_action_so_it_cannot_dispatch(w: World) -> None:
    proposed = propose_move(w)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())

    erase_event_body(w.store, w.ctx, EventId("evt_1"))

    assert action_state(w.store, proposed.proposal.action_id) == "cancelled"
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert category(caught) is ErrorCategory.PERMISSION_DENIED
    assert_nothing_sent(w)
