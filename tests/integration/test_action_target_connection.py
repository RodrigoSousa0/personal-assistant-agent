"""D6.6 acceptance 2: the connection an action acts on (migration 020).

An action records its target connection and that connection's generation at proposal time. The
dispatch claim refuses (`known_not_sent`) when the connection is not active, moved generation or
is held by recovery; pausing, revoking or forgetting the connection cancels the actions that
provably sent nothing (`proposed`, `awaiting_approval`, `ready`, `known_not_sent`, reason
`connection_unavailable`) through a trigger, and leaves dispatching, `unknown` and confirmed ones
alone. A generation mismatch found at claim time is permanent and closes the action the same way;
an inactive connection or a recovery hold is transient and keeps its state. The adapter must serve
the target connection, and a capability that requires a target refuses a proposal without one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest

from pa.actions.adapters import (
    AdapterAck,
    CalendarEvent,
    EffectAdapter,
    FakeCalendar,
    FakeOwnerChannel,
)
from pa.actions.policy import CAPABILITIES
from pa.actions.proposals import ProposedAction
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ConnectionState,
    DispatchOutcome,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.connection import _statements, load_migrations
from pa.ops.recovery import HoldScope, RecoveryReason
from tests.integration.d6_support import (
    CALENDAR_CONN,
    CONTROL_CONN,
    EVENT_ID,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    ProcessDied,
    World,
    action_state,
    approve,
    build_world,
    count,
    ctx,
    ensure_calendar,
    move_payload,
    notice_payload,
    rows,
)


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    ensure_calendar(world.store, world.ctx, T0)
    yield world
    world.store.close()


def propose_move_on(
    w: World, target: ConnectionId | None = CALENDAR_CONN, etag: str = "etag-1"
) -> ProposedAction:
    """An explicit target, `None` included: the world's default targeting is not used here."""
    return w.actions.propose(
        w.ctx,
        move_payload(w, etag=etag),
        intent_key=f"move:{EVENT_ID}:{etag}",
        now=w.clock.now(),
        target_connection_id=target,
    )


def approved_move_on(w: World, target: ConnectionId | None = CALENDAR_CONN) -> ActionId:
    proposed = propose_move_on(w, target)
    w.approvals.record(w.ctx, approve(w, proposed), w.clock.now())
    return proposed.proposal.action_id


def notice_on(w: World, key: str = "n:1", target: ConnectionId | None = CONTROL_CONN) -> ActionId:
    proposed = w.actions.propose(
        w.ctx,
        notice_payload(w, f"Synthetic notice {key}", pinned=True),
        intent_key=key,
        now=w.clock.now(),
        target_connection_id=target,
    )
    assert proposed.state is ActionState.READY
    return proposed.proposal.action_id


class DiesBeforeProviderChannel(FakeOwnerChannel):
    """The owner channel whose process dies right after the claim, before the provider call."""

    def __init__(self, w: World) -> None:
        super().__init__(CONTROL_CONN, w.channel.chat_id, w.clock)

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        raise ProcessDied


def set_state(w: World, connection: ConnectionId, state: ConnectionState) -> None:
    w.store.connections.set_connection_state(w.ctx, connection, state, w.clock.now())


def target_of(w: World, action_id: ActionId) -> sqlite3.Row:
    return rows(
        w.store,
        "SELECT target_connection_id, target_connection_generation, cancel_reason, state"
        " FROM actions WHERE action_id = ?",
        action_id,
    )[0]


def attempts(w: World, action_id: ActionId) -> int:
    return count(w.store, "dispatch_attempts", "action_id = ?", action_id)


def cli_ctx() -> TrustedContext:
    return ctx(OWNER, TrustedChannel.CLI)


# --- recorded at proposal -----------------------------------------------------------------------


def test_a_proposal_records_its_target_connection_and_that_connections_generation(
    w: World,
) -> None:
    set_state(w, CALENDAR_CONN, ConnectionState.PAUSED)
    set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)  # generation 3 now

    move = propose_move_on(w)
    notice = notice_on(w)

    moved = target_of(w, move.proposal.action_id)
    assert (moved["target_connection_id"], moved["target_connection_generation"]) == (
        CALENDAR_CONN,
        3,
    )
    sent = target_of(w, notice)
    assert (sent["target_connection_id"], sent["target_connection_generation"]) == (
        CONTROL_CONN,
        1,
    )


def test_every_registered_capability_requires_a_target_connection() -> None:
    assert CAPABILITIES and all(spec.target_required for spec in CAPABILITIES.values())


