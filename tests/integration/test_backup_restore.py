"""D2.4 / D11.1 / D2.8: `pa backup create|verify|restore` and the same-directory restore gap.

Real databases in `tmp_path`, a dict-backed fake keyring, the D6 synthetic world. Nothing touches
the Credential Manager, the runtime data folder or the network.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.app import build_parser, main
from pa.core.ids import EventId
from pa.core.models import ConnectionState, RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.ops import backup as backup_module
from pa.ops.backup import (
    BACKUP_KEEP,
    RestoreResult,
    create_backup,
    instance_lock,
    list_backups,
    restore_backup,
    sidecar_path,
    verify_backup,
)
from pa.ops.deletion_manifest import KEY_SECRET_NAME, DeletionManifest, open_deletion_manifest
from pa.ops.recovery import (
    RecoveryReason,
    RecoveryState,
    approval_expired_by_recovery,
    instance_file,
)
from pa.ops.secrets import SERVICE_NAME, SecretStore
from tests.integration.d6_support import (
    CONTROL_CONN,
    OWNER,
    SOURCE_CONN,
    action_state,
    approve,
    approved_move,
    build_world,
    ctx,
    propose_move,
)
from tests.integration.test_deletion_manifest import MemoryBackend

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[2]


class Env:
    """One synthetic installation: data folder, keyring, database path, backup folder."""

    def __init__(self, tmp_path: Path) -> None:
        self.data = tmp_path
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.keyring = MemoryBackend()
        self.secrets = SecretStore(self.keyring)
        self.db = tmp_path / "pa.db"
        self.manifest_path = tmp_path / "deletion-manifest.jsonl"
        self.backups = tmp_path / "backups"

    def manifest(self) -> DeletionManifest:
        return open_deletion_manifest(self.manifest_path, self.secrets)

    def open(self) -> Store:
        return open_store(self.db, now=NOW, deletion_manifest=self.manifest())

    def restore(self, backup_db: Path, *, now: datetime = NOW) -> RestoreResult:
        return restore_backup(
            backup_db,
            self.db,
            deletion_manifest_path=self.manifest_path,
            secret_store=self.secrets,
            mode=RuntimeMode.FIXTURE,
            now=now,
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path / "install")


def scalar(path: Path, sql: str) -> int:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def live_scalar(store: Store, sql: str, *args: object) -> int:
    with store.db.reader() as conn:
        return conn.execute(sql, args).fetchone()[0]


def seeded_backup(env: Env) -> Path:
    with env.open() as store:
        return create_backup(store, env.backups, now=NOW).path


# --- 1. create, verify, tamper, repository refusal ----------------------------------------


def test_create_then_verify_passes_and_the_sidecar_holds_ids_and_hashes_only(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)

    verified = verify_backup(backup, deletion_manifest=env.manifest())
    record = verified.record
    assert verified.warnings == ()
    assert record.schema_version == backup_module.SUPPORTED_SCHEMA_VERSION
    assert record.deletion_manifest_sequence == 0
    assert record.created_at.startswith("2026-10-27T12:00:00")
    with env.open() as store, store.db.reader() as conn:
        live_id = conn.execute("SELECT instance_id FROM instance_identity").fetchone()[0]
    assert record.instance_id == live_id
    sidecar_text = sidecar_path(backup).read_text(encoding="utf-8")
    assert "Synthetic source fixture" not in sidecar_text
    assert json.loads(sidecar_text)["sha256"] == record.sha256
    # The copy is one self-contained file: nothing beside it but its sidecar.
    assert sorted(p.name for p in env.backups.iterdir()) == [
        backup.name,
        sidecar_path(backup).name,
    ]


def test_a_tampered_byte_fails_verify(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    data = bytearray(backup.read_bytes())
    data[len(data) // 2] ^= 0xFF
    backup.write_bytes(bytes(data))
    with pytest.raises(PaError) as caught:
        verify_backup(backup)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "hash" in str(caught.value)


def test_a_corrupt_database_with_a_forged_hash_still_fails_the_integrity_check(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    data = bytearray(backup.read_bytes())
    data[:16] = b"not a database!!"
    backup.write_bytes(bytes(data))
    record = json.loads(sidecar_path(backup).read_text(encoding="utf-8"))
    record["sha256"] = hashlib.sha256(bytes(data)).hexdigest()
    sidecar_path(backup).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        verify_backup(backup)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_backup_without_its_sidecar_or_with_a_newer_schema_does_not_verify(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)

    newer = backup.with_name("20261027T120000999999Z.db")
    shutil.copyfile(backup, newer)
    conn = sqlite3.connect(newer)
    conn.execute(
        "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
        (backup_module.SUPPORTED_SCHEMA_VERSION + 1, "2026-10-27T12:00:00.000000Z"),
    )
    conn.commit()
    conn.close()
    record = json.loads(sidecar_path(backup).read_text(encoding="utf-8"))
    record["sha256"] = hashlib.sha256(newer.read_bytes()).hexdigest()
    sidecar_path(newer).write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(PaError) as caught:
        verify_backup(newer)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "newer" in str(caught.value)

    sidecar_path(backup).unlink()
    with pytest.raises(PaError) as caught:
        verify_backup(backup)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_backup_into_the_repository_tree_is_refused_and_creates_nothing(env: Env) -> None:
    inside = REPO / "tests" / "_backup_refused_probe"
    with env.open() as store:
        with pytest.raises(PaError) as caught:
            create_backup(store, inside, now=NOW)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        with pytest.raises(PaError):
            create_backup(store, REPO, now=NOW)
    assert not inside.exists()


def test_create_needs_the_store_opened_with_its_manifest(env: Env) -> None:
    with open_store(env.db, now=NOW) as store, pytest.raises(PaError) as caught:
        create_backup(store, env.backups, now=NOW)
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- 2. the same-directory restore ---------------------------------------------------------


def test_restoring_a_snapshot_into_its_own_directory_cannot_resurrect_erased_data(
    env: Env,
) -> None:
    world = build_world(env.data)
    # Two approved calendar moves the snapshot carries. One is pinned to the obligation whose
    # chat holds X, so erasing X cancels it; the other has no obligation, so only the recovery
    # fence stands between its restored approval and the provider.
    pinned_id = approved_move(world)
    loose = propose_move(world, pinned=False)
    world.approvals.record(world.ctx, approve(world, loose), world.clock.now())
    action_id = loose.proposal.action_id
    world.store.close()

    with env.open() as store:
        backup = create_backup(store, env.backups, now=NOW).path
        with store.db.reader() as conn:
            snapshot_instance = conn.execute(
                "SELECT instance_id FROM instance_identity"
            ).fetchone()[0]

        # After the snapshot: the owner erases event X and forgets connection C.
        erase_event_body(store, ctx(), EventId("evt_1"))
        store.connections.set_connection_state(
            ctx(), CONTROL_CONN, ConnectionState.FORGOTTEN, NOW + timedelta(hours=1)
        )
        assert (
            live_scalar(store, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH '1'")
            == 0
        )

    # The snapshot really does hold the text the restore must not bring back.
    assert scalar(backup, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH '1'") == 1
    assert scalar(backup, "SELECT COUNT(*) FROM source_bodies WHERE body LIKE '%number 1'") == 1
    assert (
        scalar(
            backup,
            "SELECT COUNT(*) FROM connections WHERE connection_id = 'conn_owner_control'"
            " AND state = 'active'",
        )
        == 1
    )

    result = env.restore(backup, now=NOW + timedelta(hours=2))

    assert result.events_erased == 1
    assert result.connections_forgotten == 1
    assert result.new_instance_id != snapshot_instance
    assert result.backup_instance_id == snapshot_instance

    with env.open() as store:
        # X: body, retrieval document, FTS entry and shared-hash row are gone; the tombstone stays.
        assert store.events.get_body(ctx(), EventId("evt_1")) is None
        assert (
            live_scalar(store, "SELECT COUNT(*) FROM source_bodies WHERE body LIKE '%number 1'")
            == 0
        )
        assert (
            live_scalar(
                store, "SELECT COUNT(*) FROM retrieval_documents WHERE body LIKE '%number 1'"
            )
            == 0
        )
        assert (
            live_scalar(store, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH '1'")
            == 0
        )
        # The other events of the chat are untouched.
        assert store.events.get_body(ctx(), EventId("evt_2")) is not None
        # C is forgotten.
        forgotten = store.connections.get_connection(ctx(), CONTROL_CONN)
        assert forgotten is not None and forgotten.state is ConnectionState.FORGOTTEN
        # The instance is in recovery with reason restore, under a rotated identity.
        status = store.recovery.status(ctx())
        assert status.state is RecoveryState.RECOVERY
        assert status.reason is RecoveryReason.RESTORE
        assert status.generation == 1
        with store.db.reader() as conn:
            stored_id = conn.execute("SELECT instance_id FROM instance_identity").fetchone()[0]
            # The snapshot's approval is dead and cannot be renewed on the same action.
            assert approval_expired_by_recovery(conn, OWNER, action_id)
        assert action_state(store, action_id) == "ready"  # held by recovery, not rewritten
        assert action_state(store, pinned_id) == "cancelled"  # the erase trigger's doing
        assert stored_id == result.new_instance_id
        assert instance_file(env.db).read_text(encoding="ascii").strip() == stored_id
        assert status.approvals_expired == 1
        assert {(h.scope.value, h.scope_id) for h in store.recovery.open_holds(ctx())} >= {
            ("connection", SOURCE_CONN),
            ("obligation", world.obligation_id),
        }
    # Opening again is an ordinary open: the identity matches, so no second recovery entry.
    with env.open() as store:
        assert store.recovery.status(ctx()).generation == 1
    assert not env.db.with_name(env.db.name + ".restoring").exists()


def test_a_restore_into_an_empty_folder_works(env: Env, tmp_path: Path) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    fresh = Env(tmp_path / "fresh")
    fresh.keyring = env.keyring
    fresh.secrets = env.secrets
    fresh.manifest_path = env.manifest_path
    fresh.restore(backup)
    with fresh.open() as store:
        assert store.recovery.status(ctx()).reason is RecoveryReason.RESTORE
        assert store.events.get_body(ctx(), EventId("evt_1")) is not None


# --- 3. fail closed ------------------------------------------------------------------------


def snapshot_of_files(env: Env) -> dict[str, bytes]:
    # The lock file is the one thing a refused restore may leave: it holds no data.
    return {
        p.name: p.read_bytes()
        for p in env.data.iterdir()
        if p.is_file() and not p.name.endswith(".lock")
    }


def test_restore_with_an_unreadable_deletion_manifest_is_refused_and_changes_nothing(
    env: Env,
) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        erase_event_body(store, ctx(), EventId("evt_1"))
        backup = create_backup(store, env.backups, now=NOW).path
    env.manifest_path.write_text("this is not a manifest\n", encoding="utf-8")
    before = snapshot_of_files(env)

    with pytest.raises(PaError) as caught:
        env.restore(backup)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert snapshot_of_files(env) == before
    assert not env.db.with_name(env.db.name + ".restoring").exists()


def test_restore_with_a_manifest_older_than_the_backup_is_refused(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        erase_event_body(store, ctx(), EventId("evt_1"))
        backup = create_backup(store, env.backups, now=NOW).path
    assert verify_backup(backup).record.deletion_manifest_sequence == 2
    env.manifest_path.write_text("", encoding="utf-8")  # entries lost since the backup
    before = snapshot_of_files(env)

    with pytest.raises(PaError, match="older than the backup"):
        env.restore(backup)
    assert snapshot_of_files(env) == before


def test_restore_is_refused_while_the_instance_lock_is_held(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    before = snapshot_of_files(env)
    with instance_lock(env.db), pytest.raises(PaError) as caught:
        env.restore(backup)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert "instance lock" in str(caught.value)
    assert snapshot_of_files(env) == before
    env.restore(backup)  # the lock was released with the context


def test_a_failure_while_building_the_copy_leaves_the_live_database_untouched(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    live_before = env.db.read_bytes()
    identity_before = instance_file(env.db).read_bytes()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "disk full")

    monkeypatch.setattr(backup_module, "reapply_deletions", boom)
    with pytest.raises(PaError):
        env.restore(backup)
    assert env.db.read_bytes() == live_before
    assert instance_file(env.db).read_bytes() == identity_before
    assert not env.db.with_name(env.db.name + ".restoring").exists()
    assert not instance_file(env.db.with_name(env.db.name + ".restoring")).exists()


# --- 4. the key ----------------------------------------------------------------------------


def test_verify_warns_when_the_manifest_key_was_replaced_or_the_manifest_is_behind(
    env: Env,
) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        before_erase = create_backup(store, env.backups, now=NOW).path
        erase_event_body(store, ctx(), EventId("evt_1"))
        after_erase = create_backup(store, env.backups, now=NOW + timedelta(seconds=1)).path
    key_name = (SERVICE_NAME, KEY_SECRET_NAME)
    assert key_name in env.keyring.items  # the key lives in the keyring, never in a file

    # Losing the keyring entry loses the protection of every earlier entry; verify says so.
    del env.keyring.items[key_name]
    replaced = open_deletion_manifest(env.manifest_path, env.secrets)
    warnings = verify_backup(before_erase, deletion_manifest=replaced).warnings
    assert any("key was replaced" in w and "1 earlier" in w for w in warnings)

    # A restore under the replaced key goes ahead (it cannot know better) but warns, and the
    # erased text of the older backup comes back: that is exactly the loss the warning names.
    result = env.restore(before_erase)
    assert any("key was replaced" in w for w in result.warnings)
    assert result.events_erased == 0
    with env.open() as store:
        assert store.events.get_body(ctx(), EventId("evt_1")) is not None

    behind = tmp_manifest_copy(env, truncate_to=1)
    assert any("behind" in w for w in verify_backup(after_erase, deletion_manifest=behind).warnings)


def tmp_manifest_copy(env: Env, *, truncate_to: int) -> DeletionManifest:
    lines = env.manifest_path.read_text(encoding="utf-8").splitlines(keepends=True)
    copy = env.data / "behind.jsonl"
    copy.write_text("".join(lines[:truncate_to]), encoding="utf-8")
    return open_deletion_manifest(copy, env.secrets)


# --- 7. retention --------------------------------------------------------------------------


def test_retention_keeps_seven_backups_and_deletes_the_oldest(env: Env) -> None:
    stamps = [NOW + timedelta(seconds=n) for n in range(BACKUP_KEEP + 2)]
    with env.open() as store:
        created = [create_backup(store, env.backups, now=stamp) for stamp in stamps]
    assert BACKUP_KEEP == 7
    assert [len(c.pruned) for c in created] == [0] * 7 + [1, 1]
    remaining = list_backups(env.backups)
    assert remaining == [c.path for c in created[2:]]
    assert not created[0].path.exists() and not sidecar_path(created[0].path).exists()
    assert not created[1].path.exists() and not sidecar_path(created[1].path).exists()
    assert all(sidecar_path(p).exists() for p in remaining)
    for path in remaining:
        verify_backup(path)
    # Files that are not backups are never touched.
    stray = env.backups / "notes.db"
    stray.write_bytes(b"x")
    with env.open() as store:
        create_backup(store, env.backups, now=NOW + timedelta(minutes=5))
    assert stray.exists() and len(list_backups(env.backups)) == 7


# --- the command line ----------------------------------------------------------------------


def test_the_command_line_creates_verifies_and_restores(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = build_world(env.data)
    world.store.close()
    monkeypatch.setenv("PA_DATA_DIR", str(env.data))
    monkeypatch.setenv("PA_MODE", "fixture")
    monkeypatch.setattr(backup_module, "_runtime_secrets", lambda: env.secrets)

    assert main(["backup", "create", "--db", str(env.db)]) == 0  # default dest: data_dir/backups
    created = list_backups(env.data / "backups")
    assert len(created) == 1
    out = capsys.readouterr().out
    assert str(created[0]) in out and "Synthetic" not in out

    assert main(["backup", "verify", str(created[0])]) == 0
    assert "ok: hash, integrity and schema" in capsys.readouterr().out

    assert main(["backup", "restore", str(created[0]), "--db", str(env.db)]) == 0
    assert "recovery entered (reason restore" in capsys.readouterr().out

    created[0].write_bytes(created[0].read_bytes()[:-1])
    assert main(["backup", "verify", str(created[0])]) == 1
    assert "verifier_failed" in capsys.readouterr().out


def test_the_parser_wires_the_three_subcommands() -> None:
    parser = build_parser()
    assert parser.parse_args(["backup", "create", "--db", "x.db"]).keep == 7
    assert parser.parse_args(["backup", "verify", "b.db"]).backup_command == "verify"
    restore = parser.parse_args(["backup", "restore", "b.db", "--db", "x.db"])
    assert restore.backup_command == "restore"
    with pytest.raises(SystemExit):
        parser.parse_args(["backup", "restore", "b.db"])  # --db is required
