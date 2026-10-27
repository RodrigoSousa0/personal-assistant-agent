"""D6.6 acceptance 2: the connection an action acts on (migration 020).

An action records its target connection and that connection's generation at proposal time. The
dispatch claim refuses (`known_not_sent`) when the connection is not active, moved generation or
is held by recovery; pausing, revoking or forgetting the connection cancels the actions that
were never dispatched (`connection_unavailable`) through a trigger, and leaves dispatched,
`unknown`, confirmed and `known_not_sent` ones alone. The world is the D6 synthetic one with one
extra calendar connection.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.adapters import AdapterAck, FakeOwnerChannel
from pa.actions.proposals import ProposedAction
from pa.core.ids import ActionId, ConnectionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    Connection,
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
    move_payload,
    notice_payload,
    rows,
)

CALENDAR_CONN = ConnectionId("conn_calendar")


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    world.store.connections.register_connection(
        world.ctx,
        Connection(
            connection_id=CALENDAR_CONN,
            owner_id=OWNER,
            provider="calendar_fixture",
            provider_principal="principal_cal",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    yield world
    world.store.close()


def propose_move_on(
    w: World, target: ConnectionId | None = CALENDAR_CONN, etag: str = "etag-1"
) -> ProposedAction:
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


def test_a_capability_with_no_connection_leaves_the_target_null(w: World) -> None:
    move = propose_move_on(w, target=None)

    row = target_of(w, move.proposal.action_id)
    assert row["target_connection_id"] is None and row["target_connection_generation"] is None
    assert row["cancel_reason"] is None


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


def test_a_linked_proposal_keeps_the_stored_target(w: World) -> None:
    first = propose_move_on(w)
    again = propose_move_on(w, target=None)  # the same intent, proposed again

    assert again.linked and again.proposal.action_id == first.proposal.action_id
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


def test_other_connections_and_untargeted_actions_are_untouched(w: World) -> None:
    on_calendar = approved_move_on(w, CALENDAR_CONN)
    notice = notice_on(w, "n:ctl", CONTROL_CONN)
    plain = notice_on(w, "n:plain", None)

    set_state(w, SOURCE_CONN, ConnectionState.PAUSED)  # the obligation's source, nobody's target
    set_state(w, CONTROL_CONN, ConnectionState.REVOKED)

    assert action_state(w.store, on_calendar) == "ready"
    assert action_state(w.store, notice) == "cancelled"  # it targeted the control connection
    assert action_state(w.store, plain) == "ready"
    assert target_of(w, plain)["cancel_reason"] is None


def test_setting_the_same_state_again_cancels_nothing(w: World) -> None:
    action_id = approved_move_on(w)

    set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)  # no change, no generation bump

    assert action_state(w.store, action_id) == "ready"


# --- dispatched and unknown actions keep their state ---------------------------------------------


def test_dispatched_unknown_confirmed_and_known_not_sent_actions_are_not_touched(w: World) -> None:
    confirmed = notice_on(w, "n:ok")
    w.outbox.dispatch(w.ctx, confirmed, w.channel, w.clock.now())

    unknown = notice_on(w, "n:unknown")
    w.channel.crash_after_accept_next()
    w.outbox.dispatch(w.ctx, unknown, w.channel, w.clock.now())

    refused = notice_on(w, "n:refused")
    w.channel.refuse_next()
    w.outbox.dispatch(w.ctx, refused, w.channel, w.clock.now())

    dispatching = notice_on(w, "n:inflight")
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, dispatching, DiesBeforeProviderChannel(w), w.clock.now())

    states = {a: action_state(w.store, a) for a in (confirmed, unknown, refused, dispatching)}
    assert states == {
        confirmed: "confirmed",
        unknown: "unknown",
        refused: "known_not_sent",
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


def test_the_claim_refuses_known_not_sent_when_the_generation_moved(w: World) -> None:
    action_id = approved_move_on(w)
    drop_trigger(w)
    set_state(w, CALENDAR_CONN, ConnectionState.PAUSED)
    set_state(w, CALENDAR_CONN, ConnectionState.ACTIVE)  # active again, but another generation

    with pytest.raises(PaError) as caught:
        w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert w.calendar.moves == 0 and attempts(w, action_id) == 0


def test_a_retry_after_known_not_sent_is_refused_for_an_inactive_connection(w: World) -> None:
    notice = notice_on(w)
    w.channel.refuse_next()
    w.outbox.dispatch(w.ctx, notice, w.channel, w.clock.now())
    assert action_state(w.store, notice) == "known_not_sent"
    set_state(w, CONTROL_CONN, ConnectionState.PAUSED)

    with pytest.raises(PaError) as caught:
        w.outbox.retry_known_not_sent(w.ctx, notice, w.channel, w.clock.now())

    assert caught.value.category is ErrorCategory.KNOWN_NOT_SENT
    assert attempts(w, notice) == 1 and w.channel.log == []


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


def test_an_action_without_a_target_is_not_blocked_by_a_held_calendar_connection(
    w: World,
) -> None:
    w.store.recovery.enter(RecoveryReason.RESTORE, w.clock.now())
    action_id = approved_move_on(w, None)
    now = w.clock.now()
    w.store.recovery.release(cli_ctx(), HoldScope.OBLIGATION, w.obligation_id, now)
    w.store.recovery.release(cli_ctx(), HoldScope.CONNECTION, SOURCE_CONN, now)

    assert w.outbox.dispatch(w.ctx, action_id, w.calendar, w.clock.now()).outcome is (
        DispatchOutcome.CONFIRMED
    )


# --- the schema ----------------------------------------------------------------------------------


def insert_clone(w: World, source: ActionId, **columns: str | int) -> None:
    """Copy one action row under a new ID, overriding columns (direct SQL, as a bug would)."""
    overrides: dict[str, str | int] = {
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
    base = approved_move_on(w, None)

    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(w, base, target_connection_id=CALENDAR_CONN)  # no generation
    with pytest.raises(sqlite3.IntegrityError):
        insert_clone(w, base, target_connection_generation=1)  # no connection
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
