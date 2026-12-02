"""D2.9: deletion-manifest and backup-sidecar hardening (AD-16, AD-27 item 8).

Acceptance 3 to 6 of the slice brief: principal-keyed entries that survive a re-consent under a
new connection ID, an OS lock around appends (two spawned processes), a chained MAC with a MACed
head file that fails closed, and an authenticated backup sidecar.

Real databases in `tmp_path` and a dict-backed fake keyring; nothing touches the Credential
Manager or the runtime data folder. Every identifier and text is synthetic.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import multiprocessing
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.ops import deletion_manifest
from pa.ops.backup import (
    RestoreResult,
    create_backup,
    restore_backup,
    sidecar_path,
    verify_backup,
)
from pa.ops.deletion_manifest import (
    HEAD_FILE_NAME,
    KEY_SECRET_NAME,
    MARK_SECRET_NAME,
    DeletionManifest,
    EntryKind,
    manifest_file_lock,
    open_deletion_manifest,
    reconcile_manifest,
)
from pa.ops.secrets import SERVICE_NAME, SecretStore
from tests.integration.test_deletion_manifest import MemoryBackend

OWNER = OwnerId("owner_a")
OLD_CONN = ConnectionId("conn_mail_old")
NEW_CONN = ConnectionId("conn_mail_new")
OTHER_CONN = ConnectionId("conn_mail_other")
PROVIDER = "mail_fixture"
PRINCIPAL = "synthetic.owner@example.test"
OTHER_PRINCIPAL = "synthetic.stranger@example.test"
NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
MARKER_PROVIDER_ID = "msg-marker-5521"
MARKER_BODY = "synthetic body about a trip"


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def register(
    store: Store,
    connection: ConnectionId,
    *,
    principal: str = PRINCIPAL,
    provider: str = PROVIDER,
) -> None:
    store.connections.register_connection(
        ctx(),
        Connection(
            connection_id=connection,
            owner_id=OWNER,
            provider=provider,
            provider_principal=principal,
            state=ConnectionState.ACTIVE,
            generation=1,
        ),
        NOW,
    )


def make_event(
    provider_id: str,
    *,
    connection: ConnectionId,
    principal: str = PRINCIPAL,
    revision: str = "1",
    body: str = MARKER_BODY,
) -> tuple[SourceEvent, str]:
    event = SourceEvent(
        event_id=EventId(f"evt_{provider_id}_{revision}_{connection}"),
        owner_id=OWNER,
        connection_id=connection,
        connection_generation=1,
        provider_id=provider_id,
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.MESSAGE,
        provider_principal=principal,
        resource_id="thread_trip",
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=NOW,
            zone="Europe/Brussels",
        ),
        observed_at=NOW,
        content_hash=content_hash(body),
    )
    return event, body


def add(
    store: Store, provider_id: str, connection: ConnectionId, *, principal: str = PRINCIPAL
) -> SourceEvent:
    event, body = make_event(provider_id, connection=connection, principal=principal)
    assert store.events.record_source_event(ctx(), event, body)
    return event


def refused(store: Store, provider_id: str, connection: ConnectionId, **kwargs: str) -> PaError:
    event, body = make_event(provider_id, connection=connection, **kwargs)
    with pytest.raises(PaError) as caught:
        store.events.record_source_event(ctx(), event, body)
    return caught.value


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def rewrite(path: Path, rows: list[dict[str, object]]) -> None:
    text = "".join(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n" for row in rows)
    path.write_bytes(text.encode("utf-8"))


class Install:
    """One synthetic installation: keyring, manifest file and head file, database."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self.keyring = MemoryBackend()
        self.secrets = SecretStore(self.keyring)
        self.manifest_path = root / "deletion-manifest.jsonl"
        self.head_path = root / HEAD_FILE_NAME
        self.db = root / "pa.db"
        self.backups = root / "backups"

    def manifest(self, **kwargs: bool) -> DeletionManifest:
        return open_deletion_manifest(self.manifest_path, self.secrets, **kwargs)

    def open(self) -> Store:
        return open_store(self.db, now=NOW, deletion_manifest=self.manifest())


@pytest.fixture
def install(tmp_path: Path) -> Install:
    return Install(tmp_path / "install")


@pytest.fixture
def store(install: Install) -> Iterator[Store]:
    opened = install.open()
    register(opened, OLD_CONN)
    yield opened
    opened.close()


# --- 3. principal-keyed entries survive a re-consent under a new connection ID ----------------


def test_an_erased_event_is_refused_after_the_account_consents_again_as_a_new_connection(
    store: Store,
) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    register(store, NEW_CONN)  # the same account consents again: a new connection ID

    error = refused(store, MARKER_PROVIDER_ID, NEW_CONN)
    assert error.category is ErrorCategory.PERMISSION_DENIED
    assert "forgotten" in error.failure.message


def test_a_different_principal_with_the_same_provider_id_is_accepted(store: Store) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    register(store, OTHER_CONN, principal=OTHER_PRINCIPAL)

    other, body = make_event(MARKER_PROVIDER_ID, connection=OTHER_CONN, principal=OTHER_PRINCIPAL)
    assert store.events.record_source_event(ctx(), other, body)


def test_the_provider_is_part_of_the_principal_key(store: Store) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    register(store, OTHER_CONN, provider="chat_fixture")  # same principal text, another provider

    other, body = make_event(MARKER_PROVIDER_ID, connection=OTHER_CONN)
    assert store.events.record_source_event(ctx(), other, body)


def test_an_event_never_erased_one_by_one_is_refused_after_its_connection_is_forgotten(
    store: Store,
) -> None:
    add(store, MARKER_PROVIDER_ID, OLD_CONN)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    register(store, NEW_CONN)

    assert refused(store, MARKER_PROVIDER_ID, NEW_CONN).category is ErrorCategory.PERMISSION_DENIED


def test_a_new_message_of_the_same_account_is_accepted_after_it_consents_again(
    store: Store,
) -> None:
    """Forgetting erases what the assistant held; it does not ban the account from the future."""
    add(store, MARKER_PROVIDER_ID, OLD_CONN)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    register(store, NEW_CONN)

    fresh, body = make_event("msg-after-reconsent", connection=NEW_CONN)
    assert store.events.record_source_event(ctx(), fresh, body)


def test_a_new_revision_of_an_erased_message_is_refused_for_the_same_account(
    store: Store,
) -> None:
    """D3.14b item 1 reversed the earlier "accepted by design": the object-level line is keyed
    on the account too, so a new connection of it cannot bring an edit of erased text back."""
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    register(store, NEW_CONN)

    assert (
        refused(store, MARKER_PROVIDER_ID, NEW_CONN, revision="2", body="edited").category
        is ErrorCategory.PERMISSION_DENIED
    )


