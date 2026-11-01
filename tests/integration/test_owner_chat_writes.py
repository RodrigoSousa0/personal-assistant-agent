"""S0b acceptance (AD-30 5.2, policy revision 3): the owner's own chat request changes the calendar
without an approval step, a tainted turn asks with a one-use token, and every other path keeps the
exact approval. Real database, the fake calendar, synthetic data only.
"""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.actions.calendar_events import calendar_create_payload
from pa.actions.policy import (
    OWNER_CHAT_WRITES_PER_DAY,
    OWNER_CHAT_WRITES_PER_TURN,
    POLICY_REVISION,
)
from pa.actions.proposals import nonce_digest
from pa.core.ids import ActionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ApprovalMode,
    DispatchOutcome,
    ProposalOrigin,
    TrustedChannel,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from tests.integration.d6_support import (
    OTHER,
    OWNER,
    World,
    action_state,
    approve,
    build_world,
    count,
    ctx,
    notice_payload,
    rows,
)

START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)
END = START + timedelta(hours=1)
CALENDAR = "cal_primary"
CHAT = ctx(OWNER, TrustedChannel.OWNER_CHAT)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def payload(i: int = 0, title: str = "Dentist") -> ActionPayload:
    start = START + timedelta(hours=2 * i)
    return calendar_create_payload(
        OWNER,
        calendar_id=CALENDAR,
        intent_key=f"chat:{i}",
        title=title,
        start=start,
        end=start + timedelta(hours=1),
    )


def chat_propose(
    w: World, i: int = 0, *, turn: str = "turn_1", tainted: bool = False, **flags: Any
):
    """An owner-chat create. The safety facts are never defaulted by the service, so the helper
    states `tainted` explicitly, as the chat agent's tool code has to."""
    return w.actions.propose(
        CHAT,
        payload(i),
        intent_key=f"chat:{i}",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id=turn,
        tainted=tainted,
        **flags,
    )


def tainted_action(w: World, i: int = 0) -> tuple[ActionId, str]:
    proposed = chat_propose(w, i, tainted=True)
    action_id = proposed.proposal.action_id
    return action_id, w.approvals.issue_confirmation(CHAT, action_id, w.clock.now())


def nothing_dispatched(w: World) -> None:
    assert w.calendar.creates == 0 and count(w.store, "dispatch_attempts") == 0


# --- the origin is set by the code path and survives a restart ----------------------------------


def test_origin_and_mode_are_set_by_the_path_and_survive_a_restart(tmp_path: Path) -> None:
    w = build_world(tmp_path)
    notice = w.actions.propose(w.ctx, notice_payload(w), intent_key="n:1", now=w.clock.now())
    default_create = w.actions.propose(w.ctx, payload(1), intent_key="chat:1", now=w.clock.now())
    direct = chat_propose(w, 2, turn="turn_a")
    token = chat_propose(w, 3, turn="turn_b", tainted=True)
    path = tmp_path / "pa.db"
    w.store.close()

    store = open_store(path)
    with store.db.reader() as conn:
        found = {
            r["action_id"]: (r["origin"], r["approval_mode"], r["turn_id"], r["tainted"])
            for r in conn.execute("SELECT * FROM actions")
        }
    store.close()
    assert found[notice.proposal.action_id] == ("notification", "automatic", None, 0)
    assert found[default_create.proposal.action_id] == ("worker", "exact", None, 0)
    assert found[direct.proposal.action_id] == ("owner_chat", "direct", "turn_a", 0)
    assert found[token.proposal.action_id] == ("owner_chat", "confirm_token", "turn_b", 1)
    assert direct.proposal.origin is ProposalOrigin.OWNER_CHAT
    assert direct.proposal.approval_mode is ApprovalMode.DIRECT


