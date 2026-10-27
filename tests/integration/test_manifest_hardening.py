"""D2.9: deletion-manifest and backup-sidecar hardening (AD-16, AD-27 item 8).

Acceptance 3 to 6 of the slice brief: principal-keyed entries that survive a re-consent under a
new connection ID, an OS lock around appends (two spawned processes), a chained MAC with a MACed
head file that fails closed, and an authenticated backup sidecar.

Real databases in `tmp_path` and a dict-backed fake keyring; nothing touches the Credential
Manager or the runtime data folder. Every identifier and text is synthetic.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import multiprocessing
import shutil
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
    DeletionManifest,
    EntryKind,
    manifest_file_lock,
    open_deletion_manifest,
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


def test_a_new_revision_of_an_erased_message_is_accepted_by_design(store: Store) -> None:
    event = add(store, MARKER_PROVIDER_ID, OLD_CONN)
    erase_event_body(store, ctx(), event.event_id)
    register(store, NEW_CONN)

    edit, body = make_event(MARKER_PROVIDER_ID, connection=NEW_CONN, revision="2", body="edited")
    assert store.events.record_source_event(ctx(), edit, body)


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
    manifest = DeletionManifest(Path(path), bytes.fromhex(key_hex))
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


def restore(install: Install, backup: Path, **kwargs: bool) -> RestoreResult:
    return restore_backup(
        backup,
        install.db,
        deletion_manifest_path=install.manifest_path,
        secret_store=install.secrets,
        mode=RuntimeMode.FIXTURE,
        now=NOW,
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
    readded, body = make_event("msg-M", connection=OLD_CONN, revision="readded:7", body="again")
    assert store.events.record_source_event(ctx(), readded, body)
    older = backup_of(install, store)  # before the erase: holds both revisions as text
    erase_event_body(store, ctx(), first.event_id)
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

    result = restore(install, older)
    assert result.events_erased == 2  # revision 1 by its own line, "readded:7" by the object line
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