def test_the_principal_marker_is_recorded_once_per_forgotten_account(
    store: Store, install: Install
) -> None:
    manifest = install.manifest()
    assert not manifest.principal_forgotten(OWNER, PROVIDER, PRINCIPAL)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    assert manifest.principal_forgotten(OWNER, PROVIDER, PRINCIPAL)
    assert not manifest.principal_forgotten(OWNER, PROVIDER, OTHER_PRINCIPAL)
    assert not manifest.principal_forgotten(OWNER, "chat_fixture", PRINCIPAL)
    kinds = [row["kind"] for row in lines(install.manifest_path)]
    assert kinds.count(EntryKind.PRINCIPAL_FORGOTTEN.value) == 1
    assert kinds.count(EntryKind.CONNECTION_FORGOTTEN.value) == 1  # the legacy line stays


def test_principal_keys_are_case_and_padding_insensitive(store: Store) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    register(store, NEW_CONN, principal=f"  {PRINCIPAL.upper()} ")

    assert refused(store, MARKER_PROVIDER_ID, NEW_CONN).category is ErrorCategory.PERMISSION_DENIED


def test_principal_entries_hold_no_plaintext_identifier(store: Store, install: Install) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)

    raw = install.manifest_path.read_text(encoding="utf-8") + install.head_path.read_text(
        encoding="utf-8"
    )
    for needle in (MARKER_PROVIDER_ID, PRINCIPAL, "example.test", PROVIDER, str(OLD_CONN)):
        assert needle not in raw
    assert install.keyring.items  # the key is in the keyring, not in the files
    for secret in install.keyring.items.values():
        assert secret not in raw


def test_reapply_erases_a_retained_event_listed_under_another_connection_of_the_account(
    tmp_path: Path, install: Install, store: Store
) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)

    # A database that never saw the erasure (an older copy) holds the text under a new ID.
    copy_path = tmp_path / "older-copy.db"
    with open_store(copy_path, now=NOW) as older:  # no manifest: nothing refuses the event
        register(older, NEW_CONN)
        add(older, MARKER_PROVIDER_ID, NEW_CONN)
    with open_store(copy_path, now=NOW, deletion_manifest=install.manifest()) as reopened:
        with reopened.db.reader() as conn:
            retention = conn.execute(
                "SELECT retention FROM source_events WHERE connection_id = ?", (NEW_CONN,)
            ).fetchone()[0]
        assert retention == "erased"


def test_entries_written_before_this_slice_stay_valid_and_the_chain_starts_after_them(
    install: Install,
) -> None:
    """The legacy format (seq, kind, hmac, at; no chain) is a prefix the file keeps verbatim."""
    key = bytes.fromhex("33" * 32)
    install.secrets.set(KEY_SECRET_NAME, key.hex())
    plain = DeletionManifest(install.root / "scratch.jsonl", key)
    check = plain.key_check
    legacy = [
        {"seq": 1, "kind": "key", "hmac": check, "at": "2026-10-01T09:00:00.000000Z"},
        {
            "seq": 2,
            "kind": "event_erased",
            "hmac": plain.event_digest(str(OWNER), str(OLD_CONN), "legacy-msg", "1"),
            "at": "2026-10-01T09:00:00.000000Z",
        },
    ]
    rewrite(install.manifest_path, legacy)
    prefix = install.manifest_path.read_bytes()

    manifest = install.manifest()
    assert manifest.has_event(str(OWNER), str(OLD_CONN), "legacy-msg", "1")
    assert manifest.highest_sequence == 2
    assert manifest.record_connection_forgotten(str(OWNER), str(OTHER_CONN), NOW)

    assert install.manifest_path.read_bytes().startswith(prefix)  # the legacy lines are untouched
    rows = lines(install.manifest_path)
    assert [("chain" in row) for row in rows] == [False, False, True]
    reopened = install.manifest()  # and the whole file verifies again
    assert reopened.has_connection(str(OWNER), str(OTHER_CONN))
    assert reopened.has_event(str(OWNER), str(OLD_CONN), "legacy-msg", "1")


def test_a_legacy_line_cannot_follow_a_chained_one(install: Install) -> None:
    manifest = install.manifest()
    manifest.record_connection_forgotten(str(OWNER), str(OLD_CONN), NOW)
    rows = lines(install.manifest_path)
    rows.append({"seq": 3, "kind": "connection_forgotten", "hmac": "ab" * 32, "at": rows[0]["at"]})
    rewrite(install.manifest_path, rows)

    with pytest.raises(PaError) as caught:
        install.manifest()
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED


# --- 4. file lock around appends --------------------------------------------------------------


def _append_worker(path: str, key_hex: str, tag: str, count: int) -> None:
    # The test proves one contiguous sequence, not the 10 s production wait: two processes that
    # take the lock fifty times each can starve one another past 10 s on a loaded Windows runner
    # (2 Nov: `source_unavailable` from the waiting process), so the workers wait longer.
    manifest = DeletionManifest(Path(path), bytes.fromhex(key_hex), lock_timeout_s=120.0)
    for index in range(count):
        manifest.record_connection_forgotten("owner_a", f"conn_{tag}_{index}", NOW)


def test_two_processes_appending_fifty_entries_each_produce_one_contiguous_sequence(
    install: Install,
) -> None:
    key_hex = "44" * 32
    context = multiprocessing.get_context("spawn")
    workers = [
        context.Process(target=_append_worker, args=(str(install.manifest_path), key_hex, tag, 50))
        for tag in ("a", "b")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=180)
        assert worker.exitcode == 0

    rows = lines(install.manifest_path)
    assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))
    kinds = [row["kind"] for row in rows]
    assert kinds.count("connection_forgotten") == 100
    assert kinds.count("key") == 1  # the second process saw the first one's epoch under the lock
    digests = [row["hmac"] for row in rows if row["kind"] == "connection_forgotten"]
    assert len(set(digests)) == 100
    reopened = DeletionManifest(install.manifest_path, bytes.fromhex(key_hex))  # chain verifies
    assert reopened.highest_sequence == 101


def test_a_held_lock_ends_the_wait_in_source_unavailable_and_writes_nothing(
    install: Install,
) -> None:
    manifest = DeletionManifest(install.manifest_path, bytes.fromhex("55" * 32), lock_timeout_s=0.3)
    with (
        manifest_file_lock(install.manifest_path, timeout_s=5.0),
        pytest.raises(PaError) as caught,
    ):
        manifest.record_connection_forgotten("owner_a", "conn_x", NOW)
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert not install.manifest_path.exists() or install.manifest_path.read_bytes() == b""
    assert manifest.record_connection_forgotten("owner_a", "conn_x", NOW)  # free again


def test_the_lock_is_released_after_an_append(install: Install) -> None:
    manifest = DeletionManifest(install.manifest_path, bytes.fromhex("66" * 32))
    manifest.record_connection_forgotten("owner_a", "conn_x", NOW)
    with manifest_file_lock(install.manifest_path, timeout_s=0.3):
        pass


