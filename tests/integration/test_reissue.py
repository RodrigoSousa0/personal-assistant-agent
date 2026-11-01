"""D6.6 acceptance 1: `john reissue`, a renewable one-use approval.

The database keeps only the nonce's hash, and the approval-request notice that held the clear
nonce is redacted once it was sent, so the owner could not recover an approve line. `john reissue`
(CLI only) replaces the nonce of an action still awaiting approval: new nonce, fresh ten-minute
window, old nonce dead, one audit row without a clear nonce. The world is the D6 synthetic one.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa import app
from pa.actions.proposals import nonce_digest
from pa.channel import cli as cli_module
from pa.channel.owner_router import InMemorySeenMessages, OwnerChannelConfig, OwnerRouter
from pa.connectors.base import InboundMessage
from pa.core.ids import ActionId, OwnerId
from pa.core.models import (
    ActionState,
    ApprovalDecisionKind,
    OwnerCommand,
    OwnerCommandKind,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.ops.recovery import HoldScope, RecoveryReason
from tests.integration.d6_support import (
    CALENDAR_CONN,
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OWNER,
    OWNER_HANDLE,
    SOURCE_CONN,
    World,
    action_state,
    advance,
    approve,
    approved_move,
    build_world,
    bump_revision,
    count,
    ctx,
    ensure_calendar,
    propose_move,
    rows,
)
from tests.integration.test_owner_cli import waiting_move_with_request

CLI = TrustedChannel.CLI
APPROVE_LINE = re.compile(r"^Approve: (/approve (\S+) (sha256:[0-9a-f]{64}) (\S+))$", re.MULTILINE)


@pytest.fixture
def w(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    world = build_world(tmp_path)
    monkeypatch.setattr(cli_module, "SystemClock", lambda: world.clock)
    yield world
    world.store.close()


def cli_ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return ctx(owner, CLI)


def stored(w: World, action_id: ActionId) -> tuple[str | None, str, str]:
    row = rows(
        w.store, "SELECT nonce_hash, expires_at, state FROM actions WHERE action_id = ?", action_id
    )[0]
    return row["nonce_hash"], row["expires_at"], row["state"]


def pa(w: World, tmp_path: Path, *argv: str) -> int:
    return app.main([argv[0], "--db", str(tmp_path / "pa.db"), "--owner", OWNER, *argv[1:]])


def refused(w: World, action_id: str) -> PaError:
    with pytest.raises(PaError) as caught:
        w.approvals.reissue(cli_ctx(), ActionId(action_id), w.clock.now())
    return caught.value


# --- the happy path: a new nonce, a fresh window, the old nonce dead -----------------------------


def test_reissue_gives_a_new_nonce_that_approves_and_kills_the_old_one(w: World) -> None:
    proposed = propose_move(w)
    old_nonce = proposed.nonce
    assert old_nonce is not None
    action_id = proposed.proposal.action_id

    issued = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())

    assert issued.nonce != old_nonce and not issued.nonce.startswith("-")
    assert issued.payload_hash == proposed.proposal.payload_hash  # same exact content
    assert action_state(w.store, action_id) == ActionState.AWAITING_APPROVAL.value

    with pytest.raises(PaError) as old:  # the old nonce is dead, and a refusal does not consume
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    assert old.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "approval_decisions") == 0
    assert action_state(w.store, action_id) == ActionState.AWAITING_APPROVAL.value

    receipt = w.approvals.record(w.ctx, approve(w, proposed, nonce=issued.nonce), w.clock.now())
    assert receipt.state is ActionState.READY and receipt.decision is ApprovalDecisionKind.APPROVE


def test_reissue_stores_only_the_hash_of_the_new_nonce(w: World) -> None:
    proposed = propose_move(w)
    issued = w.approvals.reissue(cli_ctx(), proposed.proposal.action_id, w.clock.now())

    nonce_hash, _, _ = stored(w, proposed.proposal.action_id)
    assert nonce_hash == nonce_digest(issued.nonce)
    with w.store.db.reader() as conn:
        dump = "\n".join(conn.iterdump())
    assert issued.nonce not in dump  # not in actions, not in the audit table, nowhere
    assert proposed.nonce is not None and proposed.nonce not in dump


def test_reissue_sets_a_fresh_ten_minute_window_from_now(w: World) -> None:
    proposed = propose_move(w)
    advance(w, timedelta(minutes=6))  # 4 minutes of the first window are left

    issued = w.approvals.reissue(cli_ctx(), proposed.proposal.action_id, w.clock.now())

    assert issued.expires_at == w.clock.now() + timedelta(minutes=10)
    assert stored(w, proposed.proposal.action_id)[1] == to_text(issued.expires_at)


def test_the_new_nonce_works_after_the_old_window_but_is_refused_after_its_own_expiry(
    w: World,
) -> None:
    proposed = propose_move(w)
    action_id = proposed.proposal.action_id
    advance(w, timedelta(minutes=6))
    issued = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())

    advance(w, timedelta(minutes=5))  # 11 minutes after the proposal: the old window is over
    assert w.clock.now() >= proposed.proposal.expires_at
    # Past its own expiry the new nonce is refused, and the action is closed.
    advance(w, timedelta(minutes=6))
    with pytest.raises(PaError) as late:
        w.approvals.record(w.ctx, approve(w, proposed, nonce=issued.nonce), w.clock.now())
    assert late.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, action_id) == ActionState.EXPIRED.value
    assert count(w.store, "approval_decisions") == 0


def test_the_new_nonce_approves_inside_its_window_even_after_the_original_one(w: World) -> None:
    proposed = propose_move(w)
    action_id = proposed.proposal.action_id
    advance(w, timedelta(minutes=6))
    issued = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())
    advance(w, timedelta(minutes=5))

    receipt = w.approvals.record(w.ctx, approve(w, proposed, nonce=issued.nonce), w.clock.now())

    assert receipt.state is ActionState.READY


def test_each_reissue_kills_the_previous_nonce(w: World) -> None:
    proposed = propose_move(w)
    action_id = proposed.proposal.action_id
    first = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())
    second = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())

    assert first.nonce != second.nonce
    with pytest.raises(PaError):
        w.approvals.record(w.ctx, approve(w, proposed, nonce=first.nonce), w.clock.now())
    w.approvals.record(w.ctx, approve(w, proposed, nonce=second.nonce), w.clock.now())


def test_reissue_draws_its_nonce_with_new_nonce_so_it_never_starts_with_a_dash(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposed = propose_move(w)
    draws = iter(
        ["-starts-with-a-dash-0000000", "-and-another-dash-000000", "clean_nonce_0000000000"]
    )
    monkeypatch.setattr("secrets.token_urlsafe", lambda _n=None: next(draws))

    issued = w.approvals.reissue(cli_ctx(), proposed.proposal.action_id, w.clock.now())

    assert issued.nonce == "clean_nonce_0000000000"


# --- refusals ------------------------------------------------------------------------------------


def _state_ready(w: World) -> ActionId:
    return approved_move(w)


def _state_denied(w: World) -> ActionId:
    proposed = propose_move(w)
    w.approvals.record(
        w.ctx,
        approve(w, proposed, decision=ApprovalDecisionKind.DENY, nonce=None, payload_hash=None),
        w.clock.now(),
    )
    return proposed.proposal.action_id


def _state_confirmed(w: World) -> ActionId:
    action_id = approved_move(w)
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    return action_id


def _state_unknown(w: World) -> ActionId:
    action_id = approved_move(w)
    w.calendar.crash_after_accept_next()
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    return action_id


def _state_known_not_sent(w: World) -> ActionId:
    action_id = approved_move(w)
    w.calendar.refuse_next()
    w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    return action_id


def _state_expired(w: World) -> ActionId:
    proposed = propose_move(w)
    advance(w, timedelta(minutes=11))
    with pytest.raises(PaError):  # the approval attempt is what closes it
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


def _state_cancelled(w: World) -> ActionId:
    proposed = propose_move(w)
    bump_revision(w)
    with pytest.raises(PaError):
        w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (_state_ready, ActionState.READY),
        (_state_denied, ActionState.DENIED),
        (_state_confirmed, ActionState.CONFIRMED),
        (_state_unknown, ActionState.UNKNOWN),
        (_state_known_not_sent, ActionState.KNOWN_NOT_SENT),
        (_state_expired, ActionState.EXPIRED),
        (_state_cancelled, ActionState.CANCELLED),
    ],
)
def test_only_an_action_awaiting_approval_can_be_reissued(
    w: World, make: Callable[[World], ActionId], expected: ActionState
) -> None:
    action_id = make(w)
    assert action_state(w.store, action_id) == expected.value
    before = stored(w, action_id)

    error = refused(w, action_id)

    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert stored(w, action_id) == before  # nothing changed, in particular not the nonce
    assert count(w.store, "approval_reissues") == 0


def test_an_unknown_or_another_owners_action_is_the_same_invalid_input(w: World) -> None:
    proposed = propose_move(w)
    before = stored(w, proposed.proposal.action_id)

    foreign = None
    with pytest.raises(PaError) as caught:
        w.approvals.reissue(cli_ctx(OTHER), proposed.proposal.action_id, w.clock.now())
    foreign = caught.value
    missing = refused(w, "act_does_not_exist")

    assert foreign.category is missing.category is ErrorCategory.INVALID_INPUT
    assert str(foreign) == str(missing)
    assert stored(w, proposed.proposal.action_id) == before
    assert count(w.store, "approval_reissues") == 0


@pytest.mark.parametrize("channel", [TrustedChannel.OWNER_CHAT, TrustedChannel.FIXTURE])
def test_only_the_cli_can_reissue(w: World, channel: TrustedChannel) -> None:
    proposed = propose_move(w)
    before = stored(w, proposed.proposal.action_id)

    with pytest.raises(PaError) as caught:
        w.approvals.reissue(ctx(OWNER, channel), proposed.proposal.action_id, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert stored(w, proposed.proposal.action_id) == before


def test_there_is_no_chat_command_for_reissue(w: World) -> None:
    """The model never holds an `ApprovalService`, and the owner's chat has no verb for it: a
    reissue shows a fresh approve line, which belongs on the trusted CLI only."""
    assert "reissue" not in {kind.value for kind in OwnerCommandKind}
    config = OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )
    router = OwnerRouter(config, InMemorySeenMessages(), w.clock)
    proposed = propose_move(w)
    message = InboundMessage(
        connection_id=CONTROL_CONN,
        provider_message_id="pm_reissue",
        chat_id=CONTROL_CHAT,
        sender_handle=OWNER_HANDLE,
        sent_at=w.clock.now(),
        text=f"/reissue {proposed.proposal.action_id}",
    )

    with pytest.raises(PaError) as caught:
        router.route(message)  # not in the grammar: never becomes an OwnerCommand

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert stored(w, proposed.proposal.action_id)[0] == nonce_digest(proposed.nonce or "")


def test_an_expired_waiting_action_is_not_renewed(w: World) -> None:
    proposed = propose_move(w)
    advance(w, timedelta(minutes=11))

    error = refused(w, proposed.proposal.action_id)

    assert error.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, proposed.proposal.action_id) == ActionState.EXPIRED.value
    assert count(w.store, "approval_reissues") == 0


def test_a_waiting_action_whose_obligation_moved_on_is_cancelled_not_renewed(w: World) -> None:
    proposed = propose_move(w)
    bump_revision(w)

    error = refused(w, proposed.proposal.action_id)

    assert error.category is ErrorCategory.STALE_REVISION
    assert action_state(w.store, proposed.proposal.action_id) == ActionState.CANCELLED.value
    assert count(w.store, "approval_reissues") == 0


# --- recovery holds ------------------------------------------------------------------------------


def test_reissue_is_refused_while_recovery_holds_apply_and_works_after_release(
    w: World,
) -> None:
    ensure_calendar(w.store, w.ctx, w.clock.now())  # so the fence holds it too
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    proposed = propose_move(w)  # proposed after the fence was entered, so it still awaits approval
    action_id = proposed.proposal.action_id
    before = stored(w, action_id)

    error = refused(w, action_id)
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert stored(w, action_id) == before
    assert count(w.store, "approval_reissues") == 0

    now = w.clock.now()
    w.store.recovery.release(cli_ctx(), HoldScope.OBLIGATION, w.obligation_id, now)
    assert refused(w, action_id).category is ErrorCategory.PERMISSION_DENIED  # connection too
    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, SOURCE_CONN, now)
    # The action's own target (the calendar connection) is a third scope, still held.
    assert refused(w, action_id).category is ErrorCategory.PERMISSION_DENIED
    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, CALENDAR_CONN, now)

    issued = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())
    assert stored(w, action_id)[0] == nonce_digest(issued.nonce)


# --- audit ---------------------------------------------------------------------------------------


def test_each_reissue_is_audited_with_who_when_and_the_hash_it_replaced(w: World) -> None:
    proposed = propose_move(w)
    action_id = proposed.proposal.action_id
    assert proposed.nonce is not None
    first = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())
    advance(w, timedelta(minutes=2))
    second = w.approvals.reissue(cli_ctx(), action_id, w.clock.now())

    log = rows(
        w.store,
        "SELECT owner_id, action_id, channel, replaced_nonce_hash, new_expires_at, reissued_at"
        " FROM approval_reissues ORDER BY reissue_id",
    )

    assert [r["replaced_nonce_hash"] for r in log] == [
        nonce_digest(proposed.nonce),
        nonce_digest(first.nonce),
    ]
    assert {(r["owner_id"], r["action_id"], r["channel"]) for r in log} == {
        (OWNER, action_id, "cli")
    }
    assert log[1]["reissued_at"] == to_text(w.clock.now())
    assert log[1]["new_expires_at"] == to_text(second.expires_at)
    columns = [r[1] for r in rows(w.store, "PRAGMA table_info(approval_reissues)")]
    assert "nonce" not in columns and "new_nonce_hash" not in columns  # never the live nonce


# --- the CLI verb --------------------------------------------------------------------------------


def test_pa_reissue_prints_the_exact_approve_line_and_pa_approve_takes_it(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, payload_hash, old_nonce, _ = waiting_move_with_request(w)

    assert pa(w, tmp_path, "reissue", action_id) == 0
    out = capsys.readouterr().out

    match = APPROVE_LINE.search(out)
    assert match is not None
    _, printed_id, printed_hash, new_nonce = match.groups()
    assert (printed_id, printed_hash) == (action_id, payload_hash)
    assert new_nonce != old_nonce
    assert out.count(new_nonce) == 1  # printed once
    assert "valid until" in out.lower()

    assert pa(w, tmp_path, "approve", action_id, payload_hash, old_nonce) == 1
    assert "permission_denied" in capsys.readouterr().out
    assert pa(w, tmp_path, "approve", action_id, payload_hash, new_nonce) == 0
    assert action_state(w.store, action_id) == "ready"


def test_after_a_reissue_the_inbox_does_not_offer_the_dead_line_from_the_old_request(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    action_id, _, old_nonce, _ = waiting_move_with_request(w)

    assert pa(w, tmp_path, "reissue", action_id) == 0
    capsys.readouterr()
    assert pa(w, tmp_path, "inbox") == 0

    out = capsys.readouterr().out
    assert action_id in out
    assert old_nonce not in out  # the unsent request still holds it, but it no longer verifies


def test_pa_reissue_refusals_exit_one_with_the_typed_category(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ready = approved_move(w)

    assert pa(w, tmp_path, "reissue", ready) == 1
    assert "permission_denied" in capsys.readouterr().out
    assert pa(w, tmp_path, "reissue", "act_does_not_exist") == 1
    assert "invalid_input" in capsys.readouterr().out
    other = app.main(["reissue", "--db", str(tmp_path / "pa.db"), "--owner", OTHER, ready])
    assert other == 1
    assert "invalid_input" in capsys.readouterr().out
    assert count(w.store, "approval_reissues") == 0


def test_pa_reissue_never_creates_a_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "absent.db"

    assert app.main(["reissue", "--db", str(path), "--owner", OWNER, "act_1"]) == 1

    assert "no database" in capsys.readouterr().out
    assert not path.exists()


# --- review round: boundary, repr, inbox text ----------------------------------------------------


def test_reissue_exactly_at_the_expiry_instant_is_expired_and_one_microsecond_earlier_works(
    w: World,
) -> None:
    on_the_line = propose_move(w)
    expiry = on_the_line.proposal.expires_at

    with pytest.raises(PaError) as late:
        w.approvals.reissue(cli_ctx(), on_the_line.proposal.action_id, expiry)

    assert late.value.category is ErrorCategory.APPROVAL_EXPIRED
    assert action_state(w.store, on_the_line.proposal.action_id) == ActionState.EXPIRED.value
    assert count(w.store, "approval_reissues") == 0

    # A second action, a microsecond before its own expiry, is renewed.
    w.clock.advance(timedelta(minutes=30))
    other = propose_move(w, etag="etag-2")
    issued = w.approvals.reissue(
        cli_ctx(), other.proposal.action_id, other.proposal.expires_at - timedelta(microseconds=1)
    )
    assert action_state(w.store, other.proposal.action_id) == ActionState.AWAITING_APPROVAL.value
    assert stored(w, other.proposal.action_id)[0] == nonce_digest(issued.nonce)


def test_the_live_nonce_never_appears_in_a_repr(w: World) -> None:
    proposed = propose_move(w)
    assert proposed.nonce is not None
    issued = w.approvals.reissue(cli_ctx(), proposed.proposal.action_id, w.clock.now())

    assert proposed.nonce not in repr(proposed)
    assert issued.nonce not in repr(issued)
    assert issued.payload_hash in repr(issued)  # the rest of the record is still shown


def test_the_inbox_points_to_pa_reissue_when_the_nonce_is_not_recoverable(
    w: World, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proposed = propose_move(w)  # no approval-request notice holds its nonce
    action_id = proposed.proposal.action_id

    assert pa(w, tmp_path, "inbox") == 0

    out = capsys.readouterr().out
    assert "the one-use nonce is not stored" in out
    assert f"john reissue {action_id}" in out


def test_the_nonce_is_not_in_the_repr_of_an_owner_command_or_an_approval_decision(
    w: World,
) -> None:
    proposed = propose_move(w)
    assert proposed.nonce is not None
    decision = approve(w, proposed)
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.APPROVE,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_repr",
        received_at=w.clock.now(),
        action_id=proposed.proposal.action_id,
        payload_hash=proposed.proposal.payload_hash,
        nonce=proposed.nonce,
    )

    assert decision.nonce == proposed.nonce and command.nonce == proposed.nonce  # still carried
    assert proposed.nonce not in repr(decision)
    assert proposed.nonce not in repr(command)
    assert proposed.proposal.payload_hash in repr(command)  # the rest is still shown
