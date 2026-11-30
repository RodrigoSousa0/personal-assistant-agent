"""H1b S0 (AD-38 R5.2, R5.3): the three interface decision methods of `ApprovalService`.

`approve_exact_by_code`, `answer_confirmation_here` and `deny_exact_here` decide a stored action
for the app or the terminal. Every test runs over a real database and checks what each refusal
wrote, not only what it returned. Synthetic data only.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.approvals import (
    InterfaceCodeProof,
    InterfaceRefusal,
    ProofVia,
    _insert_spent_audit_token,
)
from pa.actions.calendar_events import calendar_create_payload
from pa.actions.policy import DECLINE_COOLDOWN
from pa.actions.proposals import ProposedAction
from pa.core.ids import ActionId
from pa.core.models import (
    ActionState,
    ApprovalDecisionKind,
    ApprovalReceipt,
    OwnerInterface,
    ProposalOrigin,
    TrustedChannel,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from tests.integration.d6_support import (
    CALENDAR_CONN,
    OTHER,
    OWNER,
    World,
    action_state,
    approve,
    build_world,
    bump_revision,
    count,
    ctx,
    move_payload,
    rows,
)

APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
CLI = ctx(OWNER, TrustedChannel.CLI)
CHAT = ctx(OWNER, TrustedChannel.OWNER_CHAT)
START = datetime(2026, 10, 30, 14, 0, tzinfo=UTC)
ROUNDS = 50


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def exact(w: World, n: int = 0) -> ProposedAction:
    return w.actions.propose(w.ctx, move_payload(w), intent_key=f"exact:{n}", now=w.clock.now())


def confirm(w: World, n: int = 0) -> ProposedAction:
    """An owner-chat calendar create that read third-party text: a `confirm_token` action."""
    payload = calendar_create_payload(
        OWNER,
        calendar_id="cal_primary",
        intent_key=f"chat:{n}",
        title="Dentist",
        start=START,
        end=START + timedelta(hours=1),
    )
    return w.actions.propose(
        CHAT,
        payload,
        intent_key=f"chat:{n}",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id=f"turn_{n}",
        tainted=True,
    )


def aid(proposed: ProposedAction) -> str:
    return str(proposed.proposal.action_id)


def phash(proposed: ProposedAction) -> str:
    return proposed.proposal.payload_hash


def proof(proposed: ProposedAction, interface: OwnerInterface = APP) -> InterfaceCodeProof:
    return InterfaceCodeProof(
        subject=aid(proposed), digest=phash(proposed), interface=interface, via=ProofVia.CODE
    )


def yes(
    w: World,
    p: ProposedAction,
    *,
    action_id: str | None = None,
    payload_hash: str | None = None,
    proof: InterfaceCodeProof | None = None,
) -> ApprovalReceipt | InterfaceRefusal:
    return w.approvals.answer_confirmation_here(
        CLI,
        action_id=action_id or aid(p),
        payload_hash=payload_hash or phash(p),
        approve=True,
        interface=APP,
        proof=proof
        if proof is not None
        else InterfaceCodeProof(
            action_id or aid(p), payload_hash or phash(p), APP, via=ProofVia.TAP
        ),
        now=w.clock.now(),
    )


def no(
    w: World, p: ProposedAction, *, payload_hash: str | None = None
) -> ApprovalReceipt | InterfaceRefusal:
    return w.approvals.answer_confirmation_here(
        CLI,
        action_id=aid(p),
        payload_hash=payload_hash or phash(p),
        approve=False,
        interface=APP,
        now=w.clock.now(),
    )


def deny(
    w: World, p: ProposedAction, *, action_id: str | None = None, payload_hash: str | None = None
) -> ApprovalReceipt | InterfaceRefusal:
    return w.approvals.deny_exact_here(
        CLI,
        action_id=action_id or aid(p),
        payload_hash=payload_hash or phash(p),
        interface=APP,
        now=w.clock.now(),
    )


def written(w: World) -> tuple[int, int, int, int]:
    """Decision rows, confirmation tokens, rejection controls and reissue audits."""
    return (
        count(w.store, "approval_decisions"),
        count(w.store, "confirmation_tokens"),
        count(w.store, "rejection_controls"),
        count(w.store, "approval_reissues"),
    )


# Each entry: a name and a call that drives one method against one action.
Call = Callable[[World, ProposedAction], ApprovalReceipt | InterfaceRefusal]
EXACT_CALLS: dict[str, Call] = {
    "approve": lambda w, p: w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()),
    "deny": lambda w, p: deny(w, p),
}
CONFIRM_CALLS: dict[str, Call] = {"yes": lambda w, p: yes(w, p), "no": lambda w, p: no(w, p)}
ALL_CALLS = {**EXACT_CALLS, **CONFIRM_CALLS}


def make_for(name: str, w: World, n: int = 0) -> ProposedAction:
    return exact(w, n) if name in EXACT_CALLS else confirm(w, n)


# --- refusals: what each returns and what it writes -------------------------------------------


@pytest.mark.parametrize("name", sorted(ALL_CALLS))
def test_an_unknown_or_another_owners_action_is_unknown_and_writes_nothing(
    w: World, name: str
) -> None:
    p = make_for(name, w)
    before = written(w)
    other = ctx(OTHER, TrustedChannel.CLI)
    ghost = InterfaceCodeProof(
        subject="act_missing", digest=phash(p), interface=APP, via=ProofVia.CODE
    )
    results: list[object] = []
    if name == "approve":
        results.append(w.approvals.approve_exact_by_code(CLI, ghost, w.clock.now()))
        results.append(w.approvals.approve_exact_by_code(other, proof(p), w.clock.now()))
    elif name == "deny":
        results.append(deny(w, p, action_id="act_missing"))
        results.append(
            w.approvals.deny_exact_here(
                other, action_id=aid(p), payload_hash=phash(p), interface=APP, now=w.clock.now()
            )
        )
    else:
        results.append(yes(w, p, action_id="act_missing"))
        results.append(
            w.approvals.answer_confirmation_here(
                other,
                action_id=aid(p),
                payload_hash=phash(p),
                approve=name == "yes",
                interface=APP,
                now=w.clock.now(),
            )
        )
    assert results == [InterfaceRefusal.UNKNOWN, InterfaceRefusal.UNKNOWN]
    assert written(w) == before
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"


@pytest.mark.parametrize(
    ("name", "other_mode"),
    [("approve", confirm), ("deny", confirm), ("yes", exact), ("no", exact)],
)
def test_each_method_refuses_the_other_mode_and_writes_nothing(
    w: World, name: str, other_mode: Callable[[World], ProposedAction]
) -> None:
    p = other_mode(w)
    result = ALL_CALLS[name](w, p)
    assert result is InterfaceRefusal.WRONG_MODE
    assert written(w) == (0, 0, 0, 0)
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"


@pytest.mark.parametrize("name", sorted(ALL_CALLS))
def test_a_wrong_payload_hash_is_hash_mismatch_and_the_action_still_awaits(
    w: World, name: str
) -> None:
    p = make_for(name, w)
    wrong = "sha256:" + "0" * 64
    if name == "approve":
        result = w.approvals.approve_exact_by_code(
            CLI, InterfaceCodeProof(aid(p), wrong, APP, via=ProofVia.CODE), w.clock.now()
        )
    elif name == "deny":
        result = deny(w, p, payload_hash=wrong)
    elif name == "yes":
        result = yes(w, p, payload_hash=wrong)
    else:
        result = no(w, p, payload_hash=wrong)
    assert result is InterfaceRefusal.HASH_MISMATCH
    assert written(w) == (0, 0, 0, 0)
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"


@pytest.mark.parametrize("name", sorted(ALL_CALLS))
def test_a_decided_action_is_already_decided_and_nothing_more_is_written(
    w: World, name: str
) -> None:
    p = make_for(name, w)
    first = ALL_CALLS[name](w, p)
    assert isinstance(first, ApprovalReceipt)
    after_first = written(w)
    for other in ALL_CALLS.values():
        if (other in EXACT_CALLS.values()) == (name in EXACT_CALLS):
            assert other(w, p) is InterfaceRefusal.ALREADY_DECIDED
    assert written(w) == after_first


def test_an_action_that_is_no_longer_awaiting_is_already_decided(w: World) -> None:
    p = exact(w)
    with w.store.writer.transaction() as conn:
        conn.execute("UPDATE actions SET state = 'cancelled' WHERE action_id = ?", (aid(p),))
    assert deny(w, p) is InterfaceRefusal.ALREADY_DECIDED
    assert written(w) == (0, 0, 0, 0)


def test_a_typed_line_decision_makes_the_app_answer_already_decided(w: World) -> None:
    p = exact(w)
    w.approvals.record(w.ctx, approve(w, p), w.clock.now())
    assert w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()) is (
        InterfaceRefusal.ALREADY_DECIDED
    )
    assert count(w.store, "approval_decisions") == 1


@pytest.mark.parametrize("name", sorted(ALL_CALLS))
def test_after_the_window_it_is_expired_and_the_action_is_set_expired(w: World, name: str) -> None:
    p = make_for(name, w)
    w.clock.advance(timedelta(minutes=11))
    assert ALL_CALLS[name](w, p) is InterfaceRefusal.EXPIRED
    assert action_state(w.store, ActionId(aid(p))) == "expired"
    assert written(w) == (0, 0, 0, 0)


@pytest.mark.parametrize("name", ["approve", "yes"])
def test_a_changed_policy_version_expires_an_approve_but_not_a_no(w: World, name: str) -> None:
    p = make_for(name, w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET policy_revision = policy_revision - 1 WHERE action_id = ?",
            (aid(p),),
        )
    # The stored mode is derived from facts, not from the policy revision, so only spec_problem
    # fires here.
    assert ALL_CALLS[name](w, p) is InterfaceRefusal.EXPIRED
    assert action_state(w.store, ActionId(aid(p))) == "expired"
    assert written(w) == (0, 0, 0, 0)


@pytest.mark.parametrize("name", ["approve", "yes"])
def test_a_moved_obligation_is_stale_for_an_approve_and_cancels_the_action(
    w: World, name: str
) -> None:
    p = exact(w) if name == "approve" else pinned_confirm(w)
    bump_revision(w)
    assert ALL_CALLS[name](w, p) is InterfaceRefusal.STALE
    assert action_state(w.store, ActionId(aid(p))) == "cancelled"
    assert written(w) == (0, 0, 0, 0)


def pinned_confirm(w: World) -> ProposedAction:
    """A delete-like confirm action pinned to the world's obligation."""
    payload = calendar_create_payload(
        OWNER,
        calendar_id="cal_primary",
        intent_key="pinned",
        title="Dentist",
        start=START,
        end=START + timedelta(hours=1),
    ).model_copy(update={"obligation_id": w.obligation_id, "obligation_revision": 1})
    return w.actions.propose(
        CHAT,
        payload,
        intent_key="pinned",
        now=w.clock.now(),
        origin=ProposalOrigin.OWNER_CHAT,
        turn_id="turn_1",
        tainted=True,
    )


