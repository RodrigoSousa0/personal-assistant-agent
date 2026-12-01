"""D4.3 acceptance: create-or-link, transitions and derived reminders over a real database.

Each test names the brief's acceptance item it proves. No model is involved: commands are built
by code, as the triage slice will build them from a validated extraction.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash, stable_key
from pa.core.ids import ConnectionId, EventId, JobId, ObligationId, OwnerId
from pa.core.models import (
    CLOSURE_FOR_KIND,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    Job,
    JobKind,
    JobState,
    LinkAuthor,
    LinkIntent,
    LinkOutcome,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.jobs import JobRepository
from pa.db.obligations import ObligationRepository
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService

OWNER = OwnerId("owner_a")
OTHER = OwnerId("owner_b")
CONN = ConnectionId("conn_chat")
OTHER_CONN = ConnectionId("conn_other")
FAMILY = "chat_family"
WORK = "chat_work"
# 24 Oct 2026 19:05 in Brussels (CEST): the evening before the clocks go back.
T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)
FIRST_DIGEST = datetime(2026, 10, 25, 7, 0, tzinfo=UTC)  # 25 Oct 08:00 CET


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db")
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
    opened.close()


@pytest.fixture
def service(store: Store) -> ObligationService:
    return ObligationService(store)


def add_window(
    store: Store,
    window_id: str,
    *,
    owner: OwnerId = OWNER,
    chat: str = FAMILY,
) -> str:
    conn_id = CONN if owner == OWNER else OTHER_CONN
    for n in (1, 2, 3):
        ref = source_evidence(n, owner, chat)
        body = f"Synthetic source fixture number {n}"
        store.events.record_source_event(
            ctx(owner),
            SourceEvent(
                event_id=ref.source_event_id,
                owner_id=owner,
                connection_id=conn_id,
                connection_generation=1,
                provider_id=ref.provider_id,
                revision=ref.revision,
                revision_authority=RevisionAuthority.PROVIDER_ORDERED,
                event_kind=EventKind.MESSAGE,
                provider_principal="principal_1",
                resource_id=chat,
                anchor=TemporalAnchor(
                    precision=TemporalPrecision.INSTANT,
                    provenance=AnchorProvenance.CONVENTION,
                    at=T0,
                    zone="Europe/Brussels",
                ),
                observed_at=T0,
                content_hash=content_hash(body),
            ),
            body,
        )
    with store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window_id, owner, conn_id, chat, _t(T0), _t(T0), _t(T0)),
        )
    return window_id


def _t(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def evidence(n: int, start: int = 0, end: int = 5) -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(f"evt_{n}"),
        revision="1",
        provider_id=f"msg_{n}",
        span_start=start,
        span_end=end,
        observed_at=T0,
    )


def source_evidence(n: int, owner: OwnerId, chat: str) -> EvidenceRef:
    ref = evidence(n)
    if owner == OWNER and chat == FAMILY:
        return ref
    suffix = f"{owner}_{chat}_{n}"
    return ref.model_copy(
        update={"source_event_id": EventId(f"evt_{suffix}"), "provider_id": f"msg_{suffix}"}
    )


def cmd(
    window_id: str,
    *,
    owner: OwnerId = OWNER,
    chat: str = FAMILY,
    intent: LinkIntent = LinkIntent.UPSERT,
    when: str | None = "natal",
    state: ObligationState = ObligationState.ACTIVE,
    kind: ObligationKind = ObligationKind.TRAVEL,
    tentative: bool = True,
    refs: tuple[EvidenceRef, ...] | None = None,
    at: datetime = T0,
    author: LinkAuthor = LinkAuthor.OTHERS,
) -> ObligationLinkCommand:
    return ObligationLinkCommand(
        owner_id=owner,
        connection_id=CONN if owner == OWNER else OTHER_CONN,
        resource_id=chat,
        window_id=window_id,
        intent=intent,
        kind=kind,
        state=state,
        tentative=tentative,
        title="Travel home for Christmas",
        due=TimeWindow(label="Natal", uncertain=True),
        when_key=None if when is None else normalise_when(when),
        evidence=refs if refs is not None else (source_evidence(1, owner, chat),),
        requested_at=at,
        author=author,
    )


def rows(store: Store, sql: str, *args: Any) -> list[sqlite3.Row]:
    with store.db.reader() as conn:
        return conn.execute(sql, args).fetchall()


def counts(store: Store) -> tuple[int, int, int, int]:
    def count(table: str) -> int:
        return rows(store, f"SELECT COUNT(*) FROM {table}")[0][0]  # noqa: S608 - fixed names

    return (
        count("obligations"),
        count("obligation_events"),
        count("obligation_links"),
        count("jobs"),
    )


def reminders(store: Store, state: JobState | None = None) -> tuple[Job, ...]:
    return tuple(
        j
        for j in store.jobs.list_jobs(ctx())
        if j.kind is JobKind.OBLIGATION_REMINDER and (state is None or j.state is state)
    )


def seed(store: Store, service: ObligationService, window: str = "win_1") -> ObligationId:
    add_window(store, window)
    result = service.create_or_link(ctx(), cmd(window))
    assert result.obligation_id is not None
    return result.obligation_id


# --- 1. First upsert -----------------------------------------------------------------------------


def test_the_first_upsert_creates_one_evidenced_obligation_with_history_link_and_reminder(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    result = service.create_or_link(ctx(), cmd("win_1"))

    assert result.outcome is LinkOutcome.CREATED and result.revision == 1
    assert result.obligation_id is not None
    obligation = service.get_obligation(ctx(), result.obligation_id)
    assert obligation is not None
    assert obligation.state is ObligationState.ACTIVE and obligation.tentative is True
    assert obligation.kind is ObligationKind.TRAVEL
    assert obligation.closure is CLOSURE_FOR_KIND[ObligationKind.TRAVEL]
    assert obligation.closure.value == "booking_confirmation"
    assert obligation.title == "Travel home for Christmas"
    assert obligation.due == TimeWindow(label="Natal", uncertain=True)
    assert obligation.evidence == (evidence(1),)
    assert obligation.creation_key == cmd("win_1").creation_key
    assert obligation.created_at == obligation.updated_at == T0

    history = service.history(ctx(), obligation.obligation_id)
    assert [(h.revision, h.from_state, h.to_state, h.window_id) for h in history] == [
        (1, None, ObligationState.ACTIVE, "win_1")
    ]
    assert history[0].evidence == (evidence(1),)
    link = service.link_for_window(ctx(), "win_1")
    assert link is not None and link.outcome is LinkOutcome.CREATED
    assert (link.intent, link.obligation_id, link.revision) == (
        LinkIntent.UPSERT,
        obligation.obligation_id,
        1,
    )

    (reminder,) = reminders(store)
    assert reminder.state is JobState.PENDING
    assert reminder.run_at == FIRST_DIGEST  # 25 Oct 08:00 Brussels = 07:00Z
    assert (reminder.obligation_id, reminder.obligation_revision) == (
        obligation.obligation_id,
        1,
    )
    assert reminder.connection_id is None
    assert reminder.dedupe_key == stable_key(
        JobKind.OBLIGATION_REMINDER, OWNER, obligation.obligation_id, 1, FIRST_DIGEST
    )
    assert counts(store) == (1, 1, 1, 1)


# --- 2. Idempotent per window --------------------------------------------------------------------


def test_the_same_command_again_is_unchanged_and_writes_nothing(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    first = service.create_or_link(ctx(), cmd("win_1"))
    before = counts(store)
    snapshot = rows(store, "SELECT * FROM obligations")[0]["updated_at"]

    again = service.create_or_link(ctx(), cmd("win_1"))

    assert again.outcome is LinkOutcome.UNCHANGED
    assert (again.obligation_id, again.revision) == (first.obligation_id, 1)
    assert counts(store) == before
    assert rows(store, "SELECT * FROM obligations")[0]["updated_at"] == snapshot


def test_a_replayed_window_returns_the_current_revision_not_the_stored_one(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", refs=(evidence(2),)))

    replay = service.create_or_link(ctx(), cmd("win_1"))

    assert replay.outcome is LinkOutcome.UNCHANGED
    assert (replay.obligation_id, replay.revision) == (obligation_id, 2)


def test_a_replay_is_unchanged_even_if_the_command_now_says_something_else(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    before = counts(store)
    replay = service.create_or_link(ctx(), cmd("win_1", intent=LinkIntent.CANCEL, when="no natal"))
    assert replay.outcome is LinkOutcome.UNCHANGED
    assert counts(store) == before


# --- 3. Second window, same key ------------------------------------------------------------------


def test_a_second_window_with_the_same_key_links_appends_evidence_and_moves_the_reminder(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")

    result = service.create_or_link(
        ctx(), cmd("win_2", refs=(evidence(1), evidence(2)), at=T0 + timedelta(hours=1))
    )

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.LINKED,
        obligation_id,
        2,
    )
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None
    assert obligation.evidence == (evidence(1), evidence(2))  # evidence(1) not duplicated
    assert obligation.title == "Travel home for Christmas"
    assert obligation.updated_at == T0 + timedelta(hours=1)
    history = service.history(ctx(), obligation_id)
    assert [h.revision for h in history] == [1, 2]
    assert history[1].window_id == "win_2" and history[1].evidence == (evidence(2),)

    cancelled = reminders(store, JobState.CANCELLED)
    pending = reminders(store, JobState.PENDING)
    assert [j.obligation_revision for j in cancelled] == [1]
    assert [j.obligation_revision for j in pending] == [2]
    assert pending[0].run_at == FIRST_DIGEST
    assert counts(store) == (1, 2, 2, 2)


def test_a_second_window_with_nothing_new_is_unchanged_but_still_recorded(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")

    result = service.create_or_link(ctx(), cmd("win_2"))

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.UNCHANGED,
        obligation_id,
        1,
    )
    link = service.link_for_window(ctx(), "win_2")
    assert link is not None and link.outcome is LinkOutcome.UNCHANGED
    assert counts(store) == (1, 1, 2, 1)
    assert [j.state for j in reminders(store)] == [JobState.PENDING]


def test_a_link_from_a_window_processed_late_does_not_break_updated_at(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", refs=(evidence(2),), at=T0 - timedelta(hours=3)))
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.updated_at == T0 and obligation.revision == 2


# --- 4. Proposed first ---------------------------------------------------------------------------


def test_a_proposed_upsert_gets_no_reminder_and_a_later_active_upsert_activates_it(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    created = service.create_or_link(ctx(), cmd("win_1", state=ObligationState.PROPOSED))
    assert created.outcome is LinkOutcome.CREATED and created.obligation_id is not None
    obligation = service.get_obligation(ctx(), created.obligation_id)
    assert obligation is not None and obligation.state is ObligationState.PROPOSED
    assert reminders(store) == ()

    add_window(store, "win_2")
    linked = service.create_or_link(ctx(), cmd("win_2", refs=(evidence(2),)))

    assert (linked.outcome, linked.revision) == (LinkOutcome.LINKED, 2)
    obligation = service.get_obligation(ctx(), created.obligation_id)
    assert obligation is not None and obligation.state is ObligationState.ACTIVE
    history = service.history(ctx(), created.obligation_id)
    assert [(h.from_state, h.to_state) for h in history] == [
        (None, ObligationState.PROPOSED),
        (ObligationState.PROPOSED, ObligationState.ACTIVE),
    ]
    (reminder,) = reminders(store)
    assert (reminder.state, reminder.obligation_revision) == (JobState.PENDING, 2)


# --- 5. Cancel by key ----------------------------------------------------------------------------


def test_a_cancel_with_the_same_key_cancels_it_and_every_pending_or_leased_reminder(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    # A second pending reminder of the same revision and one already leased to a worker.
    with store.writer.transaction() as conn:
        JobRepository.insert_job(
            conn,
            Job(
                job_id=JobId("job_extra"),
                owner_id=OWNER,
                kind=JobKind.OBLIGATION_REMINDER,
                dedupe_key="extra-reminder",
                run_at=FIRST_DIGEST + timedelta(days=1),
                state=JobState.PENDING,
                obligation_id=obligation_id,
                obligation_revision=1,
                created_at=T0,
            ),
        )
    leased = store.jobs.lease_next(
        ctx(), "worker_1", FIRST_DIGEST + timedelta(hours=1), timedelta(minutes=5)
    )
    assert leased is not None and leased.state is JobState.LEASED
    add_window(store, "win_2")

    result = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, at=T0 + timedelta(minutes=5))
    )

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.CANCELLED,
        obligation_id,
        2,
    )
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.state is ObligationState.CANCELLED
    jobs = reminders(store)
    assert len(jobs) == 2 and all(j.state is JobState.CANCELLED for j in jobs)
    assert all(j.lease_owner is None and j.lease_until is None for j in jobs)
    assert reminders(store, JobState.PENDING) == ()
    assert reminders(store, JobState.LEASED) == ()


def far_cmd(window_id: str, days: int, *, state: ObligationState = ObligationState.ACTIVE) -> Any:
    """An upsert whose due is a certain day `days` after T0 (a flight booked weeks ahead)."""
    day = (T0 + timedelta(days=days)).date()
    return cmd(window_id, when="voo de natal", state=state).model_copy(
        update={"due": TimeWindow(start_day=day, zone="Europe/Brussels", uncertain=False)}
    )


def test_a_certain_due_40_days_away_gets_the_due_day_reminder_and_a_heads_up_7_days_before(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    result = service.create_or_link(ctx(), far_cmd("win_1", 40))
    assert result.obligation_id is not None

    # T0 is 24 Oct 2026; 40 days on is 3 Dec. The heads-up is 26 Nov 08:00 CET (07:00Z).
    pending = sorted(reminders(store, JobState.PENDING), key=lambda j: j.run_at)
    assert [j.run_at for j in pending] == [
        datetime(2026, 11, 26, 7, 0, tzinfo=UTC),
        datetime(2026, 12, 3, 7, 0, tzinfo=UTC),
    ]
    assert pending[1].run_at - pending[0].run_at == timedelta(days=7)
    assert {(j.obligation_id, j.obligation_revision) for j in pending} == {
        (result.obligation_id, 1)
    }
    assert len({j.dedupe_key for j in pending}) == 2


def test_a_certain_due_10_days_away_gets_only_the_due_day_reminder(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    service.create_or_link(ctx(), far_cmd("win_1", 10))

    (only,) = reminders(store)
    assert only.run_at == datetime(2026, 11, 3, 7, 0, tzinfo=UTC)


def test_an_uncertain_due_far_away_gets_no_heads_up(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    far = far_cmd("win_1", 90)
    uncertain = far.model_copy(update={"due": far.due.model_copy(update={"uncertain": True})})
    service.create_or_link(ctx(), uncertain)

    assert len(reminders(store)) == 1


def test_accepting_a_proposed_far_due_derives_both_reminders_and_a_cancel_removes_both(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    created = service.create_or_link(ctx(), far_cmd("win_1", 40, state=ObligationState.PROPOSED))
    assert created.obligation_id is not None
    assert reminders(store) == ()

    service.decide_proposed(
        ctx(), created.obligation_id, accept=True, expected_revision=1, now=T0 + timedelta(hours=1)
    )
    assert len(reminders(store, JobState.PENDING)) == 2

    add_window(store, "win_2")
    cancel = far_cmd("win_2", 40).model_copy(
        update={"intent": LinkIntent.CANCEL, "requested_at": T0 + timedelta(hours=2)}
    )
    service.create_or_link(ctx(), cancel)

    jobs = reminders(store)
    assert len(jobs) == 2 and all(j.state is JobState.CANCELLED for j in jobs)


def test_a_new_revision_replaces_both_reminders_with_two_for_the_new_revision(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    first = service.create_or_link(ctx(), far_cmd("win_1", 40))
    add_window(store, "win_2")
    moved = service.create_or_link(
        ctx(),
        far_cmd("win_2", 40).model_copy(
            update={"evidence": (evidence(1), evidence(2)), "requested_at": T0 + timedelta(hours=1)}
        ),
    )
    assert moved.outcome is LinkOutcome.LINKED and moved.obligation_id == first.obligation_id

    assert [j.obligation_revision for j in reminders(store, JobState.CANCELLED)] == [1, 1]
    pending = reminders(store, JobState.PENDING)
    assert [j.obligation_revision for j in pending] == [2, 2]
    assert len({j.run_at for j in pending}) == 2  # the heads-up and the due-day reminder


def test_a_cancel_leaves_finished_reminders_alone(store: Store, service: ObligationService) -> None:
    seed(store, service)
    now = FIRST_DIGEST + timedelta(hours=1)
    leased = store.jobs.lease_next(ctx(), "worker_1", now, timedelta(minutes=5))
    assert leased is not None
    store.jobs.complete(ctx(), leased.job_id, "worker_1", JobState.SUCCEEDED, now)
    add_window(store, "win_2")

    service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL))

    assert [j.state for j in reminders(store)] == [JobState.SUCCEEDED]


# --- 6. Cancel by the only open candidate --------------------------------------------------------


def test_a_cancel_quoting_no_natal_cancels_the_one_open_natal_obligation(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")

    result = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="no natal", author=LinkAuthor.OWNER)
    )

    assert (result.outcome, result.obligation_id) == (LinkOutcome.CANCELLED, obligation_id)
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.state is ObligationState.CANCELLED
    assert counts(store)[0] == 1  # a cancel never creates


# --- 7. Cancel with nothing open -----------------------------------------------------------------


def test_a_cancel_with_nothing_open_records_no_match_and_repeats_as_no_match(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")

    first = service.create_or_link(ctx(), cmd("win_1", intent=LinkIntent.CANCEL, when="no natal"))
    assert (first.outcome, first.obligation_id, first.revision) == (
        LinkOutcome.NO_MATCH,
        None,
        None,
    )
    link = service.link_for_window(ctx(), "win_1")
    assert link is not None and link.outcome is LinkOutcome.NO_MATCH and link.obligation_id is None
    assert counts(store) == (0, 0, 1, 0)

    again = service.create_or_link(ctx(), cmd("win_1", intent=LinkIntent.CANCEL, when="no natal"))
    assert again.outcome is LinkOutcome.NO_MATCH
    assert counts(store) == (0, 0, 1, 0)


# --- 8. Cancel with two candidates ---------------------------------------------------------------


def test_a_cancel_with_two_open_travel_obligations_is_ambiguous_and_changes_nothing(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", when="páscoa", refs=(evidence(2),)))
    add_window(store, "win_3")
    before = counts(store)
    states = rows(store, "SELECT obligation_id, state, revision FROM obligations ORDER BY 1")

    result = service.create_or_link(ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="no natal"))

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.AMBIGUOUS,
        None,
        None,
    )
    after = counts(store)
    assert after == (before[0], before[1], before[2] + 1, before[3])  # only the link row
    assert (
        rows(store, "SELECT obligation_id, state, revision FROM obligations ORDER BY 1") == states
    )
    assert len(reminders(store, JobState.PENDING)) == 2
    link = service.link_for_window(ctx(), "win_3")
    assert link is not None and link.outcome is LinkOutcome.AMBIGUOUS
    # Replaying the window gives the stored ambiguity back, not a fresh decision.
    assert (
        service.create_or_link(
            ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="no natal")
        ).outcome
        is LinkOutcome.AMBIGUOUS
    )


# --- 9. Reopen -----------------------------------------------------------------------------------


def test_an_upsert_after_cancellation_with_the_same_key_reopens_with_a_new_reminder(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL))
    add_window(store, "win_3")

    result = service.create_or_link(
        ctx(), cmd("win_3", refs=(evidence(3),), at=T0 + timedelta(days=2))
    )

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.REOPENED,
        obligation_id,
        3,
    )
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.state is ObligationState.ACTIVE
    assert obligation.evidence == (evidence(1), evidence(3))
    history = service.history(ctx(), obligation_id)
    assert [(h.revision, h.from_state, h.to_state) for h in history] == [
        (1, None, ObligationState.ACTIVE),
        (2, ObligationState.ACTIVE, ObligationState.CANCELLED),
        (3, ObligationState.CANCELLED, ObligationState.ACTIVE),
    ]
    (pending,) = reminders(store, JobState.PENDING)
    assert pending.obligation_revision == 3
    # Requested on 26 Oct 19:05 Brussels, so the next 08:00 is 27 Oct (CET, 07:00Z).
    assert pending.run_at == datetime(2026, 10, 27, 7, 0, tzinfo=UTC)
    assert len(reminders(store)) == 2  # revision 1 stays cancelled; revision 3 is new


# --- 10. No when_key -----------------------------------------------------------------------------


def test_an_upsert_without_a_when_key_links_the_single_open_candidate(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")

    result = service.create_or_link(ctx(), cmd("win_2", when=None, refs=(evidence(2),)))

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.LINKED,
        obligation_id,
        2,
    )
    assert counts(store)[0] == 1


def test_an_upsert_without_a_when_key_is_ambiguous_with_two_open_candidates(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", when="páscoa", refs=(evidence(2),)))
    add_window(store, "win_3")
    before = counts(store)

    result = service.create_or_link(ctx(), cmd("win_3", when=None, refs=(evidence(3),)))

    assert result.outcome is LinkOutcome.AMBIGUOUS and result.obligation_id is None
    assert counts(store) == (before[0], before[1], before[2] + 1, before[3])


def test_an_upsert_without_a_when_key_and_no_candidate_creates(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    result = service.create_or_link(ctx(), cmd("win_1", when=None))
    assert result.outcome is LinkOutcome.CREATED and result.revision == 1
    assert counts(store) == (1, 1, 1, 1)


def test_different_when_keys_in_one_chat_stay_separate_obligations(
    store: Store, service: ObligationService
) -> None:
    natal = seed(store, service)
    add_window(store, "win_2")
    pascoa = service.create_or_link(ctx(), cmd("win_2", when="páscoa", refs=(evidence(2),)))
    assert pascoa.outcome is LinkOutcome.CREATED and pascoa.obligation_id != natal
    assert len(service.list_obligations(ctx())) == 2


# --- 11. Owners and chats ------------------------------------------------------------------------


def test_the_same_when_key_in_another_chat_is_a_separate_obligation(
    store: Store, service: ObligationService
) -> None:
    family = seed(store, service)
    add_window(store, "win_2", chat=WORK)

    result = service.create_or_link(ctx(), cmd("win_2", chat=WORK))

    assert result.outcome is LinkOutcome.CREATED and result.obligation_id != family
    assert len(service.list_obligations(ctx())) == 2
    assert len(reminders(store, JobState.PENDING)) == 2


def test_a_cancel_in_one_chat_never_reaches_another_chats_obligation(
    store: Store, service: ObligationService
) -> None:
    family = seed(store, service)
    add_window(store, "win_2", chat=WORK)

    result = service.create_or_link(
        ctx(), cmd("win_2", chat=WORK, intent=LinkIntent.CANCEL, when="no natal")
    )

    assert result.outcome is LinkOutcome.NO_MATCH
    obligation = service.get_obligation(ctx(), family)
    assert obligation is not None and obligation.state is ObligationState.ACTIVE


def test_another_owners_obligations_are_invisible(store: Store, service: ObligationService) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_b", owner=OTHER)

    theirs = service.create_or_link(ctx(OTHER), cmd("win_b", owner=OTHER))

    assert theirs.outcome is LinkOutcome.CREATED and theirs.obligation_id != obligation_id
    assert service.get_obligation(ctx(OTHER), obligation_id) is None
    assert service.history(ctx(OTHER), obligation_id) == ()
    assert service.link_for_window(ctx(OTHER), "win_1") is None
    assert [o.obligation_id for o in service.list_obligations(ctx(OTHER))] == [theirs.obligation_id]
    assert [o.obligation_id for o in service.list_obligations(ctx())] == [obligation_id]


def test_a_command_for_another_owner_is_permission_denied_and_writes_nothing(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_b", owner=OTHER)
    before = counts(store)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(OWNER), cmd("win_b", owner=OTHER))

    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert counts(store) == before


# --- 12. Rollback --------------------------------------------------------------------------------


def _fail_insert(conn: sqlite3.Connection, job: Job) -> bool:
    raise RuntimeError("injected fault before the reminder insert")


def test_a_fault_after_the_obligation_insert_and_before_the_reminder_rolls_everything_back(
    store: Store, service: ObligationService, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_window(store, "win_1")
    monkeypatch.setattr(JobRepository, "insert_job", staticmethod(_fail_insert))

    with pytest.raises(RuntimeError, match="injected fault"):
        service.create_or_link(ctx(), cmd("win_1"))

    assert counts(store) == (0, 0, 0, 0)
    monkeypatch.undo()
    # The same window can be processed afterwards: nothing half-written blocks it.
    assert service.create_or_link(ctx(), cmd("win_1")).outcome is LinkOutcome.CREATED
    assert counts(store) == (1, 1, 1, 1)


def test_a_fault_while_linking_restores_the_revision_history_and_old_reminder(
    store: Store, service: ObligationService, monkeypatch: pytest.MonkeyPatch
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    before = counts(store)
    monkeypatch.setattr(JobRepository, "insert_job", staticmethod(_fail_insert))

    with pytest.raises(RuntimeError, match="injected fault"):
        service.create_or_link(ctx(), cmd("win_2", refs=(evidence(2),)))

    assert counts(store) == before
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.revision == 1
    assert obligation.evidence == (evidence(1),)
    assert [(j.obligation_revision, j.state) for j in reminders(store)] == [(1, JobState.PENDING)]


# --- 13. The Christmas sequence ------------------------------------------------------------------


def test_christmas_then_afinal_no_natal_leaves_one_cancelled_obligation_and_no_reminder(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_2")
    add_window(store, "win_3")

    created = service.create_or_link(ctx(), cmd("win_2", when="Natal"))
    cancelled = service.create_or_link(
        ctx(),
        cmd(
            "win_3",
            intent=LinkIntent.CANCEL,
            when="no Natal",
            at=T0 + timedelta(minutes=30),
            author=LinkAuthor.OWNER,
        ),
    )

    assert created.outcome is LinkOutcome.CREATED
    assert (cancelled.outcome, cancelled.obligation_id) == (
        LinkOutcome.CANCELLED,
        created.obligation_id,
    )
    (only,) = service.list_obligations(ctx())
    assert only.state is ObligationState.CANCELLED and only.revision == 2
    assert [h.to_state for h in service.history(ctx(), only.obligation_id)] == [
        ObligationState.ACTIVE,
        ObligationState.CANCELLED,
    ]
    assert reminders(store, JobState.PENDING) == ()
    assert reminders(store, JobState.LEASED) == ()
    assert [j.state for j in reminders(store)] == [JobState.CANCELLED]


# --- Reads and input checks ----------------------------------------------------------------------


def test_list_obligations_filters_by_state_and_scopes_to_the_owner(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", when="páscoa", state=ObligationState.PROPOSED))
    add_window(store, "win_3")
    service.create_or_link(ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="natal"))

    assert len(service.list_obligations(ctx())) == 2
    assert [o.state for o in service.list_obligations(ctx(), ObligationState.PROPOSED)] == [
        ObligationState.PROPOSED
    ]
    assert [o.state for o in service.list_obligations(ctx(), ObligationState.CANCELLED)] == [
        ObligationState.CANCELLED
    ]
    assert service.list_obligations(ctx(), ObligationState.CLOSED) == ()


def test_a_window_of_another_chat_cannot_carry_the_command(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_work", chat=WORK)
    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_work", chat=FAMILY))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert counts(store) == (0, 0, 0, 0)


def test_an_unknown_window_is_invalid_input(store: Store, service: ObligationService) -> None:
    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_missing"))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert counts(store) == (0, 0, 0, 0)


def test_a_closed_obligation_reopens_without_reusing_its_completion_receipt(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    # A later slice owns closure; this fixture represents its already-persisted result.
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'closed', receipt_id = 'receipt_fixture'"
            " WHERE obligation_id = ?",
            (obligation_id,),
        )
    add_window(store, "win_2")

    result = service.create_or_link(ctx(), cmd("win_2", tentative=False, refs=(evidence(2),)))

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.REOPENED,
        obligation_id,
        2,
    )
    reopened = service.get_obligation(ctx(), obligation_id)
    assert reopened is not None
    assert reopened.state is ObligationState.ACTIVE
    assert reopened.receipt_id is None and reopened.tentative is False
    assert reopened.evidence == (evidence(1), evidence(2))
    assert service.history(ctx(), obligation_id)[-1].from_state is ObligationState.CLOSED
    assert [j.obligation_revision for j in reminders(store, JobState.PENDING)] == [2]


@pytest.mark.parametrize("terminal", [ObligationState.CANCELLED, ObligationState.CLOSED])
def test_a_proposed_only_match_preserves_a_terminal_obligation_and_its_reminders(
    store: Store, service: ObligationService, terminal: ObligationState
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL))
    if terminal is ObligationState.CLOSED:
        # Receipt-based closure belongs to a later slice; represent its persisted result.
        with store.writer.transaction() as conn:
            conn.execute(
                "UPDATE obligations SET state = 'closed', receipt_id = 'receipt_fixture'"
                " WHERE obligation_id = ?",
                (obligation_id,),
            )
    add_window(store, "win_3")
    before = service.get_obligation(ctx(), obligation_id)
    assert before is not None and before.state is terminal
    before_history = service.history(ctx(), obligation_id)
    before_reminders = reminders(store)
    before_counts = counts(store)

    result = service.create_or_link(
        ctx(),
        cmd("win_3", state=ObligationState.PROPOSED, tentative=False, refs=(evidence(3),)),
    )

    current = service.get_obligation(ctx(), obligation_id)
    assert current is not None
    assert current.state is terminal
    assert current.receipt_id == before.receipt_id
    assert current == before
    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.UNCHANGED,
        obligation_id,
        before.revision,
    )
    assert service.history(ctx(), obligation_id) == before_history
    assert reminders(store) == before_reminders
    assert counts(store) == (
        before_counts[0],
        before_counts[1],
        before_counts[2] + 1,
        before_counts[3],
    )
    link = service.link_for_window(ctx(), "win_3")
    assert link is not None and link.outcome is LinkOutcome.UNCHANGED

    after_proposed_counts = counts(store)
    replay = service.create_or_link(
        ctx(), cmd("win_3", state=ObligationState.PROPOSED, refs=(evidence(3),))
    )
    assert replay == result
    assert counts(store) == after_proposed_counts
    assert service.get_obligation(ctx(), obligation_id) == before
    assert reminders(store) == before_reminders

    add_window(store, "win_4")
    active = service.create_or_link(ctx(), cmd("win_4", refs=(evidence(3),)))
    assert (active.outcome, active.obligation_id, active.revision) == (
        LinkOutcome.REOPENED,
        obligation_id,
        before.revision + 1,
    )
    reopened = service.get_obligation(ctx(), obligation_id)
    assert reopened is not None and reopened.state is ObligationState.ACTIVE
    assert reopened.receipt_id is None
    assert reopened.evidence == (evidence(1), evidence(3))
    assert len(service.history(ctx(), obligation_id)) == len(before_history) + 1
    assert [j.obligation_revision for j in reminders(store, JobState.PENDING)] == [
        before.revision + 1
    ]


@pytest.mark.parametrize("intent", [LinkIntent.UPSERT, LinkIntent.CANCEL])
def test_an_unnamed_bill_cannot_link_or_cancel_a_travel_obligation(
    store: Store, service: ObligationService, intent: LinkIntent
) -> None:
    travel_id = seed(store, service)
    add_window(store, "win_bill")

    result = service.create_or_link(
        ctx(), cmd("win_bill", kind=ObligationKind.BILL, when=None, intent=intent)
    )

    assert result.outcome is (
        LinkOutcome.CREATED if intent is LinkIntent.UPSERT else LinkOutcome.NO_MATCH
    )
    travel = service.get_obligation(ctx(), travel_id)
    assert travel is not None and travel.state is ObligationState.ACTIVE and travel.revision == 1
    assert len(service.history(ctx(), travel_id)) == 1


def test_a_stale_repository_update_cannot_overwrite_the_current_revision(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    stale = service.get_obligation(ctx(), obligation_id)
    assert stale is not None
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", refs=(evidence(2),)))
    before = counts(store)

    with pytest.raises(PaError) as caught, store.writer.transaction() as conn:
        ObligationRepository.update(conn, stale, expected_revision=1)

    assert caught.value.category is ErrorCategory.STALE_REVISION
    current = service.get_obligation(ctx(), obligation_id)
    assert current is not None and current.revision == 2
    assert current.evidence == (evidence(1), evidence(2))
    assert counts(store) == before


@pytest.mark.parametrize("missing", [False, True])
def test_erased_or_missing_evidence_cannot_publish_a_pending_inference_result(
    store: Store, service: ObligationService, missing: bool
) -> None:
    add_window(store, "win_1")
    pending_result = cmd("win_1")
    if missing:
        with store.writer.transaction() as conn:
            conn.execute("DELETE FROM source_events WHERE event_id = 'evt_1'")
    else:
        erase_event_body(store, ctx(), EventId("evt_1"))

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), pending_result)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert counts(store) == (0, 0, 0, 0)


def test_another_owners_evidence_cannot_support_an_obligation(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_b", owner=OTHER)
    add_window(store, "win_1")
    foreign_ref = source_evidence(1, OTHER, FAMILY)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_1", refs=(foreign_ref,)))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert counts(store) == (0, 0, 0, 0)


def test_erasing_existing_support_prevents_link_and_new_reminder_publication(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    pending_result = cmd("win_2", refs=(evidence(2),))
    erase_event_body(store, ctx(), EventId("evt_1"))
    before = counts(store)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), pending_result)

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert counts(store) == before
    current = service.get_obligation(ctx(), obligation_id)
    assert current is not None and current.revision == 1
    assert [j.obligation_revision for j in reminders(store)] == [1]


@pytest.mark.parametrize("state", ["paused", "revoked", "forgotten"])
def test_connection_revocation_before_publication_blocks_pending_inference(
    store: Store, service: ObligationService, state: str
) -> None:
    add_window(store, "win_1")
    pending_result = cmd("win_1")
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE connections SET state = ?, generation = 2 WHERE connection_id = ?",
            (state, CONN),
        )

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), pending_result)

    # Forget erases the connection's sources (migration 010), so the pending result's evidence
    # is gone before the connection check is reached; paused or revoked sources still exist.
    expected = ErrorCategory.PERMISSION_DENIED
    if state == "forgotten":
        expected = ErrorCategory.SOURCE_UNAVAILABLE
    assert caught.value.category is expected
    assert counts(store) == (0, 0, 0, 0)


def test_reconsent_does_not_publish_evidence_from_an_old_connection_generation(
    store: Store, service: ObligationService
) -> None:
    add_window(store, "win_1")
    pending_result = cmd("win_1")
    with store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET generation = 3 WHERE connection_id = ?", (CONN,))

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), pending_result)

    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert counts(store) == (0, 0, 0, 0)


def two_trips(store: Store, service: ObligationService) -> tuple[ObligationId, ObligationId]:
    """Christmas, already cancelled, and Easter, open with its reminder, in one chat."""
    christmas = seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="natal"))
    add_window(store, "win_3")
    easter = service.create_or_link(
        ctx(), cmd("win_3", when="páscoa", refs=(evidence(2),), at=T0 + timedelta(hours=1))
    )
    assert easter.obligation_id is not None
    return christmas, easter.obligation_id


@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED, LinkAuthor.OWNER])
def test_christmas_cancelled_again_is_unchanged_and_easter_keeps_its_revision_and_reminder(
    store: Store, service: ObligationService, author: LinkAuthor
) -> None:
    """Deep review F5: the cancelled Christmas trip said to be cancelled again used to fall
    through to the one open candidate and cancel Easter."""
    christmas, easter = two_trips(store, service)
    before = service.get_obligation(ctx(), easter)
    pending = reminders(store, JobState.PENDING)
    add_window(store, "win_4")

    again = service.create_or_link(
        ctx(), cmd("win_4", intent=LinkIntent.CANCEL, when="natal", author=author)
    )

    assert (again.outcome, again.obligation_id) == (LinkOutcome.UNCHANGED, christmas)
    assert service.get_obligation(ctx(), easter) == before
    assert reminders(store, JobState.PENDING) == pending and pending


# A window the owner and someone else wrote (`mixed`) grants no more than a contact's (DR1a-2).
@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED])
def test_a_contacts_cancel_without_a_key_match_leaves_the_one_open_candidate_alone(
    store: Store, service: ObligationService, author: LinkAuthor
) -> None:
    obligation_id = seed(store, service)
    before = service.get_obligation(ctx(), obligation_id)
    add_window(store, "win_2")

    result = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="no natal", author=author)
    )

    assert (result.outcome, result.obligation_id) == (LinkOutcome.NO_MATCH, None)
    assert service.get_obligation(ctx(), obligation_id) == before


@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED, LinkAuthor.OWNER])
def test_the_owners_own_cancel_with_two_open_candidates_is_ambiguous(
    store: Store, service: ObligationService, author: LinkAuthor
) -> None:
    seed(store, service)
    add_window(store, "win_2")
    service.create_or_link(ctx(), cmd("win_2", when="páscoa", refs=(evidence(2),)))
    add_window(store, "win_3")
    states = rows(store, "SELECT obligation_id, state, revision FROM obligations ORDER BY 1")

    result = service.create_or_link(
        ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="no natal", author=author)
    )

    assert result.outcome is LinkOutcome.AMBIGUOUS
    assert (
        rows(store, "SELECT obligation_id, state, revision FROM obligations ORDER BY 1") == states
    )


@pytest.mark.parametrize("author", [LinkAuthor.OTHERS, LinkAuthor.MIXED, LinkAuthor.OWNER])
def test_an_organisers_cancel_with_the_same_key_cancels_the_open_obligation(
    store: Store, service: ObligationService, author: LinkAuthor
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")

    result = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="natal", author=author)
    )

    assert (result.outcome, result.obligation_id) == (LinkOutcome.CANCELLED, obligation_id)


@pytest.mark.parametrize("replayed_by", [LinkAuthor.OTHERS, LinkAuthor.MIXED])
def test_a_window_whose_link_was_stored_before_the_rule_changed_replays_without_deciding_again(
    store: Store, service: ObligationService, replayed_by: LinkAuthor
) -> None:
    """Deep review F5, replay: a stored link answers its window. A cancel stored as CANCELLED
    is replayed as unchanged on the same obligation, and a stored NO_MATCH stays NO_MATCH, when
    the window comes back with a command that would now decide differently. Nothing new is
    created or cancelled."""
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    first = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="no natal", author=LinkAuthor.OWNER)
    )
    assert first.outcome is LinkOutcome.CANCELLED
    add_window(store, "win_3")
    stored_no_match = service.create_or_link(
        ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="no pascoa", author=LinkAuthor.OWNER)
    )
    assert stored_no_match.outcome is LinkOutcome.NO_MATCH
    before = counts(store)

    replay = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, when="no natal", author=replayed_by)
    )
    replay_no_match = service.create_or_link(
        ctx(), cmd("win_3", intent=LinkIntent.CANCEL, when="no pascoa", author=replayed_by)
    )

    assert replay.outcome is LinkOutcome.UNCHANGED and replay.obligation_id == obligation_id
    assert replay_no_match.outcome is LinkOutcome.NO_MATCH
    assert counts(store) == before


@pytest.mark.parametrize("field,value", [("revision", "unobserved"), ("provider_id", "wrong")])
def test_evidence_must_name_the_retained_source_revision_and_provider(
    store: Store, service: ObligationService, field: str, value: str
) -> None:
    add_window(store, "win_1")
    ref = evidence(1).model_copy(update={field: value})

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_1", refs=(ref,)))

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert counts(store) == (0, 0, 0, 0)
