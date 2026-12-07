"""H1b-D: the approval routes of the app API (AD-38 R5.1, R5.3), acceptance D1 to D21.

Starlette's `TestClient` drives the real guard and routes over the real SQLite store of the D6
synthetic world, with an injected clock and an injected code source. The code store, the approval
service and the interface reads are the real ones; the Telegram side is the real approval service
(a proposal button tap and the typed `/approve` decision). Every approval is a calendar move John
prepared in the background (an `exact` action). Synthetic data only; no model, no network.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from pa.actions.approvals import ApprovalService
from pa.actions.calendar_events import calendar_create_payload
from pa.appserver import codes as codes_module
from pa.appserver.approve import ApprovalDeps
from pa.appserver.auth import LoginCodes, SessionOrigin, Sessions
from pa.appserver.codes import session_key
from pa.appserver.server import create_app
from pa.channel.interface_approvals import InterfaceApprovals
from pa.cli.local_channel import LocalOwnerChannel
from pa.core.models import CapabilityId, OwnerInterface, TrustedChannel
from pa.core.results import PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.ops.runtime import RuntimeParts, Supervisor
from pa.ops.sources import SourceRegistry
from tests.integration.d6_support import (
    OTHER,
    OWNER,
    DiesBeforeProvider,
    ProcessDied,
    World,
    action_state,
    approve,
    bump_revision,
    count,
    move_payload,
    rows,
)
from tests.integration.d6_support import ctx as d6_ctx
from tests.integration.test_appserver_api import settings_for
from tests.integration.test_confirmation_routes import (
    BASE,
    CODE,
    PORT,
    SHOWN,
    Rig,
    error_of,
    hold_calendar,
    make,
    race,
)

APP = OwnerInterface.APP
TERMINAL = OwnerInterface.TERMINAL
CHAT = d6_ctx(OWNER, TrustedChannel.OWNER_CHAT)
ROUNDS = 50
HEX24 = re.compile(r"^[0-9a-f]{24}$")


# --- the rig: the confirmation rig, plus the approval routes ------------------------------------


@dataclass
class Spies:
    """Calls the approval routes must never make. A test that needs the real thing reads `calls`."""

    calls: list[str]


@pytest.fixture(autouse=True)
def reissue_and_stored_line_spies(monkeypatch: pytest.MonkeyPatch) -> Iterator[Spies]:
    """D13 and D3: no route reaches `reissue`, the typed-line path or the stored approval line,
    in any test of this module. The race tests call `record` themselves, as Telegram does, through
    `telegram_line`, which lifts the spy for that one call."""
    spies = Spies([])

    def tripwire(name: str) -> Callable[..., Any]:
        def hit(*args: Any, **kwargs: Any) -> Any:
            spies.calls.append(name)
            raise AssertionError(f"{name} was called by an approval route")

        return hit

    monkeypatch.setattr(ApprovalService, "reissue", tripwire("ApprovalService.reissue"))
    monkeypatch.setattr(LocalOwnerChannel, "reissue", tripwire("LocalOwnerChannel.reissue"))
    import pa.channel.cli as cli_module

    monkeypatch.setattr(cli_module, "_verified_line", tripwire("cli._verified_line"))
    yield spies
    assert spies.calls == []


def wire(base: Rig, *, wait_s: float = 0.3) -> ApprovalDeps:
    """Give the confirmation rig's app the approval routes, over the same code store, answered
    records and `POST` budget (as `Supervisor.approval_deps` does)."""
    deps = ApprovalDeps(
        approvals=InterfaceApprovals(base.store),
        service=ApprovalService(base.store),
        ctx=base.confirm.ctx,
        clock=base.clock,
        codes=base.codes,
        answered=base.answered,
        rates=base.confirm.rates,
        wait_s=wait_s,
    )
    base.app = create_app(
        deps=base.view,
        logins=LoginCodes(base.tmp / "app" / "login.json", base.clock),
        sessions=base.sessions,
        port=PORT,
        chat=base.cdeps,
        confirm=base.confirm,
        approve=deps,
    )
    return deps


@dataclass
class ARig:
    base: Rig
    deps: ApprovalDeps

    def __getattr__(self, name: str) -> Any:
        return getattr(self.base, name)

    @property
    def world(self) -> World:
        return self.base.chat.world


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ARig]:
    base = make(tmp_path)
    yield ARig(base, wire(base))
    base.store.close()


@dataclass(frozen=True)
class Prop:
    id: str
    digest: str
    nonce: str
    proposed: Any


def exact(rig: ARig, n: int = 0) -> Prop:
    w = rig.world
    proposed = w.actions.propose(
        w.ctx, move_payload(w), intent_key=f"exact:{n}", now=rig.clock.now()
    )
    assert proposed.nonce, "an exact proposal carries a nonce"
    return Prop(
        str(proposed.proposal.action_id),
        proposed.proposal.payload_hash,
        proposed.nonce,
        proposed,
    )


def card(client: TestClient, prop_or_id: Prop | str) -> Any:
    ident = prop_or_id if isinstance(prop_or_id, str) else prop_or_id.id
    return client.get(f"/api/v1/approvals/{ident}")


def ask(client: TestClient, prop: Prop, hash_: str | None = None, **extra: Any) -> Any:
    return client.post(
        f"/api/v1/approvals/{prop.id}/code", json={"payload_hash": hash_ or prop.digest, **extra}
    )


def go(
    client: TestClient,
    prop: Prop,
    code: str | None = CODE,
    hash_: str | None = None,
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {"payload_hash": hash_ or prop.digest, **extra}
    if code is not None:
        body["code"] = code
    return client.post(f"/api/v1/approvals/{prop.id}", json=body)


def deny(client: TestClient, prop: Prop, hash_: str | None = None, **extra: Any) -> Any:
    return client.post(
        f"/api/v1/approvals/{prop.id}/deny", json={"payload_hash": hash_ or prop.digest, **extra}
    )


def with_code(client: TestClient, prop: Prop) -> str:
    response = ask(client, prop)
    assert response.status_code == 200, response.text
    return response.json()["code"]


def key_of(client: TestClient) -> str:
    return session_key(client.token)  # type: ignore[attr-defined]  # a test handle


def decisions(rig: ARig, prop: Prop) -> list[sqlite3.Row]:
    return rows(rig.store, "SELECT * FROM approval_decisions WHERE action_id = ?", prop.id)


def nonce_hash(rig: ARig, prop: Prop) -> str | None:
    return rows(rig.store, "SELECT nonce_hash FROM actions WHERE action_id = ?", prop.id)[0][0]


def state(rig: ARig, prop: Prop) -> str:
    return action_state(rig.store, prop.id)  # type: ignore[arg-type]  # an action ID


def telegram_line(rig: ARig, prop: Prop) -> Any:
    """The owner's typed `/approve` decision, as the router makes it (the exact one-use line)."""
    return rig.world.approvals.record(
        rig.world.ctx, approve(rig.world, prop.proposed), rig.clock.now()
    )


