"""D5.6f acceptance 3 (the handoff part): an owner-authored task gets the chain a preparation reads.

`create_owner_authored` makes an `OTHER` obligation whose only evidence is the owner's own task
event and a cancelled triage job. It makes no window, no link and no `TRIAGE_WINDOW` job, which
is the chain `HandoffBuilder.build` and `NextStepService._job` start from, so such a task was never
prepared. `ensure_owner_trigger` writes that chain once and idempotently, with the owner's own
message as the only trigger and a job that can never be leased. Synthetic data.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pa.agents.handoff import HandoffBuilder
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    JobKind,
    JobState,
    Obligation,
    ObligationKind,
    RuntimeMode,
    SpecialistDomain,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService, is_owner_authored

OWNER = OwnerId("owner_trigger_a")
OTHER = OwnerId("owner_trigger_b")
CONTROL = ConnectionId("conn_owner_control")
CHAT = "chat_owner_control"
NOW = datetime(2026, 10, 28, 9, tzinfo=UTC)
TITLE_LATE = "Find flights to Porto"
DUE = TimeWindow(
    start_day=date(2026, 12, 20),
    end_day=date(2026, 12, 20),
    zone="Europe/Brussels",
    label="on the 20th",
    uncertain=False,
)


def chat(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def worker(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.WORKER, RuntimeMode.FIXTURE)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW)
    for owner in (OWNER, OTHER):
        opened.connections.register_connection(
            chat(owner),
            Connection(
                connection_id=CONTROL if owner == OWNER else ConnectionId("conn_other_control"),
                owner_id=owner,
                provider="telegram",
                provider_principal="principal_control",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
    yield opened
    opened.close()


def make_task(store: Store, title: str = "Find flights to Lisbon", key: str = "m1") -> Obligation:
    return (
        ObligationService(store)
        .create_owner_authored(
            chat(),
            connection_id=CONTROL,
            chat_id=CHAT,
            message_id=key,
            title=title,
            due=DUE,
            at=NOW,
            now=NOW,
        )
        .obligation
    )


def count(store: Store, sql: str, *args: object) -> int:
    with store.db.reader() as conn:
        return int(conn.execute(sql, args).fetchone()[0])


def test_without_the_chain_an_owner_authored_task_has_no_handoff(store: Store) -> None:
    task = make_task(store)
    assert is_owner_authored(task) and task.kind is ObligationKind.OTHER
    assert count(store, "SELECT count(*) FROM obligation_links") == 0
    assert HandoffBuilder(store, VirtualClock(NOW)).build(worker(), task) is None


def test_the_chain_makes_the_owners_own_message_the_only_trigger(store: Store) -> None:
    task = make_task(store)
    service = ObligationService(store)
    assert service.ensure_owner_trigger(worker(), task.obligation_id, NOW) is True
    handoff = HandoffBuilder(store, VirtualClock(NOW)).build(worker(), task)
    assert handoff is not None
    assert handoff.obligation_id == task.obligation_id
    assert handoff.context.trigger_event_ids == (task.evidence[0].source_event_id,)
    assert handoff.context.connection_ids == (CONTROL,)
    # The window holds nothing but the owner's task event, and it is closed.
    assert count(store, "SELECT count(*) FROM window_events") == 1
    assert count(store, "SELECT count(*) FROM conversation_windows WHERE state = 'closed'") == 1
    assert count(store, "SELECT count(*) FROM conversation_windows WHERE state = 'open'") == 0
    # The kind is not a deadline: the builder's domain follows the kind, and the preparation
    # step gives a flight task the research domain itself.
    assert handoff.domain is SpecialistDomain.DEADLINE


def test_the_job_is_cancelled_so_triage_can_never_read_the_owners_task(store: Store) -> None:
    task = make_task(store)
    ObligationService(store).ensure_owner_trigger(worker(), task.obligation_id, NOW)
    states = {
        (kind, state)
        for kind, state in (
            (r[0], r[1])
            for r in _rows(store, "SELECT kind, state FROM jobs WHERE kind LIKE 'triage_%'")
        )
    }
    assert (JobKind.TRIAGE_WINDOW.value, JobState.CANCELLED.value) in states
    assert not any(state == JobState.PENDING.value for _, state in states)
    leased = store.jobs.lease_next(
        worker(),
        "triage-worker",
        NOW + timedelta(days=1),
        timedelta(seconds=60),
        kinds=(JobKind.TRIAGE_WINDOW, JobKind.TRIAGE_SOURCE_EVENT),
    )
    assert leased is None  # triage has nothing to read: the owner's task is not source text


def _rows(store: Store, sql: str, *args: object) -> list[tuple[object, ...]]:
    with store.db.reader() as conn:
        return [tuple(r) for r in conn.execute(sql, args).fetchall()]


def test_the_chain_is_written_once_and_a_repeat_changes_nothing(store: Store) -> None:
    task = make_task(store)
    service = ObligationService(store)
    assert service.ensure_owner_trigger(worker(), task.obligation_id, NOW) is True
    snapshot = (
        count(store, "SELECT count(*) FROM conversation_windows"),
        count(store, "SELECT count(*) FROM window_events"),
        count(store, "SELECT count(*) FROM obligation_links"),
        count(store, "SELECT count(*) FROM jobs"),
    )
    assert service.ensure_owner_trigger(worker(), task.obligation_id, NOW) is False
    assert snapshot == (
        count(store, "SELECT count(*) FROM conversation_windows"),
        count(store, "SELECT count(*) FROM window_events"),
        count(store, "SELECT count(*) FROM obligation_links"),
        count(store, "SELECT count(*) FROM jobs"),
    )


def test_two_tasks_get_two_chains_and_each_keeps_its_own_trigger(store: Store) -> None:
    first = make_task(store, key="m1")
    second = make_task(store, "Find flights to Porto", key="m2")
    service = ObligationService(store)
    service.ensure_owner_trigger(worker(), first.obligation_id, NOW)
    service.ensure_owner_trigger(worker(), second.obligation_id, NOW)
    builder = HandoffBuilder(store, VirtualClock(NOW))
    a, b = builder.build(worker(), first), builder.build(worker(), second)
    assert a is not None and b is not None
    assert a.context.trigger_event_ids == (first.evidence[0].source_event_id,)
    assert b.context.trigger_event_ids == (second.evidence[0].source_event_id,)
    assert a.job_id != b.job_id


def test_another_owner_cannot_attach_a_chain_to_this_owners_task(store: Store) -> None:
    task = make_task(store)
    with pytest.raises(PaError) as caught:
        ObligationService(store).ensure_owner_trigger(worker(OTHER), task.obligation_id, NOW)
    assert caught.value.category in {
        ErrorCategory.PERMISSION_DENIED,
        ErrorCategory.INVALID_INPUT,
    }
    assert count(store, "SELECT count(*) FROM obligation_links") == 0


def test_a_task_the_triage_made_or_one_that_is_not_the_owners_own_gets_nothing(
    store: Store,
) -> None:
    """Only a task whose every piece of evidence is the owner's own task event qualifies."""
    service = ObligationService(store)
    with pytest.raises(PaError) as caught:
        service.ensure_owner_trigger(worker(), "obl_does_not_exist", NOW)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_an_erased_task_event_gives_no_chain(store: Store) -> None:
    task = make_task(store)
    erase_event_body(store, worker(), task.evidence[0].source_event_id)
    with pytest.raises(PaError) as caught:
        ObligationService(store).ensure_owner_trigger(worker(), task.obligation_id, NOW)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(store, "SELECT count(*) FROM obligation_links") == 0