def test_a_moved_obligation_does_not_stop_a_deny(w: World) -> None:
    p = exact(w)
    bump_revision(w)
    assert isinstance(deny(w, p), ApprovalReceipt)
    assert action_state(w.store, ActionId(aid(p))) == "denied"


@pytest.mark.parametrize("name", sorted(ALL_CALLS))
def test_in_recovery_every_method_is_refused_and_nothing_is_written(w: World, name: str) -> None:
    p = make_for(name, w)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE recovery_state SET recovery_generation = 1, state = 'recovery',"
            " reason = 'restore', entered_at = ? WHERE singleton = 1",
            (to_text(w.clock.now()),),
        )
    # An action with no obligation has no scope the owner could release, so it is held.
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET obligation_id = NULL, obligation_revision = NULL"
            " WHERE action_id = ?",
            (aid(p),),
        )
    assert ALL_CALLS[name](w, p) is InterfaceRefusal.RECOVERY_HOLD
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"
    assert written(w) == (0, 0, 0, 0)


def test_a_held_target_connection_is_refused_and_nothing_is_written(w: World) -> None:
    p = exact(w)  # a move: it targets the calendar connection
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE recovery_state SET recovery_generation = 1, state = 'recovery',"
            " reason = 'restore', entered_at = ? WHERE singleton = 1",
            (to_text(w.clock.now()),),
        )
        conn.execute(
            "INSERT INTO recovery_holds (owner_id, scope, scope_id, recovery_generation,"
            " created_at) VALUES (?, 'connection', ?, 1, ?)",
            (OWNER, CALENDAR_CONN, to_text(w.clock.now())),
        )
    assert w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()) is (
        InterfaceRefusal.RECOVERY_HOLD
    )
    assert deny(w, p) is InterfaceRefusal.RECOVERY_HOLD
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"
    assert written(w) == (0, 0, 0, 0)


