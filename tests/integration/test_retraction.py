"""D3.12 acceptance 6 and 7: what a provider delete does (AD-27 owner decision 2).

The text and the history stay stored; the earlier revisions are never retrieved, windowed or used
as context again; the obligations that cite them are flagged for the owner and the actions still
waiting to go out are cancelled with the reason `source_retracted`; actions that may already have
reached the provider are left alone; and a repeated delete changes nothing. Synthetic text only.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from itertools import permutations
from pathlib import Path
from typing import Any

import pytest

from pa.agents.context_builder import ContextBuilder
from pa.channel.owner_router import StoredSentMessages
from pa.connectors.fake_provider import FakeItem, FakeProvider
from pa.connectors.fake_whatsapp import FakeChatBridge
from pa.connectors.sync import SyncRunner
from pa.connectors.whatsapp import WhatsAppAdapter
from pa.core.canonical import content_hash, payload_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    ActionState,
    AnchorProvenance,
    Connection,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    EventKind,
    EvidenceRef,
    JobKind,
    JobState,
    LinkIntent,
    ObligationKind,
    ObligationLinkCommand,
    ObligationState,
    ProviderPage,
    RetentionState,
    RetrievalQuery,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    normalise_when,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.db.runs import RunRepository
from pa.db.store import Store, open_store
from pa.db.windows import WindowRepository
from pa.ingest.retraction import reapply_retractions
from pa.ingest.triage import build_triage_context
from pa.memory.chunk_index import ChunkIndex, ChunkQuery
from pa.memory.chunks import Corpus
from pa.memory.retrieval import EvidenceRetriever
from tests.integration.d6_support import (
    CONTROL_CONN,
    FAMILY,
    OTHER,
    OTHER_CONN,
    OWNER,
    SOURCE_CONN,
    T0,
    DiesBeforeProvider,
    ProcessDied,
    World,
    action_state,
    approve,
    approved_move,
    build_world,
    cancel_obligation,
    count,
    ctx,
    notice_payload,
    propose_move,
    rows,
)

MINUTE = timedelta(minutes=1)
LATER = T0 + 30 * MINUTE


@pytest.fixture
def w(tmp_path: Path) -> Iterator[World]:
    world = build_world(tmp_path)
    yield world
    world.store.close()


def ref(n: int) -> EvidenceRef:
    return EvidenceRef(
        source_event_id=EventId(f"evt_{n}"),
        revision="1",
        provider_id=f"msg_{n}",
        span_start=0,
        span_end=5,
        observed_at=T0,
    )


def source_event(
    provider_id: str,
    revision: str,
    kind: EventKind = EventKind.MESSAGE,
    *,
    body: str | None = None,
    minute: float = 1,
    owner: OwnerId = OWNER,
    connection: ConnectionId = SOURCE_CONN,
    author: str | None = None,
    from_me: bool = False,
) -> tuple[SourceEvent, str]:
    text = "" if kind is EventKind.DELETE else (body or f"synthetic {provider_id} {revision}")
    return (
        SourceEvent(
            event_id=EventId(f"evt_x_{owner}_{provider_id}_{revision}"),
            owner_id=owner,
            connection_id=connection,
            connection_generation=1,
            provider_id=provider_id,
            revision=revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=kind,
            provider_principal="principal_1",
            resource_id=FAMILY,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.CONVENTION,
                at=T0,
                zone="Europe/Brussels",
            ),
            observed_at=T0 + minute * MINUTE,
            content_hash=content_hash(text),
            author_handle=author,
            from_me=from_me,
        ),
        text,
    )


def record(w: World, item: tuple[SourceEvent, str]) -> bool:
    return w.store.events.record_source_event(ctx(item[0].owner_id), *item)


def delete_msg(w: World, n: int = 1, revision: str = "revoked", minute: float = 5) -> SourceEvent:
    """The provider deleting `msg_n` (the object evt_n is a revision of)."""
    item = source_event(f"msg_{n}", revision, EventKind.DELETE, minute=minute)
    assert record(w, item) is True
    return item[0]


def snapshot(w: World) -> dict[str, Any]:
    """Everything a delete could change in the dependents, for a before/after comparison."""
    tables = {
        "obligations": "SELECT * FROM obligations ORDER BY obligation_id",
        "obligation_events": "SELECT * FROM obligation_events ORDER BY obligation_id, revision",
        "actions": "SELECT action_id, state, updated_at FROM actions ORDER BY action_id",
        "jobs": "SELECT job_id, state FROM jobs ORDER BY job_id",
        "retractions": "SELECT event_id, retracted_by_event_id FROM source_retractions ORDER BY 1",
        "effects": "SELECT effect, target_id FROM retraction_effects ORDER BY 1, 2",
    }
    return {name: [tuple(r) for r in rows(w.store, sql)] for name, sql in tables.items()}


def make_pending_and_dispatched_actions(w: World) -> dict[str, Any]:
    """One action in each interesting state, all derived from or unrelated to `msg_1`."""
    out: dict[str, Any] = {}
    # unknown: the process died after the claim and recovery marked it unknown.
    unknown = approved_move(w)
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, unknown, DiesBeforeProvider(), w.clock.now())
    assert w.outbox.recover_in_flight(w.ctx, w.clock.now()) == 1
    out["unknown"] = unknown
    # dispatching: claimed and in flight.
    second = propose_move(w, etag="etag-3")
    w.approvals.record(w.ctx, approve(w, second, message_id="pm_2"), w.clock.now())
    with pytest.raises(ProcessDied):
        w.outbox.dispatch(w.ctx, second.proposal.action_id, DiesBeforeProvider(), w.clock.now())
    out["dispatching"] = second.proposal.action_id
    # awaiting approval, pinned to the obligation that cites msg_1.
    out["awaiting"] = propose_move(w, etag="etag-2").proposal.action_id
    # ready (automatic capability), pinned to the same obligation.
    pinned = w.actions.propose(
        w.ctx,
        notice_payload(w, "Pinned note", pinned=True),
        intent_key="n:pinned",
        now=w.clock.now(),
    )
    out["ready_pinned"] = pinned.proposal.action_id
    # ready, unpinned, but its own evidence cites the revision that will be retracted.
    cited = w.actions.propose(
        w.ctx,
        notice_payload(w, "Cited note"),
        intent_key="n:cited",
        evidence=(ref(1),),
        now=w.clock.now(),
    )
    out["ready_cited"] = cited.proposal.action_id
    # ready, unrelated to the deleted source.
    unrelated = w.actions.propose(
        w.ctx, notice_payload(w, "Unrelated note"), intent_key="n:unrelated", now=w.clock.now()
    )
    out["ready_unrelated"] = unrelated.proposal.action_id
    return out


# --- what the delete hides, and what it keeps -------------------------------------------------


def test_a_delete_keeps_the_text_and_the_history_and_marks_the_earlier_revisions_retracted(
    w: World,
) -> None:
    edit = source_event("msg_1", "2", EventKind.EDIT, body="Synthetic edited text of one", minute=2)
    record(w, edit)
    delete = delete_msg(w)

    ids = w.store.events.retracted_ids(w.ctx, [EventId("evt_1"), edit[0].event_id, delete.event_id])
    assert ids == {EventId("evt_1"), edit[0].event_id}  # the delete itself is not a revision
    # Nothing was deleted: every revision, its body and the events list are intact.
    assert [e.event_id for e in w.store.events.list_events(w.ctx)][:2] == [
        EventId("evt_1"),
        EventId("evt_2"),
    ]
    assert w.store.events.get_body(w.ctx, EventId("evt_1")) == "Synthetic source fixture number 1"
    assert w.store.events.get_body(w.ctx, edit[0].event_id) == "Synthetic edited text of one"
    assert rows(w.store, "SELECT retention FROM source_events WHERE event_id = 'evt_1'")[0][0] == (
        RetentionState.RETAINED.value
    )
    # The other objects are untouched.
    assert not w.store.events.is_retracted(w.ctx, EventId("evt_2"))
    result = w.store.events.retraction_for(w.ctx, delete.event_id)
    assert result is not None
    assert result.retracted_event_ids == (EventId("evt_1"), edit[0].event_id)
    assert result.reason == "source_retracted"


def test_a_retracted_revision_is_absent_from_search_exact_reads_and_the_chunk_index(
    w: World,
) -> None:
    kept = source_event("msg_kept", "1", body="zebracorn plan stays", minute=1)
    gone = source_event("msg_gone", "1", body="zebracorn plan removed", minute=2)
    record(w, kept)
    record(w, gone)
    index = ChunkIndex(w.store)
    index.index_personal(w.ctx, [kept[0].event_id, gone[0].event_id])
    chunk_query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": "zebracorn", "cutoff": LATER, "now": LATER}
    )
    assert len(index.search(w.ctx, chunk_query).hits) == 2

    record(w, source_event("msg_gone", "revoked", EventKind.DELETE, minute=3))

    hits = index.search(w.ctx, chunk_query).hits
    assert [h.event_id for h in hits] == [kept[0].event_id]
    assert (
        rows(w.store, "SELECT COUNT(*) FROM retrieval_chunks WHERE event_id = ?", gone[0].event_id)[
            0
        ][0]
        == 0
    )
    # Re-indexing the retracted event is refused, not silently redone.
    report = index.index_personal(w.ctx, [gone[0].event_id])
    assert (report.indexed, report.skipped) == (0, (gone[0].event_id,))
    # The whole-message projection and the exact-ID read agree.
    retriever = EvidenceRetriever(w.store)
    query = RetrievalQuery.model_validate(
        {
            "connection_ids": (SOURCE_CONN,),
            "cutoff": LATER,
            "query": "zebracorn",
            "exact_event_ids": (gone[0].event_id,),
        }
    )
    found = retriever.search(w.ctx, query)
    assert [e.evidence.source_event_id for e in found.excerpts] == [kept[0].event_id]
    read = retriever.read(w.ctx, (gone[0].event_id,), connection_ids=(SOURCE_CONN,), cutoff=LATER)
    assert read.excerpts == ()


def test_the_search_itself_excludes_a_retracted_event_even_if_a_derived_row_survived(
    w: World,
) -> None:
    """Defence in depth: the retraction deletes the derived rows, but the query must not depend
    on that having happened (a stale rebuild, a restored copy)."""
    gone = source_event("msg_gone", "1", body="zebracorn plan removed", minute=2)
    record(w, gone)
    index = ChunkIndex(w.store)
    index.index_personal(w.ctx, [gone[0].event_id])
    with w.store.writer.transaction() as conn:
        conn.execute("DROP TRIGGER retract_event_derivatives")  # let the derived row survive
    record(w, source_event("msg_gone", "revoked", EventKind.DELETE, minute=3))
    assert count(w.store, "retrieval_chunks", "event_id = ?", gone[0].event_id) == 1

    query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": "zebracorn", "cutoff": LATER, "now": LATER}
    )

    assert index.search(w.ctx, query).hits == ()


def test_a_retracted_revision_is_not_shown_to_the_model_from_a_triage_window(
    tmp_path: Path,
) -> None:
    # Its own store: the shared world's hand-written window has no members to list.
    with open_store(tmp_path / "windows.db") as store:
        store.connections.register_connection(
            ctx(),
            Connection(
                connection_id=SOURCE_CONN,
                owner_id=OWNER,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        windows = WindowRepository(store.db)
        first, second = source_event("msg_a", "1", minute=1), source_event("msg_b", "1", minute=1.2)
        for item in (first, second):
            store.events.record_source_event(ctx(), *item)
            assert windows.admit_event(ctx(), item[0].event_id).admitted
        store.events.record_source_event(
            ctx(), *source_event("msg_a", "revoked", EventKind.DELETE, minute=3)
        )
        (window,) = windows.close_due_windows(ctx(), LATER + timedelta(hours=1))
        assert window.event_ids == (first[0].event_id, second[0].event_id)  # history is kept

        context = build_triage_context(ctx(), store, window, {"somebody_else"})

        assert [m.event.event_id for m in context.new] == [second[0].event_id]


def test_a_retracted_trigger_is_refused_by_the_context_builder_and_history_skips_it(
    w: World,
) -> None:
    delete_msg(w, 1)
    builder = ContextBuilder(w.store, w.clock)

    def request(**changes: Any) -> ContextRequest:
        fields: dict[str, Any] = {
            "condition": ContextCondition.B0,
            "connection_ids": (SOURCE_CONN,),
            "trigger_event_ids": (EventId("evt_2"),),
            "cutoff": w.clock.now(),
            "valid_at": w.clock.now(),
        }
        fields.update(changes)
        return ContextRequest(**fields)

    with pytest.raises(PaError) as caught:
        builder.build(w.ctx, request(trigger_event_ids=(EventId("evt_1"),)))
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    chosen = builder.build(w.ctx, request(history_exact_ids=(EventId("evt_1"), EventId("evt_3"))))
    assert [e.evidence.source_event_id for e in chosen.history] == [EventId("evt_3")]


# --- the dependents -------------------------------------------------------------------------


def second_obligation(w: World) -> Any:
    """A deadline obligation that cites evt_3, which no test deletes."""
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_3', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=SOURCE_CONN,
            resource_id=FAMILY,
            window_id="win_3",
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.DEADLINE,
            state=ObligationState.ACTIVE,
            tentative=True,
            title="Hand in the synthetic form",
            due=TimeWindow(label="Friday", uncertain=True),
            when_key=normalise_when("friday"),
            evidence=(ref(3),),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    return result.obligation_id


def test_an_obligation_that_cites_a_retracted_revision_is_flagged_for_the_owner(w: World) -> None:
    other = second_obligation(w)
    before = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert before is not None and before.state is ObligationState.ACTIVE
    reminders = rows(
        w.store,
        "SELECT job_id FROM jobs WHERE obligation_id = ? AND kind = ? AND state = ?",
        w.obligation_id,
        JobKind.OBLIGATION_REMINDER.value,
        JobState.PENDING.value,
    )
    assert reminders  # a real reminder exists to be cancelled

    delete = delete_msg(w, 1)

    flagged = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert flagged is not None
    assert flagged.state is ObligationState.WAITING_USER  # the existing "needs the owner" state
    assert flagged.revision == before.revision + 1
    history = w.obligations.history(w.ctx, w.obligation_id)
    assert (history[-1].from_state, history[-1].to_state, history[-1].reason) == (
        ObligationState.ACTIVE,
        ObligationState.WAITING_USER,
        "source_retracted",
    )
    assert (
        rows(
            w.store,
            "SELECT COUNT(*) FROM jobs WHERE obligation_id = ? AND kind = ? AND state IN (?, ?)",
            w.obligation_id,
            JobKind.OBLIGATION_REMINDER.value,
            JobState.PENDING.value,
            JobState.LEASED.value,
        )[0][0]
        == 0
    )
    untouched = w.obligations.get_obligation(w.ctx, other)
    assert untouched is not None and untouched.state is ObligationState.ACTIVE
    assert untouched.revision == 1
    result = w.store.events.retraction_for(w.ctx, delete.event_id)
    assert result is not None and result.flagged_obligation_ids == (w.obligation_id,)


def test_a_closed_obligation_is_history_and_is_not_reopened_by_a_delete(w: World) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'cancelled' WHERE obligation_id = ?", (w.obligation_id,)
        )
    delete_msg(w, 1)
    cancelled = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert cancelled is not None and cancelled.state is ObligationState.CANCELLED
    assert count(w.store, "retraction_effects", "effect = 'obligation_flagged'") == 0


def test_an_obligation_already_waiting_for_the_owner_is_recorded_without_a_new_revision(
    w: World,
) -> None:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET state = 'waiting_user' WHERE obligation_id = ?",
            (w.obligation_id,),
        )
    delete = delete_msg(w, 1)
    waiting = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert waiting is not None and (waiting.state, waiting.revision) == (
        ObligationState.WAITING_USER,
        1,
    )
    result = w.store.events.retraction_for(w.ctx, delete.event_id)
    assert result is not None and result.flagged_obligation_ids == (w.obligation_id,)


def test_pending_actions_derived_from_the_source_are_cancelled_and_dispatched_ones_are_not(
    w: World,
) -> None:
    made = make_pending_and_dispatched_actions(w)
    assert action_state(w.store, made["unknown"]) == "unknown"
    assert action_state(w.store, made["dispatching"]) == "dispatching"
    assert action_state(w.store, made["awaiting"]) == "awaiting_approval"
    assert action_state(w.store, made["ready_pinned"]) == "ready"
    assert action_state(w.store, made["ready_cited"]) == "ready"
    attempts_before = count(w.store, "dispatch_attempts")

    delete = delete_msg(w, 1)

    # Cancelled by the retraction itself, before anything tries to approve or send them.
    for name in ("awaiting", "ready_pinned", "ready_cited"):
        assert action_state(w.store, made[name]) == ActionState.CANCELLED.value, name
    # May already have reached the provider, or is unrelated: left exactly as they were.
    assert action_state(w.store, made["unknown"]) == "unknown"
    assert action_state(w.store, made["dispatching"]) == "dispatching"
    assert action_state(w.store, made["ready_unrelated"]) == "ready"
    assert count(w.store, "dispatch_attempts") == attempts_before

    result = w.store.events.retraction_for(w.ctx, delete.event_id)
    assert result is not None
    assert set(result.cancelled_action_ids) == {
        made["awaiting"],
        made["ready_pinned"],
        made["ready_cited"],
    }
    reasons = rows(
        w.store,
        "SELECT DISTINCT reason FROM retraction_effects WHERE effect = 'action_cancelled'",
    )
    assert [r[0] for r in reasons] == ["source_retracted"]


def test_a_pending_triage_job_for_a_retracted_event_is_cancelled(w: World) -> None:
    jobs = w.store.jobs
    for n in (7, 8):
        record(w, source_event(f"msg_{n}", "1", minute=n))
    created = jobs.materialize_jobs(w.ctx, LATER)
    assert {j.source_event_id for j in created} >= {
        EventId("evt_x_owner_a_msg_7_1"),
        EventId("evt_x_owner_a_msg_8_1"),
    }
    leased = jobs.lease_next(w.ctx, "worker_1", LATER, timedelta(minutes=5))
    assert leased is not None  # one job is mid-flight when the delete lands
    victim = leased.source_event_id
    assert victim is not None
    provider = rows(w.store, "SELECT provider_id FROM source_events WHERE event_id = ?", victim)[0][
        0
    ]

    record(w, source_event(provider, "revoked", EventKind.DELETE, minute=20))

    assert jobs.get_job(w.ctx, leased.job_id).state is JobState.CANCELLED  # type: ignore[union-attr] # the job exists
    with pytest.raises(PaError) as caught:  # the worker can no longer commit its result
        jobs.complete(w.ctx, leased.job_id, "worker_1", JobState.SUCCEEDED, LATER)
    assert caught.value.category is ErrorCategory.STALE_REVISION


# --- idempotence and atomicity --------------------------------------------------------------


def test_a_second_delete_changes_nothing(w: World) -> None:
    make_pending_and_dispatched_actions(w)
    first = delete_msg(w, 1)
    after_first = snapshot(w)
    assert after_first["effects"], "the first delete must have done something to compare against"

    # The same revision delivered again is a duplicate: no new event, no change.
    again = source_event("msg_1", "revoked", EventKind.DELETE, minute=5)
    assert record(w, again) is False
    assert snapshot(w) == after_first

    # A delete with another revision token is a new event and the new head, but it finds nothing
    # left to retract, so no obligation, action, job or retraction row changes.
    other = source_event("msg_1", "revoked_b", EventKind.DELETE, minute=9)
    assert record(w, other) is True
    assert snapshot(w) == after_first
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_1")
    assert head is not None and head.event_id == other[0].event_id
    # Re-applying every delete head is a no-op as well.
    assert reapply_retractions(w.store, w.ctx) == ()
    assert snapshot(w) == after_first
    result = w.store.events.retraction_for(w.ctx, first.event_id)
    assert result is not None and result.retracted_event_ids == (EventId("evt_1"),)


def test_a_fault_while_cancelling_actions_rolls_the_whole_delete_back(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = make_pending_and_dispatched_actions(w)
    before = snapshot(w)
    events_before = count(w.store, "source_events")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected fault after the obligation was flagged")

    monkeypatch.setattr("pa.ingest.retraction._cancel_actions", fail)
    with pytest.raises(RuntimeError, match="injected fault"):
        delete_msg(w, 1)

    assert snapshot(w) == before  # the obligation is not flagged either
    assert count(w.store, "source_events") == events_before
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_1")
    assert head is not None and head.event_id == EventId("evt_1")
    assert action_state(w.store, made["awaiting"]) == "awaiting_approval"

    monkeypatch.undo()
    delete_msg(w, 1)  # and the delete applies cleanly once the fault is gone
    assert action_state(w.store, made["awaiting"]) == "cancelled"


def test_a_delete_of_another_owners_object_does_not_touch_this_owner(w: World) -> None:
    mine = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert mine is not None
    foreign = source_event("msg_1", "1", owner=OTHER, connection=OTHER_CONN)
    record(w, foreign)
    foreign_delete = source_event(
        "msg_1", "revoked", EventKind.DELETE, owner=OTHER, connection=OTHER_CONN
    )
    record(w, foreign_delete)

    assert w.store.events.is_retracted(ctx(OTHER), foreign[0].event_id) is True
    assert not w.store.events.is_retracted(w.ctx, EventId("evt_1"))
    still = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert still is not None and still.state is mine.state and still.revision == mine.revision


# --- acceptance 7: the owner's erase still deletes the text ---------------------------------


def test_owner_erase_of_a_retracted_event_still_removes_its_text_and_index_rows(w: World) -> None:
    unique = source_event("msg_erase", "1", body="quokkaword secret plan", minute=2)
    record(w, unique)
    index = ChunkIndex(w.store)
    index.index_personal(w.ctx, [unique[0].event_id])
    assert count(w.store, "retrieval_chunks", "event_id = ?", unique[0].event_id) == 1

    record(w, source_event("msg_erase", "revoked", EventKind.DELETE, minute=3))

    # Retracted: the text is still stored, the derived copies are gone.
    assert count(w.store, "source_bodies", "body LIKE '%quokkaword%'") == 1
    assert count(w.store, "retrieval_chunks", "event_id = ?", unique[0].event_id) == 0
    assert w.store.events.get_body(w.ctx, unique[0].event_id) == "quokkaword secret plan"

    assert erase_event_body(w.store, w.ctx, unique[0].event_id) is True

    assert count(w.store, "source_bodies", "body LIKE '%quokkaword%'") == 0
    assert w.store.events.get_body(w.ctx, unique[0].event_id) is None
    assert (
        rows(w.store, "SELECT retention FROM source_events WHERE event_id = ?", unique[0].event_id)[
            0
        ][0]
        == RetentionState.ERASED.value
    )
    for fts in ("retrieval_chunks_fts", "evidence_fts"):
        with w.store.db.reader() as conn:
            matches = conn.execute(
                f"SELECT COUNT(*) FROM {fts} WHERE {fts} MATCH 'quokkaword'"  # noqa: S608 - fixed names
            ).fetchone()[0]
        assert matches == 0, fts
    # The tombstone and the retraction record stay: erasing text is not un-retracting.
    assert w.store.events.is_retracted(w.ctx, unique[0].event_id) is True


# --- end to end through a real adapter ----------------------------------------------------------


@pytest.mark.anyio
async def test_a_whatsapp_revoke_retracts_the_message_through_the_sync_path(tmp_path: Path) -> None:
    chat = "120363000000000001@g.us"
    friend = "351000000001@s.whatsapp.net"
    principal = "351000000099@s.whatsapp.net"
    conn_id = ConnectionId("conn_wa_retract")
    owner = OwnerId("owner_wa_retract")
    owner_ctx = ctx(owner)
    with open_store(tmp_path / "wa.db") as store:
        store.connections.register_connection(
            owner_ctx,
            Connection(
                connection_id=conn_id,
                owner_id=owner,
                provider="whatsapp",
                provider_principal=principal,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        bridge = FakeChatBridge()
        bridge.add_message(chat, "m1", "dinner on friday?", sender=friend)
        adapter = WhatsAppAdapter(
            bridge,
            owner_id=owner,
            connection_id=conn_id,
            principal=principal,
            selected_chats=(chat,),
            sent_messages=StoredSentMessages(store, owner),
        )
        runner = SyncRunner(store.sync, store.jobs)
        await runner.run_once(owner_ctx, adapter, conn_id, T0 + MINUTE)
        (message,) = store.events.list_events(owner_ctx)
        assert not store.events.is_retracted(owner_ctx, message.event_id)

        bridge.add_revoke(chat, "m1")
        await runner.run_once(owner_ctx, adapter, conn_id, T0 + 2 * MINUTE)

        assert store.events.is_retracted(owner_ctx, message.event_id)
        assert store.events.get_body(owner_ctx, message.event_id) == "dinner on friday?"
        head = store.events.get_head(owner_ctx, conn_id, message.provider_id)
        assert head is not None and head.event_kind is EventKind.DELETE


# --- inside D3.9's per-event SAVEPOINT --------------------------------------------------------

FINGERPRINT = payload_hash({"query": "retraction"})


def _sync_store(tmp_path: Path) -> Store:
    store = open_store(tmp_path / "sync_retract.db")
    store.connections.register_connection(
        ctx(),
        Connection(
            connection_id=SOURCE_CONN,
            owner_id=OWNER,
            provider="fake_mail",
            provider_principal="principal_fake",
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        T0,
    )
    return store


def _publish(store: Store, *specs: tuple[str, str, str, EventKind], final: str, at: Any) -> Any:
    batch = store.sync.begin_batch(ctx(), SOURCE_CONN, FINGERPRINT, at)
    staged = tuple(
        FakeProvider.stage_item(batch, FakeItem(provider_id=p, text=text, revision=rev, kind=kind))
        for p, text, rev, kind in specs
    )
    batch = store.sync.stage_page(
        ctx(),
        batch.batch_id,
        ProviderPage(items=staged, final_token=final),
        at,
        requested_page=None,
    )
    return store.sync.publish_batch(ctx(), batch.batch_id, at)


def test_a_delete_published_in_a_batch_retracts_the_object_and_the_cursor_advances(
    tmp_path: Path,
) -> None:
    with _sync_store(tmp_path) as store:
        _publish(store, ("m1", "plan one", "1", EventKind.MESSAGE), final="t1", at=T0)
        receipt = _publish(store, ("m1", "", "gone", EventKind.DELETE), final="t2", at=T0 + MINUTE)
        assert receipt.quarantined_count == 0
        first = store.events.find_event(ctx(), SOURCE_CONN, "m1", "1")
        assert first is not None and store.events.is_retracted(ctx(), first.event_id)
        cursor = store.sync.get_cursor(ctx(), SOURCE_CONN, FINGERPRINT)
        assert cursor is not None and cursor.token == "t2"


def test_a_retraction_that_hits_invalid_input_stops_the_publication_not_quarantines_the_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D3.9 quarantines an `invalid_input` event and publishes the rest. For a delete that would
    leave the deleted text retrievable with the cursor past it, so the retraction re-raises it
    under another category and the whole publication rolls back to be retried."""
    with _sync_store(tmp_path) as store:
        _publish(store, ("m1", "plan one", "1", EventKind.MESSAGE), final="t1", at=T0)

        def refuse(*args: Any, **kwargs: Any) -> None:
            raise PaError(ErrorCategory.INVALID_INPUT, "a dependent row is unusable")

        monkeypatch.setattr("pa.ingest.retraction._flag_obligations", refuse)
        with pytest.raises(PaError) as caught:
            _publish(
                store,
                ("m2", "another", "1", EventKind.MESSAGE),
                ("m1", "", "gone", EventKind.DELETE),
                final="t2",
                at=T0 + MINUTE,
            )
        assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

        assert store.sync.list_quarantine(ctx(), SOURCE_CONN) == ()  # not quarantined
        assert [e.provider_id for e in store.events.list_events(ctx())] == ["m1"]  # all undone
        first = store.events.find_event(ctx(), SOURCE_CONN, "m1", "1")
        assert first is not None and not store.events.is_retracted(ctx(), first.event_id)
        cursor = store.sync.get_cursor(ctx(), SOURCE_CONN, FINGERPRINT)
        assert cursor is not None and cursor.token == "t1"  # the cursor did not advance

        monkeypatch.undo()  # and the same batch applies cleanly once the fault is gone
        _publish(store, ("m1", "", "gone", EventKind.DELETE), final="t2", at=T0 + 2 * MINUTE)
        assert store.events.is_retracted(ctx(), first.event_id)


