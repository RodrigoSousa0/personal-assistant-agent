"""T1: one targeted scenario per invariant (I1-I9) of the sync simulation.

Each scenario scripts `Step`s through `Sim`, which also checks every invariant after every step, so
a targeted test proves its own claim and keeps the rest honest. The assertions here name the
specific outcome the invariant promises; the random run (test_random_interleavings.py) covers the
interleavings nobody wrote down. Synthetic data only.

  I1 nothing lost            I4 no staged text left      I7 quarantine visible
  I2 nothing duplicated      I5 erasure not resurrected  I8 circuit breaker
  I3 cursor never ahead      I6 retraction follows the   I9 no silent wedge
                                author
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pa.core.models import CursorCoverage
from pa.core.results import ErrorCategory
from pa.ops.deletion_manifest import DeletionManifest
from tests.recovery.sim_support import (
    BREAKER_MIN,
    CONN,
    FAULTS,
    FINGERPRINT,
    MANIFEST_KEY,
    OWNER,
    CrashingWriter,
    ProcessDied,
    Sim,
    Step,
    position,
)


def adds(*objs: str, author: str = "alice") -> list[Step]:
    return [Step("add", obj, author) for obj in objs]


def edits(obj: str, count: int) -> list[Step]:
    return [Step("edit", obj) for _ in range(count)]


def rows(sim: Sim, sql: str, *params: Any) -> list[sqlite3.Row]:
    with sim.store.db.reader() as c:
        return c.execute(sql, params).fetchall()


def scalar(sim: Sim, sql: str, *params: Any) -> Any:
    return rows(sim, sql, *params)[0][0]


def staged_rows(sim: Sim) -> int:
    return scalar(sim, "SELECT COUNT(*) FROM sync_staged_events")


def batch_states(sim: Sim) -> list[str]:
    return [r[0] for r in rows(sim, "SELECT state FROM sync_batches ORDER BY rowid")]


def retracted_idents(sim: Sim) -> set[tuple[str, str]]:
    found = rows(
        sim,
        "SELECT e.provider_id, e.revision FROM source_retractions r JOIN source_events e"
        " ON e.owner_id = r.owner_id AND e.event_id = r.event_id",
    )
    return {(r[0], r[1]) for r in found}


def indexed_docs(sim: Sim) -> set[str]:
    found = rows(
        sim,
        "SELECT e.provider_id FROM retrieval_documents d JOIN source_events e"
        " ON e.owner_id = d.owner_id AND e.seq = d.event_seq",
    )
    return {r[0] for r in found}


def sync_state(sim: Sim) -> Any:
    return sim.store.sync.get_sync_state(sim.ctx, CONN, FINGERPRINT)


def token_of(sim: Sim, obj: str, rev: str) -> str:
    return next(e.token for e in sim.provider.log if e.ident == (obj, rev) and e.text)


@pytest.fixture
def sim(tmp_path: Path, sim_template: Path) -> Iterator[Sim]:
    world = Sim(tmp_path / "sim", sim_template)
    yield world
    world.close()


# --- the harness: the crash really is a crash ---------------------------------------------------


def test_the_crash_writer_rolls_back_a_death_before_the_commit_and_keeps_one_after_it(
    sim: Sim,
) -> None:
    def insert(n: int) -> None:
        with sim.store.writer.transaction() as conn:
            conn.execute(
                "INSERT INTO owners (owner_id, created_at)"
                " VALUES (?, '2026-10-26T08:00:00.000000Z')",
                (f"probe{n}",),
            )

    writer: CrashingWriter = sim.writer
    writer.arm(1, before_commit=True)
    with pytest.raises(ProcessDied):
        insert(1)
    assert scalar(sim, "SELECT COUNT(*) FROM owners WHERE owner_id = 'probe1'") == 0
    writer.arm(1, before_commit=False)
    with pytest.raises(ProcessDied):
        insert(2)
    assert scalar(sim, "SELECT COUNT(*) FROM owners WHERE owner_id = 'probe2'") == 1
    insert(3)  # fires once only
    assert scalar(sim, "SELECT COUNT(*) FROM owners WHERE owner_id = 'probe3'") == 1


# --- I1 nothing lost -----------------------------------------------------------------------------


def test_i1_nothing_is_lost_under_faults_duplicate_delivery_reordering_and_an_expired_cursor(
    sim: Sim,
) -> None:
    sim.run_steps(
        [
            *adds("o0", "o1", "o2", "o3"),
            Step("edit", "o1"),
            Step("delete", "o2", "author"),
            Step("fault", arg="unavailable"),
            Step("run"),
            Step("deliver", arg="overlap"),
            Step("fault", arg="exception", n=1),
            Step("run"),
            Step("deliver", arg="reverse"),
            Step("run"),
            Step("run"),
            Step("deliver", arg="rotate"),
            Step("expire"),
            Step("run"),
            Step("run"),
        ]
    )
    sim.settle()
    assert set(sim.stored()) == {e.ident for e in sim.provider.log}
    assert sim.last_token == len(sim.provider.log)


def test_i1_a_page_lost_midway_resumes_the_same_batch_without_a_gap(sim: Sim) -> None:
    sim.run_steps([*adds("o0", "o1", "o2", "o3", "o4", "o5"), Step("fault", arg="exception", n=1)])
    sim.execute(Step("run"))
    assert sim.last_outcome is not None and sim.last_outcome.error is not None
    assert sim.last_outcome.error.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert (batch_states(sim), staged_rows(sim), len(sim.stored())) == (["staging"], 3, 0)

    sim.execute(Step("run"))

    assert batch_states(sim) == ["published"]  # the same batch carried on, nothing refetched
    assert set(sim.stored()) == {e.ident for e in sim.provider.log}


def test_i1_pausing_mid_sync_abandons_the_batch_and_the_resume_still_delivers_everything(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0", "o1", "o2", "o3"), Step("run", "", "pause", 2)])
    assert batch_states(sim) == ["abandoned"] and staged_rows(sim) == 0
    assert sim.conn_state()[0] == "paused"

    sim.run_steps([Step("resume"), Step("run")])

    assert set(sim.stored()) == {e.ident for e in sim.provider.log}
    assert sim.conn_state() == ("active", 3)  # paused (2) and resumed (3): a new generation


# --- I2 nothing duplicated ------------------------------------------------------------------------


def test_i2_one_event_per_revision_despite_redelivery_overlap_and_a_rebuild(sim: Sim) -> None:
    sim.run_steps(
        [
            *adds("o0", "o1", "o2"),
            Step("edit", "o0"),
            Step("readd", "o1"),
            Step("readd", "o0", n=1),
            Step("deliver", arg="overlap"),
            Step("run"),
            Step("expire"),
            Step("run"),
            Step("readd", "o2"),
            Step("run"),
            Step("expire"),
            Step("run"),
            Step("run"),
        ]
    )
    idents = {e.ident for e in sim.provider.log}
    assert len(sim.provider.log) > len(idents)  # the log really does repeat itself
    assert set(sim.stored()) == idents
    assert scalar(sim, "SELECT COUNT(*) FROM source_events") == len(idents)
    assert scalar(sim, "SELECT COUNT(*) FROM sync_batches WHERE mode = 'rebuild'") >= 3
    assert scalar(sim, "SELECT COUNT(*) FROM jobs") <= len(idents)


# --- I3 the cursor never runs ahead of the published events -----------------------------------

_CRASH_SETUP = [*adds("o0", "o1", "o2"), Step("run")]
_CRASH_CHANGES = [
    Step("edit", "o0"),
    Step("delete", "o1", "author"),
    Step("poison", "o2"),
    Step("add", "o3", "bob"),
    Step("index"),
]


def _outcome_of(sim: Sim) -> dict[str, Any]:
    """Everything a clean and a crashed-then-recovered run must agree on, by identity (batch and
    event IDs differ between runs by design)."""
    quarantine = {
        ident: (row["reason"], row["released_at"] is None)
        for ident, row in sim.quarantine().items()
    }
    stored = {ident: (row["content_hash"], row["retention"]) for ident, row in sim.stored().items()}
    cursor = rows(sim, "SELECT version, token, coverage FROM source_cursors")[0]
    return {
        "stored": stored,
        "retracted": retracted_idents(sim),
        "quarantine": quarantine,
        "cursor": (position(cursor[1]), cursor[2]),
        "jobs": scalar(sim, "SELECT COUNT(*) FROM jobs"),
        "routes": scalar(sim, "SELECT COUNT(*) FROM event_routes"),
        "staged": staged_rows(sim),
    }


@pytest.mark.parametrize("before_commit", [True, False], ids=["before_commit", "after_commit"])
def test_i3_a_crash_at_every_transaction_boundary_of_a_sync_run_ends_in_the_clean_outcome(
    tmp_path: Path, sim_template: Path, before_commit: bool
) -> None:
    baseline = Sim(tmp_path / "baseline", sim_template)
    baseline.run_steps([*_CRASH_SETUP, *_CRASH_CHANGES])
    before = baseline.writer.transactions
    baseline.execute(Step("run"))
    transactions = baseline.writer.transactions - before
    baseline.settle()
    expected = _outcome_of(baseline)
    baseline.close()
    assert transactions >= 7  # recover, resume, begin, stage, publish, state, jobs
    assert expected["quarantine"] and expected["retracted"]  # the run has real work in it

    for boundary in range(1, transactions + 1):
        crashed = Sim(tmp_path / f"crash{boundary}", sim_template)
        crashed.run_steps([*_CRASH_SETUP, *_CRASH_CHANGES])
        crashed.execute(Step("crash", arg="before" if before_commit else "after", n=boundary))
        crashed.execute(Step("run"))  # dies at the chosen transaction; invariants hold after it
        assert crashed.crashes == 1, f"the process did not die at transaction {boundary}"
        crashed.settle()
        assert _outcome_of(crashed) == expected, f"boundary {boundary}, before={before_commit}"
        crashed.close()


def test_i3_the_cursor_moves_only_with_a_published_batch(sim: Sim) -> None:
    sim.run_steps([*adds("o0", "o1", "o2", "o3"), Step("fault", arg="exception", n=1), Step("run")])
    assert rows(sim, "SELECT * FROM source_cursors") == []  # staged pages never move it
    sim.execute(Step("run", "", "pause", 1))  # a batch that cannot publish
    assert rows(sim, "SELECT * FROM source_cursors") == []
    sim.run_steps([Step("resume"), Step("run")])
    cursor = rows(sim, "SELECT version, token FROM source_cursors")[0]
    assert (cursor[0], position(cursor[1])) == (1, len(sim.provider.log))


def test_i3_an_expired_cursor_keeps_the_published_position_until_the_rebuild_publishes(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("add", "o2", "bob"), Step("expire")])
    sim.execute(Step("run"))  # the provider refuses the token
    cursor = rows(sim, "SELECT version, token, coverage FROM source_cursors")[0]
    assert (cursor[0], position(cursor[1]), cursor[2]) == (
        1,
        2,
        CursorCoverage.REBUILD_REQUIRED.value,
    )
    sim.execute(Step("run"))
    rebuilt = rows(sim, "SELECT version, token, coverage FROM source_cursors")[0]
    assert (rebuilt[0], position(rebuilt[1]), rebuilt[2]) == (2, 3, "complete")


# --- I4 no staged text left behind ------------------------------------------------------------


def test_i4_a_transient_failure_keeps_the_text_for_resumption_and_a_day_without_progress_ends_it(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0", "o1", "o2", "o3", "o4", "o5"), Step("fault", arg="exception", n=1)])
    sim.execute(Step("run"))
    assert staged_rows(sim) == 3  # kept so the next run resumes instead of refetching

    sim.run_steps([Step("timejump"), Step("fault", arg="unavailable"), Step("run")])

    assert staged_rows(sim) == 0
    assert batch_states(sim)[0] == "abandoned"  # the next one found the provider down


@pytest.mark.parametrize("fault", ["permission", "invalid"])
def test_i4_a_batch_the_provider_makes_unpublishable_is_ended_with_its_text(
    sim: Sim, fault: str
) -> None:
    sim.run_steps(
        [*adds("o0", "o1", "o2", "o3", "o4", "o5"), Step("fault", arg=fault, n=1), Step("run")]
    )
    assert staged_rows(sim) == 0
    assert batch_states(sim) == ["abandoned"]


def test_i4_forgetting_the_connection_deletes_the_staged_text_and_the_position(sim: Sim) -> None:
    sim.run_steps(
        [
            *adds("o0", "o1", "o2", "o3", "o4", "o5"),
            Step("fault", arg="exception", n=1),
            Step("run"),
        ]
    )
    assert staged_rows(sim) == 3
    sim.execute(Step("forget"))
    assert staged_rows(sim) == 0 and batch_states(sim) == ["abandoned"]
    assert rows(sim, "SELECT * FROM source_cursors") == []


def test_i4_erasing_an_event_removes_its_staged_copy_and_the_batch_still_publishes(
    sim: Sim,
) -> None:
    sim.run_steps(
        [
            *adds("o0", "o1", "o2"),
            Step("run"),
            Step("readd", "o0"),
            *adds("o3", "o4", "o5"),
            Step("fault", arg="exception", n=1),
            Step("run"),
        ]
    )
    token = token_of(sim, "o0", "r1")
    assert scalar(sim, "SELECT COUNT(*) FROM sync_staged_events WHERE body LIKE ?", f"%{token}%")
    sim.execute(Step("erase", "o0"))
    assert not scalar(
        sim, "SELECT COUNT(*) FROM sync_staged_events WHERE body LIKE ?", f"%{token}%"
    )
    sim.execute(Step("run"))
    assert set(sim.stored()) == {e.ident for e in sim.provider.log}
    assert staged_rows(sim) == 0


# --- I5 erasure is never resurrected ----------------------------------------------------------


def test_i5_erased_text_stays_gone_through_redelivery_a_new_revision_a_rebuild_and_a_restart(
    sim: Sim,
) -> None:
    sim.run_steps(
        [
            *adds("o0", "o1"),
            Step("edit", "o0"),
            Step("run"),
            Step("index"),
            Step("erase", "o0"),  # r1
            Step("readd", "o0"),  # r1 again
            Step("edit", "o0"),  # r3, a new revision of an erased object
            Step("poison", "o0"),  # a conflicting rewrite of it
            Step("expire"),
            Step("run"),
            Step("restart"),
            Step("run"),
            Step("index"),
        ]
    )
    sim.settle()
    stored = sim.stored()
    assert stored[("o0", "r1")]["retention"] == "erased"
    assert ("o0", "r3") not in stored  # never stored: the owner erased this object
    assert ("o0", "r2") in stored  # stored before the erase: it stays
    token = token_of(sim, "o0", "r1")
    assert scalar(sim, "SELECT COUNT(*) FROM source_bodies WHERE body LIKE ?", f"%{token}%") == 0
    assert scalar(sim, "SELECT COUNT(*) FROM retrieval_chunks WHERE text LIKE ?", f"%{token}%") == 0
    assert scalar(sim, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH ?", token) == 0


def test_i5_an_erase_that_dies_between_its_commit_and_its_manifest_line_is_repaired_on_open(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("index")])
    sim.execute(Step("crash", arg="after", n=1))
    sim.execute(Step("erase", "o0"))  # committed, then the process died before the manifest
    assert sim.crashes == 1 and ("o0", "r1") in sim.erased
    reopened = DeletionManifest(sim.manifest_path, MANIFEST_KEY)
    assert reopened.has_event(OWNER, CONN, "o0", "r1")  # reconcile on open wrote the line

    sim.run_steps([Step("readd", "o0"), Step("expire"), Step("run")])

    assert sim.stored()[("o0", "r1")]["retention"] == "erased"


def test_i5_a_forgotten_account_that_consents_again_as_a_new_connection_gets_none_of_the_old_text(
    sim: Sim,
) -> None:
    """D2.9: forgotten is terminal, so consenting again is a NEW connection for the same account.
    The account-keyed manifest lines must refuse what the old connection held, whatever the
    connection ID, while a message the assistant never held is accepted."""
    old = sim.conn_id
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("index"), Step("forget")])
    assert all(e["retention"] == "erased" for e in sim.stored().values())

    sim.run_steps([Step("reconsent"), *adds("o2"), Step("readd", "o0"), Step("run")])
    sim.settle()

    assert sim.conn_id != old and sim.conn_state()[0] == "active"
    stored = sim.stored()  # the new connection's events
    assert set(stored) == {("o2", "r1")}  # o0 and o1 were held: refused; o2 is new: accepted
    assert sim.last_token == len(sim.provider.log)  # caught up: refused items are not a wedge
    assert scalar(sim, "SELECT COUNT(*) FROM source_events WHERE connection_id = ?", old) == 2
    assert not scalar(
        sim,
        "SELECT COUNT(*) FROM source_events WHERE connection_id = ? AND retention <> 'erased'",
        old,
    )
    for obj in ("o0", "o1"):
        token = token_of(sim, obj, "r1")
        found = "SELECT COUNT(*) FROM source_bodies WHERE body LIKE ?"
        assert scalar(sim, found, f"%{token}%") == 0
        found = "SELECT COUNT(*) FROM retrieval_chunks WHERE text LIKE ?"
        assert scalar(sim, found, f"%{token}%") == 0


def test_i5_an_account_that_consents_again_twice_still_refuses_every_earlier_connections_text(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0"), Step("run"), Step("forget"), Step("reconsent"), *adds("o1")])
    sim.run_steps([Step("run"), Step("forget"), Step("reconsent"), Step("readd", "o0")])
    sim.run_steps([Step("readd", "o1"), *adds("o2"), Step("run")])
    sim.settle()
    assert sim.epoch == 2
    assert set(sim.stored()) == {("o2", "r1")}


# --- I6 retraction follows the author ---------------------------------------------------------


def test_i6_only_the_author_can_retract_and_the_owners_own_message_binds_through_the_principal(
    sim: Sim,
) -> None:
    sim.run_steps(
        [
            Step("add", "o0", "alice"),
            Step("add", "o1", "owner"),
            Step("run"),
            Step("index"),
            Step("delete", "o0", "other", 1),  # mallory
            Step("delete", "o1", "other", 0),  # bob
            Step("run"),
        ]
    )
    assert retracted_idents(sim) == set()
    assert indexed_docs(sim) >= {"o0", "o1"}
    assert scalar(sim, "SELECT COUNT(*) FROM refused_deletes") == 2

    sim.run_steps([Step("delete", "o0", "author"), Step("delete", "o1", "author", 1), Step("run")])

    assert retracted_idents(sim) == {("o0", "r1"), ("o1", "r1")}
    assert indexed_docs(sim).isdisjoint({"o0", "o1"})
    assert scalar(sim, "SELECT COUNT(*) FROM retrieval_chunks WHERE text LIKE '%o0%'") == 0


@pytest.mark.parametrize("order", ["reverse", "rotate"])
def test_i6_a_delete_that_arrives_before_its_message_still_retracts_it_but_only_by_the_author(
    sim: Sim, order: str
) -> None:
    sim.run_steps(
        [
            Step("add", "o0", "alice"),
            Step("delete", "o0", "author"),
            Step("add", "o1", "alice"),
            Step("delete", "o1", "other", 1),
            Step("deliver", arg=order),
            Step("run"),
        ]
    )
    sim.settle()
    retracted = retracted_idents(sim)
    assert ("o0", "r1") in retracted  # the author's revoke, whichever came first
    assert ("o1", "r1") not in retracted  # a stranger's, even when it came first


def test_i6_an_edit_that_arrives_after_the_authors_delete_is_retracted_on_arrival(
    sim: Sim,
) -> None:
    sim.run_steps(
        [
            Step("add", "o0", "alice"),
            Step("delete", "o0", "author"),
            Step("edit", "o0"),
            Step("deliver", arg="reverse"),
            Step("run"),
            Step("index"),
        ]
    )
    assert retracted_idents(sim) == {("o0", "r1"), ("o0", "r3")}
    assert "o0" not in indexed_docs(sim)


# --- I7 quarantine is visible -----------------------------------------------------------------


def test_i7_a_conflicting_revision_stays_open_while_its_own_batch_has_a_healthy_revision(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0"), Step("run"), Step("poison", "o0"), Step("edit", "o0"), Step("run")])
    row = sim.quarantine()[("o0", "r1")]
    assert row["reason"] == "conflicting_content" and row["released_at"] is None
    assert ("o0", "r2") in sim.stored()  # the healthy revision published in the same batch

    sim.run_steps([Step("edit", "o0"), Step("run")])  # a later batch with a healthy revision

    assert sim.quarantine()[("o0", "r1")]["released_at"] is not None
    assert scalar(sim, "SELECT quarantined_count FROM source_sync_state") == 0


def test_i7_a_rejected_item_staged_by_a_batch_that_was_abandoned_stays_visible(sim: Sim) -> None:
    sim.run_steps([*adds("o0"), Step("run"), Step("reject", "o0"), *adds("o1", "o2", "o3")])
    sim.run_steps([Step("fault", arg="permission", n=1), Step("run")])
    assert batch_states(sim)[-1] == "abandoned"
    row = sim.quarantine()[("o0", "x2")]
    assert row["reason"] == "invalid_item" and row["released_at"] is None

    sim.execute(Step("run"))  # the provider sends it again: the same row, seen twice
    assert sim.quarantine()[("o0", "x2")]["times_seen"] == 2
    assert sim.quarantine()[("o0", "x2")]["released_at"] is None
    assert scalar(sim, "SELECT quarantined_count FROM source_sync_state") == 1

    sim.run_steps([Step("edit", "o0"), Step("run")])
    assert sim.quarantine()[("o0", "x2")]["released_at"] is not None


def test_i7_the_same_poison_delivered_again_is_one_row_and_never_loops(sim: Sim) -> None:
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("poison", "o0")])
    for n in range(4):
        sim.run_steps([Step("readd", "o0", n=1), Step("add", f"o{n + 2}", "bob"), Step("run")])
        assert sim.last_outcome is not None and sim.last_outcome.error is None
        assert sim.last_token == len(sim.provider.log)  # every run moves on: no poison loop
    assert len(sim.quarantine()) == 1


# --- I8 the circuit breaker -------------------------------------------------------------------


def _poisoned(extra: int) -> list[Step]:
    """Five stored objects, then five conflicting rewrites and `extra` healthy edits."""
    setup = [*adds("o0", "o1", "o2", "o3", "o4", "o5", "o6", "o7"), Step("run")]
    poison = [Step("poison", f"o{n}") for n in range(5)]
    healthy = [Step("edit", f"o{5 + n % 3}") for n in range(extra)]
    return [*setup, *poison, *healthy]


def test_i8_one_and_two_poison_items_never_trip_the_breaker_however_small_the_batch(
    sim: Sim,
) -> None:
    sim.run_steps([*adds("o0", "o1", "o2"), Step("run"), Step("poison", "o0")])
    sim.execute(Step("run"))  # a batch of one item, quarantined alone
    assert sim.last_outcome is not None and sim.last_outcome.receipt is not None
    assert sim.last_outcome.receipt.quarantined_count == 1
    sim.run_steps([Step("poison", "o1"), Step("poison", "o2"), Step("run")])
    assert sim.last_outcome.receipt is not None
    assert sim.last_outcome.receipt.quarantined_count == 2
    assert sim.last_token == len(sim.provider.log)


def test_i8_five_refused_items_among_enough_healthy_ones_publish(sim: Sim) -> None:
    sim.run_steps(_poisoned(15))  # 5 of 20 staged: not over a quarter
    sim.execute(Step("run"))
    assert sim.last_outcome is not None and sim.last_outcome.receipt is not None
    assert sim.last_outcome.receipt.quarantined_count == BREAKER_MIN
    assert sim.last_token == len(sim.provider.log)


def test_i8_a_mass_of_refused_items_stops_the_publication_and_leaves_the_cursor_where_it_was(
    sim: Sim,
) -> None:
    sim.run_steps(_poisoned(14))  # 5 of 19 staged: over a quarter
    before = rows(sim, "SELECT version, token FROM source_cursors")[0]
    stored_before = len(sim.stored())

    sim.execute(Step("run"))

    error = sim.last_outcome.error if sim.last_outcome else None
    assert error is not None and error.category is ErrorCategory.INVALID_INPUT
    assert tuple(rows(sim, "SELECT version, token FROM source_cursors")[0]) == tuple(before)
    assert len(sim.stored()) == stored_before and sim.quarantine() == {}
    state = sync_state(sim)
    assert state.consecutive_failures == 1
    assert state.last_failure_category is ErrorCategory.INVALID_INPUT
    sim.settle()  # nothing improves, and the failure stays visible (I9)
    assert sync_state(sim).consecutive_failures >= 1


# --- I9 no silent wedge -----------------------------------------------------------------------


@pytest.mark.parametrize("fault", FAULTS)
def test_i9_every_failure_is_recorded_with_its_category_and_the_next_good_run_clears_it(
    sim: Sim, fault: str
) -> None:
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("edit", "o0"), Step("fault", arg=fault)])
    sim.execute(Step("run"))
    expected = {
        "unavailable": ErrorCategory.SOURCE_UNAVAILABLE,
        "rate_limited": ErrorCategory.RATE_LIMITED,
        "invalid": ErrorCategory.INVALID_INPUT,
        "permission": ErrorCategory.PERMISSION_DENIED,
        "exception": ErrorCategory.SOURCE_UNAVAILABLE,  # an untyped failure is wrapped
    }[fault]
    state = sync_state(sim)
    assert (state.last_failure_category, state.consecutive_failures) == (expected, 1)
    assert state.next_due_at is not None  # the supervisor backs off from here

    sim.execute(Step("run"))

    assert sync_state(sim).consecutive_failures == 0
    assert sim.last_token == len(sim.provider.log)


def test_i9_a_paused_connection_fails_visibly_and_catches_up_after_the_resume(sim: Sim) -> None:
    sim.run_steps([*adds("o0"), Step("run"), Step("pause"), Step("edit", "o0"), Step("run")])
    assert sim.last_outcome is not None and sim.last_outcome.error is not None
    assert sim.last_outcome.error.category is ErrorCategory.PERMISSION_DENIED
    assert sync_state(sim).consecutive_failures == 1

    sim.run_steps([Step("resume"), Step("run")])

    assert sync_state(sim).consecutive_failures == 0
    assert sim.last_token == len(sim.provider.log)


def test_i9_a_poison_item_does_not_wedge_the_source_behind_it(sim: Sim) -> None:
    """The poison loop: before D3.9 one conflicting revision failed every later run."""
    sim.run_steps([*adds("o0", "o1"), Step("run"), Step("poison", "o0")])
    for n in range(5):
        sim.run_steps([Step("add", f"o{n + 2}", "bob"), Step("run")])
        assert sim.last_outcome is not None and sim.last_outcome.error is None
    assert sim.last_token == len(sim.provider.log)
    assert sync_state(sim).consecutive_failures == 0
    assert sync_state(sim).quarantined_count == 1  # and the gap is still shown
