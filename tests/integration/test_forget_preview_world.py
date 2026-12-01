"""H5a part B1, acceptance items 1 to 5, 20 (shared selections) and 22: the reach of each forget
scope equals what the real erasure then changes, store by store, on the rich world.

The oracle (`tests/integration/forget_world.py`) reads every owner-scoped table before and after the
real erasure and counts changed rows through a fixed table-to-store map; it shares no SQL with the
dry run. Every fixture is synthetic.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EntityId, EventId
from pa.core.models import ConnectionState, RetentionState
from pa.db import retention
from pa.db.erasure_reach import (
    ErasureReach,
    ErasureStore,
    KeptReason,
    ReachExtras,
    reach_of_connection,
    reach_of_events,
    reach_of_note,
    read_back,
)
from pa.db.retention import erase_chat
from pa.memory.conversation import (
    ConversationLog,
    owner_chat_event_ids,
    sweep_owner_turns,
)
from pa.memory.notes import OwnerNotes
from pa.memory.owner_profile import OwnerProfile, sweep_owner_answers, sweep_profile_pages
from tests.integration.forget_world import (
    CHAT_A,
    CONNECTION_FORGET,
    CTRL,
    EXCLUDED_TABLES,
    OTHER,
    OWNER,
    STORE_OF_TABLE,
    UNSEEDED,
    WA,
    Snapshot,
    World,
    build_world,
    compare_counts,
    event,
    oracle_counts,
    snapshot,
    unmapped_tables,
)

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@dataclass(slots=True)
class Scope:
    name: str
    reach: Callable[[World], ErasureReach]
    run: Callable[[World], None]


def _profile(world: World) -> OwnerProfile:
    clock = VirtualClock(NOW)
    return OwnerProfile(
        world.store,
        clock,
        ConversationLog(world.store, clock),
        control_connection_id=ConnectionId(CTRL),
        owner_entity=EntityId("ent_fw"),
    )


def forget_chat_reach(world: World) -> ErasureReach:
    ctx = world.ctx
    with world.store.db.reader() as conn:
        return reach_of_events(
            conn,
            ctx,
            lambda c: owner_chat_event_ids(c, ctx),
            extras=lambda c: ReachExtras(
                turns=sweep_owner_turns(c, ctx, apply=False),
                pages=sweep_profile_pages(c, ctx, apply=False),
                answers=sweep_owner_answers(c, ctx, apply=False),
            ),
            scope="chat",
        )


def erase_chat_reach(world: World) -> ErasureReach:
    from pa.db.retention import chat_event_ids

    ctx = world.ctx
    with world.store.db.reader() as conn:
        return reach_of_events(
            conn,
            ctx,
            lambda c: chat_event_ids(c, ctx, WA, CHAT_A),
            skip_erased=True,
            scope="chat_of_source",
        )


def note_reach(world: World) -> ErasureReach:
    with world.store.db.reader() as conn:
        return reach_of_note(
            conn,
            world.ctx,
            "note_free",
            history=lambda c: OwnerNotes(world.store, VirtualClock(NOW)).forget_history(
                c, world.ctx.owner_id, "note_free"
            ),
        )


def connection_reach(world: World) -> ErasureReach:
    with world.store.db.reader() as conn:
        return reach_of_connection(conn, world.ctx, WA)


def run_forget_chat(world: World) -> None:
    _profile(world).forget_chat(world.ctx)


def run_erase_chat(world: World) -> None:
    erase_chat(world.store, world.ctx, ConnectionId(WA), CHAT_A)


def run_forget_note(world: World) -> None:
    OwnerNotes(world.store, VirtualClock(NOW)).forget(world.ctx, "note_free", turn_id="turn_x")


def run_forget_connection(world: World) -> None:
    world.store.connections.set_connection_state(
        world.ctx, ConnectionId(WA), ConnectionState.FORGOTTEN, NOW
    )


SCOPES = (
    Scope("forget_chat", forget_chat_reach, run_forget_chat),
    Scope("erase_chat_a", erase_chat_reach, run_erase_chat),
    Scope("forget_note", note_reach, run_forget_note),
    Scope("forget_connection", connection_reach, run_forget_connection),
)


@dataclass(slots=True)
class Run:
    """One scope: the reach before, the real erasure, and the owner snapshots around it."""

    world: World
    reach: ErasureReach
    oracle: Counter[ErasureStore]
    before_a: Snapshot
    after_a: Snapshot
    before_b: Snapshot
    after_b: Snapshot


def reach_and_oracle(tmp_path: Path, scope: Scope, name: str | None = None) -> Run:
    world = build_world(tmp_path / f"{name or scope.name}.db")
    return run_scope(world, scope)


def run_scope(world: World, scope: Scope) -> Run:
    reach = scope.reach(world)
    before_a, before_b = snapshot(world.store, OWNER), snapshot(world.store, OTHER)
    scope.run(world)
    after_a, after_b = snapshot(world.store, OWNER), snapshot(world.store, OTHER)
    counts = oracle_counts(world.store, before_a, after_a)
    return Run(world, reach, counts, before_a, after_a, before_b, after_b)


@pytest.mark.parametrize("scope", SCOPES, ids=lambda s: s.name)
def test_preview_count_equals_the_rows_the_erasure_changed(tmp_path: Path, scope: Scope) -> None:
    """Item 1, per scope: the reach's count per store equals the oracle's, and no store differs."""
    run = reach_and_oracle(tmp_path, scope)
    assert compare_counts(run.reach.counts, run.oracle) == {}


@pytest.mark.parametrize("scope", SCOPES, ids=lambda s: s.name)
def test_the_other_owner_is_untouched_and_never_counted(tmp_path: Path, scope: Scope) -> None:
    """Item 3: owner B (same hashes, chat IDs, note text, page IDs and reply references) is
    byte-identical after owner A's erasure; every identity of the reach is owner A's."""
    run = reach_and_oracle(tmp_path, scope)
    assert run.before_b == run.after_b
    with run.world.store.db.reader() as conn:
        owned = {
            row[0]
            for row in conn.execute(
                "SELECT event_id FROM source_events WHERE owner_id = ?", (OWNER,)
            )
        }
    assert all(f.event_id in owned for f in run.reach.events)


def test_the_oracle_maps_or_excludes_every_owner_table(tmp_path: Path) -> None:
    """Acceptance 2: a table the oracle neither maps nor excludes (with a reason) is a hole; the
    skill versions were one. Both lists are real, and disjoint."""
    world = build_world(tmp_path / "w.db")
    assert unmapped_tables(world.store) == []
    assert not set(STORE_OF_TABLE) & set(EXCLUDED_TABLES)
    assert all(reason for reason, _ in EXCLUDED_TABLES.values())


@pytest.mark.parametrize("scope", SCOPES, ids=lambda s: s.name)
def test_an_excluded_table_changes_only_by_cascade_or_not_at_all(
    tmp_path: Path, scope: Scope
) -> None:
    """Acceptance 2: every excluded table is unchanged by the erasure, or it changed as the
    bookkeeping or cascade of a mapped store that is non-zero in this scope (or, for the
    connection's own tables, in the connection scope). `EXCLUDED_TABLES` is read here."""
    run = reach_and_oracle(tmp_path, scope)
    # A table can only prove "unchanged" if it held rows: the ones that hold none are named, with
    # their reason, in UNSEEDED and read as unchecked; the list must match the world exactly.
    empty = {t for t in EXCLUDED_TABLES if not run.before_a.get(t)}
    assert empty == set(UNSEEDED), sorted(empty ^ set(UNSEEDED))
    assert all(UNSEEDED.values())
    checked = set(EXCLUDED_TABLES) - set(UNSEEDED)
    assert {"obligation_events", "sent_messages", "owner_command_receipts"} <= checked
    changed: dict[str, str] = {}
    for table, (reason, causes) in EXCLUDED_TABLES.items():
        if run.before_a.get(table) == run.after_a.get(table):
            continue
        changed[table] = reason
        allowed = any(
            (c == CONNECTION_FORGET and scope.name == "forget_connection")
            or (isinstance(c, ErasureStore) and run.oracle[c] > 0)
            for c in causes
        )
        assert allowed, f"{table} changed ({reason}) with no mapped cause in {scope.name}"
    if scope.name == "forget_chat":
        assert "obligation_redactions" in changed  # the excluded tables really are exercised
    if scope.name == "erase_chat_a":
        assert {"learning_events", "skill_activation_audit"} <= set(changed)


def test_every_store_is_non_zero_for_some_scope(tmp_path: Path) -> None:
    """Item 1 non-vacuity: an oracle that passes on an empty world would pass anything. The
    deletion record is a file and is checked in `test_forget_preview.py`."""
    seen: Counter[ErasureStore] = Counter()
    for scope in SCOPES:
        world = build_world(tmp_path / f"nv_{scope.name}.db")
        seen.update(scope.reach(world).counts)
    missing = [s for s in ErasureStore if s is not ErasureStore.MANIFEST_LINES and not seen[s]]
    assert not missing, missing


def test_negative_control_one_count_off_by_one_fails(tmp_path: Path) -> None:
    """Item 1 negative control: raising one store's count by one makes the comparison fail."""
    run = reach_and_oracle(tmp_path, SCOPES[1])
    assert compare_counts(run.reach.counts, run.oracle) == {}
    raised = Counter(run.reach.counts)
    raised[ErasureStore.CHUNKS] += 1
    n = run.oracle[ErasureStore.CHUNKS]
    assert compare_counts(raised, run.oracle) == {ErasureStore.CHUNKS: (n + 1, n)}


def test_owner_tasks_are_kept_and_the_extracted_task_is_redacted(tmp_path: Path) -> None:
    """Item 2: `/forget chat` redacts the extracted task and keeps the two tasks the owner made;
    erasing the owner-task event itself redacts that task."""
    world = build_world(tmp_path / "w.db")
    reach = forget_chat_reach(world)
    redacted = {i[0] for i in reach.identities[ErasureStore.TASKS_REDACTED]}
    assert redacted == {"obl_ctrl"}
    assert {i[0] for i in reach.kept[KeptReason.OWNER_TASK]} == {"obl_task1", "obl_task2"}
    run_forget_chat(world)
    with world.store.db.reader() as conn:
        titles = dict(
            conn.execute(
                "SELECT obligation_id, title FROM obligations WHERE owner_id = ?", (OWNER,)
            ).fetchall()
        )
    assert titles["obl_task1"] == "SENTINEL-task title" == titles["obl_task2"]
    assert titles["obl_ctrl"] == "Source erased"
    with world.store.db.reader() as conn:
        again = reach_of_events(conn, world.ctx, ["evt_task_cmd"])
    assert "obl_task1" in {i[0] for i in again.identities[ErasureStore.TASKS_REDACTED]}


def test_shared_digest_line_is_counted_once_and_removed_with_chat_a(tmp_path: Path) -> None:
    """Item 4: the A+B line is under `digest_lines` and `digest_lines_shared`; the B-only line is
    neither counted nor removed."""
    world = build_world(tmp_path / "w.db")
    reach = erase_chat_reach(world)
    assert {i[0] for i in reach.identities[ErasureStore.DIGEST_LINES]} == {"digest_ab"}
    assert {i[0] for i in reach.identities[ErasureStore.DIGEST_LINES_SHARED]} == {"digest_ab"}
    run_erase_chat(world)
    with world.store.db.reader() as conn:
        left = {
            r[0]
            for r in conn.execute("SELECT note_id FROM owner_notes WHERE owner_id = ?", (OWNER,))
        }
    assert "digest_ab" not in left
    assert "digest_b" in left


def test_shared_text_is_kept_and_reported(tmp_path: Path) -> None:
    """Item 5: the message of chat A whose text a retained message of chat B shares: its body row
    survives, and the reach lists it under `shared_text` and does not count it as removed."""
    world = build_world(tmp_path / "w.db")
    reach = erase_chat_reach(world)
    assert len(reach.kept[KeptReason.SHARED_TEXT]) == 1
    run_erase_chat(world)
    with world.store.db.reader() as conn:
        survived = conn.execute(
            "SELECT count(*) FROM source_bodies b WHERE b.owner_id = ? AND b.body LIKE ?",
            (OWNER, "%shared by two chats%"),
        ).fetchone()[0]
    assert survived == 1


def test_connection_scope_blanks_site_replies_and_cancels_every_unsent_answer(
    tmp_path: Path,
) -> None:
    """Item 22: forgetting a connection removes the trusted site; the replies that cited its pages
    are blanked and, by F24, every unsent answer is cancelled."""
    run = reach_and_oracle(tmp_path, SCOPES[3])
    reach, oracle = run.reach, run.oracle
    assert reach.count(ErasureStore.WEB_SITES) == 1
    assert oracle[ErasureStore.WEB_SITES] == 1
    assert reach.count(ErasureStore.REPLIES_BLANKED) == oracle[ErasureStore.REPLIES_BLANKED] > 0
    assert reach.count(ErasureStore.ANSWERS_CANCELLED) == oracle[ErasureStore.ANSWERS_CANCELLED] > 0


def test_the_connection_scope_counts_the_actions_trigger_020_cancels(tmp_path: Path) -> None:
    """Edge 3: an unsent action aimed at the forgotten connection is cancelled (not redacted) by
    trigger 020; the reach counts it, the oracle sees it by its `cancel_reason`, and the settled
    one aimed at it is not counted."""
    run = reach_and_oracle(tmp_path, SCOPES[3])
    cancelled = {i[0] for i in run.reach.identities[ErasureStore.ACTIONS_CANCELLED]}
    assert "act_cal_target_wa" in cancelled and "act_cal_target_wa_sent" not in cancelled
    with run.world.store.db.reader() as conn:
        state, reason, redacted = conn.execute(
            "SELECT state, cancel_reason, redacted FROM actions WHERE action_id = ?",
            ("act_cal_target_wa",),
        ).fetchone()
    assert (state, reason, redacted) == ("cancelled", "connection_unavailable", 0)


def test_the_connection_scope_reads_back_clean_with_its_kept_reasons(tmp_path: Path) -> None:
    """Acceptance 4: `read_back` after the real forget of the connection finds nothing left, and
    the kept reasons are exactly the ones expected (two notices in flight)."""
    run = reach_and_oracle(tmp_path, SCOPES[3])
    with run.world.store.db.reader() as conn:
        back = read_back(conn, run.world.ctx, run.reach)
    assert dict(back.left) == {}
    assert dict(back.kept) == {KeptReason.DISPATCHING: 2}
    assert back.epoch_moved is True


def test_the_dry_run_changes_nothing(tmp_path: Path) -> None:
    """Every reach function is a read: the owner's rows are identical after each."""
    world = build_world(tmp_path / "w.db")
    before = snapshot(world.store, OWNER)
    for scope in SCOPES:
        scope.reach(world)
    assert snapshot(world.store, OWNER) == before
    with world.store.db.reader() as conn:
        assert isinstance(conn, sqlite3.Connection)


# --- item 20: the shared selections return what the inline SQL returned ------------------------


def test_the_shared_selections_return_what_the_earlier_inline_sql_returned(tmp_path: Path) -> None:
    """Item 20: the earlier SQL of each rule is kept here as the oracle; the shared function (or
    fragment) gives the same rows on the rich world."""
    world = build_world(tmp_path / "w.db")
    ctx = world.ctx
    retained = RetentionState.RETAINED.value
    prefix = "owner_command:chat:"
    with world.store.db.reader() as conn:
        # `forget_all`'s selection of the owner's chat messages
        earlier = [
            r["event_id"]
            for r in conn.execute(
                "SELECT event_id FROM source_events WHERE owner_id = ? AND retention = ?"
                " AND substr(provider_id, 1, ?) = ?",
                (OWNER, retained, len(prefix), prefix),
            )
        ]
        assert owner_chat_event_ids(conn, ctx) == earlier != []
        # `erase_chat`'s selection of one chat
        earlier = [
            r["event_id"]
            for r in conn.execute(
                "SELECT event_id FROM source_events WHERE owner_id = ? AND connection_id = ?"
                " AND resource_id = ? AND retention = ? ORDER BY seq",
                (OWNER, WA, CHAT_A, retained),
            )
        ]
        assert retention.chat_event_ids(conn, ctx, ConnectionId(WA), CHAT_A) == earlier != []
        # `_erase_group`'s select of the provider object's group
        row = conn.execute(
            "SELECT connection_id, provider_id FROM source_events WHERE event_id = 'evt_a1'"
        ).fetchone()
        earlier_group = conn.execute(
            "SELECT content_hash, revision FROM source_events WHERE owner_id = ?"
            " AND connection_id = ? AND provider_id = ? AND (event_id = ? OR retention = ?)",
            (OWNER, row["connection_id"], row["provider_id"], "evt_a1", retained),
        ).fetchall()
        group = retention.provider_object_group(
            conn, ctx, EventId("evt_a1"), row["connection_id"], row["provider_id"]
        )
        assert [tuple(r) for r in group] == [tuple(r) for r in earlier_group]
        assert len(group) == 2  # the event and its second revision
        # `_staged_research_of`'s obligation select, per event, against the many-event form
        events = conn.execute(
            "SELECT event_id, connection_id, resource_id FROM source_events WHERE owner_id = ?",
            (OWNER,),
        ).fetchall()
        per_event: dict[str, int] = {}
        for ev in events:
            earlier_rows = conn.execute(
                "SELECT obligation_id, revision FROM obligations WHERE owner_id = ? AND ("
                " obligation_id IN (SELECT obligation_id FROM chat_erasable_obligations"
                "  WHERE owner_id = ? AND connection_id = ? AND resource_id = ?)"
                " OR EXISTS (SELECT 1 FROM json_each(obligations.evidence_json) AS evidence"
                "  WHERE json_extract(evidence.value, '$.source_event_id') = ?))",
                (OWNER, OWNER, ev["connection_id"], ev["resource_id"], ev["event_id"]),
            ).fetchall()
            shared = retention.obligations_reached(conn, ctx, EventId(ev["event_id"]), ev)
            assert [tuple(r) for r in shared] == [tuple(r) for r in earlier_rows]
            for r in earlier_rows:
                per_event[r["obligation_id"]] = r["revision"]
        many = retention.obligations_reached_many(
            conn,
            ctx,
            {(e["connection_id"], e["resource_id"]) for e in events},
            [e["event_id"] for e in events],
        )
        assert {k: v.revision for k, v in many.items()} == per_event
        # the owner-wide observation sweep, the turn sweep, the profile-page sweep, the answers
        sweep = retention.sweep_observation_caches(conn, ctx, apply=False)
        assert sorted(sweep.chunk_ids) == sorted(
            r[0]
            for r in conn.execute(
                "SELECT chunk_id FROM retrieval_chunks WHERE owner_id = ?"
                " AND corpus = 'observation'",
                (OWNER,),
            )
        )
        assert (
            sweep.snapshots
            == conn.execute(
                "SELECT count(*) FROM workflow_step_snapshots WHERE owner_id = ?", (OWNER,)
            ).fetchone()[0]
        )
        turns = sweep_owner_turns(conn, ctx, apply=False)
        assert (
            turns.count
            == conn.execute(
                "SELECT count(*) FROM conversation_turns WHERE owner_id = ?", (OWNER,)
            ).fetchone()[0]
        )
        pages = sweep_profile_pages(conn, ctx, apply=False)
        assert {k[0] for k in pages.keys} == {
            r[0]
            for r in conn.execute(
                "SELECT page_id FROM memory_pages WHERE owner_id = ? AND (page_id = ?"
                " OR page_id GLOB ?)",
                (OWNER, "owner-profile", "owner-profile-[0-9]*"),
            )
        }
        answers = sweep_owner_answers(conn, ctx, apply=False)
        assert {k[0] for k in answers.keys} == {
            r[0]
            for r in conn.execute(
                "SELECT action_id FROM actions WHERE owner_id = ? AND redacted = 0"
                " AND capability = 'notify_owner' AND state <> 'dispatching'"
                " AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'",
                (OWNER,),
            )
        }
        # the retained events that share a text (the rows `UNSHARED_BODY` looks for)
        hashes = [
            r[0]
            for r in conn.execute(
                "SELECT content_hash FROM source_bodies WHERE owner_id = ?", (OWNER,)
            )
        ]
        sharers = retention.retained_sharers(conn, ctx, hashes)
        for h in hashes:
            expected = {
                r[0]
                for r in conn.execute(
                    "SELECT event_id FROM source_events WHERE owner_id = ? AND content_hash = ?"
                    " AND retention = ?",
                    (OWNER, h, retained),
                )
            }
            assert sharers.get(h, set()) == expected
    # the body statement is the earlier text, assembled from the one fragment
    assembled = (
        "DELETE FROM source_bodies WHERE owner_id = ? AND content_hash = ? AND "  # noqa: S608
        + retention.UNSHARED_BODY
    )
    assert " ".join(assembled.split()) == (
        "DELETE FROM source_bodies WHERE owner_id = ? AND content_hash = ?"
        " AND NOT EXISTS (SELECT 1 FROM source_events WHERE owner_id = ?"
        " AND content_hash = ? AND retention = ? AND body_ref IS NOT 'dropped')"
    )


@pytest.mark.parametrize("total", [500, 501])
def test_the_reach_equals_the_oracle_at_exactly_one_chunk_and_one_over(
    tmp_path: Path, total: int
) -> None:
    """Edge 6: the chunk boundary (500 identities per statement) must not lose or repeat a row.
    Chat A holds exactly `total` retained events."""
    world = build_world(tmp_path / f"n{total}.db")
    with world.store.db.reader() as conn:
        have = len(retention.chat_event_ids(conn, world.ctx, ConnectionId(WA), CHAT_A))
    with world.store.writer.transaction() as c:
        for i in range(total - have):
            event(c, OWNER, f"evt_pad{i}", WA, f"wa:pad{i}", CHAT_A)
    with world.store.db.reader() as conn:
        assert len(retention.chat_event_ids(conn, world.ctx, ConnectionId(WA), CHAT_A)) == total
    run = run_scope(world, SCOPES[1])
    assert compare_counts(run.reach.counts, run.oracle) == {}
    assert run.oracle[ErasureStore.MESSAGES] >= total - 2  # research events are counted apart