# --- 5. chained MAC and the MACed head file ---------------------------------------------------


@pytest.fixture
def chained(install: Install) -> Install:
    """A manifest with six chained lines: a key epoch and five forgotten connections."""
    manifest = install.manifest()
    for index in range(5):
        manifest.record_connection_forgotten(str(OWNER), f"conn_c{index}", NOW)
    assert len(lines(install.manifest_path)) == 6
    return install


def assert_refused(install: Install) -> None:
    with pytest.raises(PaError) as caught:
        install.manifest()
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "cannot be trusted" in caught.value.failure.message


def test_an_untouched_chained_manifest_opens(chained: Install) -> None:
    manifest = chained.manifest()
    assert manifest.highest_sequence == 6
    assert all("chain" in row for row in lines(chained.manifest_path))
    head = json.loads(chained.head_path.read_text(encoding="utf-8"))
    assert head["seq"] == 6
    assert head["chain"] == lines(chained.manifest_path)[-1]["chain"]


def test_a_deleted_middle_line_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    del rows[2]
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_a_deleted_middle_line_with_renumbered_sequences_is_still_refused(
    chained: Install,
) -> None:
    rows = lines(chained.manifest_path)
    del rows[2]
    for number, row in enumerate(rows, start=1):
        row["seq"] = number
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_two_swapped_lines_are_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rows[2], rows[3] = rows[3], rows[2]
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_two_swapped_lines_with_corrected_sequences_are_refused_by_the_chain(
    chained: Install,
) -> None:
    rows = lines(chained.manifest_path)
    rows[2], rows[3] = rows[3], rows[2]
    rows[2]["seq"], rows[3]["seq"] = 3, 4
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_an_edited_middle_line_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rows[3]["hmac"] = "00" * 32
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_an_edited_timestamp_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rows[3]["at"] = "2026-01-01T00:00:00.000000Z"
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_a_truncated_last_line_is_refused_because_the_head_is_ahead(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rewrite(chained.manifest_path, rows[:-1])
    assert_refused(chained)


def test_a_manifest_cut_back_to_its_start_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rewrite(chained.manifest_path, rows[:2])
    assert_refused(chained)


def test_stripping_every_chain_value_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    for row in rows:
        del row["chain"]
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_a_missing_head_file_is_refused_once_chained_lines_exist(chained: Install) -> None:
    chained.head_path.unlink()
    assert_refused(chained)


def test_a_head_with_a_wrong_mac_is_refused(chained: Install) -> None:
    head = json.loads(chained.head_path.read_text(encoding="utf-8"))
    head["mac"] = "00" * 32
    chained.head_path.write_text(json.dumps(head), encoding="utf-8")
    assert_refused(chained)


def test_a_head_with_an_edited_sequence_is_refused(chained: Install) -> None:
    head = json.loads(chained.head_path.read_text(encoding="utf-8"))
    head["seq"] = 3
    chained.head_path.write_text(json.dumps(head), encoding="utf-8")
    assert_refused(chained)


def test_a_garbage_head_is_refused(chained: Install) -> None:
    chained.head_path.write_text("not json", encoding="utf-8")
    assert_refused(chained)


def test_a_head_that_lags_by_one_append_is_accepted_and_repaired_by_the_next_append(
    install: Install,
) -> None:
    """A crash between the fsync of the lines and the write of the head leaves the head one
    batch behind. That is not tampering: the head's own entry still matches the file."""
    manifest = install.manifest()
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    stale_head = install.head_path.read_bytes()
    manifest.record_connection_forgotten(str(OWNER), "conn_c1", NOW)
    install.head_path.write_bytes(stale_head)

    reopened = install.manifest()
    assert reopened.has_connection(str(OWNER), "conn_c1")
    reopened.record_connection_forgotten(str(OWNER), "conn_c2", NOW)
    assert json.loads(install.head_path.read_text(encoding="utf-8"))["seq"] == 4
    install.manifest()


def test_a_head_file_made_under_another_key_does_not_block_a_replaced_key(
    install: Install,
) -> None:
    """Key loss stays a reported loss of protection, not a bricked manifest."""
    old = DeletionManifest(install.manifest_path, bytes.fromhex("11" * 32))
    old.record_connection_forgotten(str(OWNER), "conn_c0", NOW)

    replaced = DeletionManifest(install.manifest_path, bytes.fromhex("22" * 32))
    assert replaced.unusable_entries == 1
    assert replaced.record_connection_forgotten(str(OWNER), "conn_c1", NOW)
    again = DeletionManifest(install.manifest_path, bytes.fromhex("22" * 32))
    assert again.has_connection(str(OWNER), "conn_c1")
    assert again.unusable_entries == 1


def test_a_torn_tail_after_chained_lines_is_still_tolerated(chained: Install) -> None:
    with chained.manifest_path.open("ab") as handle:
        handle.write(b'{"at":"2026')  # the process died mid-append
    manifest = chained.manifest()
    assert manifest.highest_sequence == 6
    assert manifest.record_connection_forgotten(str(OWNER), "conn_c9", NOW)
    assert chained.manifest().has_connection(str(OWNER), "conn_c9")


# --- 6. authenticated backup sidecar ----------------------------------------------------------


def backup_of(install: Install, store: Store, when: datetime = NOW) -> Path:
    return create_backup(store, install.backups, now=when).path


def sidecar_json(backup: Path) -> dict[str, object]:
    return json.loads(sidecar_path(backup).read_text(encoding="utf-8"))


def write_sidecar(backup: Path, body: dict[str, object]) -> None:
    sidecar_path(backup).write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_new_sidecar_carries_a_mac_and_verifies(install: Install, store: Store) -> None:
    backup = backup_of(install, store)
    body = sidecar_json(backup)
    assert body["format_version"] == 2
    assert isinstance(body["mac"], str)
    assert len(str(body["mac"])) == 64
    verified = verify_backup(backup, deletion_manifest=install.manifest())
    assert verified.warnings == ()


def test_swapping_in_an_older_backup_and_fixing_the_recorded_hash_is_detected(
    install: Install, store: Store
) -> None:
    """The rollback this exists for: bring back a copy that still holds erased text, then edit
    the sidecar's hash (and sequence) to match. Hash and integrity alone cannot see it."""
    older = backup_of(install, store, NOW)
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    newer = backup_of(install, store, NOW + timedelta(seconds=1))

    shutil.copyfile(older, newer)
    forged = sidecar_json(newer)
    forged["sha256"] = file_hash(older)
    forged["deletion_manifest_sequence"] = sidecar_json(older)["deletion_manifest_sequence"]
    write_sidecar(newer, forged)

    with pytest.raises(PaError) as caught:
        verify_backup(newer, deletion_manifest=install.manifest())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert "authentic" in caught.value.failure.message


@pytest.mark.parametrize("field", ["instance_id", "created_at", "schema_version"])
def test_any_edited_sidecar_field_fails_the_mac(install: Install, store: Store, field: str) -> None:
    backup = backup_of(install, store)
    body = sidecar_json(backup)
    value = body[field]
    body[field] = value + 1 if isinstance(value, int) else f"{value}x"
    write_sidecar(backup, body)
    with pytest.raises(PaError, match="authentic"):
        verify_backup(backup, deletion_manifest=install.manifest())


def test_an_authenticated_sidecar_without_its_mac_is_refused(
    install: Install, store: Store
) -> None:
    backup = backup_of(install, store)
    body = sidecar_json(backup)
    del body["mac"]
    write_sidecar(backup, body)
    with pytest.raises(PaError, match="authentic"):
        verify_backup(backup, deletion_manifest=install.manifest())
    # Even the escape hatch is for old sidecars, which say so; a v2 sidecar that lost its MAC
    # is indistinguishable from a forgery and still needs the explicit acceptance.
    verified = verify_backup(
        backup, deletion_manifest=install.manifest(), accept_unauthenticated=True
    )
    assert any("not authenticated" in warning for warning in verified.warnings)


def old_sidecar(backup: Path) -> None:
    body = sidecar_json(backup)
    del body["mac"]
    body["format_version"] = 1
    write_sidecar(backup, body)


def test_a_legacy_sidecar_is_refused_without_the_flag_and_warns_with_it(
    install: Install, store: Store
) -> None:
    backup = backup_of(install, store)
    old_sidecar(backup)

    with pytest.raises(PaError, match="--accept-unauthenticated") as caught:
        verify_backup(backup, deletion_manifest=install.manifest())
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    verified = verify_backup(
        backup, deletion_manifest=install.manifest(), accept_unauthenticated=True
    )
    assert any("not authenticated" in warning for warning in verified.warnings)


def test_verify_without_the_manifest_key_cannot_authenticate_and_says_so(
    install: Install, store: Store
) -> None:
    backup = backup_of(install, store)
    with pytest.raises(PaError, match="authentic"):
        verify_backup(backup, deletion_manifest=None)
    verified = verify_backup(backup, deletion_manifest=None, accept_unauthenticated=True)
    assert any("not authenticated" in warning for warning in verified.warnings)


def restore(install: Install, backup: Path, **kwargs: Any) -> RestoreResult:
    return restore_backup(
        backup,
        install.db,
        deletion_manifest_path=install.manifest_path,
        secret_store=install.secrets,
        mode=RuntimeMode.FIXTURE,
        now=NOW + timedelta(seconds=1),  # not the backup's own instant
        **kwargs,
    )


def test_restore_refuses_a_tampered_sidecar_and_changes_nothing(
    install: Install, store: Store
) -> None:
    older = backup_of(install, store, NOW)
    add(store, MARKER_PROVIDER_ID, OLD_CONN)
    newer = backup_of(install, store, NOW + timedelta(seconds=1))
    shutil.copyfile(older, newer)
    forged = sidecar_json(newer)
    forged["sha256"] = file_hash(older)
    write_sidecar(newer, forged)
    store.close()
    before = install.db.read_bytes()

    with pytest.raises(PaError, match="authentic"):
        restore(install, newer)
    assert install.db.read_bytes() == before


def test_restore_accepts_a_legacy_sidecar_only_with_the_flag(
    install: Install, store: Store
) -> None:
    backup = backup_of(install, store)
    old_sidecar(backup)
    store.close()
    with pytest.raises(PaError, match="--accept-unauthenticated"):
        restore(install, backup)
    result = restore(install, backup, accept_unauthenticated=True)
    assert any("not authenticated" in warning for warning in result.warnings)


def test_the_sidecar_mac_is_domain_separated_from_the_manifest_chain(install: Install) -> None:
    manifest = install.manifest()
    payload = b"synthetic payload"
    sidecar = manifest.mac("backup-sidecar", payload)
    chain_like = hmac.new(
        bytes.fromhex(install.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)]),
        payload,
        hashlib.sha256,
    ).hexdigest()
    assert sidecar != chain_like
    assert sidecar != manifest.mac("another-purpose", payload)