def test_a_proposal_without_a_target_connection_is_refused_for_a_capability_that_needs_one(
    w: World,
) -> None:
    with pytest.raises(PaError) as move:
        propose_move_on(w, target=None)
    with pytest.raises(PaError) as notice:
        w.actions.propose(
            w.ctx,
            notice_payload(w, "Synthetic notice", pinned=True),
            intent_key="n:untargeted",
            now=w.clock.now(),
            target_connection_id=None,
        )

    assert move.value.category is notice.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "actions") == 0  # fail-closed: nothing was stored


def test_an_unknown_or_another_owners_connection_is_the_same_invalid_input(w: World) -> None:
    for target in (ConnectionId("conn_nope"), OTHER_CONN):
        with pytest.raises(PaError) as caught:
            propose_move_on(w, target)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert str(caught.value).endswith("unknown connection")
    assert count(w.store, "actions") == 0


@pytest.mark.parametrize("state", [ConnectionState.PAUSED, ConnectionState.REVOKED])
def test_nothing_is_proposed_against_a_connection_that_is_not_active(
    w: World, state: ConnectionState
) -> None:
    set_state(w, CALENDAR_CONN, state)

    with pytest.raises(PaError) as caught:
        propose_move_on(w)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert count(w.store, "actions") == 0


def test_the_same_intent_proposed_again_for_the_same_target_links(w: World) -> None:
    first = propose_move_on(w)
    again = propose_move_on(w)

    assert again.linked and again.proposal.action_id == first.proposal.action_id
    assert target_of(w, first.proposal.action_id)["target_connection_id"] == CALENDAR_CONN


def test_an_equivalent_action_for_another_target_is_ambiguous_not_linked(w: World) -> None:
    """Consent given for one connection must not be spent on another through a link."""
    first = propose_move_on(w, target=CALENDAR_CONN)

    with pytest.raises(PaError) as caught:
        propose_move_on(w, target=CONTROL_CONN)

    assert caught.value.category is ErrorCategory.AMBIGUOUS
    assert count(w.store, "actions") == 1
    assert target_of(w, first.proposal.action_id)["target_connection_id"] == CALENDAR_CONN


# --- the trigger: pending actions are cancelled --------------------------------------------------


@pytest.mark.parametrize(
    "state", [ConnectionState.PAUSED, ConnectionState.REVOKED, ConnectionState.FORGOTTEN]
)
def test_a_connection_going_away_cancels_awaiting_and_ready_actions_that_target_it(
    w: World, state: ConnectionState
) -> None:
    waiting = propose_move_on(w, etag="etag-1").proposal.action_id
    second = propose_move_on(w, etag="etag-2")
    ready = second.proposal.action_id
    w.approvals.record(w.ctx, approve(w, second, message_id="pm_2"), w.clock.now())
    assert {action_state(w.store, a) for a in (waiting, ready)} == {"awaiting_approval", "ready"}

    set_state(w, CALENDAR_CONN, state)

    for action_id in (waiting, ready):
        row = target_of(w, action_id)
        assert row["state"] == "cancelled"
        assert row["cancel_reason"] == "connection_unavailable"
    assert count(w.store, "dispatch_attempts") == 0


@pytest.mark.parametrize("state", [ConnectionState.PAUSED, ConnectionState.REVOKED])
def test_a_cancelled_action_is_never_sent_and_its_effect_can_be_proposed_again_on_resume(
    w: World, state: ConnectionState
) -> None:
    action_id = approved_move_on(w)
    set_state(w, CALENDAR_CONN, state)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0

    if state is ConnectionState.PAUSED:  # the owner resumes; the old action stays cancelled
        set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)
        fresh = propose_move_on(w)
        assert not fresh.linked and fresh.proposal.action_id != action_id
        row = target_of(w, fresh.proposal.action_id)
        assert row["target_connection_generation"] == 3  # the new generation, not the old one
        w.approvals.record(w.ctx, approve(w, fresh, message_id="pm_fresh"), w.clock.now())
        result = w.outbox.dispatch(w.ctx, fresh.proposal.action_id, w.calendar, w.clock.now())
        assert result.outcome is DispatchOutcome.CONFIRMED
    assert action_state(w.store, action_id) == "cancelled"


def test_a_generation_move_alone_cancels_pending_actions(w: World) -> None:
    """A re-consent that keeps the state `active` but moves the generation."""
    action_id = approved_move_on(w)

    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET generation = generation + 1, updated_at = ?"
            " WHERE connection_id = ?",
            (to_text(w.clock.now()), CALENDAR_CONN),
        )

    row = target_of(w, action_id)
    assert (row["state"], row["cancel_reason"]) == ("cancelled", "connection_unavailable")


