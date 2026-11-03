"""Receipt-driven closure (D6.4, plan section 8): only the predicate's own receipt closes."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.approvals import ApprovalService
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ActionService
from pa.channel.notifications import notify_owner_payload
from pa.core.clock import VirtualClock
from pa.core.ids import ObligationId
from pa.core.models import (
    ActionPayload,
    ApprovalDecision,
    ApprovalDecisionKind,
    CapabilityId,
    Connection,
    ConnectionState,
    ObligationKind,
    ObligationState,
    RuntimeMode,
    TrustedChannel,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService
from tests.integration.test_obligation_service import (
    CONN,
    OTHER,
    OTHER_CONN,
    OWNER,
    T0,
    add_window,
    cmd,
    ctx,
)

START = T0 + timedelta(days=1)
END = START + timedelta(hours=1)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "pa.db") as opened:
        for owner, conn_id in ((OWNER, CONN), (OTHER, OTHER_CONN)):
            opened.connections.register_connection(
                ctx(owner),
                Connection(
                    connection_id=conn_id,
                    owner_id=owner,
                    provider="chat_fixture",
                    provider_principal="principal_1",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                T0,
            )
        yield opened


def _obligation(
    store: Store, kind: ObligationKind, window: str = "w1", when: str = "x"
) -> tuple[ObligationId, int]:
    add_window(store, window)
    result = ObligationService(store).create_or_link(ctx(), cmd(window, kind=kind, when=when))
    assert result.obligation_id is not None and result.revision is not None
    return result.obligation_id, result.revision


def _confirmed_move(store: Store, obligation_id: ObligationId, revision: int) -> str:
    """A move approved by the owner, dispatched to the fake calendar and read back."""
    spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
    payload = ActionPayload(
        owner_id=ctx().owner_id,
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        capability_version=spec.capability_version,
        payload_schema_version=spec.payload_schema_version,
        target="cal",
        arguments={
            "calendar_id": "cal",
            "event_id": "evt",
            "etag": "etag-1",
            "title": "Meeting",
            "start": to_text(START),
            "end": to_text(END),
        },
        obligation_id=obligation_id,
        obligation_revision=revision,
        policy_revision=POLICY_REVISION,
    )
    proposed = ActionService(store).propose(
        ctx(), payload, intent_key="evt:etag-1", now=T0, target_connection_id=CONN
    )
    assert proposed.nonce is not None
    owner = issue_trusted_context(ctx().owner_id, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)
    ApprovalService(store).record(
        owner,
        ApprovalDecision(
            owner_id=owner.owner_id,
            channel=TrustedChannel.OWNER_CHAT,
            provider_message_id="m1",
            action_id=proposed.proposal.action_id,
            decision=ApprovalDecisionKind.APPROVE,
            payload_hash=proposed.proposal.payload_hash,
            nonce=proposed.nonce,
            received_at=T0,
        ),
        T0,
    )
    calendar = FakeCalendar(VirtualClock(T0), str(CONN))
    calendar.add_event("evt", T0, T0 + timedelta(hours=1), etag="etag-1")
    Outbox(store).dispatch(ctx(), proposed.proposal.action_id, calendar, T0)
    with store.db.reader() as conn:
        return conn.execute(
            "SELECT receipt_id FROM action_receipts WHERE action_id = ?",
            (proposed.proposal.action_id,),
        ).fetchone()[0]


def test_a_meeting_closes_on_its_calendar_readback_receipt(store: Store) -> None:
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, obligation_id, revision)
    closed = ObligationService(store).close_on_receipt(
        ctx(), obligation_id, expected_revision=revision, receipt_id=receipt, now=T0
    )
    assert closed.state is ObligationState.CLOSED and closed.receipt_id == receipt
    assert closed.revision == revision + 1
    history = ObligationService(store).history(ctx(), obligation_id)
    assert history[-1].reason == "receipt_verified" and history[-1].window_id is None


def test_an_unknown_or_foreign_receipt_never_closes(store: Store) -> None:
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, obligation_id, revision)
    service = ObligationService(store)
    with pytest.raises(PaError) as unknown:
        service.close_on_receipt(
            ctx(), obligation_id, expected_revision=revision, receipt_id="rcpt_missing", now=T0
        )
    assert unknown.value.category is ErrorCategory.VERIFIER_FAILED
    with pytest.raises(PaError) as foreign:
        service.close_on_receipt(
            ctx(OTHER), obligation_id, expected_revision=revision, receipt_id=receipt, now=T0
        )
    assert foreign.value.category is ErrorCategory.INVALID_INPUT
    current = service.get_obligation(ctx(), obligation_id)
    assert current is not None and current.state is not ObligationState.CLOSED


def test_a_stale_revision_does_not_close(store: Store) -> None:
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, obligation_id, revision)
    with pytest.raises(PaError) as caught:
        ObligationService(store).close_on_receipt(
            ctx(), obligation_id, expected_revision=revision + 5, receipt_id=receipt, now=T0
        )
    assert caught.value.category is ErrorCategory.STALE_REVISION


def test_a_receipt_for_an_earlier_revision_does_not_close_a_revised_obligation(
    store: Store,
) -> None:
    # Review, 26 Oct: a move approved and confirmed for revision 1 is no proof for the meeting
    # once it has been revised; closing needs an effect planned against the current revision.
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, obligation_id, revision)
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET revision = revision + 1 WHERE obligation_id = ?",
            (obligation_id,),
        )
    with pytest.raises(PaError) as caught:
        ObligationService(store).close_on_receipt(
            ctx(), obligation_id, expected_revision=revision + 1, receipt_id=receipt, now=T0
        )
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_kinds_without_a_verifier_stay_open_even_with_a_valid_receipt(store: Store) -> None:
    meeting_id, meeting_revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, meeting_id, meeting_revision)
    service = ObligationService(store)
    deadline_id, deadline_revision = _obligation(store, ObligationKind.DEADLINE, "w2", "y")
    with pytest.raises(PaError) as caught:
        service.close_on_receipt(
            ctx(),
            deadline_id,
            expected_revision=deadline_revision,
            receipt_id=receipt,
            now=T0,
        )
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_receipt_for_another_obligation_of_the_same_kind_never_closes(store: Store) -> None:
    first_id, first_revision = _obligation(store, ObligationKind.MEETING, "w1", "a")
    second_id, second_revision = _obligation(store, ObligationKind.MEETING, "w3", "b")
    assert first_id != second_id
    receipt = _confirmed_move(store, first_id, first_revision)
    service = ObligationService(store)
    with pytest.raises(PaError) as caught:
        service.close_on_receipt(
            ctx(), second_id, expected_revision=second_revision, receipt_id=receipt, now=T0
        )
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    untouched = service.get_obligation(ctx(), second_id)
    assert untouched is not None and untouched.state is ObligationState.ACTIVE


def test_an_owner_notice_receipt_cannot_close_a_meeting(store: Store) -> None:
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    channel = FakeOwnerChannel(str(CONN), "control_chat", VirtualClock(T0))
    payload = notify_owner_payload(
        ctx().owner_id,
        target="control_chat",
        text="Reminder: meeting",
        obligation_id=obligation_id,
        obligation_revision=revision,
    )
    proposed = ActionService(store).propose(
        ctx(), payload, intent_key="notice:1", now=T0, target_connection_id=CONN
    )
    Outbox(store).dispatch(ctx(), proposed.proposal.action_id, channel, T0)
    with store.db.reader() as conn:
        receipt = conn.execute(
            "SELECT receipt_id, phase FROM action_receipts WHERE action_id = ?",
            (proposed.proposal.action_id,),
        ).fetchone()
    assert receipt["phase"] == "accepted"
    with pytest.raises(PaError) as caught:
        ObligationService(store).close_on_receipt(
            ctx(),
            obligation_id,
            expected_revision=revision,
            receipt_id=receipt["receipt_id"],
            now=T0,
        )
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_closing_again_on_the_same_receipt_returns_the_closed_obligation(store: Store) -> None:
    obligation_id, revision = _obligation(store, ObligationKind.MEETING)
    receipt = _confirmed_move(store, obligation_id, revision)
    service = ObligationService(store)
    closed = service.close_on_receipt(
        ctx(), obligation_id, expected_revision=revision, receipt_id=receipt, now=T0
    )
    again = service.close_on_receipt(
        ctx(), obligation_id, expected_revision=revision, receipt_id=receipt, now=T0
    )
    assert again == closed
    assert len(service.history(ctx(), obligation_id)) == revision + 1