# --- object-level entries: any revision of an erased object --------------------------------


def test_a_readded_revision_of_an_erased_object_is_forgotten_before_and_after_a_restore(
    install: Install, store: Store
) -> None:
    """Gmail can re-add a message as a new revision (`readded:<historyId>`): the per-revision
    lines do not match it, the object-level ones do."""
    first = add(store, "msg-M", OLD_CONN)  # revision "1"
    older = backup_of(install, store)  # before the erase: holds the text
    erase_event_body(store, ctx(), first.event_id)
    # The provider re-adds the message afterwards. Intake refuses any new revision of an object
    # the owner erased (the D3.12 database-side rule), so the text never comes back at all.
    readded, body = make_event("msg-M", connection=OLD_CONN, revision="readded:7", body="again")
    with pytest.raises(PaError) as refused:
        store.events.record_source_event(ctx(), readded, body)
    assert refused.value.failure.category is ErrorCategory.PERMISSION_DENIED
    register(store, NEW_CONN)  # the same account under a new connection ID
    register(store, OTHER_CONN, principal=OTHER_PRINCIPAL)
    manifest = store.deletion_manifest
    assert manifest is not None
    owner = str(OWNER)

    assert manifest.is_object_forgotten(owner, str(OLD_CONN), "msg-M")
    assert manifest.is_object_forgotten(owner, str(NEW_CONN), "msg-M")  # through the account
    assert manifest.is_object_forgotten_by_principal(owner, PROVIDER, PRINCIPAL, "msg-M")
    assert not manifest.is_object_forgotten(owner, str(OLD_CONN), "msg-other")
    assert not manifest.is_object_forgotten(owner, str(OTHER_CONN), "msg-M")  # another account
    assert not manifest.is_object_forgotten_by_principal(owner, PROVIDER, OTHER_PRINCIPAL, "msg-M")
    # The revision-level question is unchanged: the new revision is not listed as itself.
    assert not manifest.is_forgotten(owner, str(OLD_CONN), "msg-M", "readded:7")
    store.close()

    # Reopening finds no re-added revision to erase: it was never stored.
    with install.open() as reopened, reopened.db.reader() as conn:
        assert (
            conn.execute("SELECT 1 FROM source_events WHERE revision = 'readded:7'").fetchone()
            is None
        )

    # A restore of the older copy: revision 1 goes by its own line.
    result = restore(install, older)
    assert result.events_erased == 1
    with install.open() as restored:
        listed = restored.deletion_manifest
        assert listed is not None
        assert listed.is_object_forgotten(owner, str(OLD_CONN), "msg-M")
        # (the restored database predates NEW_CONN, so ask through the account instead)
        assert listed.is_object_forgotten_by_principal(owner, PROVIDER, PRINCIPAL, "msg-M")
        with restored.db.reader() as conn:
            retained = conn.execute(
                "SELECT COUNT(*) FROM source_events WHERE provider_id = 'msg-M'"
                " AND retention = 'retained'"
            ).fetchone()[0]
        assert retained == 0