# =================================================================================================
# D1. The card
# =================================================================================================


def test_d1_the_card_has_the_contracts_fields_and_a_preview_even_with_minimal_replies_on(
    tmp_path: Path,
) -> None:
    base = make(tmp_path)
    try:
        base.cdeps = dataclasses.replace(base.cdeps, minimal=lambda: True)
        base.view = dataclasses.replace(base.view, minimal=lambda: True)
        rig = ARig(base, wire(base))
        prop = exact(rig)

        response = card(rig.client(), prop)

        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {
            "schema",
            "action_id",
            "label",
            "task_id",
            "preview",
            "payload_hash",
            "expires_at",
        }
        assert body["action_id"] == prop.id and body["payload_hash"] == prop.digest
        assert body["label"] == "Move event"
        assert body["task_id"] == str(rig.world.obligation_id)
        assert body["preview"] and all(
            set(p) == {"t", "origin", "text", "altered"} for p in body["preview"]
        )
        quoted = [p for p in body["preview"] if p["t"] == "quoted"]
        assert [p["text"] for p in quoted] == ["Dinner"] and quoted[0]["origin"] == "third_party"
        assert body["expires_at"] == (rig.clock.now() + timedelta(minutes=10)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    finally:
        base.store.close()


def test_d1_the_card_is_404_for_unknown_decided_another_owners_and_a_shapeless_id(
    rig: ARig,
) -> None:
    client = rig.client()
    prop = exact(rig)
    assert deny(client, prop).status_code == 200

    assert card(client, "act_does_not_exist").status_code == 404
    assert card(client, prop).status_code == 404  # decided
    assert card(client, "a" * 81).status_code == 404  # not an ID: no read
    # Another owner's action is indistinguishable from a missing one at the read itself: the
    # route's context is fixed, so this is the only place another owner can be asked about it.
    stranger = d6_ctx(OTHER, TrustedChannel.CLI)
    live = exact(rig, 1)
    assert rig.deps.approvals.card(stranger, live.id, rig.clock.now()) is None
    assert rig.deps.approvals.lookup(stranger, live.id, rig.clock.now()).state.value == "unknown"
    assert card(client, live).status_code == 200


def test_d1_a_lan_session_may_read_the_card(rig: ARig) -> None:
    prop = exact(rig)

    response = card(rig.client(origin=SessionOrigin.LAN), prop)

    assert response.status_code == 200 and response.json()["action_id"] == prop.id


def test_d1_a_window_that_has_passed_is_no_card(rig: ARig) -> None:
    client = rig.client()
    prop = exact(rig)
    rig.clock.advance(timedelta(minutes=10))

    assert card(client, prop).status_code == 404


# =================================================================================================
# D2. Asking supersedes nothing
# =================================================================================================


def test_d2_asking_for_a_code_leaves_telegrams_token_the_nonce_and_the_typed_line_working(
    rig: ARig,
) -> None:
    w = rig.world
    prop = exact(rig)
    token = w.approvals.issue_proposal_button(CHAT, prop.id, rig.clock.now())
    before = nonce_hash(rig, prop)
    tokens = lambda: rows(rig.store, "SELECT * FROM confirmation_tokens")  # noqa: E731
    assert len(tokens()) == 1 and tokens()[0]["consumed_at"] is None
    client = rig.client()

    assert ask(client, prop).status_code == 200

    assert nonce_hash(rig, prop) == before
    assert len(tokens()) == 1 and tokens()[0]["consumed_at"] is None  # Telegram's: unspent
    receipt = telegram_line(rig, prop)  # the typed line still approves
    assert receipt.state.value == "ready"
    late = go(client, prop)
    assert error_of(late) == (409, "permission_denied", "already_decided")
    assert w.calendar.moves == 0
    del token


# =================================================================================================
# D3. Approve with the code
# =================================================================================================


@pytest.mark.parametrize(
    ("interface", "prefix"), [(APP, "app:button:"), (TERMINAL, "terminal:button:")]
)
def test_d3_approve_with_the_code_is_ready_with_one_audited_decision_and_no_reissue(
    rig: ARig, interface: OwnerInterface, prefix: str
) -> None:
    prop = exact(rig)
    before = nonce_hash(rig, prop)
    client = rig.client(interface)
    with_code(client, prop)

    response = go(client, prop)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "schema": 1,
        "action_id": prop.id,
        "state": "ready",
        "repeated": False,
        "reply": "Approved; it goes out on the next pass.",
    }
    assert state(rig, prop) == "ready"
    (decision,) = decisions(rig, prop)
    assert decision["channel"] == "cli" and decision["payload_hash"] == prop.digest
    assert decision["provider_message_id"].startswith(prefix)
    assert HEX24.match(decision["provider_message_id"].removeprefix(prefix))
    spent = [
        t for t in rows(rig.store, "SELECT * FROM confirmation_tokens") if t["channel"] == "cli"
    ]
    assert len(spent) == 1 and spent[0]["consumed_at"] is not None
    assert spent[0]["outcome"] == "approved"
    assert count(rig.store, "approval_reissues") == 0
    assert nonce_hash(rig, prop) == before  # never read, never written
    assert rig.world.calendar.moves == 0  # no provider call inside a request