def test_only_a_context_from_the_owners_own_channel_can_propose_as_the_owner(w: World) -> None:
    for channel in (TrustedChannel.WORKER, TrustedChannel.FIXTURE):
        with pytest.raises(PaError) as caught:
            w.actions.propose(
                ctx(OWNER, channel),
                payload(),
                intent_key="chat:0",
                now=w.clock.now(),
                origin=ProposalOrigin.OWNER_CHAT,
                turn_id="turn_1",
                tainted=False,
            )
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "actions") == 0


def test_an_owner_chat_write_must_name_its_turn(w: World) -> None:
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            CHAT,
            payload(),
            intent_key="chat:0",
            now=w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            tainted=False,
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "turn" in caught.value.failure.message
    assert count(w.store, "actions") == 0


@pytest.mark.parametrize(
    "origin",
    [
        ProposalOrigin.WORKER,
        ProposalOrigin.TRIAGE,
        ProposalOrigin.SPECIALIST,
        ProposalOrigin.SCHEDULE_REPAIR,
        ProposalOrigin.NOTIFICATION,
    ],
)
def test_any_other_origin_still_needs_the_exact_approval_line(
    w: World, origin: ProposalOrigin
) -> None:
    proposed = w.actions.propose(
        w.ctx, payload(), intent_key="chat:0", now=w.clock.now(), origin=origin
    )
    assert proposed.state is ActionState.AWAITING_APPROVAL
    assert proposed.proposal.approval_mode is ApprovalMode.EXACT and proposed.nonce
    # Even claiming to be untainted and unguested changes nothing for a non-owner origin.
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    nothing_dispatched(w)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    result = w.outbox.dispatch(w.ctx, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED


# --- direct: the owner's own request ------------------------------------------------------------


def test_an_untainted_owner_chat_create_dispatches_with_no_approval_and_is_verified(
    w: World,
) -> None:
    proposed = chat_propose(w)
    assert proposed.state is ActionState.READY and proposed.nonce is None
    action_id = proposed.proposal.action_id
    result = w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.creates == 1
    assert count(w.store, "approval_decisions") == 0  # no approval step existed
    receipts = rows(
        w.store, "SELECT verifier, phase FROM action_receipts WHERE action_id = ?", action_id
    )
    assert [(r["verifier"], r["phase"]) for r in receipts] == [
        ("calendar.readback_created", "domain_completed")
    ]
    # One use: a second dispatch of the confirmed action is refused.
    with pytest.raises(PaError):
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert w.calendar.creates == 1


def test_a_direct_create_is_idempotent_across_a_crash_and_a_replay(w: World) -> None:
    first = chat_propose(w)
    action_id = first.proposal.action_id
    w.calendar.crash_after_accept_next()
    result = w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN and w.calendar.creates == 1

    replay = chat_propose(w)  # the same message processed again after the crash
    assert replay.linked is True and replay.proposal.action_id == action_id
    assert replay.state is ActionState.UNKNOWN
    assert count(w.store, "actions") == 1
    with pytest.raises(PaError):  # unknown is never dispatched again by code
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    with pytest.raises(PaError):
        w.outbox.retry_known_not_sent(CHAT, action_id, w.calendar, w.clock.now())
    assert w.calendar.creates == 1

    reconciled = w.outbox.reconcile(CHAT, action_id, w.calendar, w.clock.now())
    assert reconciled.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.creates == 1 and w.calendar.event_count == 2  # the seeded dinner + this one


def test_a_new_action_for_the_same_event_key_finds_its_event_with_a_409_not_a_second_one(
    w: World,
) -> None:
    first = chat_propose(w)
    w.calendar.crash_after_accept_next()
    w.outbox.dispatch(CHAT, first.proposal.action_id, w.calendar, w.clock.now())
    # The first action's row is lost track of (cancelled by hand), so the replay is a new action
    # with the same event key. The provider answers "exists" and the create stands once.
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'cancelled'")
    again = chat_propose(w)
    assert again.linked is False and again.proposal.action_id != first.proposal.action_id
    assert (
        again.proposal.payload.arguments["event_key"]
        == first.proposal.payload.arguments["event_key"]
    )
    result = w.outbox.dispatch(CHAT, again.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED
    assert w.calendar.creates == 1 and w.calendar.event_count == 2


# --- confirm_token: a tainted turn ----------------------------------------------------------


def test_a_tainted_create_stays_pending_until_the_token_is_consumed(w: World) -> None:
    proposed = chat_propose(w, tainted=True)
    action_id = proposed.proposal.action_id
    assert proposed.state is ActionState.AWAITING_APPROVAL
    assert proposed.proposal.approval_mode is ApprovalMode.CONFIRM_TOKEN
    assert proposed.nonce is None  # there is no exact approval line to type
    with pytest.raises(PaError):
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    nothing_dispatched(w)

    token = w.approvals.issue_confirmation(CHAT, action_id, w.clock.now())
    assert action_state(w.store, action_id) == "awaiting_approval"
    receipt = w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert receipt.state is ActionState.READY and receipt.action_id == action_id
    result = w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED and w.calendar.creates == 1
    decision = rows(w.store, "SELECT decision, channel, payload_hash FROM approval_decisions")[0]
    assert (decision["decision"], decision["channel"]) == ("approve", "owner_chat")
    assert decision["payload_hash"] == proposed.proposal.payload_hash


def test_the_token_is_stored_hashed_and_never_carries_the_payload_hash(w: World) -> None:
    action_id, token = tainted_action(w)
    stored = rows(w.store, "SELECT * FROM confirmation_tokens")[0]
    assert stored["token_hash"] == nonce_digest(token) and token not in stored["token_hash"]
    assert len(token.encode()) <= 40  # room for a prefix inside Telegram's 64-byte callback_data
    payload_hash = rows(w.store, "SELECT payload_hash FROM actions")[0]["payload_hash"]
    assert payload_hash.removeprefix("sha256:") not in token
    with w.store.db.reader() as conn:  # the token itself is written nowhere
        for table in ("confirmation_tokens", "actions", "approval_decisions"):
            for row in conn.execute(f"SELECT * FROM {table}"):  # noqa: S608  # fixed names
                assert token not in " ".join(str(v) for v in tuple(row))
    assert action_id


def test_a_wrong_owner_or_channel_or_worker_fails_and_leaves_the_token_unspent(w: World) -> None:
    action_id, token = tainted_action(w)
    now = w.clock.now()
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(ctx(OTHER, TrustedChannel.OWNER_CHAT), token, now)
    assert caught.value.category is ErrorCategory.INVALID_INPUT  # same as an unknown token
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(ctx(OWNER, TrustedChannel.CLI), token, now)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED  # issued for the chat
    for channel in (TrustedChannel.WORKER, TrustedChannel.FIXTURE):
        with pytest.raises(PaError) as caught:
            w.approvals.consume_confirmation(ctx(OWNER, channel), token, now)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CHAT, "not-a-token", now)
    assert action_state(w.store, action_id) == "awaiting_approval"
    nothing_dispatched(w)
    # None of that spent it.
    assert w.approvals.consume_confirmation(CHAT, token, now).state is ActionState.READY


def test_an_expired_token_fails_expires_the_action_and_dispatches_nothing(w: World) -> None:
    action_id, token = tainted_action(w)
    w.clock.advance(timedelta(minutes=10))
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, action_id) == "expired"
    nothing_dispatched(w)
    with pytest.raises(PaError):  # and it stays dead
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())


