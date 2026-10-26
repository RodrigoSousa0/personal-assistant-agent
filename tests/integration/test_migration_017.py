"""Migration 017 and the workflow store: vocabulary CHECKs, immutability, owner scoping and the
payload-hash guard. The store tests live here because they need the migrated schema."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pa.core.canonical import canonical_json, payload_hash
from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, schema_version
from pa.db.store import Store
from pa.workflows.model import (
    Workflow,
    WorkflowRole,
    WorkflowRunResult,
    WorkflowState,
    WorkflowStop,
)
from pa.workflows.store import WorkflowStore
from tests.integration.workflow_support import (
    OTHER,
    OWNER,
    T0,
    cookie_fragment,
    ctx,
    make_store,
    workflow_a,
)

STAMP = to_text(T0)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = make_store(tmp_path)
    yield opened
    opened.close()


@pytest.fixture
def workflows(store: Store) -> WorkflowStore:
    from pa.core.clock import VirtualClock

    return WorkflowStore(store, VirtualClock(T0))


def schema_sql(store: Store, name: str) -> str:
    with store.db.reader() as conn:
        return str(
            conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0]
        )


def row_for(workflow: Workflow, **changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "owner_id": OWNER,
        "workflow_id": workflow.workflow_id,
        "version": workflow.version,
        "role": workflow.role.value,
        "task_family": workflow.task_family,
        "site_key": workflow.site_key,
        "state": "candidate",
        "definition_json": canonical_json(workflow).decode("utf-8"),
        "payload_hash": payload_hash(workflow),
        "parent_version": workflow.parent_version,
        "created_at": STAMP,
    }
    return row | changes


def insert(conn: sqlite3.Connection, row: dict[str, object]) -> None:
    conn.execute(
        # Column names come from this module's own dict keys; every value is bound.
        f"INSERT INTO workflows ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


def insert_approved(conn: sqlite3.Connection, workflow: Workflow, **changes: object) -> None:
    """A row cannot enter approved; this is how a test gets one there without the store."""
    insert(conn, row_for(workflow, **changes))
    conn.execute(
        "UPDATE workflows SET state = 'approved', approved_at = ? WHERE workflow_id = ?"
        " AND version = ?",
        (STAMP, workflow.workflow_id, workflow.version),
    )


def run_row(**changes: object) -> dict[str, object]:
    row: dict[str, object] = {
        "owner_id": OWNER,
        "run_id": "wfrun_1",
        "workflow_id": "flights_a",
        "version": 1,
        "started_at": STAMP,
        "finished_at": STAMP,
        "stop": "completed",
        "failure_category": None,
        "steps_executed": 2,
        "records_extracted": 3,
        "records_dropped": 0,
        "drift_steps": 0,
        "model_calls": 0,
        "elapsed_ms": 10,
        "step_outcomes_json": "[]",
    }
    return row | changes


def insert_run(conn: sqlite3.Connection, row: dict[str, object]) -> None:
    conn.execute(
        f"INSERT INTO workflow_runs ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
        tuple(row.values()),
    )


# --- Schema -----------------------------------------------------------------------------------


def test_the_schema_is_at_version_17_or_later_with_the_workflow_tables(store: Store) -> None:
    assert SUPPORTED_SCHEMA_VERSION >= 17
    with store.db.reader() as conn:
        assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"workflows", "workflow_runs", "workflows_one_approved"} <= names


def test_state_role_stop_and_failure_checks_match_the_code_vocabulary(store: Store) -> None:
    workflows_sql = schema_sql(store, "workflows")
    for state in WorkflowState:
        assert f"'{state.value}'" in workflows_sql
    for role in WorkflowRole:
        assert f"'{role.value}'" in workflows_sql
    runs_sql = schema_sql(store, "workflow_runs")
    for stop in WorkflowStop:
        assert f"'{stop.value}'" in runs_sql
    for category in ErrorCategory:
        assert f"'{category.value}'" in runs_sql
    # Exactly the vocabulary: nothing in the CHECKs that the code does not know.
    assert len(list(WorkflowState)) == 3 and len(list(WorkflowRole)) == 2
    assert len(list(WorkflowStop)) == 3 and len(list(ErrorCategory)) == 11


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "draft"},
        {"role": "macro"},
        {"version": 0},
        {"workflow_id": "Flights"},
        {"workflow_id": ""},
        {"task_family": ""},
        {"payload_hash": "md5:abc"},
        {"payload_hash": "sha256:short"},
        {"definition_json": "x" * 70_000},
        {"created_at": "yesterday"},
        {"state": "approved"},  # approved without an approval time
        {"state": "candidate", "approved_at": STAMP},
        {"state": "retired"},  # retired without a retirement time
        {"parent_version": 1},  # a parent is older than the version
        {"owner_id": "owner_nobody"},  # foreign key
    ],
)
def test_the_workflows_table_rejects_invalid_rows(store: Store, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a(), **changes))


def test_a_parent_must_exist_and_belong_to_the_same_workflow(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a(version=2, parent=1)))  # v1 was never stored
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert(conn, row_for(workflow_a(version=2, parent=1)))


def test_a_workflow_version_is_unique_per_owner_and_other_owners_have_their_own(
    store: Store,
) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert(conn, row_for(workflow_a(), owner_id=OTHER))
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))


# --- Immutability and transitions -------------------------------------------------------------


@pytest.mark.parametrize(
    "column, value",
    [
        ("definition_json", "{}"),
        ("payload_hash", "sha256:" + "0" * 64),
        ("task_family", "other"),
        ("site_key", "other"),
        ("role", "fragment"),
        ("version", 9),
        ("workflow_id", "other"),
        ("parent_version", None),
        ("created_at", "2027-01-01T00:00:00.000000Z"),
    ],
)
def test_a_stored_version_cannot_be_edited(store: Store, column: str, value: object) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"), store.writer.transaction() as c:
        c.execute(f"UPDATE workflows SET {column} = ?", (value,))  # noqa: S608 - fixed names


@pytest.mark.parametrize("state", ["approved", "retired"])
def test_a_version_can_only_enter_as_a_candidate(store: Store, state: str) -> None:
    changes: dict[str, object] = {"state": state}
    changes |= {"approved_at": STAMP} if state == "approved" else {"retired_at": STAMP}
    with (
        pytest.raises(sqlite3.IntegrityError, match="candidate first"),
        store.writer.transaction() as conn,
    ):
        insert(conn, row_for(workflow_a(), **changes))


def test_only_an_unused_candidate_can_be_deleted(store: Store) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert(conn, row_for(workflow_a(version=2, parent=1)))
        insert(conn, row_for(workflow_a(version=3, parent=2)))
        conn.execute(
            "UPDATE workflows SET state = 'approved', approved_at = ? WHERE version = 1", (STAMP,)
        )
        conn.execute(
            "UPDATE workflows SET state = 'retired', retired_at = ? WHERE version = 2", (STAMP,)
        )
    for version in (1, 2):
        with (
            pytest.raises(sqlite3.IntegrityError, match="never deleted"),
            store.writer.transaction() as conn,
        ):
            conn.execute("DELETE FROM workflows WHERE version = ?", (version,))
    with store.writer.transaction() as conn:
        conn.execute("DELETE FROM workflows WHERE version = 3")
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM workflows").fetchone()[0] == 2


def test_states_only_move_forward_and_times_are_set_once(store: Store) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        conn.execute("UPDATE workflows SET state = 'approved', approved_at = ?", (STAMP,))
    for sql in (
        "UPDATE workflows SET state = 'candidate', approved_at = NULL",
        "UPDATE workflows SET approved_at = '2027-01-01T00:00:00.000000Z'",
    ):
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(sql)
    with store.writer.transaction() as conn:
        conn.execute("UPDATE workflows SET state = 'retired', retired_at = ?", (STAMP,))
    for sql in (
        "UPDATE workflows SET state = 'approved', retired_at = NULL",
        "UPDATE workflows SET state = 'candidate', approved_at = NULL, retired_at = NULL",
        "UPDATE workflows SET retired_at = '2027-01-01T00:00:00.000000Z'",
    ):
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            conn.execute(sql)


def test_at_most_one_version_per_workflow_is_approved(store: Store) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert(conn, row_for(workflow_a(version=2, parent=1)))
        conn.execute(
            "UPDATE workflows SET state = 'approved', approved_at = ? WHERE version = 1", (STAMP,)
        )
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        conn.execute(
            "UPDATE workflows SET state = 'approved', approved_at = ? WHERE version = 2", (STAMP,)
        )


def test_runs_need_a_real_version_and_a_consistent_outcome(store: Store) -> None:
    with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
        insert_run(conn, run_row())  # no such workflow version
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert_run(conn, run_row())
        insert_run(conn, run_row(run_id="wfrun_2", stop="stopped_before_effect"))
        insert_run(
            conn,
            run_row(
                run_id="wfrun_3",
                stop="failed",
                failure_category="source_unavailable",
                records_extracted=0,
            ),
        )
    for changes in (
        {"run_id": "bad_1", "stop": "failed"},  # failed without a category
        {"run_id": "bad_2", "failure_category": "source_unavailable"},  # category on success
        {"run_id": "bad_3", "stop": "failed", "failure_category": "oops", "records_extracted": 0},
        {"run_id": "bad_4", "stop": "failed", "failure_category": "verifier_failed"},  # records
        {"run_id": "bad_5", "stop": "paused"},
        {"run_id": "bad_6", "model_calls": -1},
        {"run_id": "bad_7", "elapsed_ms": -1},
        {"run_id": "bad_8", "started_at": "now"},
        {"run_id": "bad_9", "owner_id": "owner_nobody"},
    ):
        with pytest.raises(sqlite3.IntegrityError), store.writer.transaction() as conn:
            insert_run(conn, run_row(**changes))


def test_a_run_is_a_record_and_never_changes(store: Store) -> None:
    with store.writer.transaction() as conn:
        insert(conn, row_for(workflow_a()))
        insert_run(conn, run_row())
    with (
        pytest.raises(sqlite3.IntegrityError, match="never changes"),
        store.writer.transaction() as conn,
    ):
        conn.execute("UPDATE workflow_runs SET records_extracted = 99")


def test_foreign_keys_and_integrity_pass_with_real_rows(
    store: Store, workflows: WorkflowStore
) -> None:
    approved = workflows.save_candidate(ctx(), workflow_a())
    workflows.approve(ctx(), "flights_a", 1, expected_hash=approved.payload_hash)
    with store.db.reader() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# --- Store behaviour --------------------------------------------------------------------------


def test_a_saved_candidate_keeps_the_canonical_definition_and_its_hash(
    store: Store, workflows: WorkflowStore
) -> None:
    saved = workflows.save_candidate(ctx(), workflow_a())
    assert saved.state is WorkflowState.CANDIDATE and saved.approved_at is None
    assert saved.payload_hash == workflow_a().payload_hash and saved.created_at == T0
    with store.db.reader() as conn:
        text = conn.execute("SELECT definition_json FROM workflows").fetchone()[0]
    assert text.encode("utf-8") == canonical_json(workflow_a())
    assert workflows.get(ctx(), "flights_a", 1) == saved


def test_a_version_number_is_used_once_and_a_parent_must_exist(workflows: WorkflowStore) -> None:
    workflows.save_candidate(ctx(), workflow_a())
    with pytest.raises(PaError) as reused:
        workflows.save_candidate(ctx(), workflow_a())
    assert reused.value.category is ErrorCategory.STALE_REVISION
    with pytest.raises(PaError) as orphan:
        workflows.save_candidate(ctx(), workflow_a(version=5, parent=4))
    assert orphan.value.category is ErrorCategory.INVALID_INPUT
    assert [s.workflow.version for s in workflows.versions(ctx(), "flights_a")] == [1]


def test_only_an_approved_version_can_be_loaded_to_run(workflows: WorkflowStore) -> None:
    with pytest.raises(PaError) as unknown:
        workflows.load_runnable(ctx(), "flights_a")
    assert unknown.value.category is ErrorCategory.INVALID_INPUT
    saved = workflows.save_candidate(ctx(), workflow_a())
    with pytest.raises(PaError) as candidate:
        workflows.load_runnable(ctx(), "flights_a")
    assert candidate.value.category is ErrorCategory.PERMISSION_DENIED
    workflows.approve(ctx(), "flights_a", 1, expected_hash=saved.payload_hash)
    assert workflows.load_runnable(ctx(), "flights_a").state is WorkflowState.APPROVED
    workflows.retire(ctx(), "flights_a", 1)
    with pytest.raises(PaError) as retired:
        workflows.load_runnable(ctx(), "flights_a")
    assert retired.value.category is ErrorCategory.PERMISSION_DENIED


def test_an_approval_binds_the_exact_payload_and_a_stale_one_changes_nothing(
    workflows: WorkflowStore,
) -> None:
    workflows.save_candidate(ctx(), workflow_a())
    with pytest.raises(PaError) as wrong:
        workflows.approve(ctx(), "flights_a", 1, expected_hash="sha256:" + "1" * 64)
    assert wrong.value.category is ErrorCategory.VERIFIER_FAILED
    still = workflows.get(ctx(), "flights_a", 1)
    assert still is not None and still.state is WorkflowState.CANDIDATE


def test_approving_a_new_version_retires_the_previous_one(workflows: WorkflowStore) -> None:
    first = workflows.save_candidate(ctx(), workflow_a())
    workflows.approve(ctx(), "flights_a", 1, expected_hash=first.payload_hash)
    second = workflows.save_candidate(ctx(), workflow_a(version=2, parent=1))
    workflows.approve(ctx(), "flights_a", 2, expected_hash=second.payload_hash)
    states = {s.workflow.version: s.state for s in workflows.versions(ctx(), "flights_a")}
    assert states == {1: WorkflowState.RETIRED, 2: WorkflowState.APPROVED}
    assert workflows.load_runnable(ctx(), "flights_a").workflow.version == 2
    with pytest.raises(PaError) as again:  # an approved version cannot be approved twice
        workflows.approve(ctx(), "flights_a", 2, expected_hash=second.payload_hash)
    assert again.value.category is ErrorCategory.STALE_REVISION


def test_approval_and_retirement_need_an_owner_channel_and_the_fixture_needs_fixture_mode(
    workflows: WorkflowStore,
) -> None:
    saved = workflows.save_candidate(ctx(), workflow_a())
    worker = ctx(channel=TrustedChannel.WORKER)
    with pytest.raises(PaError) as approve:
        workflows.approve(worker, "flights_a", 1, expected_hash=saved.payload_hash)
    assert approve.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError) as retire:
        workflows.retire(worker, "flights_a", 1)
    assert retire.value.category is ErrorCategory.PERMISSION_DENIED
    assert workflows.save_candidate(worker, workflow_a(version=2, parent=1))  # a worker may propose
    personal_fixture = issue_trusted_context(OWNER, TrustedChannel.FIXTURE, RuntimeMode.PERSONAL)
    with pytest.raises(PaError) as personal:
        workflows.save_candidate(personal_fixture, workflow_a(version=3, parent=2))
    assert personal.value.category is ErrorCategory.PERMISSION_DENIED


def test_another_owners_workflow_is_invisible(workflows: WorkflowStore) -> None:
    saved = workflows.save_candidate(ctx(), workflow_a())
    workflows.approve(ctx(), "flights_a", 1, expected_hash=saved.payload_hash)
    stranger = ctx(OTHER)
    assert workflows.get(stranger, "flights_a", 1) is None
    assert workflows.versions(stranger, "flights_a") == ()
    assert workflows.approved_for_family(stranger, "flight_search") == ()
    with pytest.raises(PaError) as invisible:
        workflows.load_runnable(stranger, "flights_a")
    with pytest.raises(PaError) as missing:
        workflows.load_runnable(stranger, "never_stored")
    assert invisible.value.failure == missing.value.failure  # no existence leak
    with pytest.raises(PaError) as approve:
        workflows.approve(stranger, "flights_a", 1, expected_hash=saved.payload_hash)
    assert approve.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        workflows.retire(stranger, "flights_a", 1)
    assert workflows.load_runnable(ctx(), "flights_a").state is WorkflowState.APPROVED
    # The same workflow id is a separate record for each owner.
    other = workflows.save_candidate(stranger, workflow_a())
    assert other.payload_hash == saved.payload_hash and other.state is WorkflowState.CANDIDATE


def test_family_lookup_returns_approved_workflows_not_fragments_or_candidates(
    workflows: WorkflowStore,
) -> None:
    for item in (workflow_a(), cookie_fragment()):
        stored = workflows.save_candidate(ctx(), item)
        workflows.approve(ctx(), item.workflow_id, 1, expected_hash=stored.payload_hash)
    workflows.save_candidate(ctx(), workflow_a().model_copy(update={"workflow_id": "flights_x"}))
    found = workflows.approved_for_family(ctx(), "flight_search")
    assert [s.workflow.workflow_id for s in found] == ["flights_a"]
    assert workflows.approved_for_family(ctx(), "flight_search", "site_z") == ()


def test_a_row_edited_outside_the_store_is_refused_by_the_hash_check(
    store: Store, workflows: WorkflowStore
) -> None:
    saved = workflows.save_candidate(ctx(), workflow_a())
    workflows.approve(ctx(), "flights_a", 1, expected_hash=saved.payload_hash)
    tampered = (
        canonical_json(workflow_a(version=1))
        .decode("utf-8")
        .replace('"value":"flight-offer"', '"value":"another-offer"')
    )
    assert tampered != canonical_json(workflow_a()).decode("utf-8")
    with store.writer.transaction() as conn:
        # Someone with file access removes the guard and edits the approved definition.
        conn.execute("DROP TRIGGER workflows_identity_immutable")
        conn.execute("UPDATE workflows SET definition_json = ?", (tampered,))
    for call in (
        lambda: workflows.get(ctx(), "flights_a", 1),
        lambda: workflows.load_runnable(ctx(), "flights_a"),
        lambda: workflows.versions(ctx(), "flights_a"),
    ):
        with pytest.raises(PaError) as refused:
            call()
        assert refused.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_stored_definition_that_widens_its_hosts_is_refused_even_with_a_matching_hash(
    store: Store, workflows: WorkflowStore
) -> None:
    data = workflow_a().model_dump(mode="json")
    data["steps"][0]["host"] = "flights-b.fixture.invalid"
    text = canonical_json(data).decode("utf-8")
    from pa.core.canonical import payload_hash as hash_of

    with store.writer.transaction() as conn:
        insert_approved(conn, workflow_a(), definition_json=text, payload_hash=hash_of(data))
    with pytest.raises(PaError) as refused:
        workflows.load_runnable(ctx(), "flights_a")
    assert refused.value.category is ErrorCategory.PERMISSION_DENIED


def test_a_row_that_disagrees_with_its_definition_is_refused(
    store: Store, workflows: WorkflowStore
) -> None:
    with store.writer.transaction() as conn:
        insert_approved(conn, workflow_a(), site_key="site_z")
    with pytest.raises(PaError) as refused:
        workflows.load_runnable(ctx(), "flights_a")
    assert refused.value.category is ErrorCategory.VERIFIER_FAILED


def test_record_run_stores_counts_and_step_outcomes_without_page_text(
    store: Store, workflows: WorkflowStore
) -> None:
    saved = workflows.save_candidate(ctx(), workflow_a())
    workflows.approve(ctx(), "flights_a", 1, expected_hash=saved.payload_hash)
    result = WorkflowRunResult(
        run_id="wfrun_x",
        workflow_id="flights_a",
        version=1,
        stop=WorkflowStop.COMPLETED,
        started_at=T0,
        finished_at=T0,
    )
    workflows.record_run(ctx(), result)
    (stored,) = workflows.runs(ctx(), "flights_a")
    assert (stored.stop, stored.model_calls, stored.records_extracted) == ("completed", 0, 0)
    assert workflows.runs(ctx(OTHER), "flights_a") == ()
    with pytest.raises(sqlite3.IntegrityError):
        workflows.record_run(ctx(), result)  # a run ID is used once