# =================================================================================================
# D4. A code reused
# =================================================================================================


def test_d4_an_identical_retry_is_repeated_with_no_text_and_does_nothing_twice(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    first = go(client, prop)

    again = go(client, prop)

    assert first.json()["repeated"] is False
    assert again.status_code == 200
    assert again.json() == {
        "schema": 1,
        "action_id": prop.id,
        "state": "ready",
        "repeated": True,
        "reply": None,
    }
    assert len(decisions(rig, prop)) == 1 and count(rig.store, "confirmation_tokens") == 1


def test_d4_a_code_from_another_session_after_the_decision_is_already_decided_and_purged(
    rig: ARig,
) -> None:
    prop = exact(rig)
    one, two = rig.client(), rig.client()
    with_code(one, prop)
    with_code(two, prop)
    assert go(one, prop).status_code == 200

    late = go(two, prop)

    assert error_of(late) == (409, "permission_denied", "already_decided")
    assert rig.codes.live(key_of(two)) == 0  # purged
    assert len(decisions(rig, prop)) == 1


def test_d4_a_code_minted_for_one_action_typed_for_another_is_400_and_the_first_still_works(
    rig: ARig,
) -> None:
    x, y = exact(rig, 0), exact(rig, 1)
    client = rig.client()
    with_code(client, x)

    wrong = go(client, y)

    assert error_of(wrong) == (400, "invalid_input", None)
    assert state(rig, y) == "awaiting_approval"
    assert go(client, x).status_code == 200


# =================================================================================================
# D5. Expiry
# =================================================================================================


def test_d5_an_expired_code_is_410_and_the_action_still_awaits_a_new_code_works(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    rig.clock.advance(timedelta(minutes=2))

    late = go(client, prop)

    assert error_of(late) == (410, "approval_expired", None)
    assert state(rig, prop) == "awaiting_approval"
    assert with_code(client, prop) == SHOWN
    assert go(client, prop, SHOWN).status_code == 200


def test_d5_a_passed_action_window_is_410_and_the_action_ends_expired(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    rig.clock.advance(timedelta(minutes=10))

    late = go(client, prop)

    assert error_of(late) == (410, "approval_expired", None)
    assert state(rig, prop) == "expired" and decisions(rig, prop) == []
    assert error_of(ask(client, prop))[0] == 410  # a closed action stays expired, not decided


def test_d5_a_code_asked_after_the_window_passed_is_410_and_closes_the_action(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    rig.clock.advance(timedelta(minutes=10))

    assert error_of(ask(client, prop))[0] == 410
    assert state(rig, prop) == "expired"


# =================================================================================================
# D6, D7. Another session's code; a wrong hash
# =================================================================================================


def test_d6_another_sessions_code_is_400_and_the_owners_own_code_is_untouched(rig: ARig) -> None:
    prop = exact(rig)
    one, two = rig.client(), rig.client()
    with_code(one, prop)

    wrong = go(two, prop)

    assert error_of(wrong) == (400, "invalid_input", None)
    assert rig.codes.live(key_of(one)) == 1
    assert go(one, prop).status_code == 200


def test_d7_a_wrong_hash_at_approve_is_409_hash_mismatch_and_the_code_is_purged(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)

    wrong = go(client, prop, hash_="sha256:" + "0" * 64)

    assert error_of(wrong) == (409, "permission_denied", "hash_mismatch")
    assert rig.codes.live(key_of(client)) == 0
    assert state(rig, prop) == "awaiting_approval" and decisions(rig, prop) == []


def test_d7_a_wrong_hash_at_the_code_route_mints_nothing(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()

    wrong = ask(client, prop, "sha256:" + "0" * 64)

    assert error_of(wrong) == (409, "permission_denied", "hash_mismatch")
    assert rig.codes.live(key_of(client)) == 0


# =================================================================================================
# D8. Stale and recovery after the spend; a busy store
# =================================================================================================


def test_d8_a_moved_obligation_is_409_stale_the_action_cancelled_and_the_code_spent(
    rig: ARig,
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    bump_revision(rig.world)

    stale = go(client, prop)

    assert error_of(stale) == (409, "stale_revision", None)
    assert state(rig, prop) == "cancelled" and decisions(rig, prop) == []
    assert rig.codes.live(key_of(client)) == 0
    assert error_of(ask(client, prop)) == (409, "permission_denied", "already_decided")


def hold_recovery(rig: ARig, *, on: bool) -> None:
    with rig.store.writer.transaction() as conn:
        if on:
            conn.execute(
                "UPDATE recovery_state SET recovery_generation = 1, state = 'recovery',"
                " reason = 'restore', entered_at = ? WHERE singleton = 1",
                (to_text(rig.clock.now()),),
            )
            conn.execute(
                "UPDATE actions SET obligation_id = NULL, obligation_revision = NULL"
                " WHERE state = 'awaiting_approval'"
            )
        else:
            conn.execute(
                "UPDATE recovery_state SET state = 'normal', reason = NULL, entered_at = NULL"
                " WHERE singleton = 1"
            )


def test_d8_recovery_is_409_recovery_hold_nothing_written_the_code_spent_a_new_one_works_after(
    rig: ARig,
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    hold_recovery(rig, on=True)

    held = go(client, prop)

    assert error_of(held) == (409, "permission_denied", "recovery_hold")
    assert state(rig, prop) == "awaiting_approval"
    assert decisions(rig, prop) == [] and count(rig.store, "confirmation_tokens") == 0
    assert rig.codes.live(key_of(client)) == 0  # spent
    hold_recovery(rig, on=False)
    assert with_code(client, prop) == SHOWN
    assert go(client, prop, SHOWN).status_code == 200


def test_d8_a_deny_in_recovery_is_409_recovery_hold_and_writes_nothing(rig: ARig) -> None:
    prop = exact(rig)
    hold_recovery(rig, on=True)

    held = deny(rig.client(), prop)

    assert error_of(held) == (409, "permission_denied", "recovery_hold")
    assert decisions(rig, prop) == [] and count(rig.store, "rejection_controls") == 0


def test_d8_a_busy_store_is_503_and_the_code_stays_usable(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    real = rig.deps.service.approve_exact_by_code

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(rig.deps.service, "approve_exact_by_code", busy)
    assert go(client, prop).status_code == 503
    assert state(rig, prop) == "awaiting_approval" and rig.codes.live(key_of(client)) == 1

    monkeypatch.setattr(rig.deps.service, "approve_exact_by_code", real)
    assert go(client, prop).status_code == 200


# =================================================================================================
# D9, D10. A crash between confirm and dispatch; a window that passes before the pass
# =================================================================================================


def outbox_pass(store: Any, rig: ARig, adapter: Any) -> Any:
    from pa.ops.prepare import dispatch_approved

    return dispatch_approved(
        CHAT, store, {CapabilityId.CALENDAR_MOVE_EVENT: adapter}, rig.clock, set()
    )


def test_d9_an_approval_then_a_stop_is_dispatched_once_by_the_next_supervisor_and_never_again(
    rig: ARig,
) -> None:
    w = rig.world
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    assert go(client, prop).status_code == 200
    assert w.calendar.moves == 0  # the route sent nothing; "the process stops" here
    assert state(rig, prop) == "ready"

    restarted = open_store(rig.tmp / "pa.db")  # a new supervisor on the same database
    try:
        first = outbox_pass(restarted, rig, w.calendar)
        second = outbox_pass(restarted, rig, w.calendar)
        assert first.confirmed == 1 and second.confirmed == 0
        assert w.calendar.moves == 1
        assert count(restarted, "action_receipts") == 1
    finally:
        restarted.close()
    # The same request after the restart (a new session, an empty code store) finds the decision.
    after = rig.client()
    assert error_of(go(after, prop)) == (409, "permission_denied", "already_decided")


def test_d9_an_unknown_outcome_is_never_retried_by_a_later_pass(rig: ARig, tmp_path: Path) -> None:
    w = rig.world
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    assert go(client, prop).status_code == 200

    with pytest.raises(ProcessDied):  # the process dies after the claim, before any outcome
        outbox_pass(rig.store, rig, DiesBeforeProvider())
    restarted = open_store(rig.tmp / "pa.db")
    try:
        assert w.outbox.recover_in_flight(w.ctx, rig.clock.now()) == 1
        assert action_state(restarted, prop.id) == "unknown"  # type: ignore[arg-type]
        later = outbox_pass(restarted, rig, w.calendar)
        assert later.confirmed == 0 and w.calendar.moves == 0
        assert action_state(restarted, prop.id) == "unknown"  # type: ignore[arg-type]
    finally:
        restarted.close()


def test_d10_a_window_that_passes_before_the_pass_ends_expired_and_is_never_sent(
    rig: ARig,
) -> None:
    w = rig.world
    prop = exact(rig)
    client = rig.client()
    rig.clock.advance(timedelta(minutes=9))
    with_code(client, prop)

    response = go(client, prop)

    assert response.status_code == 200
    assert response.json()["reply"] == "Approved; it goes out on the next pass."
    rig.clock.advance(timedelta(minutes=2))  # past the 10-minute window before the outbox pass
    report = outbox_pass(rig.store, rig, w.calendar)
    assert report.confirmed == 0 and w.calendar.moves == 0
    assert state(rig, prop) == "expired"


def test_audit4_16_an_expired_approval_tells_the_owner_once_and_is_never_sent(
    rig: ARig,
) -> None:
    from pa.channel.expired_notice import deliver_expired_notices, render_expired_notice

    w = rig.world
    prop = exact(rig)
    client = rig.client()
    rig.clock.advance(timedelta(minutes=9))
    with_code(client, prop)
    assert go(client, prop).status_code == 200
    rig.clock.advance(timedelta(minutes=2))
    report = outbox_pass(rig.store, rig, w.calendar)
    assert report.expired == (prop.id,) and w.calendar.moves == 0

    before = len(w.channel.log)
    for _ in range(2):  # a repeat pass proposes the same intent and sends nothing more
        left = deliver_expired_notices(w.ctx, w.store, w.channel, rig.clock, report.expired)
        assert left == ()
    assert [r.text for r in w.channel.log[before:]] == [render_expired_notice().text]
    assert w.calendar.moves == 0 and state(rig, prop) == "expired"


# =================================================================================================
# D11. Interfaces at once
# =================================================================================================


def decided(result: object) -> bool:
    """Whether one racer's call decided: an HTTP 200, or a Telegram call that did not raise."""
    if isinstance(result, BaseException):
        return False
    status = getattr(result, "status_code", None)
    return status == 200 if status is not None else True


def test_d11_app_approve_app_deny_a_telegram_tap_and_the_typed_line_decide_once(
    rig: ARig,
) -> None:
    w = rig.world
    outcomes: set[str] = set()
    for n in range(ROUNDS):
        prop = exact(rig, n)
        client = rig.client()
        with_code(client, prop)
        token = w.approvals.issue_proposal_button(CHAT, prop.id, rig.clock.now())
        results = race(
            [
                lambda c=client, p=prop: go(c, p),
                lambda c=client, p=prop: deny(c, p),
                lambda t=token: w.approvals.consume_confirmation(CHAT, t, rig.clock.now()),
                lambda p=prop: telegram_line(rig, p),
            ]
        )
        assert count(rig.store, "approval_decisions", "action_id = ?", prop.id) == 1, (n, results)
        crashed = [
            r for r in results if isinstance(r, BaseException) and not isinstance(r, PaError)
        ]
        assert not crashed, (n, crashed)
        assert sum(decided(r) for r in results) == 1, (n, results)
        outcomes.add(state(rig, prop))
        assert state(rig, prop) in {"ready", "denied"}
    assert outcomes <= {"ready", "denied"}


# =================================================================================================
# D12. Deny
# =================================================================================================


def test_d12_a_deny_is_denied_remembered_with_no_end_audited_and_purges_every_code(
    rig: ARig,
) -> None:
    prop = exact(rig)
    one, two = rig.client(), rig.client()
    with_code(one, prop)
    with_code(two, prop)

    response = deny(one, prop)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "schema": 1,
        "action_id": prop.id,
        "state": "denied",
        "repeated": False,
        "reply": "Not approved. John AI will not propose this again.",
    }
    assert state(rig, prop) == "denied"
    (decision,) = decisions(rig, prop)
    assert decision["provider_message_id"].startswith("app:deny:")
    (control,) = rows(rig.store, "SELECT * FROM rejection_controls WHERE action_id = ?", prop.id)
    assert control["until"] is None and control["payload_hash"] == prop.digest
    assert rig.codes.live(key_of(one)) == 0 and rig.codes.live(key_of(two)) == 0
    again = deny(one, prop)
    assert again.status_code == 200 and again.json()["repeated"] is True
    assert again.json()["reply"] is None
    assert error_of(go(two, prop))[0] == 409  # a code that was purged and a decision recorded


def test_d12_a_wrong_hash_at_deny_is_409_and_writes_no_row(rig: ARig) -> None:
    prop = exact(rig)

    wrong = deny(rig.client(), prop, "sha256:" + "0" * 64)

    assert error_of(wrong) == (409, "permission_denied", "hash_mismatch")
    assert decisions(rig, prop) == [] and count(rig.store, "rejection_controls") == 0
    assert state(rig, prop) == "awaiting_approval"


def test_d12_a_terminal_deny_says_terminal_and_a_no_after_a_yes_is_refused(rig: ARig) -> None:
    prop = exact(rig, 0)
    terminal = rig.client(TERMINAL)
    assert deny(terminal, prop).status_code == 200
    (decision,) = decisions(rig, prop)
    assert decision["provider_message_id"].startswith("terminal:deny:")

    other = exact(rig, 1)
    client = rig.client()
    with_code(client, other)
    assert go(client, other).status_code == 200
    assert error_of(deny(client, other)) == (409, "permission_denied", "already_decided")


def test_d12_a_deny_after_another_interface_decided_is_409(rig: ARig) -> None:
    prop = exact(rig)
    telegram_line(rig, prop)

    refused = deny(rig.client(), prop)

    assert error_of(refused) == (409, "permission_denied", "already_decided")
    assert len(decisions(rig, prop)) == 1


def test_d12_and_d16_a_lan_session_is_refused_on_every_post_before_any_read(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop = exact(rig)
    reads: list[str] = []

    def spy(name: str) -> Callable[..., Any]:
        def hit(*args: Any, **kwargs: Any) -> Any:
            reads.append(name)
            raise AssertionError(name)

        return hit

    monkeypatch.setattr(rig.deps.approvals, "lookup", spy("lookup"))
    monkeypatch.setattr(rig.deps.approvals, "card", spy("card"))
    monkeypatch.setattr(rig.deps.approvals, "close_if_late", spy("close"))
    monkeypatch.setattr(rig.codes, "mint", spy("mint"))
    monkeypatch.setattr(rig.codes, "spend", spy("spend"))
    monkeypatch.setattr(rig.answered, "get", spy("answered"))
    client = rig.client(origin=SessionOrigin.LAN)
    posts = [
        (f"/api/v1/approvals/{prop.id}/code", {"payload_hash": prop.digest}),
        (f"/api/v1/approvals/{prop.id}", {"payload_hash": prop.digest, "code": CODE}),
        (f"/api/v1/approvals/{prop.id}/deny", {"payload_hash": prop.digest}),
        (f"/api/v1/approvals/{prop.id}/code", {"not": "even a valid body"}),
        (f"/api/v1/approvals/{prop.id}", {"payload_hash": prop.digest, "nonce": "n"}),
    ]
    for path, body in posts:
        response = client.post(path, json=body)
        assert error_of(response) == (403, "permission_denied", "lan_read_only"), path
        assert response.json()["error"]["message"] == "Approve on the computer."

    assert reads == []
    assert state(rig, prop) == "awaiting_approval"


# =================================================================================================
# D13. `reissue` from the app
# =================================================================================================


@pytest.mark.parametrize("line", ["reissue {id}", "/reissue {id}"])
def test_d13_a_chat_line_reissue_runs_nothing(
    rig: ARig, line: str, reissue_and_stored_line_spies: Spies
) -> None:
    """The chat route takes a `reissue <id>` line as an ordinary message and stores it as a
    question; no reissue, no nonce change and no decision follows. This proves the chat route's
    behaviour for those two lines only, not what the router would do with other command words."""
    prop = exact(rig)
    before = nonce_hash(rig, prop)
    client = rig.client()

    response = client.post(
        "/api/v1/chat/messages",
        json={
            "client_id": "00000001-0000-4000-8000-000000000000",
            "text": line.format(id=prop.id),
            "language": None,
        },
    )

    assert response.status_code < 500, response.text
    assert reissue_and_stored_line_spies.calls == []  # also asserted at teardown
    assert count(rig.store, "approval_reissues") == 0
    assert nonce_hash(rig, prop) == before and state(rig, prop) == "awaiting_approval"


def test_d13_no_approval_route_reaches_reissue_through_the_whole_flow(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    card(client, prop)
    with_code(client, prop)
    assert go(client, prop).status_code == 200  # the autouse spies fail the test on any call
    assert count(rig.store, "approval_reissues") == 0


# =================================================================================================
# D15. Mode separation
# =================================================================================================


def test_d15_a_confirm_token_action_is_404_on_every_approval_route(rig: ARig) -> None:
    item = hold_calendar(rig.base, 0)
    client = rig.client()

    assert client.get(f"/api/v1/approvals/{item.id}").status_code == 404
    assert (
        client.post(
            f"/api/v1/approvals/{item.id}/code", json={"payload_hash": item.digest}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/approvals/{item.id}", json={"payload_hash": item.digest, "code": CODE}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/approvals/{item.id}/deny", json={"payload_hash": item.digest}
        ).status_code
        == 404
    )
    assert action_state(rig.store, item.id) == "awaiting_approval"  # type: ignore[arg-type]
    assert count(rig.store, "approval_decisions") == 0


# =================================================================================================
# D17. No nonce in or out
# =================================================================================================


def test_d17_a_nonce_field_is_400_on_every_route_that_takes_a_body(rig: ARig) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)

    assert ask(client, prop, nonce=prop.nonce).status_code == 400
    assert go(client, prop, nonce=prop.nonce).status_code == 400
    assert deny(client, prop, nonce=prop.nonce).status_code == 400
    assert state(rig, prop) == "awaiting_approval" and rig.codes.live(key_of(client)) == 1
    assert go(client, prop, None).status_code == 400  # no code field at all
    assert go(client, prop, "x" * 65).status_code == 400  # a code that cannot be one


def test_d17_no_response_or_log_holds_the_nonce_an_approve_line_or_a_secret(
    rig: ARig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    one, two = exact(rig, 0), exact(rig, 1)
    client = rig.client()
    other = rig.client()
    bodies: list[str] = []
    bodies.append(card(client, one).text)
    shown = ask(client, one)
    bodies.append(shown.text)
    bodies.append(go(client, one, "WRONG1").text)
    bodies.append(go(client, one, shown.json()["code"]).text)
    bodies.append(go(client, one, shown.json()["code"]).text)
    bodies.append(card(client, one).text)
    bodies.append(ask(other, two).text)
    bodies.append(deny(other, two).text)
    bodies.append(go(other, two).text)
    bodies.append(card(client, "act_nothing").text)
    token = client.token  # type: ignore[attr-defined]
    sha = __import__("hashlib").sha256(CODE.encode()).hexdigest()
    records = [r.getMessage() for r in caplog.records]

    for text in bodies:
        assert one.nonce not in text and two.nonce not in text
        assert "Approve:" not in text and "/approve" not in text.lower()
    for secret in (one.nonce, two.nonce, CODE, sha, token):
        assert all(secret not in text for text in bodies), secret
        assert all(secret not in line for line in records), secret
    assert SHOWN in bodies[1]  # the code appears in its own body, and nowhere else
    assert [i for i, text in enumerate(bodies) if SHOWN in text] == [1, 6]  # the two /code bodies
    for obj in (rig.codes, *rig.codes.entries(), rig.answered, rig.deps):
        text = repr(obj)
        assert all(s not in text for s in (CODE, SHOWN, sha, one.nonce)), text


# =================================================================================================
# D18. Features
# =================================================================================================


def test_d18_features_lists_approvals_when_the_routes_are_wired_and_not_otherwise(
    rig: ARig, tmp_path: Path
) -> None:
    assert "approvals" in rig.client().get("/api/v1/me").json()["features"]
    bare = Sessions(rig.clock)
    app = create_app(
        deps=rig.view,
        logins=LoginCodes(tmp_path / "app" / "login2.json", rig.clock),
        sessions=bare,
        port=PORT,
        chat=rig.cdeps,
        confirm=rig.base.confirm,
    )
    client = TestClient(app, base_url=BASE, raise_server_exceptions=False)
    client.headers["Authorization"] = f"Bearer {bare.open()}"
    features = client.get("/api/v1/me").json()["features"]
    assert "approvals" not in features and "confirmations" in features
    # Not wired: the routes are still there and say so, never a 404.
    assert client.get("/api/v1/approvals/act_x").status_code == 503
    assert client.post("/api/v1/approvals/act_x", json={}).status_code == 503
    assert client.post("/api/v1/approvals/act_x/code", json={}).status_code == 503
    assert client.post("/api/v1/approvals/act_x/deny", json={}).status_code == 503


# =================================================================================================
# D19 to D21. A tap never approves; a cancelled approve; a store error after the decision
# =================================================================================================


def test_d19_a_spend_that_returns_a_tap_proof_is_503_nothing_decided_and_the_code_released(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    real = rig.codes.spend

    def tapped(*args: Any, **kwargs: Any) -> Any:
        spent = real(*args, **kwargs)
        tap = rig.codes.tap_proof(spent.proof.subject, spent.proof.digest, APP)
        return dataclasses.replace(spent, proof=tap)

    monkeypatch.setattr(rig.codes, "spend", tapped)

    response = go(client, prop)

    assert error_of(response) == (503, "source_unavailable", None)
    assert decisions(rig, prop) == [] and state(rig, prop) == "awaiting_approval"
    assert count(rig.store, "confirmation_tokens") == 0
    monkeypatch.setattr(rig.codes, "spend", real)
    assert go(client, prop).status_code == 200  # released: the same code works


class Boom(BaseException):
    """What a cancellation looks like to the approval call: not an `Exception`."""


def test_d20_a_base_exception_inside_the_approval_call_frees_the_reservation(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)

    def cancelled(*args: Any, **kwargs: Any) -> Any:
        raise Boom

    with monkeypatch.context() as scoped:  # the autouse tripwires stay on outside this block
        scoped.setattr(rig.deps.service, "approve_exact_by_code", cancelled)
        with contextlib.suppress(BaseException):  # the cancellation reaches the caller
            go(client, prop)

    again = rig.codes.spend(key_of(client), prop.id, prop.digest, CODE, APP)  # not reserved
    assert again.proof.subject == prop.id
    rig.codes.release(again)
    assert go(client, prop).status_code == 200


@pytest.mark.parametrize("verb", ["approve", "deny"])
def test_d21_a_store_error_after_the_decision_still_answers_the_real_outcome(
    rig: ARig, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    prop = exact(rig)
    client = rig.client()
    method = "approve_exact_by_code" if verb == "approve" else "deny_exact_here"
    real = getattr(rig.deps.service, method)
    decided = {"yes": False}

    def deciding(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        decided["yes"] = True
        return result

    def broken(name: str) -> Callable[..., Any]:
        def read(*args: Any, **kwargs: Any) -> Any:
            if decided["yes"]:
                raise sqlite3.OperationalError("database is locked")
            return getattr(InterfaceApprovals, name)(rig.deps.approvals, *args, **kwargs)

        return read

    monkeypatch.setattr(rig.deps.service, method, deciding)
    monkeypatch.setattr(rig.deps.approvals, "lookup", broken("lookup"))
    monkeypatch.setattr(rig.deps.approvals, "card", broken("card"))
    monkeypatch.setattr(rig.deps.approvals, "close_if_late", broken("close_if_late"))
    monkeypatch.setattr(rig.deps.approvals, "_read", broken("_read"))  # any later store read
    if verb == "approve":
        with_code(client, prop)

    response = go(client, prop) if verb == "approve" else deny(client, prop)

    assert response.status_code == 200, response.text
    assert response.json()["state"] == ("ready" if verb == "approve" else "denied")
    assert rig.codes.live(key_of(client)) == 0  # spent
    assert len(decisions(rig, prop)) == 1


# =================================================================================================
# Fixes folded into the brief: honest refusals and the budget
# =================================================================================================


def test_a_code_request_while_a_spend_is_in_flight_is_already_decided_and_changes_nothing(
    rig: ARig,
) -> None:
    prop = exact(rig)
    client = rig.client()
    with_code(client, prop)
    reserved = rig.codes.spend(key_of(client), prop.id, prop.digest, CODE, APP)

    refused = ask(client, prop)

    assert error_of(refused) == (409, "permission_denied", "already_decided")
    rig.codes.release(reserved)
    assert go(client, prop).status_code == 200  # the original code still works


def test_an_identical_request_that_arrives_during_the_decision_waits_and_is_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = make(tmp_path / "slow")
    try:
        rig = ARig(base, wire(base, wait_s=5.0))
        prop = exact(rig)
        client = rig.client()
        with_code(client, prop)

        class NoBlockingWait(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                raise AssertionError("a duplicate must not park a worker thread in Event.wait")

        original_init = codes_module.Flight.__init__

        def init(self: Any) -> None:
            original_init(self)
            self.done = NoBlockingWait()

        monkeypatch.setattr(codes_module.Flight, "__init__", init)
        real = rig.deps.service.approve_exact_by_code
        inside, release = threading.Event(), threading.Event()

        def slow(*args: Any, **kwargs: Any) -> Any:
            inside.set()
            release.wait(timeout=10)
            return real(*args, **kwargs)

        monkeypatch.setattr(rig.deps.service, "approve_exact_by_code", slow)
        out: dict[str, Any] = {}

        def first() -> None:
            out["first"] = go(client, prop)

        def second() -> None:
            inside.wait(timeout=10)
            threading.Timer(0.3, release.set).start()
            out["second"] = go(client, prop)

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert out["first"].json()["repeated"] is False
        assert out["second"].status_code == 200 and out["second"].json()["repeated"] is True
        assert out["second"].json()["reply"] is None
        assert len(decisions(rig, prop)) == 1
    finally:
        base.store.close()


def test_a_waiter_held_past_the_wait_answers_busy_not_already_decided(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = make(tmp_path / "slow_timeout")
    try:
        rig = ARig(base, wire(base, wait_s=0.3))
        prop = exact(rig)
        client = rig.client()
        with_code(client, prop)
        real = rig.deps.service.approve_exact_by_code
        inside, release = threading.Event(), threading.Event()

        def slow(*args: Any, **kwargs: Any) -> Any:
            inside.set()
            release.wait(timeout=10)
            return real(*args, **kwargs)

        monkeypatch.setattr(rig.deps.service, "approve_exact_by_code", slow)
        out: dict[str, Any] = {}
        first = threading.Thread(target=lambda: out.update(first=go(client, prop)))
        first.start()
        assert inside.wait(timeout=10)

        waited = go(client, prop)

        assert (
            waited.status_code == 503 and waited.json()["error"]["category"] == "source_unavailable"
        )
        release.set()
        first.join(timeout=30)
        assert out["first"].status_code == 200 and len(decisions(rig, prop)) == 1
    finally:
        base.store.close()


def test_the_twenty_first_post_in_a_minute_across_the_routes_is_429(rig: ARig) -> None:
    client = rig.client()
    statuses = []
    for n in range(20):
        path = "/api/v1/confirmations/cnf_x/code" if n % 2 else "/api/v1/approvals/act_x/code"
        statuses.append(client.post(path, json={"digest": "d", "payload_hash": "d"}).status_code)
    assert 429 not in statuses

    extra = client.post("/api/v1/approvals/act_x/deny", json={"payload_hash": "d"})

    assert error_of(extra) == (429, "rate_limited", "session_rate")


def test_sign_out_forgets_the_sessions_approval_codes_and_answered_records(rig: ARig) -> None:
    prop, done = exact(rig, 0), exact(rig, 1)
    client = rig.client()
    with_code(client, prop)
    with_code(client, done)
    assert go(client, done).status_code == 200
    assert rig.codes.live(key_of(client)) == 1
    assert rig.answered.get(key_of(client), done.id, "yes") == "ready"

    assert client.delete("/api/v1/session").status_code == 204

    assert rig.codes.live(key_of(client)) == 0
    assert rig.answered.get(key_of(client), done.id, "yes") is None


def test_sign_out_forgets_each_shared_store_once(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The approval routes share the confirmation routes' code and answered stores."""
    client = rig.client()
    seen: list[str] = []
    for name, store in (("codes", rig.codes), ("answered", rig.answered)):
        real = store.forget_session

        def counted(key: str, real: Any = real, name: str = name) -> None:
            seen.append(name)
            real(key)

        monkeypatch.setattr(store, "forget_session", counted)

    assert client.delete("/api/v1/session").status_code == 204

    assert sorted(seen) == ["answered", "codes"]


# =================================================================================================
# Fix round: the card's trust label, close_if_late, and the production wiring
# =================================================================================================


def exact_create(rig: ARig) -> Prop:
    """A background calendar create (an `exact` action): its title is a model's rewrite."""
    start = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
    payload = calendar_create_payload(
        OWNER,
        calendar_id="cal_primary",
        intent_key="bg:create",
        title="Winter dinner",
        start=start,
        end=start + timedelta(hours=2),
    )
    w = rig.world
    proposed = w.actions.propose(w.ctx, payload, intent_key="bg:create", now=rig.clock.now())
    assert proposed.nonce, "a background proposal is exact"
    return Prop(
        str(proposed.proposal.action_id), proposed.proposal.payload_hash, proposed.nonce, proposed
    )


def test_f1_every_quoted_part_of_a_background_card_is_third_party_created_title_included(
    rig: ARig,
) -> None:
    client = rig.client()
    created, moved = exact_create(rig), exact(rig)

    for prop, title in ((created, "Winter dinner"), (moved, "Dinner")):
        body = card(client, prop).json()
        quoted = [p for p in body["preview"] if p["t"] == "quoted"]
        assert [p["text"] for p in quoted] == [title], body
        assert {p["origin"] for p in quoted} == {"third_party"}, body


def test_f2a_a_past_window_under_a_recovery_hold_is_410_and_the_row_stays_awaiting(
    rig: ARig,
) -> None:
    prop = exact(rig)
    client = rig.client()
    hold_recovery(rig, on=True)
    rig.clock.advance(timedelta(minutes=10))

    late = ask(client, prop)

    assert error_of(late)[0] == 410
    assert state(rig, prop) == "awaiting_approval"  # nothing is written during a hold


def test_f2b_an_action_that_moved_before_the_compare_and_set_is_left_untouched(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.channel.interface_approvals as module

    prop = exact(rig)
    with rig.store.db.reader() as conn:
        stale = module.load_action(conn, OWNER, prop.id)  # the snapshot the close would hold
    assert stale is not None
    telegram_line(rig, prop)  # a decision lands first: the action is `ready`
    rig.clock.advance(timedelta(minutes=10))
    monkeypatch.setattr(module, "load_action", lambda *_a, **_k: stale)
    monkeypatch.setattr(module, "_decision_exists", lambda *_a, **_k: False)

    rig.deps.approvals.close_if_late(rig.deps.ctx, prop.id, rig.clock.now())  # must not raise

    assert state(rig, prop) == "ready"


def test_wiring_approval_deps_is_none_without_confirm_and_shares_its_objects_by_identity(
    rig: ARig,
) -> None:
    parts = RuntimeParts(registry=SourceRegistry(settings_for(rig.tmp)), clock=rig.clock)
    sup = Supervisor(settings_for(rig.tmp), parts, owner=OWNER, db_path=rig.tmp / "pa.db")
    sup._store = rig.store  # what `_start` does

    assert sup.approval_deps(None) is None
    deps = sup.approval_deps(rig.base.confirm)

    assert isinstance(deps, ApprovalDeps)
    assert deps.codes is rig.base.confirm.codes
    assert deps.answered is rig.base.confirm.answered
    assert deps.rates is rig.base.confirm.rates
    assert deps.ctx is rig.base.confirm.ctx


def test_wiring_the_supervisors_app_lists_approvals_in_features(
    rig: ARig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.appserver.server as server

    seen: dict[str, Any] = {}
    real = server.create_app

    def capture(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(server, "create_app", capture)
    parts = RuntimeParts(registry=SourceRegistry(settings_for(rig.tmp)), clock=rig.clock)
    sup = Supervisor(settings_for(rig.tmp), parts, owner=OWNER, db_path=rig.tmp / "pa.db")
    sup._store = rig.store
    sup._desk = rig.base.desk

    app = sup._build_app()

    assert isinstance(seen["approve"], ApprovalDeps)
    assert seen["approve"].codes is seen["confirm"].codes
    client = TestClient(
        app, base_url=f"http://127.0.0.1:{seen['port']}", raise_server_exceptions=False
    )
    client.headers["Authorization"] = f"Bearer {seen['sessions'].open()}"
    features = client.get("/api/v1/me").json()["features"]
    assert "approvals" in features and "confirmations" in features
