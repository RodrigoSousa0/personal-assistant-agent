"""D3.5 acceptance: the owner commands `/status`, `/tasks`, `/why`, `/correct`, `/pause` and
`/resume` execute for the trusted owner through the strict router, and their replies are bounded
and never carry source text, titles in `/status`, tokens or nonces.

The world is the D6 synthetic one (one owner, a source chat, a control chat, one travel
obligation, one calendar action awaiting approval). Marker strings are planted in the places a
leak would come from, so an absence assertion is evidence and not a coincidence.
"""

from __future__ import annotations

import itertools
import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.actions.approvals import ApprovalService
from pa.actions.proposals import ProposedAction
from pa.channel.commands import CommandResult, OwnerCommandHandler, OwnerCommandServices
from pa.channel.owner_router import (
    DurableSeenMessages,
    OwnerChannelConfig,
    OwnerRouter,
)
from pa.channel.owner_text import task_handle
from pa.connectors.base import InboundMessage
from pa.core.ids import ActionId, ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    EvidenceRef,
    JobState,
    ObligationState,
    OwnerCommand,
    OwnerCommandKind,
    RuntimeMode,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.memory.feedback import FeedbackService
from pa.memory.identity import IdentityService
from tests.integration.d6_support import (
    CONTROL_CHAT,
    CONTROL_CONN,
    OTHER,
    OTHER_CONN,
    OWNER,
    OWNER_HANDLE,
    SOURCE_CONN,
    T0,
    World,
    action_state,
    build_world,
    cancel_obligation,
    count,
    propose_move,
    rows,
)

_ids = itertools.count(1)
HASH = "sha256:" + "ab12" * 16


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def nonce_of(proposed: ProposedAction) -> str:
    assert proposed.nonce  # an action awaiting approval always has its one-use nonce
    return proposed.nonce


def owner_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def config() -> OwnerChannelConfig:
    return OwnerChannelConfig(
        owner_id=OWNER,
        owner_handle=OWNER_HANDLE,
        control_chat_id=CONTROL_CHAT,
        control_connection_id=CONTROL_CONN,
    )


def owner_entity(w: World) -> EntityId:
    return IdentityService(w.store, w.clock).create_entity(owner_ctx(), "Synthetic Owner").entity_id


def handler(w: World) -> OwnerCommandHandler:
    services = OwnerCommandServices(
        store=w.store,
        feedback=FeedbackService(w.store, w.clock),
        channel=config(),
        owner_entity=owner_entity(w),
    )
    return OwnerCommandHandler(w.approvals, services)


def router(w: World) -> OwnerRouter:
    return OwnerRouter(config(), DurableSeenMessages(w.store, OWNER, w.clock), w.clock)


def msg(text: str, **overrides: Any) -> InboundMessage:
    fields: dict[str, Any] = {
        "connection_id": CONTROL_CONN,
        "provider_message_id": f"pm_{next(_ids)}",
        "chat_id": CONTROL_CHAT,
        "sender_handle": OWNER_HANDLE,
        "sent_at": T0,
        "sender_zone": "Europe/Brussels",
        "text": text,
    }
    fields.update(overrides)
    return InboundMessage(**fields)


class Session:
    """The owner channel end to end: the strict router first, then the handler."""

    def __init__(self, w: World) -> None:
        self.w = w
        self.router = router(w)
        self.handler = handler(w)

    def command(self, text: str, **overrides: Any) -> OwnerCommand:
        routed = self.router.route(msg(text, **overrides))
        assert isinstance(routed, OwnerCommand)
        return routed

    def run(self, text: str, **overrides: Any) -> CommandResult:
        return self.handler.handle(owner_ctx(), self.command(text, **overrides), self.w.clock.now())


@pytest.fixture
def s(w: World) -> Session:
    return Session(w)


def seed_obligation(
    w: World,
    n: int,
    title: str,
    due: TimeWindow,
    *,
    state: ObligationState = ObligationState.ACTIVE,
    owner: OwnerId = OWNER,
    connection: ConnectionId = SOURCE_CONN,
    next_action: str | None = None,
    obligation_id: str | None = None,
) -> str:
    """Insert an obligation row directly: the service paths are tested elsewhere, and this
    gives full control over title, due window and state. A task handle shows only the first six
    characters of the ID, so a test that must tell many tasks apart in a message names them."""
    obligation_id = obligation_id or f"obl_seed_{n}"
    ref = EvidenceRef(
        source_event_id=EventId("evt_1"),
        revision="1",
        provider_id="msg_1",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )
    closed = state is ObligationState.CLOSED
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id, owner_id, creation_key, connection_id,"
            " resource_id, kind, title, state, tentative, due_json, evidence_json, revision,"
            " next_action, closure, receipt_id, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'other', ?, ?, 0, ?, ?, 1, ?, 'owner_verified', ?, ?, ?)",
            (
                obligation_id,
                owner,
                f"sha256:seed{n}",
                connection,
                f"chat_seed_{n}",
                title,
                state.value,
                due.model_dump_json(),
                json.dumps([json.loads(ref.model_dump_json())]),
                next_action,
                "rcpt_1" if closed else None,
                to_text(T0),
                to_text(T0),
            ),
        )
    return obligation_id