def test_a_token_works_until_the_last_second_of_its_ten_minutes(w: World) -> None:
    _, token = tainted_action(w)
    w.clock.advance(timedelta(minutes=9, seconds=59))
    assert w.approvals.consume_confirmation(CHAT, token, w.clock.now()).state is ActionState.READY


def test_a_reused_token_fails_and_dispatches_nothing_more(w: World) -> None:
    action_id, token = tainted_action(w)
    w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert w.calendar.creates == 1


def test_a_second_token_replaces_the_first(w: World) -> None:
    action_id, first = tainted_action(w)
    second = w.approvals.issue_confirmation(CHAT, action_id, w.clock.now())
    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CHAT, first, w.clock.now())
    assert w.approvals.consume_confirmation(CHAT, second, w.clock.now()).state is ActionState.READY


def test_no_declines_the_action_and_remembers_the_refusal(w: World) -> None:
    action_id, token = tainted_action(w)
    receipt = w.approvals.decline_confirmation(CHAT, token, w.clock.now())
    assert receipt.state is ActionState.DENIED
    assert count(w.store, "rejection_controls") == 1
    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    with pytest.raises(PaError):  # the same exact change is not asked again
        chat_propose(w, tainted=True)
    nothing_dispatched(w)
    assert action_id


def test_the_exact_approval_line_and_a_reissue_cannot_approve_a_token_action(w: World) -> None:
    proposed = chat_propose(w, tainted=True)
    forged = approve(w, proposed, nonce="guess-guess-guess-guess")
    with pytest.raises(PaError):
        w.approvals.record(w.ctx, forged, w.clock.now())
    with pytest.raises(PaError):
        w.approvals.reissue(
            ctx(OWNER, TrustedChannel.CLI), proposed.proposal.action_id, w.clock.now()
        )
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    nothing_dispatched(w)