def test_forgetting_a_connection_also_lists_its_objects_for_the_account(
    install: Install, store: Store
) -> None:
    add(store, "msg-M", OLD_CONN)
    store.connections.set_connection_state(ctx(), OLD_CONN, ConnectionState.FORGOTTEN, NOW)
    register(store, NEW_CONN)
    manifest = store.deletion_manifest
    assert manifest is not None
    assert manifest.is_object_forgotten(str(OWNER), str(NEW_CONN), "msg-M")
    assert not manifest.is_object_forgotten(str(OWNER), str(NEW_CONN), "msg-never-held")
    assert "msg-M" not in install.manifest_path.read_text(encoding="utf-8")


def record(store: Store, provider_id: str, revision: str, body: str) -> SourceEvent:
    event, text = make_event(provider_id, connection=OLD_CONN, revision=revision, body=body)
    assert store.events.record_source_event(ctx(), event, text)
    return event


def test_erasing_one_revision_erases_every_other_revision_of_the_object_at_once(
    install: Install, store: Store
) -> None:
    first = record(store, "msg-M", "1", "first text of the object")
    edit = record(store, "msg-M", "2", "edited text of the object")
    readded = record(store, "msg-M", "readded:7", "re-added text of the object")
    other = record(store, "msg-other", "1", "text of another object")

    assert erase_event_body(store, ctx(), first.event_id) is True  # a body row was removed

    # No reopen in between: the siblings are tombstones with no body, the other object is intact.
    for gone in (first, edit, readded):
        assert store.events.get_body(ctx(), gone.event_id) is None
        found = store.events.get_event(ctx(), gone.event_id)
        assert found is not None and found.retention.value == "erased"
    assert store.events.get_body(ctx(), other.event_id) == "text of another object"
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_bodies").fetchone()[0] == 1
    manifest = store.deletion_manifest
    assert manifest is not None
    for revision in ("1", "2", "readded:7"):
        assert manifest.has_event(str(OWNER), str(OLD_CONN), "msg-M", revision)
    assert not manifest.has_event(str(OWNER), str(OLD_CONN), "msg-other", "1")
    assert manifest.is_object_forgotten(str(OWNER), str(OLD_CONN), "msg-M")


def test_erasing_a_sibling_keeps_a_body_another_object_still_needs(
    install: Install, store: Store
) -> None:
    shared = "the same words in two objects"
    first = record(store, "msg-M", "1", shared)
    record(store, "msg-M", "2", "an edit of the object")
    keeper = record(store, "msg-N", "1", shared)

    erase_event_body(store, ctx(), first.event_id)
    assert store.events.get_body(ctx(), keeper.event_id) == shared  # shared by content, kept


# --- reapply and reconcile cost: proportional to what changed ----------------------------