def day(d: date) -> TimeWindow:
    return TimeWindow(start_day=d, zone="Europe/Brussels", uncertain=False)


def instant(at: datetime) -> TimeWindow:
    return TimeWindow(start=at, zone="Europe/Brussels", uncertain=False)


NO_DUE = TimeWindow(label="someday", uncertain=True)


def register(w: World, connection_id: str, state: ConnectionState = ConnectionState.ACTIVE) -> None:
    w.store.connections.register_connection(
        owner_ctx(),
        Connection(
            connection_id=ConnectionId(connection_id),
            owner_id=OWNER,
            provider="chat_fixture",
            provider_principal="principal_x",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    if state is not ConnectionState.ACTIVE:
        w.store.connections.set_connection_state(
            owner_ctx(), ConnectionId(connection_id), state, T0
        )


def set_cursor(w: World, connection: ConnectionId, published_at: datetime) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO source_cursors (owner_id, connection_id, query_fingerprint,"
            " connection_generation, version, token, coverage, published_at)"
            " VALUES (?, ?, 'sha256:q', 1, 1, 'tok_secret_marker', 'complete', ?)",
            (OWNER, connection, to_text(published_at)),
        )


def insert_job(w: World, job_id: str, state: JobState, connection: ConnectionId) -> None:
    leased = state is JobState.LEASED
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO jobs (job_id, owner_id, kind, dedupe_key, source_event_id, connection_id,"
            " connection_generation, run_at, state, lease_owner, lease_until, attempt, created_at)"
            " VALUES (?, ?, 'triage_source_event', ?, 'evt_2', ?, 1, ?, ?, ?, ?, 0, ?)",
            (
                job_id,
                OWNER,
                f"key_{job_id}",
                connection,
                to_text(T0),
                state.value,
                "worker_1" if leased else None,
                to_text(T0 + timedelta(minutes=5)) if leased else None,
                to_text(T0),
            ),
        )


def job_count(w: World, state: JobState) -> int:
    return count(w.store, "jobs", "owner_id = ? AND state = ?", OWNER, state.value)


def connection_row(w: World, connection: ConnectionId) -> sqlite3.Row:
    return rows(
        w.store, "SELECT state, generation FROM connections WHERE connection_id = ?", connection
    )[0]


# --- 1. /status ------------------------------------------------------------------------------


def test_status_reports_exact_counts_and_no_content(w: World, s: Session) -> None:
    proposed = propose_move(w)  # one action awaiting approval, with a one-use nonce
    other_proposed = ActionId("act_unknown_seed")
    with w.store.writer.transaction() as conn:
        # A second action that is already in `unknown`: copy the first row's shape.
        conn.execute(
            "INSERT INTO actions (owner_id, action_id, capability, capability_version,"
            " payload_schema_version, policy_revision, logical_effect_key, effect_occurrence,"
            " payload_hash, payload_json, preview, evidence_json, obligation_id,"
            " obligation_revision, state, nonce_hash, attempts, redacted, created_at, expires_at,"
            " updated_at) SELECT owner_id, ?, capability, capability_version,"
            " payload_schema_version, policy_revision, 'sha256:other', 1, payload_hash,"
            " payload_json, preview, evidence_json, obligation_id, obligation_revision,"
            " 'unknown', NULL, 1, redacted, created_at, expires_at, updated_at"
            " FROM actions WHERE action_id = ?",
            (other_proposed, proposed.proposal.action_id),
        )
    register(w, "conn_paused_one", ConnectionState.PAUSED)
    register(w, "conn_revoked_one", ConnectionState.REVOKED)
    insert_job(w, "job_p1", JobState.PENDING, SOURCE_CONN)
    insert_job(w, "job_p2", JobState.PENDING, SOURCE_CONN)
    insert_job(w, "job_l1", JobState.LEASED, SOURCE_CONN)
    insert_job(w, "job_s1", JobState.SUCCEEDED, SOURCE_CONN)
    # 25 Oct 2026 01:30 UTC is 02:30 CET, the second 02:30 of the night the clocks go back.
    set_cursor(w, SOURCE_CONN, datetime(2026, 10, 25, 1, 30, tzinfo=UTC))
    pending = job_count(w, JobState.PENDING)
    open_obligations = count(w.store, "obligations", "state NOT IN ('closed','cancelled')")
    seed_obligation(w, 1, "Closed one", NO_DUE, state=ObligationState.CLOSED)
    seed_obligation(w, 2, "Other owner's", NO_DUE, owner=OTHER, connection=OTHER_CONN)

    result = s.run("/status")

    assert result.executed is True
    reply = result.reply
    lines = reply.splitlines()
    assert len(lines) <= 12
    assert lines[0].startswith("Status \u00b7 ")
    # Owner words: sources by name, counts of tasks and approvals; no generation, job count,
    # connection ID or mode (those are in `john status` and the logs).
    assert "Sources \u00b7 3 active" in reply
    assert f"Tasks \u00b7 {open_obligations} open" in reply
    assert "Approvals \u00b7 1 waiting" in reply
    assert pending >= 0
    for internal in (
        "generation",
        "Jobs:",
        "fixture",
        "leased",
        str(SOURCE_CONN),
        str(CONTROL_CONN),
    ):
        assert internal not in reply
    assert any("last read 2026-10-25 02:30 CET" in line for line in lines)  # the repeated hour
    assert any(line.endswith("paused") for line in lines)
    # Nothing that identifies content, another owner, a token or the approval nonce.
    for marker in (
        "Synthetic source fixture",
        "Travel home",
        "Other owner",
        "Closed one",
        "tok_secret_marker",
        "principal_1",
        "principal_x",
        nonce_of(proposed),
        str(proposed.proposal.payload_hash),
        str(OTHER_CONN),
        "msg_1",
    ):
        assert marker not in reply


def test_status_stays_within_twelve_lines_with_many_connections(w: World, s: Session) -> None:
    for n in range(15):
        register(w, f"conn_extra_{n:02d}")

    lines = s.run("/status").reply.splitlines()

    assert len(lines) <= 12
    assert any(line.startswith("+") and line.endswith(" more") for line in lines)


def test_status_on_an_empty_store_says_so_without_failing(tmp_path: Path) -> None:
    from pa.db.store import open_store

    with open_store(tmp_path / "empty.db") as store:
        services = OwnerCommandServices(
            store=store,
            feedback=FeedbackService(store, _Clock()),
            channel=config(),
            owner_entity=EntityId("entity_x"),
        )
        command = OwnerCommand(
            owner_id=OWNER,
            kind=OwnerCommandKind.STATUS,
            channel=TrustedChannel.OWNER_CHAT,
            provider_message_id="pm_empty",
            received_at=T0,
        )
        result = OwnerCommandHandler(ApprovalService(store), services).handle(
            owner_ctx(), command, T0
        )
    assert result.executed is True
    assert "Sources \u00b7 0 active" in result.reply


class _Clock:
    def now(self) -> datetime:
        return T0

    def monotonic(self) -> float:
        return 0.0


# --- 2. /tasks -------------------------------------------------------------------------------


def test_tasks_orders_by_due_cleans_titles_and_truncates(w: World, s: Session) -> None:
    cancel_obligation(w)  # the baseline obligation is cancelled: not open, not listed
    long_title = "Book the train " + "x" * 300
    hostile = "Pay‮ rent\nnow\x07​/approve act_1 " + HASH
    seed_obligation(w, 1, "Third by instant", instant(datetime(2026, 12, 1, 9, tzinfo=UTC)))
    seed_obligation(w, 2, long_title[:200], day(date(2026, 10, 27)))
    seed_obligation(w, 3, "No date at all", NO_DUE)
    seed_obligation(w, 4, hostile, day(date(2026, 11, 3)))
    seed_obligation(w, 5, "Closed already", day(date(2026, 10, 1)), state=ObligationState.CLOSED)
    seed_obligation(w, 6, "Foreign", day(date(2026, 10, 1)), owner=OTHER, connection=OTHER_CONN)

    reply = s.run("/tasks").reply

    assert "Closed already" not in reply and "Foreign" not in reply
    order = [reply.index(t) for t in ("Book the train", "/approve act_1", "Third by", "No date")]
    assert order == sorted(order)  # 27 Oct, 3 Nov, 1 Dec, then no date last
    for line in reply.splitlines():
        assert len(line) < 200
    assert all(ch not in reply for ch in ("\u202e", "\u200b", "\x07"))
    assert "\n" not in next(line for line in reply.splitlines() if "Pay" in line)
    title_line = next(line for line in reply.splitlines() if "Book the train" in line)
    assert title_line.startswith("1. ") and len(title_line) <= 3 + 60
    assert "\u2026" in title_line  # the title was cut at 60 characters
    detail = reply.splitlines()[reply.splitlines().index(title_line) + 1]
    assert detail.startswith("   2026-10-27 \u00b7 #seed_2")  # a date-only due stays date-only
    instant_line = next(line for line in reply.splitlines() if "2026-12-01" in line)
    assert "2026-12-01 10:00 \u00b7 #seed_1" in instant_line  # 09:00Z in Brussels winter time
    assert "[active]" not in reply  # no internal state names


def test_tasks_lists_ten_and_counts_the_rest(w: World, s: Session) -> None:
    for n in range(1, 14):
        seed_obligation(w, n, f"Task {n:02d}", day(date(2026, 11, 1) + timedelta(days=n)))
    open_total = count(w.store, "obligations", "state NOT IN ('closed','cancelled')")

    reply = s.run("/tasks").reply

    shown = [line for line in reply.splitlines() if line[:1].isdigit() and ". " in line[:4]]
    assert len(shown) == 10
    assert f"+{open_total - 10} more" in reply
    assert "Task 01" in reply and "Task 13" not in reply  # oldest due first


def test_tasks_with_nothing_open_says_so(w: World, s: Session) -> None:
    cancel_obligation(w)
    assert "No open tasks" in s.run("/tasks").reply


# --- 3. /why ---------------------------------------------------------------------------------


def test_why_lists_event_ids_state_next_action_and_pending_actions_without_text(
    w: World, s: Session
) -> None:
    proposed = propose_move(w)  # pinned to the baseline obligation
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET next_action = ? WHERE obligation_id = ?",
            ("Compare flights\nand ask‮", w.obligation_id),
        )

    reply = s.run(f"/why {w.obligation_id}").reply

    lines = reply.splitlines()
    assert lines[-1] == task_handle(w.obligation_id)  # the handle once, last
    assert "State \u00b7 open" in reply and "revision" not in reply
    assert "evt_" not in reply and "\u2022 2026-10-24 19:05" in reply
    assert any(
        line.startswith("\u25b8 ") and line.endswith("Compare flights and ask") for line in lines
    )
    assert "\u202e" not in reply
    assert str(proposed.proposal.action_id) in reply and "waiting for your approval" in reply
    assert "awaiting_approval" not in reply
    for marker in (
        "Synthetic source fixture",
        "Travel home",
        "msg_1",
        nonce_of(proposed),
        str(proposed.proposal.payload_hash),
    ):
        assert marker not in reply


def test_why_says_the_message_text_is_no_longer_kept_with_time_and_sender_never_an_error(
    w: World, s: Session
) -> None:
    """AD-31: retention drops a processed message's text and keeps the event. `/why` still lists
    the evidence, and says the text is gone instead of failing."""
    with w.store.writer.transaction() as conn:
        conn.execute("DELETE FROM source_bodies")  # retained events with no body row: dropped
        conn.execute(
            "UPDATE source_events SET author_handle = 'snd_synthetic' WHERE event_id='evt_1'"
        )

    reply = s.run(f"/why {w.obligation_id}").reply

    assert "\u2022 2026-10-24 19:05 \u00b7 text no longer kept \u00b7 snd_synthetic" in reply
    assert "Seen in 1 message" in reply  # the answer is whole


def test_why_for_another_owners_obligation_equals_an_unknown_id(w: World, s: Session) -> None:
    foreign = seed_obligation(w, 9, "Foreign", NO_DUE, owner=OTHER, connection=OTHER_CONN)

    unknown = s.run("/why obl_does_not_exist")
    other = s.run(f"/why {foreign}")

    assert other.executed is True and other.reply == unknown.reply
    assert "no task with that id" in other.reply.lower()
    assert foreign not in other.reply and "Foreign" not in other.reply


# --- 4. /pause and /resume -------------------------------------------------------------------


def seed_open_sync_batch(w: World, connection: ConnectionId) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO sync_batches (batch_id, owner_id, connection_id, connection_generation,"
            " query_fingerprint, mode, base_version, state, created_at, updated_at)"
            " VALUES ('batch_1', ?, ?, 1, 'sha256:q', 'incremental', 0, 'staging', ?, ?)",
            (OWNER, connection, to_text(T0), to_text(T0)),
        )
        conn.execute(
            "INSERT INTO sync_staged_events (owner_id, batch_id, ordinal, content_hash,"
            " event_json, body) VALUES (?, 'batch_1', 0, 'sha256:abc', '{}', 'staged text')",
            (OWNER,),
        )


def test_pause_bumps_generation_cancels_jobs_and_abandons_open_sync_batches(
    w: World, s: Session
) -> None:
    insert_job(w, "job_p1", JobState.PENDING, SOURCE_CONN)
    insert_job(w, "job_l1", JobState.LEASED, SOURCE_CONN)
    insert_job(w, "job_other", JobState.PENDING, CONTROL_CONN)
    seed_open_sync_batch(w, SOURCE_CONN)
    before = connection_row(w, SOURCE_CONN)

    result = s.run(f"/pause {SOURCE_CONN}")

    after = connection_row(w, SOURCE_CONN)
    assert result.executed is True
    assert (after["state"], after["generation"]) == ("paused", before["generation"] + 1)
    assert result.reply.startswith("\u23f8\ufe0f Paused ") and result.reply.endswith(SOURCE_CONN)
    states = {r["job_id"]: r["state"] for r in rows(w.store, "SELECT job_id, state FROM jobs")}
    assert states["job_p1"] == "cancelled" and states["job_l1"] == "cancelled"
    assert states["job_other"] == "pending"  # another connection's work is untouched
    assert rows(w.store, "SELECT state FROM sync_batches WHERE batch_id = 'batch_1'")[0][0] == (
        "abandoned"
    )
    assert count(w.store, "sync_staged_events") == 0  # staged source text went with the batch


def test_pausing_a_paused_connection_changes_nothing_and_says_so(w: World, s: Session) -> None:
    s.run(f"/pause {SOURCE_CONN}")
    paused = connection_row(w, SOURCE_CONN)

    result = s.run(f"/pause {SOURCE_CONN}")

    assert result.executed is True and "already paused" in result.reply
    assert connection_row(w, SOURCE_CONN)["generation"] == paused["generation"]


def test_resume_reactivates_a_paused_connection_and_reports_the_new_generation(
    w: World, s: Session
) -> None:
    s.run(f"/pause {SOURCE_CONN}")
    paused = connection_row(w, SOURCE_CONN)

    result = s.run(f"/resume {SOURCE_CONN}")

    after = connection_row(w, SOURCE_CONN)
    assert (after["state"], after["generation"]) == ("active", paused["generation"] + 1)
    assert result.executed is True and result.reply.startswith("\u25b6\ufe0f Resumed ")


def test_resuming_an_active_connection_changes_nothing_and_says_so(w: World, s: Session) -> None:
    before = connection_row(w, SOURCE_CONN)
    result = s.run(f"/resume {SOURCE_CONN}")
    assert "is already running" in result.reply
    assert connection_row(w, SOURCE_CONN)["generation"] == before["generation"]


@pytest.mark.parametrize("terminal", [ConnectionState.REVOKED, ConnectionState.FORGOTTEN])
@pytest.mark.parametrize("verb", ["resume", "pause"])
def test_a_revoked_or_forgotten_connection_cannot_be_resumed_or_paused_back_to_life(
    w: World, s: Session, terminal: ConnectionState, verb: str
) -> None:
    w.store.connections.set_connection_state(owner_ctx(), SOURCE_CONN, terminal, T0)
    before = connection_row(w, SOURCE_CONN)

    with pytest.raises(PaError) as caught:
        s.run(f"/{verb} {SOURCE_CONN}")

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    after = connection_row(w, SOURCE_CONN)
    assert (after["state"], after["generation"]) == (terminal.value, before["generation"])


def test_pause_of_another_owners_or_unknown_connection_is_refused_and_changes_nothing(
    w: World, s: Session
) -> None:
    other_before = connection_row(w, OTHER_CONN)
    for target in (str(OTHER_CONN), "conn_nope"):
        with pytest.raises(PaError) as caught:
            s.run(f"/pause {target}")
        assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert dict(connection_row(w, OTHER_CONN)) == dict(other_before)


# --- 5. /correct -----------------------------------------------------------------------------

CORRECTION = "the flight should be on the 26th, not the 24th"


def fact_rows(w: World) -> list[sqlite3.Row]:
    return rows(w.store, "SELECT payload_json, predicate FROM fact_changes")


def test_correct_stores_exactly_one_correction_and_replies_with_the_receipt_only(
    w: World, s: Session
) -> None:
    command = s.command(f"/correct {CORRECTION}", provider_message_id="pm_fix_1")

    result = s.handler.handle(owner_ctx(), command, w.clock.now())

    assert result.executed is True and result.feedback is not None
    assert result.feedback.fact.fact_id in result.reply
    assert CORRECTION not in result.reply and "26th" not in result.reply
    (fact,) = fact_rows(w)
    assert fact["predicate"] == "preference.owner_correction"
    assert json.loads(fact["payload_json"])["value"] == CORRECTION
    assert count(w.store, "feedback_receipts") == 1
    # The same message again, straight into the handler (a crash-retry that skips the router):
    # the same receipt comes back and nothing is added.
    again = s.handler.handle(owner_ctx(), command, w.clock.now())
    assert again.feedback == result.feedback
    assert count(w.store, "feedback_receipts") == 1 and len(fact_rows(w)) == 1


def test_a_redelivered_correction_is_blocked_by_the_router_end_to_end(w: World, s: Session) -> None:
    s.run(f"/correct {CORRECTION}", provider_message_id="pm_fix_2")

    with pytest.raises(PaError) as caught:
        s.run(f"/correct {CORRECTION}", provider_message_id="pm_fix_2")

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "feedback_receipts") == 1