def test_any_other_error_during_retraction_also_aborts_the_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _sync_store(tmp_path) as store:
        _publish(store, ("m1", "plan one", "1", EventKind.MESSAGE), final="t1", at=T0)

        def crash(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("injected fault during retraction")

        monkeypatch.setattr("pa.ingest.retraction._cancel_actions", crash)
        with pytest.raises(RuntimeError, match="injected fault"):
            _publish(store, ("m1", "", "gone", EventKind.DELETE), final="t2", at=T0 + MINUTE)
        assert store.sync.list_quarantine(ctx(), SOURCE_CONN) == ()
        assert len(store.events.list_events(ctx())) == 1


# --- deletes are bound to the author -------------------------------------------------------------

ALICE = "alice_handle"
MALLORY = "mallory_handle"


def evidence_of(event: SourceEvent) -> EvidenceRef:
    return EvidenceRef(
        source_event_id=event.event_id,
        revision=event.revision,
        provider_id=event.provider_id,
        span_start=0,
        span_end=5,
        observed_at=event.observed_at,
    )


def obligation_citing(
    w: World,
    event: SourceEvent,
    window_id: str,
    when: str,
    *,
    connection: ConnectionId = SOURCE_CONN,
) -> Any:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES (?, ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (window_id, OWNER, connection, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    result = w.obligations.create_or_link(
        w.ctx,
        ObligationLinkCommand(
            owner_id=OWNER,
            connection_id=connection,
            resource_id=FAMILY,
            window_id=window_id,
            intent=LinkIntent.UPSERT,
            kind=ObligationKind.DEADLINE,
            state=ObligationState.ACTIVE,
            tentative=True,
            title=f"Synthetic task {when}",
            due=TimeWindow(label=when, uncertain=True),
            when_key=normalise_when(when),
            evidence=(evidence_of(event),),
            requested_at=T0,
        ),
    )
    assert result.obligation_id is not None
    return result.obligation_id


def notice_citing(w: World, event: SourceEvent, key: str) -> Any:
    proposed = w.actions.propose(
        w.ctx,
        notice_payload(w, f"Note {key}"),
        intent_key=f"n:{key}",
        evidence=(evidence_of(event),),
        now=w.clock.now(),
    )
    assert proposed.state is ActionState.READY
    return proposed.proposal.action_id


def routes_of(w: World) -> dict[str, tuple[str, str | None]]:
    return {
        r["event_id"]: (r["route"], r["reason"])
        for r in rows(w.store, "SELECT event_id, route, reason FROM event_routes")
    }


def test_a_revoke_from_another_sender_retracts_nothing_and_cancels_nothing(w: World) -> None:
    message = source_event("msg_a", "1", body="synthetic plan by alice", author=ALICE)
    record(w, message)
    obligation = obligation_citing(w, message[0], "win_a", "friday")
    action = notice_citing(w, message[0], "a")
    before = snapshot(w)

    revoke = source_event("msg_a", "revoked", EventKind.DELETE, minute=5, author=MALLORY)
    assert record(w, revoke) is True  # stored for the record

    assert snapshot(w) == before  # nothing retracted, flagged or cancelled
    assert not w.store.events.is_retracted(w.ctx, message[0].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
    assert head is not None and head.event_id == message[0].event_id  # the head did not move
    assert action_state(w.store, action) == "ready"
    still = w.obligations.get_obligation(w.ctx, obligation)
    assert still is not None and still.state is ObligationState.ACTIVE
    assert w.store.events.get_body(w.ctx, message[0].event_id) == "synthetic plan by alice"
    w.store.jobs.materialize_jobs(w.ctx, LATER)
    assert routes_of(w)[revoke[0].event_id] == ("skipped", "delete_not_by_author")


def test_a_pre_emptive_revoke_from_a_non_author_does_not_retract_the_later_real_message(
    w: World,
) -> None:
    record(w, source_event("msg_late", "revoked", EventKind.DELETE, minute=1, author=MALLORY))
    real = source_event("msg_late", "1", body="synthetic plan by alice", minute=2, author=ALICE)
    record(w, real)

    assert not w.store.events.is_retracted(w.ctx, real[0].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_late")
    assert head is not None and head.event_id == real[0].event_id  # the message is the head
    created = w.store.jobs.materialize_jobs(w.ctx, LATER)
    assert real[0].event_id in {j.source_event_id for j in created}  # and it is triaged


def test_the_authors_own_revoke_retracts_and_cancels(w: World) -> None:
    message = source_event("msg_a", "1", body="synthetic plan by alice", author=ALICE)
    record(w, message)
    obligation = obligation_citing(w, message[0], "win_a", "friday")
    action = notice_citing(w, message[0], "a")

    record(w, source_event("msg_a", "revoked", EventKind.DELETE, minute=5, author=ALICE))

    assert w.store.events.is_retracted(w.ctx, message[0].event_id)
    flagged = w.obligations.get_obligation(w.ctx, obligation)
    assert flagged is not None and flagged.state is ObligationState.WAITING_USER
    assert action_state(w.store, action) == "cancelled"


def test_the_owners_revoke_of_their_own_message_binds_through_the_connection_principal(
    w: World,
) -> None:
    """A from_me revision's author is the connection's principal, whatever handle form the
    bridge reported for the sender."""
    mine = source_event("msg_mine", "1", author="owner_lid_form", from_me=True)
    record(w, mine)
    record(w, source_event("msg_mine", "revoked", EventKind.DELETE, minute=5, author="principal_1"))
    assert w.store.events.is_retracted(w.ctx, mine[0].event_id)

    other = source_event("msg_other", "1", author="owner_lid_form", from_me=True)
    record(w, other)
    record(w, source_event("msg_other", "revoked", EventKind.DELETE, minute=5, author=MALLORY))
    assert not w.store.events.is_retracted(w.ctx, other[0].event_id)


def test_a_delete_for_a_never_seen_object_retracts_the_late_original_only_by_its_author(
    w: World,
) -> None:
    record(w, source_event("msg_x", "revoked", EventKind.DELETE, minute=1, author=ALICE))
    original = source_event("msg_x", "1", minute=2, author=ALICE)
    record(w, original)
    assert w.store.events.is_retracted(w.ctx, original[0].event_id)  # by its author: hidden

    record(w, source_event("msg_y", "revoked", EventKind.DELETE, minute=1, author=ALICE))
    stranger = source_event("msg_y", "1", minute=2, author=MALLORY)
    record(w, stranger)
    assert not w.store.events.is_retracted(w.ctx, stranger[0].event_id)  # not the revoker's


def test_a_delete_with_no_sender_binds_unconditionally_as_gmail_deletes_do(w: World) -> None:
    mail = source_event("mail_1", "1", EventKind.EMAIL, author="someone@example.test")
    record(w, mail)
    record(w, source_event("mail_1", "gone", EventKind.DELETE, minute=5, author=None))
    assert w.store.events.is_retracted(w.ctx, mail[0].event_id)


# --- the same provider ID on two connections ---------------------------------------------------


def test_a_delete_on_one_connection_leaves_the_same_provider_id_on_another_alone(
    w: World,
) -> None:
    other = source_event("msg_1", "1", body="synthetic twin on B", connection=CONTROL_CONN)
    record(w, other)
    b_obligation = obligation_citing(w, other[0], "win_b", "monday", connection=CONTROL_CONN)
    b_action = notice_citing(w, other[0], "b")
    a_action = w.actions.propose(
        w.ctx,
        notice_payload(w, "Note a"),
        intent_key="n:a",
        evidence=(ref(1),),
        now=w.clock.now(),
    ).proposal.action_id

    delete_msg(w, 1)  # on SOURCE_CONN

    assert w.store.events.is_retracted(w.ctx, EventId("evt_1"))
    assert not w.store.events.is_retracted(w.ctx, other[0].event_id)
    assert w.store.events.get_head(w.ctx, CONTROL_CONN, "msg_1") is not None
    kept = w.obligations.get_obligation(w.ctx, b_obligation)
    assert kept is not None and kept.state is ObligationState.ACTIVE and kept.revision == 1
    assert action_state(w.store, b_action) == "ready"
    assert action_state(w.store, a_action) == "cancelled"  # A's own dependent was cancelled


# --- a delete and quarantined poison items in one batch -------------------------------------------


def test_a_delete_and_a_poison_item_in_one_batch_both_take_effect_correctly(
    tmp_path: Path,
) -> None:
    with _sync_store(tmp_path) as store:
        _publish(
            store,
            ("m1", "plan one", "1", EventKind.MESSAGE),
            ("poison", "original", "1", EventKind.MESSAGE),
            final="t1",
            at=T0,
        )
        receipt = _publish(
            store,
            ("m1", "", "gone", EventKind.DELETE),
            ("poison", "other text under the same revision", "1", EventKind.MESSAGE),
            ("m3", "fresh", "1", EventKind.MESSAGE),
            final="t2",
            at=T0 + MINUTE,
        )
        assert receipt.quarantined_count == 1  # the poison item was set aside alone
        first = store.events.find_event(ctx(), SOURCE_CONN, "m1", "1")
        assert first is not None and store.events.is_retracted(ctx(), first.event_id)
        assert store.events.find_event(ctx(), SOURCE_CONN, "m3", "1") is not None
        poison = store.events.find_event(ctx(), SOURCE_CONN, "poison", "1")
        assert poison is not None and not store.events.is_retracted(ctx(), poison.event_id)
        cursor = store.sync.get_cursor(ctx(), SOURCE_CONN, FINGERPRINT)
        assert cursor is not None and cursor.token == "t2"


# --- intake of a revision of an erased object -----------------------------------------------------


def test_a_new_revision_of_an_object_the_owner_erased_is_not_stored_again(w: World) -> None:
    first = source_event("msg_erased", "1", body="synthetic erased words", minute=1)
    record(w, first)
    assert erase_event_body(w.store, w.ctx, first[0].event_id) is True

    # Direct intake refuses it; the same erased revision is still a plain duplicate.
    again = source_event("msg_erased", "readded:9", body="synthetic erased words", minute=2)
    with pytest.raises(PaError) as caught:
        record(w, again)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert record(w, first) is False
    assert count(w.store, "source_bodies", "body LIKE '%erased words%'") == 0
    assert w.store.events.is_listed_forgotten(again[0]) is True


# --- the write fences ---------------------------------------------------------------------------


def test_a_new_action_cannot_cite_a_retracted_revision(w: World) -> None:
    delete_msg(w, 1)
    with pytest.raises(PaError) as caught:
        w.actions.propose(
            w.ctx,
            notice_payload(w, "Cites a deleted message"),
            intent_key="n:fence",
            evidence=(ref(1),),
            now=w.clock.now(),
        )
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


def test_a_new_obligation_link_cannot_cite_a_retracted_revision_but_a_cancel_still_works(
    w: World,
) -> None:
    delete_msg(w, 1)
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO conversation_windows (window_id, owner_id, connection_id, resource_id,"
            " state, opened_at, last_event_at, total_bytes, closed_at, close_reason)"
            " VALUES ('win_fence', ?, ?, ?, 'closed', ?, ?, 10, ?, 'quiet')",
            (OWNER, SOURCE_CONN, FAMILY, to_text(T0), to_text(T0), to_text(T0)),
        )
    command = ObligationLinkCommand(
        owner_id=OWNER,
        connection_id=SOURCE_CONN,
        resource_id=FAMILY,
        window_id="win_fence",
        intent=LinkIntent.UPSERT,
        kind=ObligationKind.DEADLINE,
        state=ObligationState.ACTIVE,
        tentative=True,
        title="Cites a deleted message",
        due=TimeWindow(label="friday", uncertain=True),
        when_key=normalise_when("friday"),
        evidence=(ref(1),),
        requested_at=T0,
    )
    with pytest.raises(PaError) as caught:
        w.obligations.create_or_link(w.ctx, command)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    # The flagged obligation cites the retracted revision; the owner can still cancel it.
    cancel_obligation(w)
    cancelled = w.obligations.get_obligation(w.ctx, w.obligation_id)
    assert cancelled is not None and cancelled.state is ObligationState.CANCELLED


def test_a_triage_result_cannot_publish_over_a_retracted_source(w: World) -> None:
    w.store.jobs.materialize_jobs(w.ctx, LATER)
    leased = w.store.jobs.lease_next(w.ctx, "worker_1", LATER, timedelta(minutes=5))
    assert leased is not None
    gone = w.store.events.get_event(w.ctx, EventId("evt_2"))
    kept = w.store.events.get_event(w.ctx, EventId("evt_3"))
    assert gone is not None and kept is not None
    delete_msg(w, 2)
    runs = RunRepository(w.store.db)

    with w.store.writer.transaction() as conn:
        runs.validate_in(conn, w.ctx, leased.job_id, "worker_1", LATER, (kept,))  # still fine
    with pytest.raises(PaError) as caught, w.store.writer.transaction() as conn:
        runs.validate_in(conn, w.ctx, leased.job_id, "worker_1", LATER, (gone,))
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE


# --- a forged revoke must not block the author's real one (F1), through the real adapter ---------

_CHAT = "120363000000000001@g.us"
_ALICE = "351000000001@s.whatsapp.net"
_MALLORY = "351000000002@s.whatsapp.net"
_PRINCIPAL = "351000000099@s.whatsapp.net"


class _WaWorld:
    def __init__(self, store: Store, owner: OwnerId, connection: ConnectionId) -> None:
        self.store, self.owner, self.connection = store, owner, connection
        self.bridge = FakeChatBridge()
        self.adapter = WhatsAppAdapter(
            self.bridge,
            owner_id=owner,
            connection_id=connection,
            principal=_PRINCIPAL,
            selected_chats=(_CHAT,),
            sent_messages=StoredSentMessages(store, owner),
        )
        self.runner = SyncRunner(store.sync, store.jobs)
        self.ctx = ctx(owner)
        self.minute = 0

    async def sync(self) -> None:
        self.minute += 1
        await self.runner.run_once(
            self.ctx, self.adapter, self.connection, T0 + self.minute * MINUTE
        )

    def message(self) -> SourceEvent:
        return next(
            e for e in self.store.events.list_events(self.ctx) if e.event_kind is EventKind.MESSAGE
        )

    def retracted(self) -> bool:
        return self.store.events.is_retracted(self.ctx, self.message().event_id)


@pytest.fixture
def wa(tmp_path: Path) -> Iterator[_WaWorld]:
    owner, connection = OwnerId("owner_wa_f1"), ConnectionId("conn_wa_f1")
    with open_store(tmp_path / "wa_f1.db") as store:
        store.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=connection,
                owner_id=owner,
                provider="whatsapp",
                provider_principal=_PRINCIPAL,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        yield _WaWorld(store, owner, connection)


@pytest.mark.anyio
async def test_a_forged_revoke_then_the_authors_real_revoke_retracts_the_message(
    wa: _WaWorld,
) -> None:
    wa.bridge.add_message(_CHAT, "m1", "secret plan", sender=_ALICE)
    await wa.sync()
    wa.bridge.add_revoke(_CHAT, "m1", sender=_MALLORY)
    await wa.sync()
    assert not wa.retracted()  # refused, as it should be
    wa.bridge.add_revoke(_CHAT, "m1", sender=_ALICE)
    await wa.sync()

    assert wa.retracted()  # the real revoke is not a duplicate of the forged one
    head = wa.store.events.get_head(wa.ctx, wa.connection, wa.message().provider_id)
    assert head is not None and head.event_kind is EventKind.DELETE
    assert wa.store.events.get_body(wa.ctx, wa.message().event_id) == "secret plan"


@pytest.mark.anyio
async def test_a_pre_emptive_forged_revoke_then_the_message_then_the_authors_revoke(
    wa: _WaWorld,
) -> None:
    wa.bridge.add_revoke(_CHAT, "m1", sender=_MALLORY)  # before the message exists here
    await wa.sync()
    wa.bridge.add_message(_CHAT, "m1", "secret plan", sender=_ALICE)
    await wa.sync()
    assert not wa.retracted()  # a stranger's revoke does not hide the real message
    wa.bridge.add_revoke(_CHAT, "m1", sender=_ALICE)
    await wa.sync()
    assert wa.retracted()


@pytest.mark.anyio
async def test_the_owners_own_revoke_after_a_counterparts_forged_one_retracts(
    wa: _WaWorld,
) -> None:
    wa.bridge.add_message(_CHAT, "m1", "my note", sender=_PRINCIPAL, from_me=True)
    await wa.sync()
    wa.bridge.add_revoke(_CHAT, "m1", sender=_ALICE)  # the counterpart tries to delete it
    await wa.sync()
    assert not wa.retracted()
    wa.bridge.add_revoke(_CHAT, "m1", sender=_PRINCIPAL, from_me=True)
    await wa.sync()
    assert wa.retracted()


@pytest.mark.anyio
async def test_the_same_senders_revoke_delivered_twice_is_still_one_event(wa: _WaWorld) -> None:
    wa.bridge.add_message(_CHAT, "m1", "secret plan", sender=_ALICE)
    await wa.sync()
    wa.bridge.add_revoke(_CHAT, "m1", sender=_ALICE)
    wa.bridge.add_revoke(_CHAT, "m1", sender=_ALICE)
    await wa.sync()
    deletes = [e for e in wa.store.events.list_events(wa.ctx) if e.event_kind is EventKind.DELETE]
    assert len(deletes) == 1 and wa.retracted()


# --- an erased sibling must not stop the author's delete -----------------------------------


def test_the_authors_revoke_still_retracts_the_live_edit_after_the_original_was_erased(
    w: World,
) -> None:
    original = source_event("msg_e", "1", body="synthetic first words", author=ALICE, minute=1)
    edit = source_event("msg_e", "2", EventKind.EDIT, body="synthetic edited words", author=ALICE)
    record(w, original)
    record(w, edit)
    assert erase_event_body(w.store, w.ctx, original[0].event_id) is True

    revoke = source_event("msg_e", "revoked", EventKind.DELETE, minute=5, author=ALICE)
    assert record(w, revoke) is True  # stored, not suppressed by the erased sibling

    assert w.store.events.is_retracted(w.ctx, edit[0].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_e")
    assert head is not None and head.event_id == revoke[0].event_id
    # And the erased original still cannot be revived by a new non-delete revision.
    again = source_event("msg_e", "3", EventKind.EDIT, body="synthetic back again", author=ALICE)
    with pytest.raises(PaError):
        record(w, again)


def test_the_same_delete_revision_from_another_sender_is_refused_loudly_not_taken_for_a_duplicate(
    w: World,
) -> None:
    """Adapters must put the sender in a delete's revision; if one does not, the store says so
    instead of letting a stranger's stored revoke swallow the author's."""
    message = source_event("msg_a", "1", author=ALICE)
    record(w, message)
    record(w, source_event("msg_a", "revoked", EventKind.DELETE, minute=5, author=MALLORY))
    with pytest.raises(PaError) as caught:
        record(w, source_event("msg_a", "revoked", EventKind.DELETE, minute=6, author=ALICE))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    # The same sender repeating it stays a duplicate.
    assert (
        record(w, source_event("msg_a", "revoked", EventKind.DELETE, minute=5, author=MALLORY))
        is False
    )


def text_delete(provider_id: str, text: str) -> tuple[SourceEvent, str]:
    item = source_event(provider_id, "gone", EventKind.DELETE, minute=5)
    return item[0].model_copy(update={"content_hash": content_hash(text)}), text


def test_a_delete_that_carries_text_is_refused_and_stores_no_text_even_for_an_erased_object(
    w: World,
) -> None:
    mail = source_event("mail_x", "1", EventKind.EMAIL, body="synthetic erased mail words")
    record(w, mail)
    assert erase_event_body(w.store, w.ctx, mail[0].event_id) is True

    with pytest.raises(PaError) as caught:
        record(w, text_delete("mail_x", "leaked quokkaword text"))
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert count(w.store, "source_bodies", "body LIKE '%quokkaword%'") == 0
    assert count(w.store, "source_events", "provider_id = 'mail_x'") == 1  # no delete stored
    # An empty delete of the same erased object is still welcome.
    assert record(w, source_event("mail_x", "gone", EventKind.DELETE, minute=6)) is True


def test_a_text_bearing_delete_in_a_batch_is_quarantined_and_stores_no_text(
    tmp_path: Path,
) -> None:
    with _sync_store(tmp_path) as store:
        _publish(store, ("m1", "plan one", "1", EventKind.MESSAGE), final="t1", at=T0)
        receipt = _publish(
            store,
            ("m1", "leaked quokkaword text", "gone", EventKind.DELETE),
            final="t2",
            at=T0 + MINUTE,
        )
        assert receipt.quarantined_count == 1
        assert count(store, "source_bodies", "body LIKE '%quokkaword%'") == 0


# --- D3.16: a stranger's delete cannot undo the author's, in any delivery order ------------


def _crossed(w: World, order: tuple[str, ...]) -> dict[str, SourceEvent]:
    items = {
        "author": source_event("msg_c", "author-del", EventKind.DELETE, minute=1, author=ALICE),
        "stranger": source_event(
            "msg_c", "stranger-del", EventKind.DELETE, minute=2, author=MALLORY
        ),
        "message": source_event("msg_c", "1", minute=3, author=ALICE, body="synthetic plan"),
    }
    for name in order:
        assert record(w, items[name]) is True
    return {name: item[0] for name, item in items.items()}


@pytest.mark.parametrize("order", list(permutations(("author", "stranger", "message"))))
def test_the_authors_delete_binds_the_message_in_every_delivery_order(
    w: World, order: tuple[str, ...]
) -> None:
    events = _crossed(w, order)

    assert w.store.events.is_retracted(w.ctx, events["message"].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_c")
    assert head is not None and head.event_kind is EventKind.DELETE
    # The text and the history are kept; the author's delete is what retracted it.
    assert w.store.events.get_body(w.ctx, events["message"].event_id) == "synthetic plan"
    result = w.store.events.retraction_for(w.ctx, events["author"].event_id)
    assert result is not None and events["message"].event_id in result.retracted_event_ids
    stranger = w.store.events.retraction_for(w.ctx, events["stranger"].event_id)
    assert stranger is not None and stranger.retracted_event_ids == ()


@pytest.mark.parametrize("order", list(permutations(("stranger", "message"))))
def test_a_strangers_delete_alone_never_removes_the_authors_message(
    w: World, order: tuple[str, ...]
) -> None:
    items = {
        "stranger": source_event(
            "msg_s", "stranger-del", EventKind.DELETE, minute=2, author=MALLORY
        ),
        "message": source_event("msg_s", "1", minute=3, author=ALICE),
    }
    for name in order:
        record(w, items[name])

    assert not w.store.events.is_retracted(w.ctx, items["message"][0].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_s")
    assert head is not None and head.event_id == items["message"][0].event_id


def test_an_edit_after_the_authors_delete_is_retracted_even_when_a_strangers_delete_is_the_head(
    w: World,
) -> None:
    _crossed(w, ("author", "stranger"))
    edit = source_event("msg_c", "2", minute=4, author=ALICE, body="synthetic edited plan")
    record(w, edit)

    assert w.store.events.is_retracted(w.ctx, edit[0].event_id)


def test_another_authors_message_is_not_bound_by_two_deletes_that_are_not_theirs(w: World) -> None:
    """[alice's delete, mallory's delete, message by carol]: a delete binds only a message by its
    own sender, so neither delete retracts carol's message."""
    record(w, source_event("msg_d", "del-a", EventKind.DELETE, minute=1, author=ALICE))
    record(w, source_event("msg_d", "del-b", EventKind.DELETE, minute=2, author=MALLORY))
    theirs = source_event("msg_d", "1", minute=3, author="carol_handle")
    record(w, theirs)

    assert not w.store.events.is_retracted(w.ctx, theirs[0].event_id)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_d")
    assert head is not None and head.event_id == theirs[0].event_id


# --- edits are bound to the author (audit 2, finding 16) -----------------------------------------


def test_an_edit_by_someone_else_is_stored_but_never_the_head(w: World) -> None:
    message = source_event("msg_a", "1", body="synthetic plan by alice friday", author=ALICE)
    record(w, message)
    forged = source_event(
        "msg_a", "edit:x", EventKind.EDIT, body="synthetic plan cancelled", minute=3, author=MALLORY
    )
    record(w, forged)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
    assert head is not None and head.event_id == message[0].event_id
    assert w.store.events.get_event(w.ctx, forged[0].event_id) is not None  # kept as history


def test_an_edit_by_the_author_becomes_the_head(w: World) -> None:
    record(w, source_event("msg_a", "1", body="synthetic plan by alice friday", author=ALICE))
    edit = source_event(
        "msg_a", "edit:y", EventKind.EDIT, body="synthetic plan moved", minute=3, author=ALICE
    )
    record(w, edit)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
    assert head is not None and head.event_id == edit[0].event_id


def test_a_strangers_second_edit_is_not_vouched_for_by_their_first(w: World) -> None:
    original = source_event("msg_a", "1", body="synthetic plan by alice friday", author=ALICE)
    record(w, original)
    for n, minute in ((1, 3), (2, 4)):
        record(
            w,
            source_event(
                "msg_a",
                f"edit:m{n}",
                EventKind.EDIT,
                body=f"forged {n}",
                minute=minute,
                author=MALLORY,
            ),
        )
        head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
        assert head is not None and head.event_id == original[0].event_id


def test_the_authors_repeated_edits_each_advance_the_head_in_order(w: World) -> None:
    record(w, source_event("msg_a", "1", body="synthetic plan by alice friday", author=ALICE))
    for n, minute in ((1, 3), (2, 4)):
        edit = source_event(
            "msg_a", f"edit:a{n}", EventKind.EDIT, body=f"edit {n}", minute=minute, author=ALICE
        )
        record(w, edit)
        head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
        assert head is not None and head.event_id == edit[0].event_id


def test_a_strangers_refused_edit_does_not_vouch_for_their_delete(w: World) -> None:
    original = source_event("msg_a", "1", body="synthetic plan by alice friday", author=ALICE)
    record(w, original)
    record(
        w,
        source_event("msg_a", "edit:m", EventKind.EDIT, body="forged", minute=3, author=MALLORY),
    )
    revoke = source_event("msg_a", "revoked", EventKind.DELETE, minute=4, author=MALLORY)
    record(w, revoke)
    head = w.store.events.get_head(w.ctx, SOURCE_CONN, "msg_a")
    assert head is not None and head.event_id == original[0].event_id
    assert not w.store.events.is_retracted(w.ctx, original[0].event_id)
    assert count(w.store, "refused_deletes", "event_id = ?", revoke[0].event_id) == 1


def test_a_refused_edit_text_is_not_searchable_or_readable(w: World) -> None:
    original = source_event("msg_a", "1", body="zebracorn plan by alice", author=ALICE)
    forged = source_event(
        "msg_a", "edit:x", EventKind.EDIT, body="zebracorn forged", minute=3, author=MALLORY
    )
    record(w, original)
    record(w, forged)
    assert w.store.events.is_retracted(w.ctx, forged[0].event_id)  # the retraction hides it
    index = ChunkIndex(w.store)
    index.index_personal(w.ctx, [original[0].event_id, forged[0].event_id])
    chunk_query = ChunkQuery.model_validate(
        {"corpora": (Corpus.PERSONAL,), "query": "zebracorn", "cutoff": LATER, "now": LATER}
    )
    assert [h.event_id for h in index.search(w.ctx, chunk_query).hits] == [original[0].event_id]
    query = RetrievalQuery.model_validate(
        {"connection_ids": (SOURCE_CONN,), "cutoff": LATER, "query": "zebracorn"}
    )
    found = EvidenceRetriever(w.store).search(w.ctx, query)
    assert [e.evidence.source_event_id for e in found.excerpts] == [original[0].event_id]
    read = EvidenceRetriever(w.store).read(
        w.ctx, (forged[0].event_id,), connection_ids=(SOURCE_CONN,), cutoff=LATER
    )
    assert read.excerpts == ()


def test_a_refused_edit_is_not_shown_to_the_model_from_a_triage_window(tmp_path: Path) -> None:
    with open_store(tmp_path / "windows.db") as store:
        store.connections.register_connection(
            ctx(),
            Connection(
                connection_id=SOURCE_CONN,
                owner_id=OWNER,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
        windows = WindowRepository(store.db)
        original = source_event("msg_a", "1", minute=1, author=ALICE)
        forged = source_event(
            "msg_a", "edit:x", EventKind.EDIT, body="forged", minute=2, author=MALLORY
        )
        for item in (original, forged):
            store.events.record_source_event(ctx(), *item)
            windows.admit_event(ctx(), item[0].event_id)
        (window,) = windows.close_due_windows(ctx(), LATER + timedelta(hours=1))
        context = build_triage_context(ctx(), store, window, {"somebody_else"})
        assert forged[0].event_id not in [m.event.event_id for m in context.new]
