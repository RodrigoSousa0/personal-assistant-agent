"""F1: the redaction audit and cancelling an obligation whose evidence was erased.

Migration 011's trigger writes one `obligation_redactions` row per redacted obligation and erased
event without bumping the obligation revision. Cancelling may rest on erased target evidence;
linking and reopening may not (plan 24.8). Helpers come from the D4.3 service tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.core.ids import EventId, ObligationId
from pa.core.models import (
    Connection,
    ConnectionState,
    EvidenceRef,
    JobState,
    LinkIntent,
    LinkOutcome,
    ObligationState,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.obligations import ObligationRedaction, ObligationRepository
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService
from tests.integration.test_obligation_service import (
    CONN,
    FAMILY,
    OTHER,
    OTHER_CONN,
    OWNER,
    T0,
    add_window,
    cmd,
    counts,
    ctx,
    evidence,
    reminders,
    rows,
    seed,
    source_evidence,
)

EVT_1, EVT_2, EVT_3 = EventId("evt_1"), EventId("evt_2"), EventId("evt_3")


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


def two_obligations(store: Store, service: ObligationService) -> tuple[ObligationId, ObligationId]:
    """Natal (cites evt_1) and Pascoa (cites evt_2), both active in the same chat."""
    natal = seed(store, service)
    add_window(store, "win_2")
    result = service.create_or_link(ctx(), cmd("win_2", when="páscoa", refs=(evidence(2),)))
    assert result.outcome is LinkOutcome.CREATED and result.obligation_id is not None
    return natal, result.obligation_id


# --- Redaction audit -----------------------------------------------------------------------------


def test_erasing_one_message_records_a_redaction_per_obligation_without_a_revision_bump(
    store: Store, service: ObligationService
) -> None:
    natal, pascoa = two_obligations(store, service)
    revisions = {o.obligation_id: o.revision for o in service.list_obligations(ctx())}
    assert service.redactions(ctx(), natal) == ()

    # evt_3 is cited by neither obligation: the whole chat is still redacted (migration 010).
    assert erase_event_body(store, ctx(), EVT_3) is True

    for obligation_id in (natal, pascoa):
        (redaction,) = service.redactions(ctx(), obligation_id)
        assert isinstance(redaction, ObligationRedaction)
        assert redaction.source_event_id == EVT_3
        assert redaction.obligation_revision == revisions[obligation_id]
        assert redaction.recorded_at.tzinfo is not None
        current = service.get_obligation(ctx(), obligation_id)
        assert current is not None and current.title == "Source erased"
        assert current.revision == revisions[obligation_id]  # a bump would strand reminders
    assert rows(store, "SELECT COUNT(*) FROM obligation_redactions")[0][0] == 2


def test_repeating_an_erasure_writes_no_new_redaction_and_a_new_event_adds_one_each(
    store: Store, service: ObligationService
) -> None:
    natal, pascoa = two_obligations(store, service)
    erase_event_body(store, ctx(), EVT_3)

    assert erase_event_body(store, ctx(), EVT_3) is False

    assert rows(store, "SELECT COUNT(*) FROM obligation_redactions")[0][0] == 2
    erase_event_body(store, ctx(), EVT_2)
    for obligation_id in (natal, pascoa):
        # Compared as a set: two erasures may share a millisecond timestamp.
        assert {r.source_event_id for r in service.redactions(ctx(), obligation_id)} == {
            EVT_2,
            EVT_3,
        }
    assert rows(store, "SELECT COUNT(*) FROM obligation_redactions")[0][0] == 4


def test_redaction_history_is_owner_scoped(store: Store, service: ObligationService) -> None:
    natal, _ = two_obligations(store, service)
    add_window(store, "win_b", owner=OTHER)
    created = service.create_or_link(ctx(OTHER), cmd("win_b", owner=OTHER))
    assert created.obligation_id is not None

    erase_event_body(store, ctx(), EVT_3)

    assert len(service.redactions(ctx(), natal)) == 1
    # Another owner sees the same as for an unknown obligation, and has no row of its own yet.
    assert service.redactions(ctx(OTHER), natal) == ()
    assert service.redactions(ctx(OTHER), created.obligation_id) == ()
    assert service.redactions(ctx(), ObligationId("obl_unknown")) == ()

    erase_event_body(store, ctx(OTHER), source_evidence(3, OTHER, FAMILY).source_event_id)

    assert len(service.redactions(ctx(OTHER), created.obligation_id)) == 1
    assert service.redactions(ctx(), created.obligation_id) == ()
    assert len(service.redactions(ctx(), natal)) == 1


# --- Cancelling an obligation whose evidence was erased -----------------------------------------


def test_a_retained_message_can_cancel_an_obligation_whose_own_evidence_was_erased(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    erase_event_body(store, ctx(), EVT_1)
    when = T0 + timedelta(minutes=5)

    result = service.create_or_link(
        ctx(), cmd("win_2", intent=LinkIntent.CANCEL, refs=(evidence(2),), at=when)
    )

    assert (result.outcome, result.obligation_id, result.revision) == (
        LinkOutcome.CANCELLED,
        obligation_id,
        2,
    )
    obligation = service.get_obligation(ctx(), obligation_id)
    assert obligation is not None and obligation.state is ObligationState.CANCELLED
    assert obligation.title == "Source erased"  # cancelling does not restore erased text
    assert reminders(store, JobState.PENDING) == () and reminders(store, JobState.LEASED) == ()
    assert all(j.state is JobState.CANCELLED for j in reminders(store))
    last = service.history(ctx(), obligation_id)[-1]
    assert (last.revision, last.to_state, last.window_id) == (2, ObligationState.CANCELLED, "win_2")
    assert last.reason == LinkOutcome.CANCELLED.value
    link = service.link_for_window(ctx(), "win_2")
    assert link is not None and link.outcome is LinkOutcome.CANCELLED
    assert len(service.redactions(ctx(), obligation_id)) == 1


def test_a_cancel_whose_own_evidence_is_erased_still_fails_closed(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    add_window(store, "win_2")
    erase_event_body(store, ctx(), EVT_1)
    before = counts(store)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL, refs=(evidence(1),)))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert counts(store) == before


@pytest.mark.parametrize("reopen", [False, True], ids=["link", "reopen"])
def test_link_and_reopen_still_fail_with_source_unavailable_when_target_evidence_is_erased(
    store: Store, service: ObligationService, reopen: bool
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    add_window(store, "win_3")
    if reopen:
        service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL, refs=(evidence(2),)))
    erase_event_body(store, ctx(), EVT_1)
    before = counts(store)
    state_before = service.get_obligation(ctx(), obligation_id)
    assert state_before is not None
    assert state_before.state is (ObligationState.CANCELLED if reopen else ObligationState.ACTIVE)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_3", refs=(evidence(3),)))

    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert counts(store) == before
    assert service.get_obligation(ctx(), obligation_id) == state_before
    assert service.link_for_window(ctx(), "win_3") is None


def test_a_cancel_with_a_wrong_revision_on_erased_target_evidence_is_invalid_input(
    store: Store, service: ObligationService
) -> None:
    obligation_id = seed(store, service)
    add_window(store, "win_2")
    erase_event_body(store, ctx(), EVT_1)
    wrong = evidence(1).model_copy(update={"revision": "9"})
    with store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET evidence_json = ? WHERE obligation_id = ?",
            ("[" + wrong.model_dump_json() + "]", obligation_id),
        )
    before = counts(store)

    with pytest.raises(PaError) as caught:
        service.create_or_link(ctx(), cmd("win_2", intent=LinkIntent.CANCEL, refs=(evidence(2),)))

    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert counts(store) == before
    current = service.get_obligation(ctx(), obligation_id)
    assert current is not None and current.state is ObligationState.ACTIVE


# --- require_evidence(allow_erased=True) keeps every check except retention ---------------------


def check(store: Store, refs: tuple[EvidenceRef, ...], *, allow_erased: bool) -> None:
    with store.writer.transaction() as conn:
        ObligationRepository.require_evidence(conn, cmd("win_1"), refs, allow_erased=allow_erased)


def test_allow_erased_skips_only_the_retention_check(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    erase_event_body(store, ctx(), EVT_1)

    check(store, (evidence(1),), allow_erased=True)  # erased, otherwise matching: accepted
    with pytest.raises(PaError) as strict:
        check(store, (evidence(1),), allow_erased=False)
    assert strict.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    with pytest.raises(PaError) as strict_default, store.writer.transaction() as conn:
        ObligationRepository.require_evidence(conn, cmd("win_1"), (evidence(1),))
    assert strict_default.value.category is ErrorCategory.SOURCE_UNAVAILABLE


@pytest.mark.parametrize(
    "update",
    [{"revision": "9"}, {"provider_id": "wrong"}],
    ids=["revision", "provider"],
)
def test_allow_erased_still_rejects_a_mismatched_revision_or_provider(
    store: Store, service: ObligationService, update: dict[str, str]
) -> None:
    seed(store, service)
    erase_event_body(store, ctx(), EVT_1)

    with pytest.raises(PaError) as caught:
        check(store, (evidence(1).model_copy(update=update),), allow_erased=True)

    assert caught.value.category is ErrorCategory.INVALID_INPUT


def test_allow_erased_still_rejects_a_missing_event_another_chat_and_a_changed_connection(
    store: Store, service: ObligationService
) -> None:
    seed(store, service)
    erase_event_body(store, ctx(), EVT_1)

    with pytest.raises(PaError) as missing:
        check(store, (evidence(7),), allow_erased=True)
    assert missing.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    with store.writer.transaction() as conn:
        with pytest.raises(PaError) as other_chat:
            ObligationRepository.require_evidence(
                conn, cmd("win_1", chat="chat_work"), (evidence(1),), allow_erased=True
            )
        assert other_chat.value.category is ErrorCategory.INVALID_INPUT

    with store.writer.transaction() as conn:
        conn.execute("UPDATE connections SET generation = 3 WHERE connection_id = ?", (CONN,))
    with pytest.raises(PaError) as stale:
        check(store, (evidence(1),), allow_erased=True)
    assert stale.value.category is ErrorCategory.STALE_REVISION