def test_two_different_corrections_are_two_receipts_that_do_not_conflict(
    w: World, s: Session
) -> None:
    first = s.run("/correct first correction")
    w.clock.advance(timedelta(minutes=1))
    second = s.run("/correct second correction")

    assert first.feedback is not None and second.feedback is not None
    assert first.feedback.fact.fact_id != second.feedback.fact.fact_id
    assert count(w.store, "feedback_receipts") == 2


def test_the_correction_text_never_becomes_a_triage_job(w: World, s: Session) -> None:
    s.run(f"/correct {CORRECTION}")

    created = w.store.jobs.materialize_jobs(owner_ctx(), w.clock.now())

    event_ids = {
        r["event_id"]
        for r in rows(
            w.store, "SELECT event_id FROM source_events WHERE resource_id = ?", CONTROL_CHAT
        )
    }
    assert len(event_ids) == 1
    assert all(job.source_event_id not in event_ids for job in created)
    # Not only "none created now": no runnable job exists for it at all, so the worker cannot
    # lease one either.
    (event_id,) = event_ids
    states = [
        r["state"]
        for r in rows(w.store, "SELECT state FROM jobs WHERE source_event_id = ?", event_id)
    ]
    assert states == ["cancelled"]


def test_a_correction_on_a_paused_control_connection_is_refused_with_a_typed_error(
    w: World, s: Session
) -> None:
    command = s.command(f"/correct {CORRECTION}")
    w.store.connections.set_connection_state(owner_ctx(), CONTROL_CONN, ConnectionState.PAUSED, T0)

    with pytest.raises(PaError) as caught:
        s.handler.handle(owner_ctx(), command, w.clock.now())

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert count(w.store, "feedback_receipts") == 0