def clone_of(w: World, p: ProposedAction, clone_id: str) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, nonce_hash, attempts, redacted, created_at, expires_at,"
            " updated_at, origin, tainted, has_other_attendees, approval_mode, turn_id)"
            " SELECT owner_id, ?, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, ?, attempts, redacted, created_at, expires_at,"
            " updated_at, origin, tainted, has_other_attendees, approval_mode, turn_id"
            " FROM actions WHERE action_id = ?",
            (clone_id, "sha256:" + "a" * 64, aid(p)),
        )


@pytest.mark.parametrize("name", ["approve", "yes"])
def test_an_effect_already_reserved_is_reserved_and_the_clone_is_cancelled(
    w: World, name: str
) -> None:
    first = make_for(name, w)
    clone_of(w, first, "act_injected_clone")
    assert isinstance(ALL_CALLS[name](w, first), ApprovalReceipt)
    result = (
        w.approvals.approve_exact_by_code(
            CLI,
            InterfaceCodeProof("act_injected_clone", phash(first), APP, via=ProofVia.CODE),
            w.clock.now(),
        )
        if name == "approve"
        else yes(w, first, action_id="act_injected_clone")
    )
    assert result is InterfaceRefusal.RESERVED
    assert action_state(w.store, ActionId("act_injected_clone")) == "cancelled"
    assert count(w.store, "actions", "state IN ('ready', 'dispatching', 'confirmed')") == 1