def test_a_token_is_refused_for_an_action_that_is_not_a_token_action(w: World) -> None:
    exact = w.actions.propose(w.ctx, payload(), intent_key="chat:0", now=w.clock.now())
    direct = chat_propose(w, 1)
    for action_id in (exact.proposal.action_id, direct.proposal.action_id):
        with pytest.raises(PaError) as caught:
            w.approvals.issue_confirmation(CHAT, action_id, w.clock.now())
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "confirmation_tokens") == 0


# --- the limits -----------------------------------------------------------------------------


def test_the_fourth_write_in_a_turn_is_refused_and_nothing_is_stored(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_TURN):
        chat_propose(w, i, turn="turn_x")
    with pytest.raises(PaError) as caught:
        chat_propose(w, 9, turn="turn_x")
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    assert count(w.store, "actions") == OWNER_CHAT_WRITES_PER_TURN
    assert chat_propose(w, 9, turn="turn_y").state is ActionState.READY  # another turn is fine
    # A replay of a write that is already stored is never refused for the limit.
    assert chat_propose(w, 0, turn="turn_x").linked is True


def test_a_tainted_write_counts_toward_the_turn_limit_too(w: World) -> None:
    chat_propose(w, 0, turn="turn_t", tainted=True)
    chat_propose(w, 1, turn="turn_t")
    chat_propose(w, 2, turn="turn_t", tainted=True)
    with pytest.raises(PaError) as caught:
        chat_propose(w, 3, turn="turn_t")
    assert caught.value.category is ErrorCategory.RATE_LIMITED


def test_the_21st_write_in_24_hours_is_refused_and_the_window_rolls(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_DAY):
        proposed = chat_propose(w, i, turn=f"turn_{i // OWNER_CHAT_WRITES_PER_TURN}")
        w.outbox.dispatch(CHAT, proposed.proposal.action_id, w.calendar, w.clock.now())
    assert w.calendar.creates == OWNER_CHAT_WRITES_PER_DAY
    with pytest.raises(PaError) as caught:
        chat_propose(w, 40, turn="turn_new")
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    assert count(w.store, "actions") == OWNER_CHAT_WRITES_PER_DAY
    assert w.calendar.creates == OWNER_CHAT_WRITES_PER_DAY  # and nothing more was dispatched
    w.clock.advance(timedelta(hours=24, minutes=1))
    assert chat_propose(w, 40, turn="turn_new").state is ActionState.READY


def test_a_write_that_was_never_made_takes_no_room(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_TURN):
        chat_propose(w, i, turn="turn_z")
    w.clock.advance(timedelta(minutes=11))  # all three windows passed unused
    assert chat_propose(w, 7, turn="turn_z").state is ActionState.READY