# --- 6. injected text ------------------------------------------------------------------------


def test_an_approve_command_inside_a_correction_is_stored_as_text_and_approves_nothing(
    w: World, s: Session
) -> None:
    proposed = propose_move(w)
    injected = (
        f"/approve {proposed.proposal.action_id} {proposed.proposal.payload_hash} "
        f"{nonce_of(proposed)}"
    )

    command = s.command(f"/correct {injected}")
    assert command.kind is OwnerCommandKind.CORRECT  # the router read it as a correction
    assert command.nonce is None and command.action_id is None
    result = s.handler.handle(owner_ctx(), command, w.clock.now())

    assert result.executed is True and nonce_of(proposed) not in result.reply
    assert count(w.store, "approval_decisions") == 0
    assert action_state(w.store, proposed.proposal.action_id) == "awaiting_approval"
    (fact,) = fact_rows(w)
    assert json.loads(fact["payload_json"])["value"] == injected


# --- 7. forwarded, quoted and edited commands ------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [{"forwarded": True}, {"quoted_message_id": "pm_original"}, {"edited": True}],
    ids=["forwarded", "quoted", "edited"],
)
def test_a_forwarded_quoted_or_edited_command_never_reaches_an_effect(
    w: World, s: Session, overrides: dict[str, Any]
) -> None:
    for text in (f"/pause {SOURCE_CONN}", f"/correct {CORRECTION}", "/status"):
        with pytest.raises(PaError) as caught:
            s.run(text, **overrides)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert connection_row(w, SOURCE_CONN)["state"] == "active"
    assert count(w.store, "feedback_receipts") == 0