def test_other_connections_are_untouched(w: World) -> None:
    on_calendar = approved_move_on(w, CALENDAR_CONN)
    notice = notice_on(w, "n:ctl", CONTROL_CONN)

    set_state(w, SOURCE_CONN, ConnectionState.PAUSED)  # the obligation's source, nobody's target
    set_state(w, CONTROL_CONN, ConnectionState.REVOKED)

    assert action_state(w.store, on_calendar) == "ready"
    assert action_state(w.store, notice) == "cancelled"  # it targeted the control connection


def test_setting_the_same_state_again_cancels_nothing(w: World) -> None:
    action_id = approved_move_on(w)

    set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)  # no change, no generation bump

    assert action_state(w.store, action_id) == "ready"


# --- dispatched and unknown actions keep their state ---------------------------------------------


def test_dispatching_unknown_and_confirmed_actions_are_not_touched(w: World) -> None:
    confirmed = notice_on(w, "n:ok")
    w.outbox.dispatch(w.ctx, confirmed, w.channel, w.clock.now())

    unknown = notice_on(w, "n:unknown")
    w.channel.crash_after_accept_next()
    w.outbox.dispatch(w.ctx, unknown, w.channel, w.clock.now())

    dispatching = notice_on(w, "n:inflight")
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, dispatching, DiesBeforeProviderChannel(w), w.clock.now())

    states = {a: action_state(w.store, a) for a in (confirmed, unknown, dispatching)}
    assert states == {
        confirmed: "confirmed",
        unknown: "unknown",
        dispatching: "dispatching",
    }

    set_state(w, CONTROL_CONN, ConnectionState.REVOKED)

    assert {a: action_state(w.store, a) for a in states} == states
    assert count(w.store, "actions", "cancel_reason IS NOT NULL") == 0
    # Nothing was resent, and an unknown action is still not retried by anyone.
    with pytest.raises(PaError) as again:
        w.outbox.dispatch(w.ctx, unknown, w.channel, w.clock.now())
    assert again.value.category is ErrorCategory.PERMISSION_DENIED
    assert len(w.channel.log) == 2  # the confirmed one and the unknown one that reached it


@pytest.mark.parametrize("state", [ConnectionState.PAUSED, ConnectionState.REVOKED])
def test_a_known_not_sent_action_is_cancelled_when_its_connection_goes_away(
    w: World, state: ConnectionState
) -> None:
    """It provably sent nothing, so it is pending for this purpose: left at the old generation
    it would reserve its effect and block the same reminder or move for good."""
    notice = notice_on(w)
    w.channel.refuse_next()
    w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    assert action_state(w.store, notice) == "known_not_sent"

    set_state(w, CONTROL_CONN, state)

    row = target_of(w, notice)
    assert (row["state"], row["cancel_reason"]) == ("cancelled", "connection_unavailable")
    set_state(w, CONTROL_CONN, ConnectionState.ACTIVE)
    again = w.actions.propose(
        w.ctx,
        notice_payload(w, "Synthetic notice n:1", pinned=True),
        intent_key="n:1",
        now=w.clock.now(),
    )  # the reservation is released: a new action replaces it
    assert not again.linked and again.proposal.action_id != notice
    assert w.outbox.dispatch(w.ctx, again.proposal.action_id, w.channel, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )
    assert len(w.channel.log) == 1


# --- the dispatch claim --------------------------------------------------------------------------


def drop_trigger(w: World) -> None:
    """Take the cancelling trigger away, so only the claim's own check stands between a stale
    action and the provider (defence in depth: the trigger is not the only guard)."""
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER cancel_actions_on_connection_change")


@pytest.mark.parametrize(
    "state", [ConnectionState.PAUSED, ConnectionState.REVOKED, ConnectionState.FORGOTTEN]
)
def test_the_claim_refuses_known_not_sent_for_an_inactive_connection(
    w: World, state: ConnectionState
) -> None:
    action_id = approved_move_on(w)
    drop_trigger(w)
    set_state(w, CALENDAR_CONN, state)
    assert action_state(w.store, action_id) == "ready"

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0
    assert action_state(w.store, action_id) == "ready"  # nothing was claimed or spent