class Spy:
    """Counts digest computations and stats of the manifest file, not wall time."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.macs = 0
        self.stats = 0
        mac, stat = DeletionManifest._mac, DeletionManifest._stat_size

        def counting_mac(manifest: DeletionManifest, kind: EntryKind, *parts: str) -> str:
            self.macs += 1
            return mac(manifest, kind, *parts)

        def counting_stat(manifest: DeletionManifest) -> int:
            self.stats += 1
            return stat(manifest)

        monkeypatch.setattr(DeletionManifest, "_mac", counting_mac)
        monkeypatch.setattr(DeletionManifest, "_stat_size", counting_stat)

    def reset(self) -> None:
        self.macs = self.stats = 0


def seeded_history(install: Install, events: int) -> None:
    """A database with `events` retained messages, two erased ones, and a forgotten connection
    that held two more; then closed, so the next open is the one that is measured."""
    with install.open() as store:
        register(store, OLD_CONN)
        register(store, OTHER_CONN, principal=OTHER_PRINCIPAL)
        kept = [add(store, f"msg-{n}", OLD_CONN) for n in range(events)]
        erase_event_body(store, ctx(), kept[0].event_id)
        erase_event_body(store, ctx(), kept[1].event_id)
        add(store, "other-1", OTHER_CONN, principal=OTHER_PRINCIPAL)
        add(store, "other-2", OTHER_CONN, principal=OTHER_PRINCIPAL)
        store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)


def test_an_unchanged_database_costs_no_digest_work_on_the_next_open(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded_history(install, 40)
    with install.open():
        pass  # this open sees the history written by the one above and records the watermark
    spy = Spy(monkeypatch)

    with install.open():
        pass
    assert spy.macs == 0
    assert spy.stats <= 6  # not one per event


def test_new_events_cost_work_in_proportion_to_the_new_events_only(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded_history(install, 40)
    with install.open():
        pass
    spy = Spy(monkeypatch)
    applied = install.root / "pa.db.manifest-applied"
    saved = applied.read_bytes()
    applied.unlink()
    with install.open():
        pass
    full = spy.macs  # a missing watermark means the full pass
    assert full > 100

    spy.reset()
    with open_store(install.db, now=NOW) as plain:  # no manifest: nothing checks these at intake
        for n in range(3):
            add(plain, f"late-{n}", OLD_CONN)
    spy.reset()
    with install.open():
        pass
    assert 0 < spy.macs <= 3 * 8  # three events, a handful of digests each
    assert spy.macs * 5 < full
    assert spy.stats <= 6
    assert saved  # the first watermark existed


def test_a_new_manifest_line_makes_the_next_open_a_full_pass(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded_history(install, 20)
    with install.open():
        pass
    other = install.manifest()
    other.record_connection_forgotten(str(OWNER), "conn_elsewhere", NOW)  # another process
    spy = Spy(monkeypatch)
    with install.open():
        pass
    assert spy.macs > 50  # every event is checked against the new line


def test_the_full_pass_erases_text_an_old_copy_brought_back(
    install: Install, tmp_path: Path
) -> None:
    """The watermark never lets a database skip an erasure it has not been checked against."""
    with install.open() as store:
        register(store, OLD_CONN)
        gone = add(store, "msg-gone", OLD_CONN)
        erase_event_body(store, ctx(), gone.event_id)
    shutil.copyfile(install.db, tmp_path / "keep.db")
    with open_store(tmp_path / "other.db", now=NOW) as older:  # a copy that never saw the erase
        register(older, NEW_CONN)
        add(older, "msg-gone", NEW_CONN)
    (tmp_path / "other.db.manifest-applied").write_bytes(
        (install.root / "pa.db.manifest-applied").read_bytes()
    )  # a watermark from a different database
    with (
        open_store(tmp_path / "other.db", now=NOW, deletion_manifest=install.manifest()) as copy,
        copy.db.reader() as conn,
    ):
        assert conn.execute("SELECT retention FROM source_events").fetchone()[0] == "erased"


@pytest.mark.parametrize("damage", ["garbage", "edited", "deleted"])
def test_a_damaged_watermark_means_a_full_pass(
    install: Install, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    seeded_history(install, 20)
    with install.open():
        pass
    applied = install.root / "pa.db.manifest-applied"
    if damage == "garbage":
        applied.write_text("not json", encoding="utf-8")
    elif damage == "edited":
        body = json.loads(applied.read_text(encoding="utf-8"))
        body["event_seq"] = 10**9  # claims everything was checked
        applied.write_text(json.dumps(body), encoding="utf-8")
    else:
        applied.unlink()
    spy = Spy(monkeypatch)
    with install.open():
        pass
    assert spy.macs > 50


def test_restore_drops_the_watermark_of_the_replaced_database(install: Install) -> None:
    with install.open() as store:
        register(store, OLD_CONN)
        older = backup_of(install, store)
    assert (install.root / "pa.db.manifest-applied").exists()
    restore(install, older)
    assert not (install.root / "pa.db.manifest-applied").exists()


def test_reconcile_skips_a_connection_whose_forgotten_batch_is_complete(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    with install.open() as store:
        register(store, OTHER_CONN, principal=OTHER_PRINCIPAL)
        for n in range(30):
            add(store, f"other-{n}", OTHER_CONN, principal=OTHER_PRINCIPAL)
        store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)
        manifest = store.deletion_manifest
        assert manifest is not None
        assert manifest.forgotten_batch_complete(str(OWNER), str(OTHER_CONN))
        spy = Spy(monkeypatch)
        assert reconcile_manifest(store, manifest, NOW) == 0
    # A rescan would cost a digest per held event (30 and more); the skip costs two lookups.
    assert spy.macs <= 4


def test_a_connection_forgotten_before_this_format_is_backfilled(install: Install) -> None:
    """Only the plain connection line exists: the first reconcile writes the account-keyed lines
    (a plain line stays on the rescan list, which costs one digest per held event)."""

    key = bytes.fromhex("44" * 32)
    install.secrets.set(KEY_SECRET_NAME, key.hex())
    plain = DeletionManifest(install.root / "scratch.jsonl", key)
    rewrite(
        install.manifest_path,
        [
            {"seq": 1, "kind": "key", "hmac": plain.key_check, "at": "2026-10-01T09:00:00.000000Z"},
            {
                "seq": 2,
                "kind": "connection_forgotten",
                "hmac": plain.connection_digest(str(OWNER), str(OTHER_CONN)),
                "at": "2026-10-01T09:00:00.000000Z",
            },
        ],
    )
    with open_store(install.db, now=NOW) as old:  # a database that still has the connection
        register(old, OTHER_CONN, principal=OTHER_PRINCIPAL)
        add(old, "old-msg", OTHER_CONN, principal=OTHER_PRINCIPAL)
    manifest = install.manifest()
    with open_store(install.db, now=NOW, deletion_manifest=manifest) as reopened:
        # Opening applied the manifest: forgotten, and the account-keyed lines were backfilled.
        assert manifest.principal_forgotten(str(OWNER), PROVIDER, OTHER_PRINCIPAL)
        register(reopened, NEW_CONN, principal=OTHER_PRINCIPAL)
        assert refused(reopened, "old-msg", NEW_CONN, principal=OTHER_PRINCIPAL).category is (
            ErrorCategory.PERMISSION_DENIED
        )


def test_a_directory_that_cannot_resolve_a_connection_is_logged_without_identifiers(
    install: Install, caplog: pytest.LogCaptureFixture
) -> None:
    manifest = install.manifest()
    manifest.attach_directory(lambda owner, connection: None)
    with caplog.at_level("WARNING", logger="pa.ops.deletion_manifest"):
        assert manifest.record_event_erased("owner_secret", "conn_secret", "msg_secret", "1", NOW)
    assert "could not resolve a connection" in caplog.text
    for identifier in ("owner_secret", "conn_secret", "msg_secret"):
        assert identifier not in caplog.text
    # Only the connection-keyed lines were written: the account-keyed ones need an identity.
    kinds = {row["kind"] for row in lines(install.manifest_path)}
    assert "principal_event_erased" not in kinds


# --- review round: a forged key line, the keyring mark, the torn tail ---------------------


def seed_legacy(install: Install) -> bytes:
    """A manifest as the D2.8 code wrote it (no chain), returned as the bytes of its file."""
    key = bytes.fromhex("33" * 32)
    install.secrets.set(KEY_SECRET_NAME, key.hex())
    plain = DeletionManifest(install.root / "scratch.jsonl", key)
    rewrite(
        install.manifest_path,
        [
            {"seq": 1, "kind": "key", "hmac": plain.key_check, "at": "2026-10-01T09:00:00.000000Z"},
            {
                "seq": 2,
                "kind": "event_erased",
                "hmac": plain.event_digest(str(OWNER), str(OLD_CONN), "legacy-msg", "1"),
                "at": "2026-10-01T09:00:00.000000Z",
            },
        ],
    )
    return install.manifest_path.read_bytes()


def forge_key_line(row: dict[str, object]) -> dict[str, object]:
    """The proof of concept: turn a chained line into a foreign key line, keeping its seq, at and
    chain, so everything after it would read as another key's epoch."""
    forged = dict(row)
    forged["kind"] = "key"
    forged["hmac"] = "ab" * 32
    return forged


def test_a_key_line_forged_mid_file_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rows[3] = forge_key_line(rows[3])
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_a_key_line_forged_as_the_last_line_is_refused(chained: Install) -> None:
    rows = lines(chained.manifest_path)
    rows[-1] = forge_key_line(rows[-1])
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)


def test_a_key_line_forged_as_the_first_chained_line_is_refused(install: Install) -> None:
    seed_legacy(install)
    manifest = install.manifest()
    for index in range(3):
        manifest.record_connection_forgotten(str(OWNER), f"conn_c{index}", NOW)
    rows = lines(install.manifest_path)
    assert "chain" not in rows[1] and "chain" in rows[2]
    rows[2] = forge_key_line(rows[2])
    rewrite(install.manifest_path, rows)
    assert_refused(install)


def test_the_legacy_prefix_stays_anchored_once_the_chain_has_started(install: Install) -> None:
    seed_legacy(install)
    manifest = install.manifest()
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    rows = lines(install.manifest_path)
    rows[1]["at"] = "2026-01-01T00:00:00.000000Z"  # edit a legacy line after the chain began
    rewrite(install.manifest_path, rows)
    assert_refused(install)


