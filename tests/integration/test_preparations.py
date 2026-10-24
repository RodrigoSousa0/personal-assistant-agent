"""Read-only preparation receipts never restore stale buffered content."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from test_feedback import CID, NOW, OTHER, OWNER, World, context
from test_feedback import world as feedback_world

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