def test_a_generation_mismatch_at_claim_time_cancels_the_action_for_good(w: World) -> None:
    """Permanent: the connection came back at another generation, so the consent can never match
    again. The claim closes the action (nothing was sent) and releases its effect."""
    action_id = approved_move_on(w)
    drop_trigger(w)
    set_state(w, CALENDAR_CONN, ConnectionState.PAUSED)
    set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)  # active again, but another generation
    assert action_state(w.store, action_id) == "ready"

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0
    row = target_of(w, action_id)
    assert (row["state"], row["cancel_reason"]) == ("cancelled", "connection_unavailable")
    with pytest.raises(PaError) as again:  # and it is not dispatchable afterwards
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert again.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_generation_mismatch_cancels_a_known_not_sent_action_at_retry_time(w: World) -> None:
    notice = notice_on(w)
    w.channel.refuse_next()
    w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    drop_trigger(w)
    set_state(w, CONTROL_CONN, ConnectionState.PAUSED)
    set_state(w, CONTROL_CONN, ConnectionState.ACTIVE)
    assert action_state(w.store, notice) == "known_not_sent"  # stuck at the old generation

    with pytest.raises(PaError) as caught:
        w.outbox.retry_known_not_sent(w.ctx, notice, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    row = target_of(w, notice)
    assert (row["state"], row["cancel_reason"]) == ("cancelled", "connection_unavailable")
    assert attempts(w, notice) == 1 and w.channel.log == []


def test_a_retry_after_known_not_sent_is_refused_for_an_inactive_connection(w: World) -> None:
    """Transient: with the trigger absent, the inactive connection keeps the action's state."""
    notice = notice_on(w)
    w.channel.refuse_next()
    w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    drop_trigger(w)
    set_state(w, CONTROL_CONN, ConnectionState.PAUSED)

    with pytest.raises(PaError) as caught:
        w.outbox.retry_known_not_sent(w.ctx, notice, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert action_state(w.store, notice) == "known_not_sent"
    assert attempts(w, notice) == 1 and w.channel.log == []


def test_a_recovery_hold_on_the_target_keeps_the_action_state(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    action_id = approved_move_on(w)
    now = w.clock.now()
    w.store.recovery.release(cli_ctx(), HoldScope.OBLIGATION, w.obligation_id, now)
    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, SOURCE_CONN, now)

    with pytest.raises(PaError):
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    row = target_of(w, action_id)
    assert (row["state"], row["cancel_reason"]) == ("ready", None)  # transient: kept as it was


def test_the_claim_refuses_an_adapter_that_serves_another_connection(w: World) -> None:
    notice = notice_on(w)  # targets the owner control connection
    elsewhere = FakeOwnerChannel(SOURCE_CONN, w.channel.chat_id, w.clock)

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, notice, elsewhere, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert elsewhere.log == [] and attempts(w, notice) == 0
    assert action_state(w.store, notice) == "ready"  # no write: still dispatchable by the right one
    assert w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )


def test_an_active_unchanged_connection_dispatches_normally(w: World) -> None:
    action_id = approved_move_on(w)
    notice = notice_on(w)

    assert w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )
    assert w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )


def test_the_claim_refuses_while_recovery_holds_the_target_connection(w: World) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    action_id = approved_move_on(w)  # proposed and approved after the fence was entered
    now = w.clock.now()
    w.store.recovery.release(cli_ctx(), HoldScope.OBLIGATION, w.obligation_id, now)
    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, SOURCE_CONN, now)
    # The obligation and its own connection are released; the calendar connection is still held.

    with pytest.raises(PaError) as held:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert held.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0

    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, CALENDAR_CONN, w.clock.now())
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())
    assert result.outcome is DispatchOutcome.CONFIRMED


def test_a_legacy_action_with_no_target_still_dispatches(w: World) -> None:
    """Rows from before migration 020 have no target; the claim skips the connection checks."""
    notice = notice_on(w)
    insert_clone(w, notice, target_connection_id=None, target_connection_generation=None)

    result = w.outbox.dispatch(w.ctx, ActionId("act_clone"), w.channel, w.clock.now())

    assert result.outcome is DispatchOutcome.CONFIRMED


# --- the schema ----------------------------------------------------------------------------------


def insert_clone(w: World, source: ActionId, **columns: str | int | None) -> None:
    """Copy one action row under a new ID, overriding columns (direct SQL, as a bug would)."""
    overrides: dict[str, str | int | None] = {
        "action_id": "act_clone",
        "logical_effect_key": "sha256:" + "c" * 64,
        **columns,
    }
    with w.store.writer.transaction() as conn:
        names = [r[1] for r in conn.execute("PRAGMA table_info(actions)")]
        values = ", ".join(f":{n}" if n in overrides else n for n in names)
        conn.execute(
            f"INSERT INTO actions ({', '.join(names)}) "  # noqa: S608 - names come from PRAGMA
            f"SELECT {values} FROM actions WHERE action_id = :source",
            {**overrides, "source": source},
        )