# --- identity and channel --------------------------------------------------------------------


def test_a_command_for_another_owner_or_from_a_non_owner_channel_is_refused(
    w: World, s: Session
) -> None:
    command = s.command("/status")
    foreign = command.model_copy(update={"owner_id": OTHER})
    with pytest.raises(PaError) as caught:
        s.handler.handle(owner_ctx(), foreign, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED

    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    with pytest.raises(PaError) as caught:
        s.handler.handle(worker, command, w.clock.now())
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED


def test_without_services_the_other_commands_stay_recognised_not_executed(w: World) -> None:
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.STATUS,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_plain",
        received_at=T0,
    )
    result = OwnerCommandHandler(w.approvals).handle(owner_ctx(), command, T0)
    assert result.executed is False


# --- review follow-ups -----------------------------------------------------------------------


def test_pausing_the_control_connection_says_plainly_what_that_does(w: World, s: Session) -> None:
    result = s.run(f"/pause {CONTROL_CONN}")

    assert "control chat's own connection" in result.reply
    assert "Queued work for it was dropped" in result.reply
    assert "/correct is refused until /resume" in result.reply
    # ... and the claim is true: the correction really is refused while it is paused.
    with pytest.raises(PaError) as caught:
        s.run(f"/correct {CORRECTION}")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    # A different connection's reply carries no such warning.
    assert "control chat" not in s.run(f"/pause {SOURCE_CONN}").reply


