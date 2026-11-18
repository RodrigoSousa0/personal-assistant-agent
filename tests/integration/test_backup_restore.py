"""D2.4 / D11.1 / D2.8: `pa backup create|verify|restore` and the same-directory restore gap.

Real databases in `tmp_path`, a dict-backed fake keyring, the D6 synthetic world. Nothing touches
the Credential Manager, the runtime data folder or the network.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.agents.fact_keys import FactKey
from pa.agents.owner_facts import OwnerFactItem, save_owner_facts
from pa.app import build_parser, main
from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.connectors.sync import SyncRunner
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId
from pa.core.models import Connection, ConnectionState, CursorExpired, RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import Database
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.ops import backup as backup_module
from pa.ops.backup import (
    BACKUP_KEEP,
    BackupRecord,
    RestoreResult,
    create_backup,
    instance_lock,
    list_backups,
    restore_backup,
    run_backup_command,
    sidecar_path,
    verify_backup,
)
from pa.ops.config import Settings
from pa.ops.deletion_manifest import (
    KEY_SECRET_NAME,
    MARK_SECRET_NAME,
    DeletionManifest,
    manifest_file_lock,
    open_deletion_manifest,
    reapply_deletions,
)
from pa.ops.recovery import (
    RecoveryReason,
    RecoveryState,
    approval_expired_by_recovery,
    instance_file,
)
from pa.ops.secrets import SERVICE_NAME, SecretStore
from pa.skills.registry import SkillRegistry
from tests.integration import test_deletion_manifest as dm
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

    def restore(
        self,
        backup_db: Path,
        *,
        now: datetime = NOW,
        accept_lost_protection: bool = False,
        accept_unauthenticated: bool = False,
    ) -> RestoreResult:
        return restore_backup(
            backup_db,
            self.db,
            deletion_manifest_path=self.manifest_path,
            secret_store=self.secrets,
            mode=RuntimeMode.FIXTURE,
            now=now,
            accept_lost_protection=accept_lost_protection,
            accept_unauthenticated=accept_unauthenticated,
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


def resign(env: Env, backup: Path, *, sha256: str) -> None:
    """Rewrite a sidecar's recorded hash and sign it again, so a test about a *later* check
    (hash, integrity, schema) is not stopped by the MAC (the MAC has its own tests in
    test_manifest_hardening)."""
    record = BackupRecord.from_json(sidecar_path(backup).read_text(encoding="utf-8"))
    forged = replace(record, sha256=sha256, mac=None).signed(env.manifest())
    sidecar_path(backup).write_text(forged.to_json(), encoding="utf-8")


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
        verify_backup(backup, deletion_manifest=env.manifest())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "hash" in str(caught.value)


def test_a_corrupt_database_with_a_forged_hash_still_fails_the_integrity_check(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    data = bytearray(backup.read_bytes())
    data[:16] = b"not a database!!"
    backup.write_bytes(bytes(data))
    resign(env, backup, sha256=hashlib.sha256(bytes(data)).hexdigest())
    with pytest.raises(PaError) as caught:
        verify_backup(backup, deletion_manifest=env.manifest())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "integrity" in str(caught.value)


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
    shutil.copyfile(sidecar_path(backup), sidecar_path(newer))
    resign(env, newer, sha256=hashlib.sha256(newer.read_bytes()).hexdigest())
    with pytest.raises(PaError) as caught:
        verify_backup(newer, deletion_manifest=env.manifest())
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "newer" in str(caught.value)

    sidecar_path(backup).unlink()
    with pytest.raises(PaError) as caught:
        verify_backup(backup, deletion_manifest=env.manifest())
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
    sequence = verify_backup(backup, deletion_manifest=env.manifest()).record
    assert sequence.deletion_manifest_sequence == 5  # key epoch and one erase's four lines
    # Cut back without its head file, the manifest is not merely old, it is untrustworthy.
    full = env.manifest_path.read_bytes()
    env.manifest_path.write_text("", encoding="utf-8")
    with pytest.raises(PaError, match="cannot be trusted"):
        env.restore(backup)
    env.manifest_path.write_bytes(full)

    # Rolled back as a pair with its head file, the keyring's high-water mark still refuses it.
    env.manifest_path.unlink()
    env.manifest_path.with_suffix(".head").unlink()
    with pytest.raises(PaError, match="high-water mark"):
        env.restore(backup)
    # Only with that mark gone too is it a valid but older manifest: refused as old.
    del env.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]
    other_db = env.data / "other.db"  # a database that cannot repair the manifest by itself
    before = snapshot_of_files(env)

    with pytest.raises(PaError, match="older than the backup") as caught:
        restore_backup(
            backup,
            other_db,
            deletion_manifest_path=env.manifest_path,
            secret_store=env.secrets,
            mode=RuntimeMode.FIXTURE,
            now=NOW,
        )
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert snapshot_of_files(env) == before
    assert not other_db.exists()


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

    # A different key in the keyring voids every earlier entry; verify says so.
    original_key = env.keyring.items[key_name]
    env.keyring.items[key_name] = "22" * 32
    # The sidecars were signed under the old key, so they also need the unauthenticated flag.
    replaced = open_deletion_manifest(env.manifest_path, env.secrets)
    warnings = verify_backup(
        before_erase, deletion_manifest=replaced, accept_unauthenticated=True
    ).warnings
    assert any("key was replaced" in w and "4 earlier" in w for w in warnings)
    assert any("not authenticated" in w for w in warnings)

    env.keyring.items[key_name] = original_key  # the right key again: the MAC verifies
    behind = behind_manifest(env)
    assert any("behind" in w for w in verify_backup(after_erase, deletion_manifest=behind).warnings)


def test_restore_under_a_replaced_key_fails_closed_unless_the_owner_accepts_the_loss(
    env: Env,
) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        before_erase = create_backup(store, env.backups, now=NOW).path
        erase_event_body(store, ctx(), EventId("evt_1"))
    env.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)] = "22" * 32
    before = snapshot_of_files(env)

    with pytest.raises(PaError, match="accept-lost-protection") as caught:
        env.restore(before_erase)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert snapshot_of_files(env) == before

    # Into a database that never saw the erasure, the explicit flag restores and warns, and the
    # erased text of the older backup comes back: exactly the loss the refusal named.
    elsewhere = env.data / "elsewhere.db"
    result = restore_backup(
        before_erase,
        elsewhere,
        deletion_manifest_path=env.manifest_path,
        secret_store=env.secrets,
        mode=RuntimeMode.FIXTURE,
        now=NOW,
        accept_lost_protection=True,
        accept_unauthenticated=True,  # the sidecar was signed under the key that was replaced
    )
    assert any("key was replaced" in w for w in result.warnings)
    assert result.events_erased == 0
    with open_store(elsewhere, now=NOW) as store:
        assert store.events.get_body(ctx(), EventId("evt_1")) is not None

    # Into the live database, which still holds the tombstone, the restore re-records it under
    # the new key first, so the text stays gone.
    result = env.restore(before_erase, accept_lost_protection=True, accept_unauthenticated=True)
    assert result.events_erased == 1
    with env.open() as store:
        assert store.events.get_body(ctx(), EventId("evt_1")) is None


def test_a_missing_key_with_existing_entries_raises_instead_of_making_a_new_key(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        erase_event_body(store, ctx(), EventId("evt_1"))
    key_name = (SERVICE_NAME, KEY_SECRET_NAME)
    del env.keyring.items[key_name]
    before = env.manifest_path.read_bytes()

    with pytest.raises(PaError, match="key is missing") as caught:
        open_deletion_manifest(env.manifest_path, env.secrets)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert key_name not in env.keyring.items  # nothing was invented
    assert env.manifest_path.read_bytes() == before

    # Only the owner's explicit acceptance makes a new key, and the old entries are then void.
    reopened = open_deletion_manifest(env.manifest_path, env.secrets, replace_lost_key=True)
    assert key_name in env.keyring.items
    assert reopened.unusable_entries == 4  # the four lines one erase writes


def test_verify_is_read_only_and_never_writes_the_keyring_or_the_manifest(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    # A machine whose keyring has no key and whose manifest does not exist yet.
    env.keyring.items.clear()
    env.manifest_path.unlink(missing_ok=True)
    monkeypatch.setenv("PA_DATA_DIR", str(env.data))
    monkeypatch.setattr(backup_module, "_runtime_secrets", lambda: env.secrets)

    # Without the key the sidecar cannot be authenticated (D2.9): refused, and still no writes.
    assert main(["backup", "verify", str(backup)]) == 1
    assert "cannot be authenticated" in capsys.readouterr().out
    assert env.keyring.items == {}
    assert not env.manifest_path.exists()

    # The owner's acceptance is the parsed flag.
    args = build_parser().parse_args(["backup", "verify", str(backup), "--accept-unauthenticated"])
    assert args.accept_unauthenticated is True
    assert run_backup_command(args, Settings(_env_file=None), print) == 0  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    assert "not authenticated" in capsys.readouterr().out
    assert env.keyring.items == {}
    assert not env.manifest_path.exists()

    # With entries on disk but no key the check is skipped with a reason, still without writes.
    env.manifest_path.write_text(
        '{"at":"2026-10-27T12:00:00.000000Z","hmac":"' + "0" * 64 + '","kind":"key","seq":1}\n',
        encoding="utf-8",
    )
    before = env.manifest_path.read_bytes()
    assert run_backup_command(args, Settings(_env_file=None), print) == 0  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument
    assert "deletion manifest not checked (the deletion manifest has entries" in (
        capsys.readouterr().out
    )
    assert env.keyring.items == {}
    assert env.manifest_path.read_bytes() == before

    env.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)] = "11" * 32
    read_only = open_deletion_manifest(env.manifest_path, env.secrets, read_only=True)
    with pytest.raises(PaError):
        read_only.record_connection_forgotten(OWNER, SOURCE_CONN, NOW)


def legacy_sidecar(backup: Path) -> None:
    body = json.loads(sidecar_path(backup).read_text(encoding="utf-8"))
    del body["mac"]
    body["format_version"] = 1
    sidecar_path(backup).write_text(json.dumps(body), encoding="utf-8")


def test_the_accept_unauthenticated_flag_parses_and_reaches_verify_and_restore(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    legacy_sidecar(backup)
    monkeypatch.setenv("PA_DATA_DIR", str(env.data))
    monkeypatch.setattr(backup_module, "_runtime_secrets", lambda: env.secrets)

    parsed = build_parser().parse_args(["backup", "verify", str(backup)])
    assert parsed.accept_unauthenticated is False  # off unless asked for
    assert main(["backup", "verify", str(backup)]) == 1
    assert "--accept-unauthenticated" in capsys.readouterr().out
    assert main(["backup", "verify", str(backup), "--accept-unauthenticated"]) == 0
    assert "not authenticated" in capsys.readouterr().out

    restore = ["backup", "restore", str(backup), "--db", str(env.db)]
    assert main(restore) == 1
    assert "--accept-unauthenticated" in capsys.readouterr().out
    assert main([*restore, "--accept-unauthenticated"]) == 0
    assert "not authenticated" in capsys.readouterr().out


def test_open_store_warns_when_the_manifest_key_was_replaced(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        erase_event_body(store, ctx(), EventId("evt_1"))
    with caplog.at_level("WARNING", logger="pa.db.store"):
        with env.open():
            pass
        assert not caplog.records  # same key: silent
        env.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)] = "22" * 32
        with env.open():
            pass
    assert any("key was replaced" in r.getMessage() for r in caplog.records)


# --- the review fixes ----------------------------------------------------------------------


def test_restore_first_records_erasures_only_the_live_database_knows(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)

    # A process without the manifest erases X: the live database is the only record of it.
    with open_store(env.db, now=NOW) as plain:
        erase_event_body(plain, ctx(), EventId("evt_1"))
    assert not env.manifest_path.exists() or env.manifest().highest_sequence == 0

    env.restore(backup)
    with env.open() as store:
        assert store.events.get_body(ctx(), EventId("evt_1")) is None
        assert (
            live_scalar(store, "SELECT COUNT(*) FROM source_bodies WHERE body LIKE '%number 1'")
            == 0
        )
    assert env.manifest().has_event(OWNER, SOURCE_CONN, "msg_1", "1")


def test_an_unreadable_live_database_stops_the_restore_with_an_explicit_error(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    env.db.write_bytes(b"this is not a database at all" * 100)
    before = snapshot_of_files(env)

    with pytest.raises(PaError, match="live database cannot be") as caught:
        env.restore(backup)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert snapshot_of_files(env) == before


@pytest.mark.parametrize("tamper", ["the_copy", "the_source_after_copying"])
def test_the_copy_is_what_gets_verified_and_used(
    env: Env, monkeypatch: pytest.MonkeyPatch, tamper: str
) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    real_copy = shutil.copyfile

    def copy_then_tamper(src: Path, dst: Path) -> Path:
        result = real_copy(src, dst)
        target = Path(dst) if tamper == "the_copy" else Path(src)
        data = bytearray(target.read_bytes())
        data[len(data) // 2] ^= 0xFF
        target.write_bytes(bytes(data))
        return result

    monkeypatch.setattr(backup_module.shutil, "copyfile", copy_then_tamper)
    if tamper == "the_copy":
        with pytest.raises(PaError, match="recorded hash"):
            env.restore(backup)
    else:
        # The verified file is the file used: a swap of the source after the copy is harmless.
        env.restore(backup)
        with env.open() as store:
            assert store.events.get_body(ctx(), EventId("evt_1")) is not None


def test_backup_files_are_owner_only_on_posix(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    modes: dict[str, int] = {}
    monkeypatch.setattr(backup_module, "_POSIX", True)  # the chmod calls, whatever the host
    real_chmod = Path.chmod

    def spy(self: Path, mode: int, **kwargs: object) -> None:
        modes[self.name] = mode
        real_chmod(self, mode)

    monkeypatch.setattr(Path, "chmod", spy)
    with env.open() as store:
        created = create_backup(store, env.backups, now=NOW)
    assert modes[env.backups.name] == 0o700
    assert modes[created.path.name] == 0o600
    assert modes[sidecar_path(created.path).name] == 0o600

    modes.clear()
    monkeypatch.setattr(backup_module, "_POSIX", False)  # Windows: the inherited ACL stands
    with env.open() as store:
        create_backup(store, env.backups, now=NOW + timedelta(seconds=1))
    assert modes == {}


def test_a_failed_replace_cannot_lose_commits_that_were_only_in_the_wal(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world(env.data)
    world.store.close()
    backup = seeded_backup(env)
    # A connection that stays open keeps the live database's last commit in the -wal file.
    holder = sqlite3.connect(env.db, isolation_level=None)
    holder.execute(
        "INSERT INTO owners (owner_id, created_at) VALUES ('owner_marker', ?)",
        ("2026-10-27T12:00:00.000000Z",),
    )
    real_replace = Path.replace

    def failing_replace(self: Path, target: Path) -> Path:
        if self.name.endswith(".instance.id"):
            raise OSError("simulated failure")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    try:
        with pytest.raises(PaError, match="could not be replaced"):
            env.restore(backup)
    finally:
        holder.close()
    # The commit is in the main database file itself, not only in a WAL that was removed.
    assert scalar(env.db, "SELECT COUNT(*) FROM owners WHERE owner_id = 'owner_marker'") == 1


@pytest.mark.anyio
async def test_a_redelivered_erased_message_is_not_staged_or_published_and_the_cursor_advances(
    env: Env,
) -> None:
    provider_conn = ConnectionId("conn_sync")
    owner_ctx = ctx()
    with env.open() as store:
        store.connections.register_connection(
            owner_ctx,
            Connection(
                connection_id=provider_conn,
                owner_id=OWNER,
                provider="fake_mail",
                provider_principal="principal_fake",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        snapshot = create_backup(store, env.backups, now=NOW).path  # before any message

        pages: dict[str | None, FakePage | CursorExpired] = {
            None: FakePage(
                (FakeItem("m1", "first synthetic mail"), FakeItem("m2", "second")),
                final_token="tok-1",
            ),
        }
        runner = SyncRunner(store.sync, store.jobs)
        first = await runner.run_once(owner_ctx, FakeProvider(pages), provider_conn, NOW)
        assert first is not None and first.events_new == 2
        erased = next(e for e in store.events.list_events(owner_ctx) if e.provider_id == "m1")
        erase_event_body(store, owner_ctx, erased.event_id)

    # An old snapshot, restored: it has never seen m1, so only the manifest can refuse it.
    env.restore(snapshot)

    with env.open() as store:
        assert store.events.list_events(owner_ctx) == ()
        again: dict[str | None, FakePage | CursorExpired] = {
            None: FakePage(
                (FakeItem("m1", "first synthetic mail"), FakeItem("m2", "second")),
                final_token="tok-2",
            )
        }
        receipt = await SyncRunner(store.sync, store.jobs).run_once(
            owner_ctx, FakeProvider(again), provider_conn, NOW + timedelta(hours=3)
        )
        assert receipt is not None
        assert [e.provider_id for e in store.events.list_events(owner_ctx)] == ["m2"]
        assert (receipt.events_new, receipt.events_duplicate) == (1, 0)
        assert receipt.cursor.version == 1 and receipt.cursor.token == "tok-2"  # it advanced
        assert store.sync.suppressed_count(receipt.batch_id) == 1  # and the drop is reported
        assert live_scalar(store, "SELECT COUNT(*) FROM sync_staged_events") == 0
        assert (
            live_scalar(store, "SELECT COUNT(*) FROM source_bodies WHERE body LIKE '%first%'") == 0
        )


def behind_manifest(env: Env) -> DeletionManifest:
    """A manifest under the same key that holds nothing: behind any backup that has entries.

    (A real manifest cannot be cut back any more: since D2.9 that is a chain or head failure,
    covered in test_manifest_hardening. This is how a manifest that never saw the erasures
    looks.)"""
    key = bytes.fromhex(env.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)])
    return DeletionManifest(env.data / "behind.jsonl", key)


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
    manifest = env.manifest()
    for path in remaining:
        verify_backup(path, deletion_manifest=manifest)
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


# --- D4.19e: forgotten notes and removed chat skills survive a restore ---------------------


def _clock() -> VirtualClock:
    return VirtualClock(NOW)


def _memory_snapshot(env: Env) -> tuple[Path, str, str, str]:
    """A synthetic install holding one note and one chat skill, backed up. Returns the backup and
    the note ID, skill ID and skill name."""
    with env.open() as store:
        dm.register(store, dm.CONN)
        note_id, skill_id, name = dm._memory_world(store)  # pyright: ignore[reportPrivateUsage]
        backup = create_backup(store, env.backups, now=NOW).path
    assert scalar(backup, "SELECT COUNT(*) FROM owner_notes") == 1
    assert scalar(backup, "SELECT COUNT(*) FROM chat_skills") == 1
    return backup, note_id, skill_id, name


def _skill_history_text_rows(store: Store) -> int:
    return live_scalar(
        store,
        "SELECT COUNT(*) FROM chat_skill_history WHERE before_description IS NOT NULL"
        " OR before_body IS NOT NULL OR after_description IS NOT NULL OR after_body IS NOT NULL",
    )


def _note_history_text_rows(store: Store, note_id: str) -> int:
    return live_scalar(
        store,
        "SELECT COUNT(*) FROM owner_note_history WHERE note_id = ?"
        " AND (before_text IS NOT NULL OR after_text IS NOT NULL)",
        note_id,
    )


def test_note_forget_recorded_and_reapplied_after_restore(env: Env) -> None:
    backup, note_id, _, _ = _memory_snapshot(env)
    with env.open() as store:
        OwnerNotes(store, _clock()).forget(dm.ctx(), note_id, turn_id="t_forget")
        assert live_scalar(store, "SELECT COUNT(*) FROM owner_notes") == 0

    env.restore(backup, now=NOW + timedelta(hours=1))

    with env.open() as store:
        assert OwnerNotes(store, _clock()).list(dm.ctx()) == ()
        assert live_scalar(store, "SELECT COUNT(*) FROM owner_notes") == 0
        # The note's history is there (who, when, what), and holds no text.
        assert [h.op for h in OwnerNotes(store, _clock()).history(dm.ctx(), note_id)][
            -1
        ] == "forget"
        assert (
            live_scalar(
                store,
                "SELECT COUNT(*) FROM owner_note_history WHERE before_text IS NOT NULL"
                " OR after_text IS NOT NULL",
            )
            == 0
        )
        assert store.deletion_manifest is not None
        assert store.deletion_manifest.is_note_forgotten(dm.OWNER, note_id)


def test_skill_removal_recorded_and_reapplied(env: Env) -> None:
    backup, _, skill_id, name = _memory_snapshot(env)
    with env.open() as store:
        SkillRegistry(store, _clock()).remove_chat_skill(dm.ctx(), name, turn_id="t_rm")

    env.restore(backup, now=NOW + timedelta(hours=1))

    with env.open() as store:
        assert SkillRegistry(store, _clock()).chat_skills(dm.ctx()) == ()
        assert _skill_history_text_rows(store) == 0
        assert store.deletion_manifest is not None
        assert store.deletion_manifest.is_chat_skill_removed(dm.OWNER, skill_id)


def test_restore_reapplies_note_and_skill_lines(env: Env) -> None:
    """Targeted: only what the manifest lists goes; a second note the owner kept stays."""
    with env.open() as store:
        dm.register(store, dm.CONN)
        note_id, _, name = dm._memory_world(store)  # pyright: ignore[reportPrivateUsage]
        kept = (
            OwnerNotes(store, _clock())
            .save(
                dm.ctx(),
                kind=NoteKind.NOTE,
                text="Keeps a spare charger",
                source=NoteSource.OWNER_STATED,
                turn_id="t_keep",
            )
            .note
        )
        backup = create_backup(store, env.backups, now=NOW).path
        OwnerNotes(store, _clock()).forget(dm.ctx(), note_id, turn_id="t_forget")
        SkillRegistry(store, _clock()).remove_chat_skill(dm.ctx(), name, turn_id="t_rm")

    with env.open() as store:
        manifest = store.deletion_manifest
        assert manifest is not None
        probe = Store(Database(_copy(backup, env.data / "probe.db")), manifest)
        try:
            result = reapply_deletions(
                probe, manifest, RuntimeMode.FIXTURE, NOW + timedelta(hours=1)
            )
        finally:
            probe.close()
    assert (result.notes_forgotten, result.skills_removed) == (1, 1)

    env.restore(backup, now=NOW + timedelta(hours=2))

    with env.open() as store:
        assert [n.note_id for n in OwnerNotes(store, _clock()).list(dm.ctx())] == [kept.note_id]
        assert SkillRegistry(store, _clock()).chat_skills(dm.ctx()) == ()
        assert _skill_history_text_rows(store) == 0
        assert _note_history_text_rows(store, note_id) == 0
        assert _note_history_text_rows(store, kept.note_id) > 0  # the kept note's history stays


def _copy(source: Path, target: Path) -> Path:
    shutil.copyfile(source, target)
    return target


def test_forgotten_fact_not_resaved_from_same_message_after_restore(env: Env) -> None:
    # The backup holds the message and no note: it predates the owner-facts mark, so after the
    # restore the pass reads the same message again.
    with env.open() as store:
        dm.register(store, dm.CONN)
        message = dm.add(store, "msg-fact-1", "synthetic: I like window seats")
        backup = create_backup(store, env.backups, now=NOW).path
        notes = OwnerNotes(store, _clock())
        item = OwnerFactItem(kind="note", key=FactKey.OTHER, text="Likes window seats")
        assert (
            save_owner_facts(
                notes, dm.ctx(), [item], event_id=message.event_id, turn_id="facts_1"
            ).saved
            == 1
        )
        (note,) = notes.list(dm.ctx())
        notes.forget(dm.ctx(), note.note_id, turn_id="t_forget")

    env.restore(backup, now=NOW + timedelta(hours=1))

    with env.open() as store:
        notes = OwnerNotes(store, _clock())
        again = save_owner_facts(
            notes, dm.ctx(), [item], event_id=message.event_id, turn_id="facts_2"
        )
        assert (again.saved, again.skipped) == (0, 1)
        assert notes.list(dm.ctx()) == ()
        # A new message that states it again is a new statement (OD-10).
        newer = dm.add(store, "msg-fact-2", "synthetic: still like window seats")
        restated = save_owner_facts(
            notes, dm.ctx(), [item], event_id=newer.event_id, turn_id="facts_3"
        )
        assert restated.saved == 1


def test_restore_after_a_busy_manifest_still_blocks_resaving_the_forgotten_fact(env: Env) -> None:
    """The forget found the manifest locked, so its lines were parked; the restore's reconcile
    drains them first, and the pass that reads the same message again still skips the fact."""
    with env.open() as store:
        dm.register(store, dm.CONN)
        message = dm.add(store, "msg-fact-1", "synthetic: I like window seats")
        backup = create_backup(store, env.backups, now=NOW).path
        notes = OwnerNotes(store, _clock())
        item = OwnerFactItem(kind="note", key=FactKey.OTHER, text="Likes window seats")
        save_owner_facts(notes, dm.ctx(), [item], event_id=message.event_id, turn_id="facts_1")
        (note,) = notes.list(dm.ctx())
        assert store.deletion_manifest is not None
        store.deletion_manifest._lock_timeout_s = 0.3  # pyright: ignore[reportPrivateUsage]
        with manifest_file_lock(env.manifest_path, timeout_s=5.0):
            notes.forget(dm.ctx(), note.note_id, turn_id="t_forget")  # succeeds, lines parked
        assert (
            not env.manifest_path.exists()
            or "note_forgotten" not in env.manifest_path.read_text(encoding="utf-8")
        )
    assert list(env.manifest_path.parent.glob("*.pending-*.json"))

    env.restore(backup, now=NOW + timedelta(hours=1))

    assert not list(env.manifest_path.parent.glob("*.pending-*.json"))
    with env.open() as store:
        notes = OwnerNotes(store, _clock())
        again = save_owner_facts(
            notes, dm.ctx(), [item], event_id=message.event_id, turn_id="facts_2"
        )
        assert (again.saved, again.skipped) == (0, 1)
        assert notes.list(dm.ctx()) == ()