def test_a_missing_head_is_refused_when_only_a_foreign_chain_exists(install: Install) -> None:
    """Even lines this key did not write count: a head that was there is not allowed to vanish."""
    old = DeletionManifest(install.manifest_path, bytes.fromhex("11" * 32))
    old.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    old.head_path.unlink()
    with pytest.raises(PaError, match="cannot be trusted"):
        DeletionManifest(install.manifest_path, bytes.fromhex("22" * 32))


def test_a_replaced_key_still_opens_and_reports_the_lost_protection(chained: Install) -> None:
    before = chained.manifest().unusable_entries
    assert before == 0
    chained.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)] = "22" * 32  # the keyring entry changed
    replaced = chained.manifest()  # opens: the old lines and head are another key's, so ignored
    assert replaced.unusable_entries == 5  # the five forgotten connections no longer protect
    assert replaced.record_connection_forgotten(str(OWNER), "conn_after", NOW)
    again = chained.manifest()
    assert again.has_connection(str(OWNER), "conn_after")
    assert again.unusable_entries == 5


# --- H1: the keyring high-water mark ----------------------------------------------------------


def mark_of(install: Install) -> dict[str, object]:
    return json.loads(install.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)])


def test_a_fresh_install_has_no_mark_and_opens_and_the_first_append_creates_it(
    install: Install,
) -> None:
    manifest = install.manifest()
    assert (SERVICE_NAME, MARK_SECRET_NAME) not in install.keyring.items
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    assert mark_of(install)["seq"] == 2  # the key epoch line and the connection line
    assert mark_of(install)["chain"] == lines(install.manifest_path)[-1]["chain"]
    install.manifest()


def test_the_mark_follows_every_batch(chained: Install) -> None:
    assert mark_of(chained)["seq"] == 6
    chained.manifest().record_connection_forgotten(str(OWNER), "conn_c9", NOW)
    assert mark_of(chained)["seq"] == 7


def test_head_deleted_and_file_cut_to_nothing_is_refused_while_the_mark_exists(
    chained: Install,
) -> None:
    chained.head_path.unlink()
    chained.manifest_path.write_bytes(b"")
    with pytest.raises(PaError, match="high-water mark"):
        chained.manifest()


def test_head_deleted_and_file_cut_to_the_legacy_prefix_is_refused_while_the_mark_exists(
    install: Install,
) -> None:
    prefix = seed_legacy(install)
    manifest = install.manifest()
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    install.head_path.unlink()
    install.manifest_path.write_bytes(prefix)
    with pytest.raises(PaError, match="high-water mark"):
        install.manifest()


def test_file_and_head_rolled_back_together_are_refused_by_the_mark(install: Install) -> None:
    manifest = install.manifest()
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    older_file, older_head = install.manifest_path.read_bytes(), install.head_path.read_bytes()
    manifest.record_connection_forgotten(str(OWNER), "conn_c1", NOW)
    install.manifest_path.write_bytes(older_file)  # a consistent, valid, older pair
    install.head_path.write_bytes(older_head)
    with pytest.raises(PaError, match="high-water mark"):
        install.manifest()


def test_a_mark_that_disagrees_with_the_file_at_its_sequence_is_refused(chained: Install) -> None:
    forged = mark_of(chained)
    forged["chain"] = "00" * 32
    chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)] = json.dumps(forged)
    with pytest.raises(PaError, match="high-water mark"):
        chained.manifest()


def test_a_malformed_mark_fails_closed(chained: Install) -> None:
    chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)] = "not json"
    with pytest.raises(PaError, match="cannot be trusted"):
        chained.manifest()


def test_a_mark_from_another_key_is_ignored(chained: Install) -> None:
    foreign = mark_of(chained)
    foreign["key_check"] = "cd" * 32
    chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)] = json.dumps(foreign)
    assert chained.manifest().highest_sequence == 6


# --- PATCH-1: a crash while a replaced key starts its epoch never bricks the manifest ------


def lost_key(install: Install) -> None:
    del install.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)]