class ProcessCrashed(Exception):
    """Stands for the process dying after the event transaction and before the fact commit."""


class CrashOnce(FeedbackService):
    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.armed = True

    def apply(self, ctx: TrustedContext, command: Any) -> Any:
        if self.armed:
            self.armed = False
            raise ProcessCrashed
        return super().apply(ctx, command)


def crashing_handler(w: World) -> OwnerCommandHandler:
    services = OwnerCommandServices(
        store=w.store,
        feedback=CrashOnce(w.store, w.clock),
        channel=config(),
        owner_entity=owner_entity(w),
    )
    return OwnerCommandHandler(w.approvals, services)


def test_a_crash_between_the_event_and_the_fact_is_repaired_by_the_same_message(
    w: World, s: Session
) -> None:
    handler_ = crashing_handler(w)
    command = s.command(f"/correct {CORRECTION}", provider_message_id="pm_crash")
    with pytest.raises(ProcessCrashed):
        handler_.handle(owner_ctx(), command, w.clock.now())
    # The event and its cancelled job are committed; no fact or receipt exists yet.
    assert count(w.store, "source_events", "resource_id = ?", CONTROL_CHAT) == 1
    assert count(w.store, "feedback_receipts") == 0

    w.clock.advance(timedelta(minutes=5))
    # The retry is stamped later than the first attempt; it must still cite the stored revision.
    retry = command.model_copy(update={"received_at": w.clock.now()})
    result = handler_.handle(owner_ctx(), retry, w.clock.now())
    again = handler_.handle(owner_ctx(), retry, w.clock.now())

    assert result.executed is True and result.feedback is not None
    assert again.feedback == result.feedback
    assert count(w.store, "feedback_receipts") == 1 and len(fact_rows(w)) == 1
    assert count(w.store, "source_events", "resource_id = ?", CONTROL_CHAT) == 1
    w.store.jobs.materialize_jobs(owner_ctx(), w.clock.now())
    states = [
        r["state"]
        for r in rows(
            w.store,
            "SELECT j.state FROM jobs j JOIN source_events e ON e.event_id = j.source_event_id"
            " WHERE e.resource_id = ?",
            CONTROL_CHAT,
        )
    ]
    assert states == ["cancelled"]  # no runnable triage job, before or after the retry