def test_the_schema_refuses_a_target_that_is_half_set_or_belongs_to_another_owner(
    w: World,
) -> None:
    base = approved_move_on(w)

    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(w, base, target_connection_generation=None)  # a connection, no generation
    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(w, base, target_connection_id=None)  # a generation, no connection
    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(
            w, base, target_connection_id=OTHER_CONN, target_connection_generation=1
        )  # another owner's connection
    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(
            w, base, target_connection_id="conn_nope", target_connection_generation=1
        )  # no such connection
    insert_clone(w, base, target_connection_id=CALENDAR_CONN, target_connection_generation=1)


def test_the_target_cannot_be_changed_after_proposal(w: World) -> None:
    action_id = approved_move_on(w)

    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET target_connection_id = ? WHERE action_id = ?",
            (CONTROL_CONN, action_id),
        )
    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET target_connection_generation = 9 WHERE action_id = ?",
            (action_id,),
        )
    assert target_of(w, action_id)["target_connection_id"] == CALENDAR_CONN


def test_cancel_reason_only_allows_the_known_reason(w: World) -> None:
    action_id = approved_move_on(w)

    with pytest.raises(sqlite3.IntegrityError), w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE actions SET cancel_reason = 'because' WHERE action_id = ?", (action_id,)
        )


def test_existing_actions_backfill_to_a_null_target_when_migration_020_runs(
    tmp_path: Path,
) -> None:
    migrations = load_migrations()
    assert migrations[-1].version >= 20
    conn = sqlite3.connect(tmp_path / "legacy.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    for migration in migrations:
        if migration.version >= 20:
            continue
        for statement in _statements(migration.sql):
            conn.execute(statement)
    stamp = to_text(T0)
    later = to_text(T0 + timedelta(hours=1))
    conn.execute("INSERT INTO owners (owner_id, created_at) VALUES ('owner_legacy', ?)", (stamp,))
    conn.execute(
        "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
        " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
        " payload_hash, payload_json, preview, evidence_json, state, attempts, redacted,"
        " created_at, expires_at, updated_at) VALUES ('owner_legacy', 'act_old', 'notify_owner',"
        " 1, 1, 1, ?, 1, ?, '{}', 'p', '[]', 'ready', 0, 0, ?, ?, ?)",
        ("sha256:" + "a" * 64, "sha256:" + "b" * 64, stamp, later, stamp),
    )
    for migration in migrations:
        if migration.version >= 20:
            for statement in _statements(migration.sql):
                conn.execute(statement)

    row = conn.execute(
        "SELECT target_connection_id, target_connection_generation, cancel_reason, state"
        " FROM actions WHERE action_id = 'act_old'"
    ).fetchone()
    conn.close()
    assert tuple(row) == (None, None, None, "ready")


# --- the adapter binding fails closed ------------------------------------------------------------


class AnonymousCalendar:
    """A calendar adapter that works but names no connection (the omission the binding must
    refuse): everything is delegated to the world's fake."""

    def __init__(self, inner: FakeCalendar) -> None:
        self._inner = inner

    def execute(self, payload: ActionPayload, correlation: str) -> AdapterAck:
        return self._inner.execute(payload, correlation)

    def lookup(self, correlation: str) -> tuple[AdapterAck, ...]:
        return self._inner.lookup(correlation)

    def readback(self, event_id: str) -> CalendarEvent | None:
        return self._inner.readback(event_id)


def test_a_targeted_move_is_refused_through_an_adapter_that_names_no_connection(w: World) -> None:
    action_id = approved_move_on(w)

    with pytest.raises(PaError) as caught:
        # Deliberately not an EffectAdapter any more: it has no connection_id.
        anonymous = cast("EffectAdapter", AnonymousCalendar(w.calendar))
        w.outbox.dispatch(w.ctx, action_id, anonymous, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0
    assert action_state(w.store, action_id) == "ready"  # no write: the right adapter still works


def test_a_targeted_move_is_refused_through_a_calendar_for_another_connection(w: World) -> None:
    action_id = approved_move_on(w)
    elsewhere = FakeCalendar(w.clock, "conn_some_other_calendar")

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, elsewhere, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert elsewhere.moves == 0 and attempts(w, action_id) == 0


def test_a_targeted_move_dispatches_through_the_adapter_of_its_connection(w: World) -> None:
    action_id = approved_move_on(w)

    assert w.calendar.connection_id == CALENDAR_CONN
    result = w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert result.outcome is DispatchOutcome.CONFIRMED and w.calendar.moves == 1
