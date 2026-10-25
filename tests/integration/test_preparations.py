"""Read-only preparation receipts never restore stale buffered content."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest

from pa.core.canonical import canonical_json, content_hash
from pa.core.ids import FactId, ObligationId
from pa.core.models import (
    FactAuthority,
    FactReceipt,
    PreparationRequest,
    TimeWindow,
    TrustedChannel,
)
from pa.core.results import PaError
from pa.db.codec import to_text
from pa.db.store import open_store
from pa.memory.facts import FactService
from tests.integration.test_feedback import CID, NOW, OTHER, OWNER, World, context
from tests.integration.test_feedback import world as feedback_world

world = feedback_world


def add_obligation(w: World, *, state: str = "active") -> ObligationId:
    with w.store.writer.transaction() as conn:
        conn.execute(
            "INSERT INTO obligations (obligation_id,owner_id,creation_key,connection_id,"
            "resource_id,kind,title,state,tentative,due_json,evidence_json,revision,closure,"
            "created_at,updated_at) VALUES ('obligation_preparation',?,?,?,'synthetic_chat',"
            "'other','Synthetic',?,0,?, ?,1,'owner_verified',?,?)",
            (
                OWNER,
                content_hash("preparation ledger"),
                CID,
                state,
                canonical_json(TimeWindow(uncertain=True)).decode(),
                canonical_json((w.ref,)).decode(),
                to_text(NOW),
                to_text(NOW),
            ),
        )
    return ObligationId("obligation_preparation")


def request(w: World, **changes: Any) -> PreparationRequest:
    fields: dict[str, Any] = dict(
        request_key="prepare_one",
        owner_epoch=w.epoch(),
        obligation_id=ObligationId("obligation_preparation"),
        expected_obligation_revision=1,
        content="Synthetic next step",
        evidence=(w.ref,),
    )
    fields.update(changes)
    return PreparationRequest(**fields)


def service(w: World) -> Any:
    from pa.obligations.preparations import PreparationService

    return PreparationService(w.store, w.clock)


def test_preparation_is_stable_read_only_replay_and_persists_on_restart(world: World) -> None:
    add_obligation(world)
    req = request(world)
    svc = service(world)
    worker = context(channel=TrustedChannel.WORKER)
    with ThreadPoolExecutor(max_workers=2) as workers:
        proposals = list(workers.map(lambda _: svc.prepare(worker, req), range(2)))
    assert proposals[0] == proposals[1]
    assert proposals[0].owner_id == OWNER
    assert svc.get(context(OTHER), proposals[0].proposal_id) is None
    with open_store(world.store.db.path) as restarted:
        from pa.obligations.preparations import PreparationService

        fresh = PreparationService(restarted, world.clock)
        assert fresh.get(context(), proposals[0].proposal_id) == proposals[0]
        assert fresh.prepare(context(), req) == proposals[0]
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert (
            conn.execute("SELECT state,revision FROM obligations").fetchone()["state"] == "active"
        )


@pytest.mark.parametrize("mutation", ["fact", "obligation", "erase", "forget", "generation"])
def test_changes_clear_content_and_replay_cannot_resurrect(world: World, mutation: str) -> None:
    add_obligation(world)
    svc = service(world)
    req = request(world)
    proposal = svc.prepare(context(), req)
    with world.store.writer.transaction() as conn:
        if mutation == "fact":
            FactService(world.store, world.clock).apply_in(conn, context(), world.delta())
        elif mutation == "obligation":
            conn.execute("UPDATE obligations SET revision=2,state='cancelled'")
        elif mutation == "erase":
            conn.execute("UPDATE source_events SET retention='erased'")
        elif mutation == "forget":
            conn.execute("UPDATE connections SET state='forgotten' WHERE owner_id=?", (OWNER,))
        else:
            conn.execute(
                "UPDATE connections SET generation=generation+1 WHERE owner_id=?", (OWNER,)
            )
        assert tuple(conn.execute("SELECT state,payload_json FROM preparations").fetchone()) == (
            "invalidated",
            None,
        )
    assert svc.get(context(), proposal.proposal_id) is None
    with pytest.raises(PaError, match="stale_revision"):
        svc.prepare(context(), req)
    with open_store(world.store.db.path) as restarted:
        from pa.obligations.preparations import PreparationService

        assert (
            PreparationService(restarted, world.clock).get(context(), proposal.proposal_id) is None
        )


@pytest.mark.parametrize("change", ["owner", "revision", "epoch", "closed", "source", "future"])
def test_preparation_rejects_invalid_owner_revision_epoch_or_evidence(
    world: World, change: str
) -> None:
    add_obligation(world)
    req = request(world)
    ctx = context()
    if change == "owner":
        ctx = context(OTHER)
    elif change == "revision":
        req = request(world, expected_obligation_revision=2)
    elif change == "epoch":
        req = request(world, owner_epoch=0)
    elif change == "closed":
        with world.store.writer.transaction() as conn:
            conn.execute("UPDATE obligations SET state='cancelled'")
        req = request(world)
    elif change == "source":
        req = request(world, evidence=(world.ref.model_copy(update={"revision": "forged"}),))
    else:
        world.clock.set_wall(NOW - timedelta(minutes=1))
    with pytest.raises(PaError):
        service(world).prepare(ctx, req)
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0


def test_request_key_binds_full_payload(world: World) -> None:
    add_obligation(world)
    svc = service(world)
    req = request(world)
    svc.prepare(context(), req)
    with pytest.raises(PaError, match="invalid_input"):
        svc.prepare(context(), req.model_copy(update={"content": "Changed synthetic next step"}))


def test_preparation_requires_canonical_current_fact_pin_and_all_support(world: World) -> None:
    add_obligation(world)
    extra = world.source("extra")
    fact = FactService(world.store, world.clock).apply(
        context(), world.delta(evidence=(world.ref, extra), authority=FactAuthority.SOURCE)
    )
    svc = service(world)
    req = request(world, fact_pins=(fact,))
    with pytest.raises(PaError, match="invalid_input"):
        svc.prepare(context(), req)
    for pin in (
        FactReceipt(fact_id=FactId("missing"), revision=1),
        fact.model_copy(update={"revision": 2}),
    ):
        with pytest.raises(PaError):
            svc.prepare(context(), request(world, fact_pins=(pin,), evidence=(world.ref, extra)))
    proposal = svc.prepare(
        context(), request(world, fact_pins=(fact,), evidence=(world.ref, extra))
    )
    assert svc.get(context(), proposal.proposal_id) == proposal
    FactService(world.store, world.clock).apply(
        context(),
        world.delta(
            mutation_key="correction_two",
            expected_revision=1,
            value="south",
            supersedes=(fact.fact_id,),
        ),
    )
    with pytest.raises(PaError, match="stale_revision"):
        svc.prepare(
            context(),
            request(world, request_key="new", fact_pins=(fact,), evidence=(world.ref, extra)),
        )


def test_model_copy_cannot_bypass_preparation_limits(world: World) -> None:
    add_obligation(world)
    with pytest.raises(PaError, match="invalid_input"):
        service(world).prepare(context(), request(world).model_copy(update={"content": "x" * 4097}))


def test_canonical_payload_byte_limit_is_enforced(world: World) -> None:
    add_obligation(world)
    # Each field is valid, but their aggregate JSON exceeds the 32KiB bound.
    refs = tuple(world.ref.model_copy(update={"url": "x" * 3000}) for _ in range(16))
    with pytest.raises(PaError, match="budget_exhausted"):
        service(world).prepare(context(), request(world, evidence=refs, content="x" * 4096))


def test_get_clears_directly_stale_payload_without_releasing_it(world: World) -> None:
    add_obligation(world)
    svc = service(world)
    proposal = svc.prepare(context(), request(world))
    # Slot revisions have no epoch trigger. A canonical read must still fence this drift.
    with world.store.writer.transaction() as conn:
        conn.execute("UPDATE preparations SET owner_epoch=owner_epoch+1")
    assert svc.get(context(), proposal.proposal_id) is None


@pytest.mark.parametrize("update", ["conflicting", "future"])
def test_older_fact_pin_remains_usable_when_its_assertion_is_still_current(
    world: World, update: str
) -> None:
    add_obligation(world)
    facts = FactService(world.store, world.clock)
    old = facts.apply(context(), world.delta())
    fields: dict[str, Any] = dict(mutation_key="later", value="south", expected_revision=1)
    if update == "future":
        fields.update(
            effective=TimeWindow(start=NOW + timedelta(days=1), uncertain=False),
            supersedes=(old.fact_id,),
        )
    facts.apply(context(), world.delta(**fields))
    req = request(world, fact_pins=(old,))
    proposal = service(world).prepare(context(), req)
    assert service(world).get(context(), proposal.proposal_id) == proposal


@pytest.mark.parametrize("change", ["generation", "forget", "erase"])
def test_fresh_epoch_cannot_republish_old_generation_or_erased_support(
    world: World, change: str
) -> None:
    add_obligation(world)
    with world.store.writer.transaction() as conn:
        if change == "generation":
            conn.execute("UPDATE connections SET generation=2 WHERE owner_id=?", (OWNER,))
        elif change == "forget":
            conn.execute("UPDATE connections SET state='forgotten' WHERE owner_id=?", (OWNER,))
            conn.execute(
                "UPDATE connections SET state='active',generation=2 WHERE owner_id=?", (OWNER,)
            )
        else:
            conn.execute("UPDATE source_events SET retention='erased'")
    with pytest.raises(PaError):
        service(world).prepare(context(), request(world))


def test_preparation_insert_failure_rolls_back_without_buffered_content(world: World) -> None:
    import sqlite3

    add_obligation(world)
    with world.store.writer.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER synthetic_preparation_failure AFTER INSERT ON preparations "
            "BEGIN SELECT RAISE(ABORT,'synthetic preparation failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="synthetic preparation failure"):
        service(world).prepare(context(), request(world))
    with world.store.db.reader() as conn:
        assert conn.execute("SELECT count(*) FROM preparations").fetchone()[0] == 0


@pytest.mark.parametrize("location", ["request", "obligation"])
def test_oversized_source_is_rejected_before_body_hydration(world: World, location: str) -> None:
    add_obligation(world)
    extra = world.source("oversized")
    body = "x" * 16385
    digest = content_hash(body)
    with world.store.writer.transaction() as conn:
        original = conn.execute(
            "SELECT content_hash FROM source_events WHERE event_id=?", (extra.source_event_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE source_events SET content_hash=? WHERE event_id=?",
            (digest, extra.source_event_id),
        )
        conn.execute(
            "UPDATE source_bodies SET content_hash=?,body=? WHERE owner_id=? AND content_hash=?",
            (digest, body, OWNER, original),
        )
        if location == "obligation":
            conn.execute(
                "UPDATE obligations SET evidence_json=?",
                (canonical_json((world.ref, extra)).decode(),),
            )
    refs = (world.ref, extra) if location == "request" else (world.ref,)
    with (
        reject_large_hydration(world, maximum=16384),
        pytest.raises(PaError, match="budget_exhausted"),
    ):
        service(world).prepare(context(), request(world, evidence=refs))


@pytest.mark.parametrize("pinned", [True, False])
def test_oversized_fact_is_rejected_before_payload_hydration(world: World, pinned: bool) -> None:
    add_obligation(world)
    facts = FactService(world.store, world.clock)
    first = facts.apply(context(), world.delta())
    oversized = facts.apply(
        context(), world.delta(mutation_key="oversized", expected_revision=1, value="x" * 32768)
    )
    pin = oversized if pinned else first
    with (
        reject_large_hydration(world, maximum=32768),
        pytest.raises(PaError, match="budget_exhausted"),
    ):
        service(world).prepare(context(), request(world, fact_pins=(pin,)))


def test_obligation_evidence_bytes_are_bounded_before_hydration(world: World) -> None:
    add_obligation(world)
    oversized = world.ref.model_copy(update={"url": "x" * 32768})
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET evidence_json=?", (canonical_json((oversized,)).decode(),)
        )
    with (
        reject_large_hydration(world, maximum=32768),
        pytest.raises(PaError, match="budget_exhausted"),
    ):
        service(world).prepare(context(), request(world))


def test_combined_canonical_evidence_work_is_bounded(world: World) -> None:
    add_obligation(world)
    with world.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE obligations SET evidence_json=?", (canonical_json((world.ref,) * 64).decode(),)
        )
    with pytest.raises(PaError, match="budget_exhausted"):
        service(world).prepare(context(), request(world))


@contextmanager
def reject_large_hydration(world: World, *, maximum: int) -> Iterator[None]:
    """Guard real SQLite rows; metadata lengths remain readable without hydrating text."""
    import sqlite3

    def guarded_row(cursor: sqlite3.Cursor, values: tuple[object, ...]) -> sqlite3.Row:
        for value in values:
            if isinstance(value, str):
                assert len(value.encode("utf-8")) <= maximum, (
                    "oversized canonical text was hydrated"
                )
        return sqlite3.Row(cursor, values)

    original_reader = world.store.db.reader

    @contextmanager
    def reader() -> Iterator[sqlite3.Connection]:
        with original_reader() as conn:
            conn.row_factory = guarded_row
            yield conn

    with world.store.writer.transaction() as conn:
        original_factory = conn.row_factory
        conn.row_factory = guarded_row
    world.store.db.reader = reader
    try:
        yield
    finally:
        world.store.db.reader = original_reader
        with world.store.writer.transaction() as conn:
            conn.row_factory = original_factory


def test_canonical_projection_never_hydrates_oversized_unpinned_source(world: World) -> None:
    add_obligation(world)
    facts = FactService(world.store, world.clock)
    first = facts.apply(context(), world.delta())
    extra = world.source("other_fact")
    facts.apply(
        context(), world.delta(mutation_key="other_fact", expected_revision=1, evidence=(extra,))
    )
    body = "x" * 16385
    digest = content_hash(body)
    with world.store.writer.transaction() as conn:
        original = conn.execute(
            "SELECT content_hash FROM source_events WHERE event_id=?", (extra.source_event_id,)
        ).fetchone()[0]
        conn.execute(
            "UPDATE source_events SET content_hash=? WHERE event_id=?",
            (digest, extra.source_event_id),
        )
        conn.execute(
            "UPDATE source_bodies SET content_hash=?,body=? WHERE owner_id=? AND content_hash=?",
            (digest, body, OWNER, original),
        )
    with reject_large_hydration(world, maximum=16384):
        proposal = service(world).prepare(context(), request(world, fact_pins=(first,)))
    assert service(world).get(context(), proposal.proposal_id) == proposal


@pytest.mark.usefixtures("fixture_support_quota_predicates")
def test_pinned_fact_support_counts_towards_evidence_work_limit(world: World) -> None:
    add_obligation(world)
    facts = FactService(world.store, world.clock)
    pins = tuple(
        facts.apply(
            context(),
            world.delta(
                mutation_key=f"many_{n}", predicate=f"predicate_{n}", evidence=(world.ref,) * 16
            ),
        )
        for n in range(4)
    )
    with pytest.raises(PaError, match="budget_exhausted"):
        service(world).prepare(context(), request(world, fact_pins=pins))