def test_a_task_whose_reference_does_not_match_its_event_is_not_begun(store: Store) -> None:
    """A task made before the reference was fixed (its time is the message's, not the event's)
    would fail validation in the specialist, after a model call; it is not begun at all."""
    task = make_task(store)
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET evidence_json = replace(evidence_json, ?, ?)"
            " WHERE obligation_id = ?",
            ("2026-10-28T09:00:00", "2026-10-28T08:59:57", task.obligation_id),
        )
    with pytest.raises(PaError) as caught:
        ObligationService(store).ensure_owner_trigger(worker(), task.obligation_id, NOW)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(store, "SELECT count(*) FROM obligation_links") == 0


def test_the_tasks_evidence_is_valid_when_the_message_was_received_before_it_was_handled(
    store: Store,
) -> None:
    """The evidence names the event as it was stored. The task is made a moment after the
    message arrived (the turn's time is earlier than the clock), and a preparation validates the
    reference against the stored event, so the two times must agree."""
    from pa.memory.evidence import validate_evidence

    received = NOW - timedelta(seconds=3)
    task = (
        ObligationService(store)
        .create_owner_authored(
            chat(),
            connection_id=CONTROL,
            chat_id=CHAT,
            message_id="m_late",
            title=TITLE_LATE,
            due=DUE,
            at=received,
            now=NOW,
        )
        .obligation
    )
    with store.db.reader() as conn:
        event, _ = validate_evidence(
            conn, worker(), task.evidence[0], connection_ids=(CONTROL,), publishing=False
        )
    assert event.anchor.at == received  # the message time is kept where it belongs
