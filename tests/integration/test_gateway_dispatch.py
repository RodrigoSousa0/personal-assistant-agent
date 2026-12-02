"""D6 acceptance 3-6 and 12: dispatch, crash recovery and reconciliation over a real database.

Providers are the in-memory fakes, so a test can count real provider-side effects. A dispatch
whose process dies is modelled with `ProcessDied`, a `BaseException`: the gateway's
`except Exception` must not turn a dead process into an outcome.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions import receipts
from pa.actions.adapters import (
    AdapterAck,
    FakeCalendar,
    FakeOwnerChannel,
    SentRecord,
    effect_content_hash,
)
from pa.actions.outbox import Outbox
from pa.actions.policy import POLICY_REVISION
from pa.channel.notifications import notify_owner_payload
from pa.core.ids import ActionId, EventId
from pa.core.models import (
    ActionPayload,
    ActionState,
    DispatchOutcome,
    ReceiptOrigin,
    ReceiptPhase,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from tests.integration.d6_support import (
    CALENDAR_CONN,
    CONTROL_CHAT,
    CONTROL_CONN,
    EVENT_END,
    EVENT_ID,
    EVENT_START,
    NEW_END,
    NEW_START,
    OTHER,
    OWNER,
    DiesBeforeProvider,
    ProcessDied,
    World,
    action_state,
    approved_move,
    build_world,
    bump_revision,
    count,
    ctx,
    notice_payload,
    propose_move,
    rows,
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def ready_notice(w: World, text: str = "Synthetic notice", key: str = "n:1") -> ActionId:
    proposed = w.actions.propose(w.ctx, notice_payload(w, text), intent_key=key, now=w.clock.now())
    assert proposed.state is ActionState.READY
    return proposed.proposal.action_id


def attempt_rows(store: Store, action_id: ActionId) -> list[tuple[int, str | None, str | None]]:
    found = rows(
        store,
        "SELECT attempt, outcome, failure_category FROM dispatch_attempts"
        " WHERE action_id = ? ORDER BY attempt",
        action_id,
    )
    return [(r["attempt"], r["outcome"], r["failure_category"]) for r in found]


# --- 12. calendar move happy path ------------------------------------------------------------


def test_an_approved_calendar_move_is_dispatched_read_back_and_receipted(w: World) -> None:
    action_id = approved_move(w)

    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert result.outcome is DispatchOutcome.CONFIRMED and result.attempt == 1
    moved = w.calendar.readback(EVENT_ID)
    assert moved is not None and (moved.start, moved.end) == (NEW_START, NEW_END)
    assert action_state(w.store, action_id) == "confirmed"
    (receipt,) = rows(w.store, "SELECT * FROM action_receipts")
    assert receipt["phase"] == ReceiptPhase.DOMAIN_COMPLETED.value
    assert receipt["origin"] == ReceiptOrigin.ACTION_CAUSED.value
    assert receipt["verifier"] == "calendar.readback"
    assert receipt["provider_reference"] == result.provider_reference
    (stored,) = rows(w.store, "SELECT payload_hash FROM actions")
    assert receipt["payload_hash"] == stored["payload_hash"]
    assert attempt_rows(w.store, action_id) == [(1, "confirmed", None)]
    assert count(w.store, "sent_messages") == 0  # a calendar move sends no chat message
    # A receipt never closes the obligation here.
    (obligation,) = rows(w.store, "SELECT state, revision, receipt_id FROM obligations")
    assert (obligation["state"], obligation["revision"], obligation["receipt_id"]) == (
        "active",
        1,
        None,
    )


def test_dispatching_twice_sends_once(w: World) -> None:
    action_id = approved_move(w)
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    with pytest.raises(PaError) as again:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert again.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 1 and count(w.store, "dispatch_attempts") == 1


class LyingCalendar(FakeCalendar):
    """Acknowledges a move, then leaves the event as it was."""

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        ack = super().execute(payload, correlation)
        self.add_event(EVENT_ID, EVENT_START, EVENT_END, etag="etag-liar")
        return ack


def test_a_failed_readback_is_reported_and_leaves_no_domain_receipt(w: World) -> None:
    liar = LyingCalendar(w.clock, CALENDAR_CONN)
    liar.add_event(EVENT_ID, EVENT_START, EVENT_END, etag="etag-1")
    action_id = approved_move(w)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, liar, w.clock.now())

    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert action_state(w.store, action_id) == "confirmed"  # the provider did accept the call
    assert count(w.store, "action_receipts") == 0
    (obligation,) = rows(w.store, "SELECT state, revision FROM obligations")
    assert (obligation["state"], obligation["revision"]) == ("active", 1)
    # And it is not sent again.
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, liar, w.clock.now())
    assert liar.moves == 1


# --- 3. crash before the provider call --------------------------------------------------------


def test_a_crash_after_the_claim_becomes_unknown_on_restart_and_is_never_redispatched(
    w: World, tmp_path: Path
) -> None:
    action_id = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, DiesBeforeProvider(), w.clock.now())
    # The claim committed; the process "died" before any outcome was written.
    assert action_state(w.store, action_id) == "dispatching"
    assert attempt_rows(w.store, action_id) == [(1, None, None)]
    w.store.close()

    restarted = open_store(tmp_path / "pa.db")
    try:
        outbox = Outbox(restarted)
        assert outbox.recover_in_flight(w.ctx, w.clock.now()) == 1
        assert action_state(restarted, action_id) == "unknown"
        assert attempt_rows(restarted, action_id) == [(1, "unknown", "unknown_after_dispatch")]

        # Restart again, and try to send: nothing ever re-dispatches an unknown action.
        assert outbox.recover_in_flight(w.ctx, w.clock.now()) == 0
        with pytest.raises(PaError) as caught:
            outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
        assert w.calendar.moves == 0
        assert count(restarted, "dispatch_attempts") == 1

        # The provider holds nothing for it, but absence is not proof: it stays unknown.
        result = outbox.reconcile(w.ctx, action_id, w.calendar, w.clock.now())
        assert result.outcome is DispatchOutcome.UNKNOWN
        assert action_state(restarted, action_id) == "unknown"
    finally:
        restarted.close()


# --- 4. accepted, then the process crashed -----------------------------------------------------


def test_crash_after_accept_is_unknown_then_reconciled_from_exactly_one_provider_record(
    w: World,
) -> None:
    action_id = ready_notice(w)
    w.channel.crash_after_accept_next()

    result = w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert result.failure is not None
    assert result.failure.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert action_state(w.store, action_id) == "unknown"
    assert len(w.channel.log) == 1  # the provider did send it
    assert count(w.store, "sent_messages") == 0 and count(w.store, "action_receipts") == 0

    with pytest.raises(PaError) as again:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert again.value.category is ErrorCategory.PERMISSION_DENIED
    assert len(w.channel.log) == 1  # still one message

    reconciled = w.outbox.reconcile(w.ctx, action_id, w.channel, w.clock.now())

    assert reconciled.outcome is DispatchOutcome.CONFIRMED
    assert reconciled.provider_reference == "fake_msg_1"
    assert action_state(w.store, action_id) == "confirmed"
    (receipt,) = rows(w.store, "SELECT * FROM action_receipts")
    assert receipt["phase"] == "accepted" and receipt["provider_reference"] == "fake_msg_1"
    (sent,) = rows(w.store, "SELECT * FROM sent_messages")
    assert (sent["chat_id"], sent["provider_message_id"], sent["action_id"]) == (
        CONTROL_CHAT,
        "fake_msg_1",
        action_id,
    )
    # The attempt keeps the outcome that was known at the time; the evidence sits beside it.
    assert attempt_rows(w.store, action_id) == [(1, "unknown", "unknown_after_dispatch")]
    assert rows(w.store, "SELECT provider_reference FROM dispatch_attempts")[0][0] == "fake_msg_1"
    assert len(w.channel.log) == 1
    with pytest.raises(PaError):
        w.outbox.reconcile(w.ctx, action_id, w.channel, w.clock.now())  # no longer unknown


# --- 5. provably not sent ----------------------------------------------------------------------


def test_a_refusal_is_known_not_sent_and_a_retry_is_a_second_attempt_of_the_same_action(
    w: World,
) -> None:
    action_id = ready_notice(w)
    w.channel.refuse_next()

    first = w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    assert first.outcome is DispatchOutcome.KNOWN_NOT_SENT and first.attempt == 1
    assert first.failure is not None and first.failure.category is ErrorCategory.KNOWN_NOT_SENT
    assert action_state(w.store, action_id) == "known_not_sent"
    assert w.channel.log == []
    # Nothing retries by itself, and a plain dispatch is not a retry.
    with pytest.raises(PaError) as plain:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert plain.value.category is ErrorCategory.PERMISSION_DENIED

    second = w.outbox.retry_known_not_sent(w.ctx, action_id, w.channel, w.clock.now())

    assert second.outcome is DispatchOutcome.CONFIRMED and second.attempt == 2
    assert count(w.store, "actions") == 1  # no new action
    assert count(w.store, "approval_decisions") == 0  # and no new consent
    assert attempt_rows(w.store, action_id) == [
        (1, "known_not_sent", "known_not_sent"),
        (2, "confirmed", None),
    ]
    assert rows(w.store, "SELECT attempts FROM actions")[0][0] == 2
    assert len(w.channel.log) == 1
    assert count(w.store, "sent_messages") == 1
    with pytest.raises(PaError):
        w.outbox.retry_known_not_sent(w.ctx, action_id, w.channel, w.clock.now())  # confirmed now


def test_a_stale_etag_is_known_not_sent_and_cannot_be_retried(w: World) -> None:
    action_id = approved_move(w)
    w.calendar.change_externally(EVENT_ID, EVENT_START, EVENT_END)

    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert result.outcome is DispatchOutcome.KNOWN_NOT_SENT
    assert result.failure is not None and "stale" in result.failure.message
    assert w.calendar.moves == 0
    with pytest.raises(PaError) as caught:
        w.outbox.retry_known_not_sent(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert count(w.store, "dispatch_attempts") == 1 and count(w.store, "actions") == 1
    assert w.calendar.moves == 0
    assert action_state(w.store, action_id) == "cancelled"  # nothing was sent: released

    # A new proposal against the current ETag is a new intent that needs a new approval.
    current = w.calendar.readback(EVENT_ID)
    assert current is not None
    replanned = propose_move(w, etag=current.etag)
    assert replanned.proposal.action_id != action_id
    assert replanned.state is ActionState.AWAITING_APPROVAL


# --- 6. timeout, then zero or several provider records ----------------------------------------


def test_a_timeout_is_unknown_and_reconcile_with_no_provider_record_stays_unknown(
    w: World,
) -> None:
    action_id = ready_notice(w)
    w.channel.timeout_next()

    result = w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert w.channel.log == []
    reconciled = w.outbox.reconcile(w.ctx, action_id, w.channel, w.clock.now())
    assert reconciled.outcome is DispatchOutcome.UNKNOWN
    assert reconciled.failure is not None
    assert action_state(w.store, action_id) == "unknown"  # never downgraded to known_not_sent
    assert count(w.store, "sent_messages") == 0
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert w.channel.log == []


def provider_record(text: str, correlation: str, n: int, content_of: ActionPayload) -> SentRecord:
    return SentRecord(
        provider_message_id=f"fake_msg_dup_{n}",
        correlation=correlation,
        text=text,
        content_hash=effect_content_hash(content_of),
        sent_at=datetime(2026, 10, 25, 7, 0, tzinfo=UTC),
    )


def test_several_matching_provider_records_stay_unknown(w: World) -> None:
    action_id = ready_notice(w)
    w.channel.timeout_next()
    w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    payload = notice_payload(w)
    for n in (1, 2):
        w.channel.log.append(provider_record("Synthetic notice", str(action_id), n, payload))

    result = w.outbox.reconcile(w.ctx, action_id, w.channel, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert action_state(w.store, action_id) == "unknown"
    assert count(w.store, "action_receipts") == 0


def test_a_provider_record_with_other_content_does_not_confirm(w: World) -> None:
    action_id = ready_notice(w)
    w.channel.timeout_next()
    w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    w.channel.log.append(
        provider_record("Different text", str(action_id), 1, notice_payload(w, "Different text"))
    )

    result = w.outbox.reconcile(w.ctx, action_id, w.channel, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert action_state(w.store, action_id) == "unknown"


def test_a_failing_provider_lookup_is_reported_and_the_action_stays_unknown(w: World) -> None:
    action_id = ready_notice(w)
    w.channel.timeout_next()
    w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    class BrokenLookup(FakeOwnerChannel):
        def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
            raise TimeoutError

    broken = BrokenLookup(w.channel.connection_id, w.channel.chat_id, w.clock)
    with pytest.raises(PaError) as caught:
        w.outbox.reconcile(w.ctx, action_id, broken, w.clock.now())
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert action_state(w.store, action_id) == "unknown"


# --- claim-time checks -------------------------------------------------------------------------


def test_a_revised_obligation_suppresses_the_pinned_notice_at_the_claim(w: World) -> None:
    proposed = w.actions.propose(
        w.ctx, notice_payload(w, pinned=True), intent_key="n:pinned", now=w.clock.now()
    )
    bump_revision(w)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert action_state(w.store, proposed.proposal.action_id) == "cancelled"
    assert w.channel.log == [] and count(w.store, "dispatch_attempts") == 0


@pytest.mark.parametrize("elapsed", [timedelta(hours=24), timedelta(hours=25)])
def test_an_expired_ready_action_is_not_dispatched(w: World, elapsed: timedelta) -> None:
    action_id = ready_notice(w)
    w.clock.advance(elapsed)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, action_id) == "expired"
    assert w.channel.log == [] and count(w.store, "dispatch_attempts") == 0


def test_an_approved_move_expires_ten_minutes_after_the_proposal(w: World) -> None:
    action_id = approved_move(w)
    w.clock.advance(timedelta(minutes=10))
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert w.calendar.moves == 0


def test_an_action_stored_under_another_policy_does_not_dispatch(w: World) -> None:
    action_id = ready_notice(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET policy_revision = ?", (POLICY_REVISION + 1,))
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert w.channel.log == []


def test_a_ready_move_without_a_recorded_approval_does_not_dispatch(w: World) -> None:
    proposed = propose_move(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'ready'")  # forged: no decision row exists

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0 and count(w.store, "dispatch_attempts") == 0


def test_a_stored_payload_that_no_longer_matches_its_hash_does_not_dispatch(w: World) -> None:
    action_id = ready_notice(w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET payload_json = replace(payload_json, 'Synthetic', 'Tampered')"
        )
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert w.channel.log == []
    assert action_state(w.store, action_id) == "ready"


def test_another_owner_cannot_dispatch_and_an_unknown_id_is_invalid(w: World) -> None:
    action_id = ready_notice(w)
    with pytest.raises(PaError) as foreign:
        w.outbox.dispatch(ctx(OTHER), action_id, w.channel, w.clock.now())
    with pytest.raises(PaError) as missing:
        w.outbox.dispatch(w.ctx, ActionId("act_missing"), w.channel, w.clock.now())
    assert foreign.value.category is missing.value.category is ErrorCategory.INVALID_INPUT
    assert w.channel.log == []


def test_an_unregistered_owner_channel_connection_is_reported_after_the_send(w: World) -> None:
    action_id = ready_notice(w)
    # A row from before migration 020 has no target connection, so the claim's adapter binding
    # does not apply to it; a targeted action is only ever sent through its own connection.
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER actions_target_connection_fixed")
        conn.execute(
            "UPDATE actions SET target_connection_id = NULL, target_connection_generation = NULL"
            " WHERE action_id = ?",
            (action_id,),
        )
    stray = FakeOwnerChannel("conn_never_registered", CONTROL_CHAT, w.clock)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, stray, w.clock.now())

    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert action_state(w.store, action_id) == "confirmed"  # it was sent; say so
    assert len(stray.log) == 1
    assert count(w.store, "sent_messages") == 0  # the echo cannot be recognised: reported above
    assert count(w.store, "action_receipts") == 1


# --- erasure while in flight -------------------------------------------------------------------


def test_erasing_the_source_while_dispatching_keeps_the_in_flight_state_visible(
    w: World,
) -> None:
    action_id = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, DiesBeforeProvider(), w.clock.now())

    erase_event_body(w.store, w.ctx, EventId("evt_1"))

    (row,) = rows(w.store, "SELECT state, payload_json, preview, redacted FROM actions")
    assert row["state"] == "dispatching"
    assert row["payload_json"] is None and row["preview"] is None and row["redacted"] == 1
    # Recovery still marks it unknown, and the erased content cannot be reconciled.
    assert w.outbox.recover_in_flight(w.ctx, w.clock.now()) == 1
    assert action_state(w.store, action_id) == "unknown"
    with pytest.raises(PaError) as caught:
        w.outbox.reconcile(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert action_state(w.store, action_id) == "unknown"


def test_erasing_after_a_confirmed_send_redacts_content_but_keeps_the_outcome(w: World) -> None:
    action_id = approved_move(w)
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    erase_event_body(w.store, w.ctx, EventId("evt_1"))

    (row,) = rows(w.store, "SELECT state, payload_json, redacted FROM actions")
    assert (row["state"], row["payload_json"], row["redacted"]) == ("confirmed", None, 1)
    assert count(w.store, "action_receipts") == 1


def test_recovery_only_touches_the_given_owners_attempts(w: World) -> None:
    action_id = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, DiesBeforeProvider(), w.clock.now())
    assert w.outbox.recover_in_flight(ctx(OTHER), w.clock.now()) == 0
    assert action_state(w.store, action_id) == "dispatching"


def test_a_refused_retry_releases_the_reservation_for_the_same_payload(w: World) -> None:
    action_id = approved_move(w)
    w.calendar.change_externally(EVENT_ID, EVENT_START, EVENT_END)
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert action_state(w.store, action_id) == "known_not_sent"
    with pytest.raises(PaError) as caught:
        w.outbox.retry_known_not_sent(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.STALE_REVISION

    again = propose_move(w)  # the very same payload and intent

    assert again.linked is False
    assert again.proposal.action_id != action_id
    assert again.state is ActionState.AWAITING_APPROVAL and again.nonce is not None
    assert action_state(w.store, action_id) == "cancelled"
    with pytest.raises(PaError):  # the cancelled one is gone for good
        w.outbox.retry_known_not_sent(w.ctx, action_id, w.calendar, w.clock.now())


# --- the gateway, not the adapter, holds the notice destination ----------------------------------


def test_a_notice_for_another_chat_than_the_adapters_is_refused_before_any_attempt(
    w: World,
) -> None:
    action_id = ready_notice(w)
    elsewhere = FakeOwnerChannel(CONTROL_CONN, "chat_elsewhere", w.clock)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, elsewhere, w.clock.now())
    with pytest.raises(PaError) as not_a_channel:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())  # no owner chat at all

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert not_a_channel.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "dispatch_attempts") == 0
    assert elsewhere.log == [] and w.channel.log == []
    assert action_state(w.store, action_id) == "ready"  # still sendable to the right channel
    assert (
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now()).outcome.value == "confirmed"
    )


# --- a check that breaks after the provider accepted ------------------------------------------


def test_a_verifier_that_raises_is_a_failed_check_and_the_send_stays_confirmed(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> ReceiptPhase:
        raise ValueError("synthetic verifier bug")

    monkeypatch.setitem(receipts.VERIFIERS, "owner_channel.accepted", broken)
    action_id = ready_notice(w)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert action_state(w.store, action_id) == "confirmed"  # never left dispatching
    assert attempt_rows(w.store, action_id) == [(1, "confirmed", None)]
    assert count(w.store, "action_receipts") == 0
    assert count(w.store, "sent_messages") == 1  # the echo is still recognised
    assert len(w.channel.log) == 1
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert len(w.channel.log) == 1


class EmptyReferenceChannel(FakeOwnerChannel):
    """Sends the message but acknowledges it without any provider reference."""

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        return replace(super().execute(payload, correlation), provider_reference="")


def test_an_acknowledgement_without_a_provider_reference_is_unknown(w: World) -> None:
    action_id = ready_notice(w)
    odd = EmptyReferenceChannel(CONTROL_CONN, CONTROL_CHAT, w.clock)

    result = w.outbox.dispatch(w.ctx, action_id, odd, w.clock.now())

    assert result.outcome is DispatchOutcome.UNKNOWN
    assert action_state(w.store, action_id) == "unknown"
    assert attempt_rows(w.store, action_id) == [(1, "unknown", "unknown_after_dispatch")]
    assert count(w.store, "action_receipts") == 0 and count(w.store, "sent_messages") == 0
    assert len(odd.log) == 1
    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, odd, w.clock.now())
    assert len(odd.log) == 1


# --- a state change during reconcile (audit 14) and a stale pin on the ready list (audit 15) ---


class ChangesStateOnLookup(FakeCalendar):
    """Another process settles the action after the provider answered the lookup."""

    store: Store | None = None

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        found = super().lookup(correlation)
        assert self.store is not None
        with self.store.writer.transaction() as conn:
            conn.execute("UPDATE actions SET state = 'known_not_sent' WHERE state = 'unknown'")
        return found


def test_an_action_that_changes_between_the_lookup_and_the_write_is_stale_and_untouched(
    w: World,
) -> None:
    calendar = ChangesStateOnLookup(w.clock, CALENDAR_CONN)
    calendar.store = w.store
    calendar.add_event(EVENT_ID, EVENT_START, EVENT_END, etag="etag-1")
    action_id = approved_move(w)
    calendar.crash_after_accept_next()
    assert (
        w.outbox.dispatch(w.ctx, action_id, calendar, w.clock.now()).outcome
        is DispatchOutcome.UNKNOWN
    )

    with pytest.raises(PaError) as caught:
        w.outbox.reconcile(w.ctx, action_id, calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert action_state(w.store, action_id) == "known_not_sent"  # the other writer's state stays
    assert count(w.store, "action_receipts") == 0


def test_a_revised_obligations_ready_action_is_cancelled_and_a_replan_is_not_ambiguous(
    w: World,
) -> None:
    from pa.core.models import CapabilityId
    from pa.ops.prepare import dispatch_approved

    action_id = approved_move(w)
    bump_revision(w)

    report = dispatch_approved(
        w.ctx, w.store, {CapabilityId.CALENDAR_MOVE_EVENT: w.calendar}, w.clock, set()
    )

    assert (report.refused, report.confirmed) == (1, 0)
    assert action_state(w.store, action_id) == "cancelled"  # no 10-minute wait holding the slot
    assert w.calendar.moves == 0
    replanned = propose_move(w, etag="etag-2", revision=2)
    assert replanned.state is ActionState.AWAITING_APPROVAL


# --- Audit3-4: reconcile checks the connection; crash recovery redacts ----------------------------


class _DiesOnTheControlChannel(DiesBeforeProvider):
    connection_id = CONTROL_CONN
    chat_id = CONTROL_CHAT


class _WrongConnection:
    """An adapter for another connection: it must never be asked."""

    connection_id = CALENDAR_CONN

    def lookup(self, correlation: str) -> tuple[object, ...]:
        raise AssertionError("reconcile asked an adapter that does not serve the connection")


def test_reconcile_refuses_an_adapter_for_another_connection_before_any_lookup(w: World) -> None:
    action_id = ready_notice(w)
    w.channel.crash_after_accept_next()
    w.outbox.dispatch(w.ctx, action_id, w.channel, w.clock.now())
    assert action_state(w.store, action_id) == "unknown"

    with pytest.raises(PaError) as caught:
        w.outbox.reconcile(w.ctx, action_id, _WrongConnection(), w.clock.now())  # type: ignore[arg-type] # a deliberately wrong test double

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, action_id) == "unknown"  # nothing changed, nothing guessed


def test_a_crash_recovered_to_unknown_keeps_no_digest_text(w: World) -> None:
    payload = notify_owner_payload(
        OWNER,
        target=CONTROL_CHAT,
        text="Digest: pay the synthetic bill",
        template="reminder_digest",
    )
    proposed = w.actions.propose(w.ctx, payload, intent_key="digest:1", now=w.clock.now())
    assert proposed.state is ActionState.READY, proposed.state
    action_id = proposed.proposal.action_id
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, action_id, _DiesOnTheControlChannel(), w.clock.now())
    (before,) = rows(w.store, "SELECT payload_json, preview FROM actions")
    assert before["payload_json"] is not None  # still held while dispatching

    assert w.outbox.recover_in_flight(w.ctx, w.clock.now()) == 1

    (row,) = rows(w.store, "SELECT state, payload_json, preview, redacted FROM actions")
    assert row["state"] == "unknown"
    assert row["payload_json"] is None and row["preview"] is None and row["redacted"] == 1