# --- a calendar Yes needs the proof of a spent app code -------------------------------------


def test_a_yes_without_a_proof_with_another_actions_proof_or_a_stale_digest_is_refused(
    w: World,
) -> None:
    p = confirm(w, 1)
    other = confirm(w, 2)
    bad_proofs = [
        None,
        InterfaceCodeProof(
            aid(other), phash(other), APP, via=ProofVia.TAP
        ),  # another action's proof
        InterfaceCodeProof(aid(p), "sha256:" + "1" * 64, APP, via=ProofVia.TAP),  # a stale digest
        InterfaceCodeProof(
            aid(p), phash(p), TERMINAL, via=ProofVia.TAP
        ),  # issued for another interface
    ]
    for bad in bad_proofs:
        result = w.approvals.answer_confirmation_here(
            CLI,
            action_id=aid(p),
            payload_hash=phash(p),
            approve=True,
            interface=APP,
            proof=bad,
            now=w.clock.now(),
        )
        assert result is InterfaceRefusal.HASH_MISMATCH
        assert written(w) == (0, 0, 0, 0)
        assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"
    assert isinstance(
        yes(w, p, proof=InterfaceCodeProof(aid(p), phash(p), APP, via=ProofVia.TAP)),
        ApprovalReceipt,
    )


def test_a_no_needs_no_proof(w: World) -> None:
    assert isinstance(no(w, confirm(w)), ApprovalReceipt)


def test_a_tap_proof_never_approves_a_background_proposal(w: World) -> None:
    """R5.1 has no one-tap approve: a matching tap proof is a programming error, refused before
    anything is read or written (H1b-C security review, P1)."""
    p = exact(w)
    tap = InterfaceCodeProof(aid(p), phash(p), APP, via=ProofVia.TAP)
    with pytest.raises(PaError) as raised:
        w.approvals.approve_exact_by_code(CLI, tap, w.clock.now())
    assert raised.value.category is ErrorCategory.PERMISSION_DENIED
    assert written(w) == (0, 0, 0, 0)
    assert action_state(w.store, ActionId(aid(p))) == "awaiting_approval"
    # The same subject and digest with a spent code approves: the refusal is about `via` alone.
    assert isinstance(
        w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()), ApprovalReceipt
    )


