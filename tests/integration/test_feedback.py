"""Authenticated correction and replay boundaries over migrated synthetic SQLite."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    EvidenceRef,
    FactAuthority,
    FactDelta,
    FactOperation,
    FeedbackCommand,
    FeedbackKind,
    MemoryPage,
    ProjectionRequest,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TimeWindow,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.facts import FactService
from pa.memory.identity import IdentityService

NOW = datetime(2026, 10, 24, 9, tzinfo=UTC)
OWNER = OwnerId("owner_feedback")
OTHER = OwnerId("owner_other")
CID = ConnectionId("conn_feedback")


def context(
    owner: OwnerId = OWNER,
    channel: TrustedChannel = TrustedChannel.CLI,
    mode: RuntimeMode = RuntimeMode.FIXTURE,
) -> TrustedContext:
    return issue_trusted_context(owner, channel, mode)


@dataclass
class World:
    store: Store
    clock: VirtualClock
    subject: EntityId
    ref: EvidenceRef

    def source(self, key: str) -> EvidenceRef:
        body = f"Synthetic evidence {key}"
        event = SourceEvent(
            event_id=EventId(f"evt_{key}"),
            owner_id=OWNER,
            connection_id=CID,
            connection_generation=1,
            provider_id=f"synthetic_{key}",
            revision="1",
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=EventKind.MESSAGE,
            provider_principal="synthetic",
            resource_id="synthetic_chat",
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=NOW,
                zone="Europe/Brussels",
            ),
            observed_at=NOW,
            content_hash=content_hash(body),
        )
        self.store.events.record_source_event(context(), event, body)
        return EvidenceRef(
            source_event_id=event.event_id,
            provider_id=event.provider_id,
            revision="1",
            span_start=0,
            span_end=9,
            observed_at=NOW,
        )

    def delta(self, **changes: Any) -> FactDelta:
        fields: dict[str, Any] = dict(
            mutation_key="correction",
            subject_id=self.subject,
            predicate="destination",
            operation=FactOperation.ASSERT,
            value="north",
            effective=TimeWindow(start=NOW, uncertain=False),
            observed_at=NOW,
            evidence=(self.ref,),
            authority=FactAuthority.OWNER,
            expected_revision=0,
        )
        fields.update(changes)
        return FactDelta(**fields)

    def command(self, **changes: Any) -> FeedbackCommand:
        fields: dict[str, Any] = dict(
            feedback_key="feedback_one", kind=FeedbackKind.FACT, delta=self.delta()
        )
        fields.update(changes)
        return FeedbackCommand(**fields)

    def epoch(self) -> int:
        with self.store.db.reader() as conn:
            return conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id=?", (OWNER,)
            ).fetchone()[0]

    def page(self, **changes: Any) -> MemoryPage:
        request = ProjectionRequest(
            page_id="profile",
            subject_id=self.subject,
            connection_ids=(CID,),
            predicates=("destination",),
            valid_at=NOW,
        )
        fields: dict[str, Any] = dict(
            owner_id=OWNER,
            request=request,
            revision=1,
            owner_epoch=self.epoch(),
            cutoff=NOW,
            description="Canonical facts",
            markdown="# Synthetic",
            content_hash=content_hash("# Synthetic"),
            source_event_ids=(self.ref.source_event_id,),
        )
        fields.update(changes)
        page = MemoryPage(**fields)
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO memory_pages (owner_id,page_id,revision,owner_epoch,request_json,"
                "page_json,content_hash,state,updated_at) VALUES (?,?,?,?,?,?,?,'ready',?)",
                (
                    page.owner_id,
                    page.page_id,
                    page.revision,
                    page.owner_epoch,
                    canonical_json(page.request).decode(),
                    canonical_json(page).decode(),
                    page.content_hash,
                    to_text(NOW),
                ),
            )
        return page


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with open_store(tmp_path / "feedback.db") as store:
        clock = VirtualClock(NOW)
        for owner, cid in ((OWNER, CID), (OTHER, ConnectionId("conn_other"))):
            store.connections.register_connection(
                context(owner),
                Connection(
                    connection_id=cid,
                    owner_id=owner,
                    provider="synthetic",
                    provider_principal="synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                NOW,
            )
        subject = (
            IdentityService(store, clock).create_entity(context(), "Synthetic Person").entity_id
        )
        result = World(
            store,
            clock,
            subject,
            EvidenceRef(
                source_event_id=EventId("unused"),
                revision="1",
                provider_id="unused",
                span_start=0,
                span_end=1,
                observed_at=NOW,
            ),
        )
        result.ref = result.source("first")
        yield result


def feedback(world: World) -> Any:
    from pa.memory.feedback import FeedbackService

    return FeedbackService(world.store, world.clock)


def test_feedback_changes_current_fact_and_duplicate_is_one_mutation(world: World) -> None:
    service = feedback(world)
    command = world.command()
    with ThreadPoolExecutor(max_workers=2) as workers:
        receipts = list(workers.map(lambda _: service.apply(context(), command), range(2)))
    assert receipts[0] == receipts[1]
    assert receipts[0].feedback_key == "feedback_one"
    result = FactService(world.store, world.clock).query(
        context(), world.subject, "destination", valid_at=NOW, known_at=NOW
    )
    assert tuple(a.value for a in result.assertions) == ("north",)
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM feedback_receipts").fetchone()[0] == 1


@pytest.mark.parametrize(
    "channel,mode",
    [(TrustedChannel.WORKER, RuntimeMode.FIXTURE), (TrustedChannel.FIXTURE, RuntimeMode.PERSONAL)],
)
def test_source_channels_cannot_supply_owner_feedback(
    world: World, channel: TrustedChannel, mode: RuntimeMode
) -> None:
    with pytest.raises(PaError, match="permission_denied"):
        feedback(world).apply(context(channel=channel, mode=mode), world.command())


def test_cross_owner_feedback_cannot_write_foreign_subject(world: World) -> None:
    with pytest.raises(PaError, match="source_unavailable"):
        feedback(world).apply(context(OTHER), world.command())
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM feedback_receipts").fetchone()[0] == 0


@pytest.mark.parametrize(
    "kind,predicate",
    [
        (FeedbackKind.PERMISSION, "destination"),
        (FeedbackKind.FACT, "permissions.calendar"),
        (FeedbackKind.FACT, "policy_revision"),
        (FeedbackKind.PREFERENCE, "preference.approval"),
        (FeedbackKind.STYLE, "style.capability"),
        (FeedbackKind.TIMING, "timing.permission"),
        (FeedbackKind.FACT, "Permission.calendar"),
    ],
)
def test_permission_policy_approval_capability_feedback_is_denied(
    world: World, kind: FeedbackKind, predicate: str
) -> None:
    command = world.command(kind=kind, delta=world.delta(predicate=predicate))
    with pytest.raises(PaError, match="permission_denied"):
        feedback(world).apply(context(), command)


@pytest.mark.parametrize(
    "kind,predicate",
    [
        (FeedbackKind.FACT, "preference.airport"),
        (FeedbackKind.PREFERENCE, "style.reply"),
        (FeedbackKind.STYLE, "destination"),
        (FeedbackKind.TIMING, "preference.hour"),
    ],
)
def test_feedback_kinds_cannot_cross_predicate_namespaces(
    world: World, kind: FeedbackKind, predicate: str
) -> None:
    with pytest.raises(PaError, match="invalid_input"):
        feedback(world).apply(
            context(), world.command(kind=kind, delta=world.delta(predicate=predicate))
        )


def test_style_preference_and_timing_are_distinct_canonical_slots(world: World) -> None:
    service = feedback(world)
    for kind, predicate in (
        (FeedbackKind.PREFERENCE, "preference.reply"),
        (FeedbackKind.STYLE, "style.reply"),
        (FeedbackKind.TIMING, "timing.reply"),
    ):
        service.apply(
            context(),
            world.command(
                feedback_key=kind.value,
                kind=kind,
                delta=world.delta(mutation_key=kind.value, predicate=predicate),
            ),
        )
    with world.store.db.reader() as conn:
        assert {row[0] for row in conn.execute("SELECT predicate FROM fact_slots")} == {
            "preference.reply",
            "style.reply",
            "timing.reply",
        }


def test_model_copy_cannot_bypass_nested_feedback_validation(world: World) -> None:
    command = world.command().model_copy(
        update={"delta": world.delta().model_copy(update={"authority": FactAuthority.SOURCE})}
    )
    with pytest.raises(PaError, match="invalid_input"):
        feedback(world).apply(context(), command)


def test_page_edit_requires_exact_owned_current_hash_and_scope(world: World) -> None:
    page = world.page()
    command = world.command(page_id=page.page_id, expected_page_hash=page.content_hash)
    service = feedback(world)
    with pytest.raises(PaError, match="stale_revision"):
        service.apply(
            context(), command.model_copy(update={"expected_page_hash": content_hash("stale")})
        )
    with pytest.raises(PaError, match="invalid_input"):
        service.apply(
            context(), command.model_copy(update={"delta": world.delta(predicate="other")})
        )
    with pytest.raises(PaError):
        service.apply(context(OTHER), command)
    assert service.apply(context(), command).fact.revision == 1
    with world.store.db.reader() as conn:
        assert (
            conn.execute("SELECT state,page_json FROM memory_pages").fetchone()["page_json"] is None
        )
    # The successful correction itself makes the page stale. Receipt lookup precedes that CAS.
    assert service.apply(context(), command).fact.revision == 1


def test_page_subject_or_epoch_mismatch_does_not_apply(world: World) -> None:
    other = (
        IdentityService(world.store, world.clock)
        .create_entity(context(), "Other Synthetic")
        .entity_id
    )
    page = world.page()
    service = feedback(world)
    command = world.command(page_id=page.page_id, expected_page_hash=page.content_hash)
    with pytest.raises(PaError, match="invalid_input"):
        service.apply(
            context(), command.model_copy(update={"delta": world.delta(subject_id=other)})
        )
    world.source("new")
    with pytest.raises(PaError, match="stale_revision"):
        service.apply(context(), command)


def test_feedback_receipt_failure_rolls_back_fact_and_epoch(world: World) -> None:
    epoch = world.epoch()
    with world.store.writer.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER synthetic_receipt_failure BEFORE INSERT ON feedback_receipts "
            "BEGIN SELECT RAISE(ABORT,'synthetic receipt failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic receipt failure"):
        feedback(world).apply(context(), world.command())
    assert world.epoch() == epoch
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM fact_slots").fetchone()[0] == 0


def test_full_command_hash_rejects_changed_kind_or_page_under_same_key(world: World) -> None:
    service = feedback(world)
    command = world.command()
    service.apply(context(), command)
    changed = command.model_copy(
        update={"page_id": "profile", "expected_page_hash": content_hash("x")}
    )
    with pytest.raises(PaError, match="invalid_input"):
        service.apply(context(), changed)


def test_receipt_survives_erasure_and_restart_without_private_body(world: World) -> None:
    command = world.command()
    receipt = feedback(world).apply(context(), command)
    erase_event_body(world.store, context(), world.ref.source_event_id)
    with open_store(world.store.db.path) as restarted:
        from pa.memory.feedback import FeedbackService

        assert FeedbackService(restarted, world.clock).apply(context(), command) == receipt
        with restarted.db.reader() as conn:
            row = conn.execute("SELECT * FROM feedback_receipts").fetchone()
            assert "north" not in str(tuple(row))
            assert conn.execute("SELECT payload_json FROM fact_changes").fetchone()[0] is None


def test_concurrent_page_edits_commit_only_the_current_page_revision(world: World) -> None:
    page = world.page()
    commands = tuple(
        world.command(
            feedback_key=f"edit_{n}",
            page_id=page.page_id,
            expected_page_hash=page.content_hash,
            delta=world.delta(mutation_key=f"edit_{n}", value=value),
        )
        for n, value in enumerate(("north", "south"))
    )
    svc = feedback(world)

    def apply(command: FeedbackCommand) -> object:
        try:
            return svc.apply(context(), command)
        except PaError as exc:
            return exc.category

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(apply, commands))
    assert results.count(ErrorCategory.STALE_REVISION) == 1
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM feedback_receipts").fetchone()[0] == 1


def test_changed_fact_payload_reusing_feedback_key_cannot_overwrite(world: World) -> None:
    svc = feedback(world)
    svc.apply(context(), world.command())
    with pytest.raises(PaError, match="invalid_input"):
        svc.apply(context(), world.command(delta=world.delta(value="south")))
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM fact_changes").fetchone()[0] == 1