def test_a_crash_between_the_lines_and_the_head_of_a_new_epoch_is_survivable(
    chained: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost_key(chained)
    replaced = chained.manifest(replace_lost_key=True)
    original = DeletionManifest._write_head
    seen: list[int | None] = []

    def crash_on_the_second_head(
        self: DeletionManifest, seq: int, chain: str, *, epoch_after: int | None = None
    ) -> None:
        seen.append(epoch_after)
        if len(seen) == 2:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the process died here")
        original(self, seq, chain, epoch_after=epoch_after)

    monkeypatch.setattr(DeletionManifest, "_write_head", crash_on_the_second_head)
    with pytest.raises(PaError):
        replaced.record_connection_forgotten(str(OWNER), "conn_new", NOW)
    monkeypatch.undo()
    assert seen == [6, None]  # the head naming the epoch start went first
    assert len(lines(chained.manifest_path)) == 8  # our key line and the new line were written

    for accept in (False, True):  # a plain reopen, and one that accepts the loss again
        reopened = chained.manifest(replace_lost_key=accept)
        assert reopened.has_connection(str(OWNER), "conn_new")
        assert reopened.unusable_entries == 5
    again = chained.manifest()
    assert again.record_connection_forgotten(str(OWNER), "conn_after", NOW)
    assert chained.manifest().has_connection(str(OWNER), "conn_after")
    assert "epoch_after" not in json.loads(chained.head_path.read_text(encoding="utf-8"))


def test_a_crash_after_the_epoch_head_and_before_the_lines_is_survivable(
    chained: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost_key(chained)
    replaced = chained.manifest(replace_lost_key=True)

    def crash_before_the_lines(self: DeletionManifest, payload: bytes) -> None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the process died here")

    monkeypatch.setattr(DeletionManifest, "_write", crash_before_the_lines)
    with pytest.raises(PaError):
        replaced.record_connection_forgotten(str(OWNER), "conn_new", NOW)
    monkeypatch.undo()
    head = json.loads(chained.head_path.read_text(encoding="utf-8"))
    assert head["epoch_after"] == 6 and head["seq"] == 6
    assert len(lines(chained.manifest_path)) == 6  # nothing of the new epoch yet

    reopened = chained.manifest()  # opens: still the foreign tail, with its epoch head
    assert reopened.record_connection_forgotten(str(OWNER), "conn_new", NOW)
    assert chained.manifest().has_connection(str(OWNER), "conn_new")


def test_an_epoch_head_cannot_excuse_a_forged_key_line(chained: Install) -> None:
    """The exception exists only for the head the manifest itself wrote at a key replacement."""
    rows = lines(chained.manifest_path)
    rows[3] = forge_key_line(rows[3])
    rewrite(chained.manifest_path, rows)
    assert_refused(chained)  # an ordinary head has no epoch_after, so the strict rule applies


def test_an_edited_epoch_after_field_fails_the_head_mac(
    chained: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost_key(chained)
    replaced = chained.manifest(replace_lost_key=True)
    monkeypatch.setattr(
        DeletionManifest,
        "_write",
        lambda self, payload: (_ for _ in ()).throw(PaError(ErrorCategory.SOURCE_UNAVAILABLE, "x")),
    )
    with pytest.raises(PaError):
        replaced.record_connection_forgotten(str(OWNER), "conn_new", NOW)
    monkeypatch.undo()
    head = json.loads(chained.head_path.read_text(encoding="utf-8"))
    head["epoch_after"] = 3
    chained.head_path.write_text(json.dumps(head), encoding="utf-8")
    assert_refused(chained)


# --- PATCH-2: the mark is backfilled from a verified head ----------------------------------


def test_an_upgraded_manifest_without_a_mark_gets_one_on_the_first_open(chained: Install) -> None:
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]  # as installed by 00cd2d3
    chained.manifest()
    assert mark_of(chained)["seq"] == 6
    assert mark_of(chained)["chain"] == lines(chained.manifest_path)[-1]["chain"]

    chained.head_path.unlink()  # and the attack the mark exists for is now refused
    chained.manifest_path.write_bytes(b"")
    with pytest.raises(PaError, match="high-water mark"):
        chained.manifest()


def test_a_mark_that_failed_to_write_is_backfilled_too(
    install: Install, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    manifest = install.manifest()
    monkeypatch.setattr(
        DeletionManifest, "_write_mark", lambda self, seq, chain: None
    )  # the keyring write that failed and was only logged
    manifest.record_connection_forgotten(str(OWNER), "conn_c0", NOW)
    monkeypatch.undo()
    assert (SERVICE_NAME, MARK_SECRET_NAME) not in install.keyring.items
    install.manifest()
    assert mark_of(install)["seq"] == 2


def test_the_backfill_never_lowers_a_mark_another_process_wrote_meanwhile(
    chained: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between this open reading "no mark" and taking the file lock, a writer in another process
    appended and wrote a higher mark: the backfill re-reads under the lock and leaves it alone."""
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]
    higher = {
        "seq": 7,
        "chain": lines(chained.manifest_path)[-1]["chain"],
        "key_check": chained.manifest().key_check,
    }
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]  # the open above backfilled one
    real_lock = manifest_file_lock

    @contextlib.contextmanager
    def racing_lock(path: Path, *, timeout_s: float) -> Iterator[None]:
        with real_lock(path, timeout_s=timeout_s):
            chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)] = json.dumps(higher)
            yield

    monkeypatch.setattr(deletion_manifest, "manifest_file_lock", racing_lock)
    chained.manifest()
    monkeypatch.undo()
    assert mark_of(chained)["seq"] == 7  # not lowered to the head's 6


def test_the_backfill_skips_quietly_while_another_process_holds_the_lock(
    chained: Install,
) -> None:
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]
    key = bytes.fromhex(chained.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)])
    with manifest_file_lock(chained.manifest_path, timeout_s=5.0):
        DeletionManifest(
            chained.manifest_path, key, mark_store=chained.secrets, lock_timeout_s=0.2
        )  # opens; the mark waits for the next open
    assert (SERVICE_NAME, MARK_SECRET_NAME) not in chained.keyring.items
    chained.manifest()
    assert mark_of(chained)["seq"] == 6


def test_an_append_does_not_take_the_file_lock_a_second_time_for_a_backfill(
    chained: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A torn tail makes the append re-read the file inside its lock. That reload must not try
    to backfill the mark: it would wait for a lock this same process already holds."""
    with chained.manifest_path.open("ab") as handle:
        handle.write(b'{"at":"2026')  # torn tail
    manifest = chained.manifest()
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]  # the mark is missing again
    taken: list[int] = []
    real_lock = manifest_file_lock

    @contextlib.contextmanager
    def counting_lock(path: Path, *, timeout_s: float) -> Iterator[None]:
        taken.append(1)
        with real_lock(path, timeout_s=timeout_s):
            yield

    monkeypatch.setattr(deletion_manifest, "manifest_file_lock", counting_lock)
    assert manifest.record_connection_forgotten(str(OWNER), "conn_c7", NOW)
    monkeypatch.undo()
    assert taken == [1]  # the append's own lock only
    assert mark_of(chained)["seq"] == 7  # and the append wrote the mark


def test_a_read_only_open_never_writes_the_mark(chained: Install) -> None:
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]
    chained.manifest(read_only=True)
    assert (SERVICE_NAME, MARK_SECRET_NAME) not in chained.keyring.items


def test_a_manifest_without_a_mark_store_never_gets_a_mark(chained: Install) -> None:
    del chained.keyring.items[(SERVICE_NAME, MARK_SECRET_NAME)]
    key = bytes.fromhex(chained.keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)])
    DeletionManifest(chained.manifest_path, key)
    assert (SERVICE_NAME, MARK_SECRET_NAME) not in chained.keyring.items


# --- H2: a stale view of a torn tail never truncates a completed line --------------------


def test_a_torn_tail_that_was_completed_by_someone_else_is_not_cut_off(chained: Install) -> None:
    with chained.manifest_path.open("ab") as handle:
        handle.write(b'{"at":"2026-10-27T09:00:00.000000Z"')  # torn: no newline
    manifest = chained.manifest()
    assert manifest.highest_sequence == 6
    size = chained.manifest_path.stat().st_size
    # Another writer replaces the torn bytes by a complete line of exactly the same length: the
    # size alone cannot tell, so the append must look at the bytes again.
    data = chained.manifest_path.read_bytes()
    torn_at = data.rfind(b"\n") + 1
    complete = b"x" * (len(data) - torn_at - 1) + b"\n"
    chained.manifest_path.write_bytes(data[:torn_at] + complete)
    assert chained.manifest_path.stat().st_size == size
    before = chained.manifest_path.read_bytes()

    with pytest.raises(PaError) as caught:
        manifest.record_connection_forgotten(str(OWNER), "conn_late", NOW)
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert chained.manifest_path.read_bytes() == before  # nothing was cut off or appended


def test_the_write_itself_refuses_to_cut_a_tail_that_is_no_longer_the_torn_one(
    chained: Install,
) -> None:
    with chained.manifest_path.open("ab") as handle:
        handle.write(b'{"at":"2026')
    manifest = chained.manifest()
    data = chained.manifest_path.read_bytes()
    chained.manifest_path.write_bytes(data[:-3] + b"zzz")  # still torn, different bytes
    before = chained.manifest_path.read_bytes()
    with pytest.raises(PaError, match="cannot be trusted"):
        manifest._write(b"")  # the guard is internal; no public path reaches it stale
    assert chained.manifest_path.read_bytes() == before