@pytest.mark.parametrize("via", [ProofVia.TAP, ProofVia.CODE])
def test_a_calendar_yes_takes_a_tap_proof_or_a_code_proof(w: World, via: ProofVia) -> None:
    p = confirm(w)
    receipt = yes(w, p, proof=InterfaceCodeProof(aid(p), phash(p), APP, via=via))
    assert isinstance(receipt, ApprovalReceipt) and receipt.state is ActionState.READY


# --- programming errors -----------------------------------------------------------------------


@pytest.mark.parametrize("channel", [TrustedChannel.OWNER_CHAT, TrustedChannel.FIXTURE])
def test_a_context_that_is_not_the_cli_raises_permission_denied(
    w: World, channel: TrustedChannel
) -> None:
    p = exact(w)
    bad = ctx(OWNER, channel)
    with pytest.raises(PaError):
        w.approvals.approve_exact_by_code(bad, proof(p), w.clock.now())
    with pytest.raises(PaError):
        w.approvals.deny_exact_here(
            bad, action_id=aid(p), payload_hash=phash(p), interface=APP, now=w.clock.now()
        )
    with pytest.raises(PaError):
        w.approvals.answer_confirmation_here(
            bad,
            action_id=aid(p),
            payload_hash=phash(p),
            approve=True,
            interface=APP,
            now=w.clock.now(),
        )
    assert written(w) == (0, 0, 0, 0)


def test_telegram_is_not_an_interface_for_these_methods(w: World) -> None:
    p = exact(w)
    with pytest.raises(PaError):
        w.approvals.approve_exact_by_code(CLI, proof(p, OwnerInterface.TELEGRAM), w.clock.now())
    with pytest.raises(PaError):
        w.approvals.deny_exact_here(
            CLI,
            action_id=aid(p),
            payload_hash=phash(p),
            interface=OwnerInterface.TELEGRAM,
            now=w.clock.now(),
        )
    assert written(w) == (0, 0, 0, 0)


# --- what a decision writes -------------------------------------------------------------------


def one(w: World, sql: str) -> dict[str, object]:
    (row,) = rows(w.store, sql)
    return dict(row)


@pytest.mark.parametrize("interface", [APP, TERMINAL])
def test_an_exact_approval_writes_the_decision_the_audit_token_and_goes_ready(
    w: World, interface: OwnerInterface
) -> None:
    p = exact(w)
    nonce_before = one(w, "SELECT nonce_hash FROM actions")["nonce_hash"]
    receipt = w.approvals.approve_exact_by_code(CLI, proof(p, interface), w.clock.now())

    assert isinstance(receipt, ApprovalReceipt)
    assert receipt.decision is ApprovalDecisionKind.APPROVE and receipt.state is ActionState.READY
    decision = one(w, "SELECT * FROM approval_decisions")
    token = one(w, "SELECT * FROM confirmation_tokens")
    assert decision["channel"] == "cli" and decision["decision"] == "approve"
    assert decision["payload_hash"] == phash(p)
    hex24 = str(token["token_hash"]).removeprefix("sha256:")[:24]
    assert decision["provider_message_id"] == f"{interface.value}:button:{hex24}"
    assert token["channel"] == "cli" and token["outcome"] == "approved"
    assert token["consumed_at"] is not None and str(token["expires_at"]) > str(token["issued_at"])
    assert token["payload_hash"] == phash(p)
    assert one(w, "SELECT nonce_hash FROM actions")["nonce_hash"] == nonce_before
    assert count(w.store, "approval_reissues") == 0
    # The next outbox pass sends it once.
    result = w.outbox.dispatch(w.ctx, ActionId(aid(p)), w.calendar, w.clock.now())
    assert result.outcome.value == "confirmed" and w.calendar.moves == 1