def test_the_limit_is_per_owner_chat_write_and_not_for_worker_proposals(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_TURN):
        chat_propose(w, i, turn="turn_w")
    worker = w.actions.propose(w.ctx, payload(8), intent_key="chat:8", now=w.clock.now())
    assert worker.state is ActionState.AWAITING_APPROVAL


# --- revision 2 -> 3 ------------------------------------------------------------------------


def test_a_pending_revision_2_action_expires_under_revision_3(w: World) -> None:
    assert POLICY_REVISION == 3
    exact = w.actions.propose(w.ctx, payload(0), intent_key="chat:0", now=w.clock.now())
    direct = chat_propose(w, 1)
    action_id, token = tainted_action(w, 2)  # a third one, awaiting its token
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET policy_revision = 2")  # as stored by revision 2

    with pytest.raises(PaError) as caught:
        w.approvals.record(w.ctx, approve(w, exact), w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(CHAT, direct.proposal.action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert caught.value.category is ErrorCategory.APPROVAL_EXPIRED
    states = {
        r["action_id"]: r["state"] for r in rows(w.store, "SELECT action_id, state FROM actions")
    }
    assert set(states.values()) == {"expired"} and action_id in states
    nothing_dispatched(w)


# --- tamper-proof ---------------------------------------------------------------------------


def _update(w: World, sql: str) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(sql)


@pytest.mark.parametrize(
    "assignment",
    [
        "approval_mode = 'direct'",
        "origin = 'worker'",
        "tainted = 0",
        "has_other_attendees = 1",
        "turn_id = 'turn_other'",
        "task_ref = 'obl_other'",
        "capability = 'notify_owner'",
    ],
)
def test_how_an_action_is_approved_cannot_be_changed_after_it_is_stored(
    w: World, assignment: str
) -> None:
    chat_propose(w, 0, tainted=True)
    with pytest.raises(sqlite3.IntegrityError):
        _update(w, f"UPDATE actions SET {assignment}")  # noqa: S608  # fixed text


def test_the_table_refuses_a_direct_or_token_mode_without_its_basis(w: World) -> None:
    chat_propose(w, 0, turn="t0")
    stored = rows(w.store, "SELECT * FROM actions")[0]
    serial = itertools.count()

    def clone(**changes: Any) -> None:
        values = {k: stored[k] for k in stored.keys()} | changes  # noqa: SIM118  # a Row
        values["action_id"] = f"act_clone_{next(serial)}"
        values["logical_effect_key"] = "sha256:" + "ab" * 32
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with w.store.writer.transaction() as conn:
            sql = f"INSERT INTO actions ({columns}) VALUES ({marks})"  # noqa: S608  # fixed names
            conn.execute(sql, tuple(values.values()))

    with pytest.raises(sqlite3.IntegrityError):
        clone(origin="worker")  # direct, but not the owner's chat
    with pytest.raises(sqlite3.IntegrityError):
        clone(tainted=1)  # direct after third-party text
    with pytest.raises(sqlite3.IntegrityError):
        clone(has_other_attendees=1)  # direct on an event with guests
    with pytest.raises(sqlite3.IntegrityError):
        clone(turn_id=None)  # direct with no turn
    with pytest.raises(sqlite3.IntegrityError):
        clone(approval_mode="confirm_token", origin="triage")
    with pytest.raises(sqlite3.IntegrityError):
        clone(capability="notify_owner")  # an owner notice is never direct


def test_a_stored_mode_that_policy_would_not_derive_is_never_honoured(w: World) -> None:
    action_id, token = tainted_action(w)
    _update(w, "DROP TRIGGER actions_approval_basis_fixed")  # an attacker with the file
    _update(w, "UPDATE actions SET tainted = 0")  # now policy derives `direct`, the row says token
    with pytest.raises(PaError) as caught:
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert action_state(w.store, action_id) == "awaiting_approval"
    nothing_dispatched(w)


def test_dispatch_recomputes_the_mode_instead_of_trusting_the_column(w: World) -> None:
    action_id, token = tainted_action(w)
    w.approvals.consume_confirmation(CHAT, token, w.clock.now())  # honestly approved, ready
    _update(w, "DROP TRIGGER actions_approval_basis_fixed")
    _update(w, "UPDATE actions SET tainted = 0")  # the facts no longer derive `confirm_token`
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    nothing_dispatched(w)


def test_the_foreign_key_and_integrity_checks_stay_clean(w: World) -> None:
    chat_propose(w, 0, tainted=True)
    with w.store.db.reader() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_a_token_action_pushed_to_ready_without_an_approval_row_is_still_not_dispatched(
    w: World,
) -> None:
    """Dispatch asks for the recorded approval itself; `ready` does not imply one."""
    action_id, _ = tainted_action(w)
    _update(w, "UPDATE actions SET state = 'ready'")  # as if some other path skipped the token
    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(CHAT, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    nothing_dispatched(w)


# --- the fix round: explicit safety facts, routes that must match, bounded refusals -------------


def test_an_owner_chat_write_must_state_whether_the_turn_is_tainted(w: World) -> None:
    """The unsafe answer is never the default: omitting `tainted` is refused, not read as False."""
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            CHAT,
            payload(),
            intent_key="chat:0",
            now=w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id="turn_1",
        )
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "third-party" in caught.value.failure.message
    assert count(w.store, "actions") == 0
    assert chat_propose(w, 0, tainted=False).state is ActionState.READY


def test_an_owner_chat_move_must_state_whether_the_event_has_guests(w: World) -> None:
    from tests.integration.d6_support import move_payload

    def move(**flags: Any):
        return w.actions.propose(
            CHAT,
            move_payload(w, pinned=False),
            intent_key="move:evt",
            now=w.clock.now(),
            origin=ProposalOrigin.OWNER_CHAT,
            turn_id="turn_1",
            tainted=False,
            **flags,
        )

    with pytest.raises(PaError) as caught:
        move()
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "actions") == 0
    assert move(has_other_attendees=True).proposal.approval_mode is ApprovalMode.CONFIRM_TOKEN


def test_an_owner_chat_move_with_no_guests_is_direct(w: World) -> None:
    from tests.integration.d6_support import move_payload

    proposed = w.actions.propose(
        CHAT,
        move_payload(w, pinned=False),
        intent_key="move:evt",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id="turn_1",
        tainted=False,
        has_other_attendees=False,
    )
    assert proposed.proposal.approval_mode is ApprovalMode.DIRECT


def test_other_origins_need_none_of_the_safety_facts(w: World) -> None:
    proposed = w.actions.propose(w.ctx, payload(), intent_key="chat:0", now=w.clock.now())
    assert proposed.proposal.approval_mode is ApprovalMode.EXACT
    assert (proposed.proposal.tainted, proposed.proposal.has_other_attendees) == (False, False)


def test_the_same_change_on_another_route_is_ambiguous_and_never_linked(w: World) -> None:
    worker = w.actions.propose(w.ctx, payload(0), intent_key="chat:0", now=w.clock.now())
    with pytest.raises(PaError) as caught:  # the owner asks for what the worker already proposed
        chat_propose(w, 0)
    assert caught.value.category is ErrorCategory.AMBIGUOUS
    assert "another route" in caught.value.failure.message
    assert count(w.store, "actions") == 1 and worker.state is ActionState.AWAITING_APPROVAL

    direct = chat_propose(w, 1)
    with pytest.raises(PaError) as caught:  # and the other way round
        w.actions.propose(w.ctx, payload(1), intent_key="chat:1", now=w.clock.now())
    assert caught.value.category is ErrorCategory.AMBIGUOUS
    with pytest.raises(PaError):  # a tainted request for what was asked untainted: another mode
        chat_propose(w, 1, tainted=True, turn="turn_1")
    assert chat_propose(w, 1).proposal.action_id == direct.proposal.action_id  # same route: linked
    assert count(w.store, "actions") == 2


def test_confirm_token_rows_count_toward_the_limits_in_every_state(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_TURN):
        chat_propose(w, i, turn="turn_ask", tainted=True)
    action_ids = [r["action_id"] for r in rows(w.store, "SELECT action_id FROM actions")]
    token = w.approvals.issue_confirmation(CHAT, action_ids[0], w.clock.now())
    w.approvals.decline_confirmation(CHAT, token, w.clock.now())  # denied
    w.clock.advance(timedelta(minutes=11))  # the other two expire unanswered
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'expired' WHERE state = 'awaiting_approval'")
    assert {r["state"] for r in rows(w.store, "SELECT state FROM actions")} == {"denied", "expired"}
    with pytest.raises(PaError) as caught:  # declining and ignoring did not free the turn
        chat_propose(w, 9, turn="turn_ask", tainted=True)
    assert caught.value.category is ErrorCategory.RATE_LIMITED


def test_asking_cannot_be_repeated_past_the_daily_limit_by_declining(w: World) -> None:
    for i in range(OWNER_CHAT_WRITES_PER_DAY):
        chat_propose(w, i, turn=f"turn_{i // OWNER_CHAT_WRITES_PER_TURN}", tainted=True)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'denied' WHERE state = 'awaiting_approval'")
    with pytest.raises(PaError) as caught:
        chat_propose(w, 50, turn="turn_fresh", tainted=True)
    assert caught.value.category is ErrorCategory.RATE_LIMITED
    w.clock.advance(timedelta(hours=24, minutes=1))  # the window rolls
    assert chat_propose(w, 50, turn="turn_fresh", tainted=True).state is (
        ActionState.AWAITING_APPROVAL
    )


def test_a_declined_confirmation_silences_the_same_change_only_for_a_few_minutes(w: World) -> None:
    action_id, token = tainted_action(w)
    w.approvals.decline_confirmation(CHAT, token, w.clock.now())
    control = rows(w.store, "SELECT until FROM rejection_controls")[0]
    assert control["until"] is not None
    w.clock.advance(timedelta(minutes=9, seconds=59))
    with pytest.raises(PaError) as caught:
        chat_propose(w, 0, tainted=True, turn="turn_2")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    w.clock.advance(timedelta(seconds=2))
    again = chat_propose(w, 0, tainted=True, turn="turn_3")
    assert again.state is ActionState.AWAITING_APPROVAL
    assert again.proposal.action_id != action_id


def test_an_exact_denial_is_still_remembered_without_end(w: World) -> None:
    from pa.core.models import ApprovalDecisionKind

    proposed = w.actions.propose(w.ctx, payload(), intent_key="chat:0", now=w.clock.now())
    w.approvals.record(
        w.ctx,
        approve(w, proposed, decision=ApprovalDecisionKind.DENY, nonce=None, payload_hash=None),
        w.clock.now(),
    )
    assert rows(w.store, "SELECT until FROM rejection_controls")[0]["until"] is None
    w.clock.advance(timedelta(days=30))
    with pytest.raises(PaError):
        w.actions.propose(w.ctx, payload(), intent_key="chat:0", now=w.clock.now())


def test_a_new_request_for_a_change_whose_outcome_is_unknown_says_so(w: World) -> None:
    first = chat_propose(w, 0, turn="turn_1")
    w.calendar.timeout_next()  # no answer: the event may or may not exist
    result = w.outbox.dispatch(CHAT, first.proposal.action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.UNKNOWN
    with pytest.raises(PaError) as caught:  # the owner asks again in a later turn
        chat_propose(w, 0, turn="turn_2")
    assert caught.value.category is ErrorCategory.UNKNOWN_AFTER_DISPATCH
    assert "check Google Calendar" in caught.value.failure.message
    assert (
        chat_propose(w, 0, turn="turn_1").linked is True
    )  # the same turn replayed: its own action
    assert count(w.store, "actions") == 1