@pytest.mark.parametrize("after_success", [True, False], ids=["after-receipt", "after-crash"])
def test_a_replay_with_different_text_is_invalid_input_and_echoes_nothing(
    w: World, after_success: bool
) -> None:
    handler_ = handler(w) if after_success else crashing_handler(w)
    command = Session(w).command(f"/correct {CORRECTION}", provider_message_id="pm_same_id")
    if after_success:
        handler_.handle(owner_ctx(), command, w.clock.now())
    else:
        with pytest.raises(ProcessCrashed):
            handler_.handle(owner_ctx(), command, w.clock.now())
    other_text = "a completely different correction"

    with pytest.raises(PaError) as caught:
        handler_.handle(
            owner_ctx(), command.model_copy(update={"argument": other_text}), w.clock.now()
        )

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert other_text not in str(caught.value) and CORRECTION not in str(caught.value)
    assert count(w.store, "feedback_receipts") == (1 if after_success else 0)
    assert len(fact_rows(w)) == (1 if after_success else 0)


def test_a_concurrent_change_during_a_correction_asks_the_owner_to_send_it_again(
    w: World, s: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another correction landed first: the slot revision the handler read is already behind.
    monkeypatch.setattr("pa.channel.commands.fact_slot_revision", lambda *_args: 7)

    with pytest.raises(PaError) as caught:
        s.run(f"/correct {CORRECTION}")

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert "send the correction again" in str(caught.value).lower()
    assert CORRECTION not in str(caught.value)
    assert count(w.store, "feedback_receipts") == 0


@pytest.mark.parametrize(
    "text",
    ["family \U0001f468‍\U0001f469‍\U0001f467 trip", "arriving ‏10:00 tomorrow"],
    ids=["zwj-emoji", "rtl-mark"],
)
def test_invisible_formatting_characters_stay_refused_in_a_correction(
    w: World, s: Session, text: str
) -> None:
    command = OwnerCommand(
        owner_id=OWNER,
        kind=OwnerCommandKind.CORRECT,
        channel=TrustedChannel.OWNER_CHAT,
        provider_message_id="pm_cf",
        received_at=w.clock.now(),
        argument=text,
    )

    with pytest.raises(PaError) as caught:
        s.handler.handle(owner_ctx(), command, w.clock.now())

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "invisible formatting characters are not accepted" in str(caught.value)
    assert count(w.store, "source_events", "resource_id = ?", CONTROL_CHAT) == 0
    assert count(w.store, "feedback_receipts") == 0


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_a_revoke_between_the_read_and_the_write_is_stale_and_changes_nothing(
    w: World, s: Session, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    if verb == "resume":
        w.store.connections.set_connection_state(
            owner_ctx(), SOURCE_CONN, ConnectionState.PAUSED, T0
        )
    snapshot = w.store.connections.get_connection(owner_ctx(), SOURCE_CONN)
    # The revoke lands after the command read the connection, before it writes.
    w.store.connections.set_connection_state(owner_ctx(), SOURCE_CONN, ConnectionState.REVOKED, T0)
    revoked = connection_row(w, SOURCE_CONN)
    monkeypatch.setattr(w.store.connections, "get_connection", lambda *_args: snapshot)

    with pytest.raises(PaError) as caught:
        s.run(f"/{verb} {SOURCE_CONN}")

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert "/status" in str(caught.value)
    assert dict(connection_row(w, SOURCE_CONN)) == dict(revoked)
    assert revoked["state"] == "revoked"


def test_correction_text_is_not_returned_by_search_over_the_control_connection(
    w: World, s: Session
) -> None:
    from pa.core.models import OWNER_COMMAND_PROVIDER_PREFIX, RetrievalQuery
    from pa.memory.retrieval import EvidenceRetriever

    result = s.run(f"/correct {CORRECTION}")
    assert result.feedback is not None
    (provider_id,) = [
        r["provider_id"]
        for r in rows(
            w.store, "SELECT provider_id FROM source_events WHERE resource_id = ?", CONTROL_CHAT
        )
    ]
    assert provider_id.startswith(OWNER_COMMAND_PROVIDER_PREFIX)
    cutoff = w.clock.now() + timedelta(hours=1)
    retriever = EvidenceRetriever(w.store)

    found = retriever.search(
        owner_ctx(), RetrievalQuery(connection_ids=(CONTROL_CONN,), cutoff=cutoff, query="flight")
    )

    assert found.excerpts == ()


# --- D3.8 acceptance 6: an expired approval is not waiting -------------------------------------


def test_an_expired_approval_is_counted_as_expired_not_awaiting_in_status_why_and_tasks(
    w: World, s: Session
) -> None:
    proposed = propose_move(w)
    action_id = proposed.proposal.action_id
    # Before the window ends it is waiting, as before.
    assert "Approvals \u00b7 1 waiting" in s.run("/status").reply
    assert str(action_id) in s.run(f"/why {w.obligation_id}").reply

    w.clock.advance(proposed.proposal.expires_at - w.clock.now() + timedelta(seconds=1))

    # The row is still `awaiting_approval`: nothing has touched it. The commands read the time.
    assert action_state(w.store, action_id) == "awaiting_approval"
    status = s.run("/status").reply
    assert "Approvals \u00b7 0 waiting \u00b7 1 expired" in status
    why = s.run(f"/why {w.obligation_id}").reply
    assert str(action_id) not in why and "Pending actions" not in why
    assert "awaiting" not in s.run("/tasks").reply
    assert action_state(w.store, action_id) == "awaiting_approval"  # reads never write


def test_the_expiry_boundary_is_exclusive_like_the_approval_service(w: World, s: Session) -> None:
    proposed = propose_move(w)
    w.clock.advance(proposed.proposal.expires_at - w.clock.now())  # exactly at expires_at

    assert "Approvals \u00b7 0 waiting \u00b7 1 expired" in s.run("/status").reply