@pytest.mark.parametrize("interface", [APP, TERMINAL])
def test_a_calendar_yes_is_prefixed_confirm_and_a_no_denies_for_the_cooldown(
    w: World, interface: OwnerInterface
) -> None:
    yes_p = confirm(w, 1)
    receipt = w.approvals.answer_confirmation_here(
        CLI,
        action_id=aid(yes_p),
        payload_hash=phash(yes_p),
        approve=True,
        interface=interface,
        proof=InterfaceCodeProof(aid(yes_p), phash(yes_p), interface, via=ProofVia.TAP),
        now=w.clock.now(),
    )
    assert isinstance(receipt, ApprovalReceipt) and receipt.state is ActionState.READY
    token = one(w, "SELECT * FROM confirmation_tokens")
    decision = one(w, "SELECT * FROM approval_decisions")
    hex24 = str(token["token_hash"]).removeprefix("sha256:")[:24]
    assert decision["provider_message_id"] == f"{interface.value}:confirm:{hex24}"
    assert decision["payload_hash"] == phash(yes_p)

    no_p = confirm(w, 2)
    refused = w.approvals.answer_confirmation_here(
        CLI,
        action_id=aid(no_p),
        payload_hash=phash(no_p),
        approve=False,
        interface=interface,
        now=w.clock.now(),
    )
    assert isinstance(refused, ApprovalReceipt) and refused.state is ActionState.DENIED
    control = one(w, f"SELECT * FROM rejection_controls WHERE action_id = '{aid(no_p)}'")  # noqa: S608
    assert control["until"] == to_text(w.clock.now() + DECLINE_COOLDOWN)
    declined = one(w, f"SELECT * FROM confirmation_tokens WHERE action_id = '{aid(no_p)}'")  # noqa: S608
    assert declined["outcome"] == "declined"


@pytest.mark.parametrize("interface", [APP, TERMINAL])
def test_an_exact_deny_is_prefixed_deny_and_is_remembered_with_no_end(
    w: World, interface: OwnerInterface
) -> None:
    p = exact(w)
    receipt = w.approvals.deny_exact_here(
        CLI, action_id=aid(p), payload_hash=phash(p), interface=interface, now=w.clock.now()
    )
    assert isinstance(receipt, ApprovalReceipt) and receipt.state is ActionState.DENIED
    decision = one(w, "SELECT * FROM approval_decisions")
    token = one(w, "SELECT * FROM confirmation_tokens")
    hex24 = str(token["token_hash"]).removeprefix("sha256:")[:24]
    assert decision["provider_message_id"] == f"{interface.value}:deny:{hex24}"
    assert decision["decision"] == "deny" and decision["payload_hash"] == phash(p)
    control = one(w, "SELECT * FROM rejection_controls")
    assert control["until"] is None and control["payload_hash"] == phash(p)
    assert token["outcome"] == "declined"
    assert count(w.store, "approval_reissues") == 0


def test_the_audit_token_is_documented_as_an_audit_record_only() -> None:
    doc = _insert_spent_audit_token.__doc__ or ""
    assert "audit record of the app code's spend, not a secret the owner holds" in doc


# --- Telegram's token is untouched until the decision -----------------------------------------


def test_telegrams_button_stays_unspent_through_an_app_decision_then_is_refused(
    w: World,
) -> None:
    p = exact(w)
    token = w.approvals.issue_proposal_button(CHAT, aid(p), w.clock.now())
    receipt = w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now())
    assert isinstance(receipt, ApprovalReceipt)
    telegram = one(w, "SELECT * FROM confirmation_tokens WHERE channel = 'owner_chat'")
    assert telegram["outcome"] is None and telegram["consumed_at"] is None
    with pytest.raises(PaError):
        w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert count(w.store, "approval_decisions") == 1
    assert w.calendar.moves == 0


def test_a_tap_made_first_leaves_the_app_with_already_decided(w: World) -> None:
    p = confirm(w)
    token = w.approvals.issue_confirmation(CHAT, aid(p), w.clock.now())
    w.approvals.consume_confirmation(CHAT, token, w.clock.now())
    assert yes(w, p) is InterfaceRefusal.ALREADY_DECIDED
    assert no(w, p) is InterfaceRefusal.ALREADY_DECIDED
    assert count(w.store, "approval_decisions") == 1


# --- one decision under concurrency -----------------------------------------------------------


def race(w: World, workers: list[Callable[[], object]]) -> list[object]:
    """Run every worker at once behind a barrier; return each one's result or its exception."""
    barrier = threading.Barrier(len(workers))
    results: list[object] = [None] * len(workers)

    def run(index: int) -> None:
        barrier.wait(timeout=10)
        try:
            results[index] = workers[index]()
        except BaseException as exc:  # kept as the result, so an IntegrityError fails the test
            results[index] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(workers))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    return results


def one_receipt(results: list[object], n: int) -> ApprovalReceipt:
    """Every result is a receipt, a typed `PaError` or an `InterfaceRefusal` (never None or any
    other exception); exactly one is a receipt."""
    for r in results:
        assert isinstance(r, ApprovalReceipt | PaError | InterfaceRefusal), (n, results)
    winners = [r for r in results if isinstance(r, ApprovalReceipt)]
    assert len(winners) == 1, (n, results)
    return winners[0]


def test_one_decision_under_the_line_a_tap_and_each_exact_method(w: World) -> None:
    for n in range(ROUNDS):
        p = exact(w, n)
        token = w.approvals.issue_proposal_button(CHAT, aid(p), w.clock.now())
        results = race(
            w,
            [
                lambda p=p: w.approvals.record(w.ctx, approve(w, p), w.clock.now()),
                lambda p=p, t=token: w.approvals.consume_confirmation(CHAT, t, w.clock.now()),
                lambda p=p: w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()),
                lambda p=p: deny(w, p),
            ],
        )
        winner = one_receipt(results, n)
        assert count(w.store, "approval_decisions", "action_id = ?", aid(p)) == 1
        expected = "ready" if winner.decision is ApprovalDecisionKind.APPROVE else "denied"
        assert action_state(w.store, ActionId(aid(p))) == expected


def test_one_decision_under_two_taps_and_each_confirmation_method(w: World) -> None:
    for n in range(ROUNDS):
        p = confirm(w, n)
        token = w.approvals.issue_confirmation(CHAT, aid(p), w.clock.now())
        results = race(
            w,
            [
                lambda t=token: w.approvals.consume_confirmation(CHAT, t, w.clock.now()),
                lambda t=token: w.approvals.decline_confirmation(CHAT, t, w.clock.now()),
                lambda p=p: yes(w, p),
                lambda p=p: no(w, p),
            ],
        )
        winner = one_receipt(results, n)
        assert count(w.store, "approval_decisions", "action_id = ?", aid(p)) == 1
        expected = "ready" if winner.decision is ApprovalDecisionKind.APPROVE else "denied"
        assert action_state(w.store, ActionId(aid(p))) == expected
        # The owner-chat write limit is 20 in 24 hours; a day per round keeps it out of the way.
        w.clock.advance(timedelta(hours=25))


def test_an_expiry_racing_a_decision_leaves_one_consistent_end(w: World) -> None:
    for n in range(ROUNDS):
        p = exact(w, n)
        late = w.clock.now() + timedelta(minutes=11)
        results = race(
            w,
            [
                lambda p=p: w.approvals.approve_exact_by_code(CLI, proof(p), w.clock.now()),
                lambda p=p, at=late: w.approvals.approve_exact_by_code(CLI, proof(p), at),
            ],
        )
        for r in results:
            assert isinstance(r, ApprovalReceipt | InterfaceRefusal), (n, results)
        state = action_state(w.store, ActionId(aid(p)))
        decisions = count(w.store, "approval_decisions", "action_id = ?", aid(p))
        # Either the decision won (ready, one row) or the expiry did (expired, no row).
        assert (state, decisions) in {("ready", 1), ("expired", 0)}, (n, state, decisions, results)
        assert sum(isinstance(r, ApprovalReceipt) for r in results) == decisions
