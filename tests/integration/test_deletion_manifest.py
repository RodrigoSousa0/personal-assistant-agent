"""D11.1 / D2.8: the external deletion manifest (AD-16, AD-27 item 8).

Real databases in `tmp_path` and a dict-backed fake keyring; nothing touches the Credential
Manager or the runtime data folder. Every identifier and text is synthetic.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pa.agents.fact_keys import FactKey
from pa.agents.owner_facts import OwnerFactItem, save_owner_facts
from pa.connectors.fake_provider import FakeItem, FakePage, FakeProvider
from pa.core.canonical import content_hash
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    CursorExpired,
    EventKind,
    ProviderPage,
    RetentionState,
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
from pa.memory.notes import NoteKind, NoteSource, OwnerNotes
from pa.ops import deletion_manifest
from pa.ops.deletion_manifest import (
    KEY_SECRET_NAME,
    DeletionManifest,
    EntryKind,
    manifest_file_lock,
    open_deletion_manifest,
    reapply_deletions,
    reconcile_manifest,
)
from pa.ops.secrets import SERVICE_NAME, SecretStore, service_name_for
from pa.skills.registry import SkillRegistry

OWNER = OwnerId("owner_a")
CONN = ConnectionId("conn_chat")
OTHER_CONN = ConnectionId("conn_other_chat")
NOW = datetime(2026, 10, 27, 9, 0, tzinfo=UTC)
MARKER_PROVIDER = "msg-marker-7731"
MARKER_BODY = "synthetic needle text about a trip"


class MemoryBackend:
    viable = True

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.items.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.items[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.items[(service, username)]


def ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def make_event(
    provider_id: str, *, body: str, connection: ConnectionId = CONN, revision: str = "1"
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
        provider_principal="principal_1",
        resource_id="chat_family",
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


def register(store: Store, *connections: ConnectionId) -> None:
    for connection in connections:
        store.connections.register_connection(
            ctx(),
            Connection(
                connection_id=connection,
                owner_id=OWNER,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )


def add(
    store: Store, provider_id: str, body: str, *, connection: ConnectionId = CONN
) -> SourceEvent:
    event, text = make_event(provider_id, body=body, connection=connection)
    assert store.events.record_source_event(ctx(), event, text)
    return event


def scalar(store: Store, sql: str, *args: object) -> int:
    with store.db.reader() as conn:
        return conn.execute(sql, args).fetchone()[0]


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def keyring() -> MemoryBackend:
    return MemoryBackend()


@pytest.fixture
def manifest_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "deletion-manifest.jsonl"


@pytest.fixture
def manifest(manifest_path: Path, keyring: MemoryBackend) -> DeletionManifest:
    return open_deletion_manifest(manifest_path, SecretStore(keyring))


@pytest.fixture
def store(tmp_path: Path, manifest: DeletionManifest) -> Iterator[Store]:
    opened = open_store(tmp_path / "pa.db", now=NOW, deletion_manifest=manifest)
    register(opened, CONN, OTHER_CONN)
    yield opened
    opened.close()


# --- 4. no plaintext, key in the keyring ---------------------------------------------------


def test_the_manifest_holds_no_plaintext_identifier_and_the_key_lives_in_the_keyring(
    store: Store, manifest_path: Path, keyring: MemoryBackend
) -> None:
    event = add(store, MARKER_PROVIDER, MARKER_BODY)
    erase_event_body(store, ctx(), event.event_id)
    store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)

    raw = manifest_path.read_text(encoding="utf-8")
    for needle in (MARKER_PROVIDER, MARKER_BODY, str(OWNER), str(CONN), str(OTHER_CONN), "chat"):
        assert needle not in raw
    key = keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)]
    assert key not in raw
    kinds = [row["kind"] for row in lines(manifest_path)]
    # Each erase writes four lines (D2.9): the revision and the object, each keyed by
    # connection and by account. A forget with no events writes the account marker and
    # then the connection line.
    assert kinds == [
        "key",
        "event_erased",
        "object_erased",
        "principal_event_erased",
        "principal_object_erased",
        "principal_forgotten",
        "connection_forgotten",
    ]
    assert [row["seq"] for row in lines(manifest_path)] == [1, 2, 3, 4, 5, 6, 7]


def test_erase_and_forget_append_once_and_repeats_add_nothing(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    event = add(store, "msg-1", "first synthetic text")
    erase_event_body(store, ctx(), event.event_id)
    erase_event_body(store, ctx(), event.event_id)
    store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)
    store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)

    assert manifest.has_event(OWNER, CONN, "msg-1", "1")
    assert manifest.has_connection(OWNER, OTHER_CONN)
    assert not manifest.has_connection(OWNER, CONN)
    assert not manifest.has_event(OWNER, CONN, "msg-1", "2")  # another revision is another identity
    # key epoch, event and object (connection- and account-keyed), account marker, connection
    assert len(lines(manifest_path)) == 7


# --- losing the key ------------------------------------------------------------------------


def test_a_new_key_cannot_match_old_entries_and_the_loss_is_reported(
    store: Store, manifest_path: Path
) -> None:
    event = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), event.event_id)
    # Four lines per erase since D2.9: revision and object, by connection and by account.
    assert DeletionManifest(manifest_path, bytes.fromhex("11" * 32)).unusable_entries == 4

    # This is the documented cost of losing the keyring entry: the old lines stay in the file
    # but no longer protect anything, and the manifest says so instead of pretending.
    lost = DeletionManifest(manifest_path, bytes.fromhex("22" * 32))
    assert lost.unusable_entries == 4
    assert not lost.has_event(OWNER, CONN, "msg-1", "1")
    assert lost.highest_sequence == 5

    # New deletions start a new key epoch, so the file stays one append-only history.
    assert lost.record_connection_forgotten(OWNER, OTHER_CONN, NOW)
    assert lost.has_connection(OWNER, OTHER_CONN)
    assert [row["kind"] for row in lines(manifest_path)] == [
        "key",
        "event_erased",
        "object_erased",
        "principal_event_erased",
        "principal_object_erased",
        "key",
        "connection_forgotten",
    ]
    assert DeletionManifest(manifest_path, bytes.fromhex("22" * 32)).unusable_entries == 4


# --- fail closed and torn tails ------------------------------------------------------------


def test_an_unparseable_or_out_of_sequence_manifest_is_refused(
    store: Store, manifest_path: Path, keyring: MemoryBackend
) -> None:
    event = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), event.event_id)
    good = manifest_path.read_text(encoding="utf-8")
    secret_store = SecretStore(keyring)

    for damaged in (
        "not json at all\n" + good,
        good.replace('"seq":2', '"seq":5'),
        good.replace('"kind":"event_erased"', '"kind":"made_up"'),
        good.replace('"at"', '"extra":1,"at"'),
    ):
        manifest_path.write_text(damaged, encoding="utf-8")
        with pytest.raises(PaError) as caught:
            open_deletion_manifest(manifest_path, secret_store)
        assert caught.value.category is ErrorCategory.VERIFIER_FAILED


def test_a_torn_final_line_is_ignored_and_cut_off_by_the_next_append(
    store: Store, manifest: DeletionManifest, manifest_path: Path, keyring: MemoryBackend
) -> None:
    event = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), event.event_id)
    with manifest_path.open("ab") as handle:
        handle.write(b'{"seq":3,"kind":"event_er')  # the process died mid-append

    reopened = open_deletion_manifest(manifest_path, SecretStore(keyring))
    assert reopened.highest_sequence == 5  # key epoch and the four lines of one erase
    assert reopened.has_event(OWNER, CONN, "msg-1", "1")
    assert reopened.record_connection_forgotten(OWNER, OTHER_CONN, NOW)
    assert [row["seq"] for row in lines(manifest_path)] == [1, 2, 3, 4, 5, 6]
    open_deletion_manifest(manifest_path, SecretStore(keyring))  # and it parses again


def test_a_second_process_sees_an_append_without_reopening(
    manifest: DeletionManifest, manifest_path: Path, keyring: MemoryBackend
) -> None:
    other = open_deletion_manifest(manifest_path, SecretStore(keyring))
    assert not other.has_connection(OWNER, CONN)
    manifest.record_connection_forgotten(OWNER, CONN, NOW)
    assert other.has_connection(OWNER, CONN)
    assert other.highest_sequence == manifest.highest_sequence == 2


# --- 5. intake -----------------------------------------------------------------------------


def test_intake_refuses_a_redelivered_forgotten_event_and_accepts_a_different_one(
    store: Store, manifest: DeletionManifest, tmp_path: Path
) -> None:
    forgotten = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), forgotten.event_id)

    # A database that never held the tombstone (restored from before the event, or a fresh sync
    # after re-consent) must still refuse it. Same manifest, different database file.
    with open_store(tmp_path / "other.db", now=NOW, deletion_manifest=manifest) as fresh:
        register(fresh, CONN)
        event, body = make_event("msg-1", body="synthetic text one")
        with pytest.raises(PaError) as caught:
            fresh.events.record_source_event(ctx(), event, body)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED
        assert "forgotten source" in str(caught.value)
        assert scalar(fresh, "SELECT COUNT(*) FROM source_events") == 0
        assert scalar(fresh, "SELECT COUNT(*) FROM source_bodies") == 0

        different, other_body = make_event("msg-2", body="a different synthetic text")
        assert fresh.events.record_source_event(ctx(), different, other_body)
        # A new revision of the erased message is refused too (D3.14b item 1): the manifest's
        # object-level line covers any revision, as the database-side rule already did.
        edit, edit_body = make_event("msg-1", body="edited synthetic text", revision="2")
        with pytest.raises(PaError) as refused_edit:
            fresh.events.record_source_event(ctx(), edit, edit_body)
        assert refused_edit.value.category is ErrorCategory.PERMISSION_DENIED
        assert scalar(fresh, "SELECT COUNT(*) FROM source_events WHERE provider_id = 'msg-1'") == 0


def test_a_duplicate_of_a_tombstone_in_the_same_database_stays_a_quiet_no_op(
    store: Store,
) -> None:
    event = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), event.event_id)
    again, body = make_event("msg-1", body="synthetic text one")
    assert store.events.record_source_event(ctx(), again, body) is False  # not an error loop


def test_intake_refuses_events_of_a_forgotten_connection_identity(
    store: Store, manifest: DeletionManifest, tmp_path: Path
) -> None:
    store.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)
    with open_store(tmp_path / "other.db", now=NOW, deletion_manifest=manifest) as fresh:
        register(fresh, OTHER_CONN)  # a restored or recreated connection with the same ID
        event, body = make_event("msg-9", body="synthetic text nine", connection=OTHER_CONN)
        with pytest.raises(PaError) as caught:
            fresh.events.record_source_event(ctx(), event, body)
        assert caught.value.category is ErrorCategory.PERMISSION_DENIED


# --- 6. crash between the erase and the append ---------------------------------------------


def test_crash_between_the_erase_and_the_append_is_repaired_once_on_reopen(
    tmp_path: Path, manifest_path: Path, keyring: MemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pa.db"
    manifest = open_deletion_manifest(manifest_path, SecretStore(keyring))
    with open_store(path, now=NOW, deletion_manifest=manifest) as store:
        register(store, CONN, OTHER_CONN)
        event = add(store, "msg-1", "synthetic text one")
        keep = add(store, "msg-2", "synthetic text two")

        def dies(_payload: bytes) -> None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the process died here")

        monkeypatch.setattr(manifest, "_write", dies)
        with pytest.raises(PaError):
            erase_event_body(store, ctx(), event.event_id)
        # The database commit happened: the text is gone and there is no manifest line yet.
        assert store.events.get_body(ctx(), event.event_id) is None
        assert store.events.get_body(ctx(), keep.event_id) is not None
        monkeypatch.undo()
    assert not manifest_path.exists() or not DeletionManifest(
        manifest_path, bytes.fromhex(keyring.items[(SERVICE_NAME, KEY_SECRET_NAME)])
    ).has_event(OWNER, CONN, "msg-1", "1")

    fresh = open_deletion_manifest(manifest_path, SecretStore(keyring))
    with open_store(path, now=NOW, deletion_manifest=fresh) as reopened:
        assert fresh.has_event(OWNER, CONN, "msg-1", "1")  # reconcile on open added it
        assert not fresh.has_event(OWNER, CONN, "msg-2", "1")
        size = manifest_path.stat().st_size
        assert reconcile_manifest(reopened, fresh, NOW) == 0  # idempotent
    with open_store(path, now=NOW, deletion_manifest=fresh):
        pass
    assert manifest_path.stat().st_size == size
    assert [row["kind"] for row in lines(manifest_path)] == [
        "key",
        "event_erased",
        "object_erased",
        "principal_event_erased",
        "principal_object_erased",
    ]


def test_a_forgotten_connection_is_reconciled_without_a_line_per_event(
    tmp_path: Path, manifest_path: Path, keyring: MemoryBackend
) -> None:
    path = tmp_path / "pa.db"
    with open_store(path, now=NOW) as plain:  # no manifest: the forget leaves no external trace
        register(plain, CONN, OTHER_CONN)
        add(plain, "msg-1", "synthetic one", connection=OTHER_CONN)
        add(plain, "msg-2", "synthetic two", connection=OTHER_CONN)
        plain.connections.set_connection_state(ctx(), OTHER_CONN, ConnectionState.FORGOTTEN, NOW)

    manifest = open_deletion_manifest(manifest_path, SecretStore(keyring))
    with open_store(path, now=NOW, deletion_manifest=manifest):
        pass
    # The forget batch carries no per-event line of the original kind: the connection's own line
    # covers its events. Since D2.9 it also holds one account-keyed line per event it held, plus
    # the account marker, all written before the connection line.
    assert [row["kind"] for row in lines(manifest_path)] == [
        "key",
        "principal_event_erased",
        "principal_event_erased",
        "principal_object_erased",
        "principal_object_erased",
        "principal_forgotten",
        "connection_forgotten",
    ]


# --- reapply on open -----------------------------------------------------------------------


def test_opening_an_old_database_with_the_manifest_erases_what_it_lists(
    tmp_path: Path, manifest: DeletionManifest
) -> None:
    path = tmp_path / "old.db"
    with open_store(path, now=NOW) as old:
        register(old, CONN, OTHER_CONN)
        gone = add(old, "msg-1", MARKER_BODY)
        kept = add(old, "msg-2", "unrelated synthetic text")
        add(old, "msg-3", "text of a forgotten chat", connection=OTHER_CONN)
        assert scalar(old, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH 'needle'")

    manifest.record_event_erased(OWNER, CONN, "msg-1", "1", NOW)
    manifest.record_connection_forgotten(OWNER, OTHER_CONN, NOW)

    with open_store(path, now=NOW, deletion_manifest=manifest) as reopened:
        assert reopened.events.get_body(ctx(), gone.event_id) is None
        assert reopened.events.get_body(ctx(), kept.event_id) is not None
        assert (
            scalar(reopened, "SELECT COUNT(*) FROM evidence_fts WHERE evidence_fts MATCH 'needle'")
            == 0
        )
        assert scalar(reopened, "SELECT COUNT(*) FROM retrieval_documents") == 1
        tombstone = reopened.events.get_event(ctx(), gone.event_id)
        assert tombstone is not None and tombstone.retention is RetentionState.ERASED
        state = reopened.connections.get_connection(ctx(), OTHER_CONN)
        assert state is not None and state.state is ConnectionState.FORGOTTEN
        assert scalar(reopened, "SELECT COUNT(*) FROM source_bodies") == 1


def test_event_digests_are_unambiguous(manifest: DeletionManifest) -> None:
    # The same characters split differently across fields must not collide.
    assert manifest.event_digest("a", "bc", "d", "e") != manifest.event_digest("ab", "c", "d", "e")
    assert manifest.event_digest("a", "b", "cd", "e") != manifest.event_digest("a", "b", "c", "de")
    assert manifest.connection_digest("a", "b") != manifest.event_digest("a", "b", "", "")
    assert EntryKind.KEY.value == "key"


@pytest.mark.anyio
async def test_a_listed_item_is_dropped_at_staging_so_its_text_never_sits_in_the_batch(
    store: Store, manifest: DeletionManifest
) -> None:
    manifest.record_event_erased(OWNER, CONN, "m1", "1", NOW)
    pages: dict[str | None, FakePage | CursorExpired] = {
        None: FakePage(
            (FakeItem("m1", "forgotten synthetic mail"), FakeItem("m2", "second")),
            final_token="tok-1",
        )
    }
    provider = FakeProvider(pages)
    batch = store.sync.begin_batch(ctx(), CONN, provider.query_fingerprint(), NOW)
    page = await provider.fetch_page(batch, None, None)
    assert isinstance(page, ProviderPage)
    batch = store.sync.stage_page(ctx(), batch.batch_id, page, NOW, requested_page=None)

    assert batch.staged_items == 1
    assert scalar(store, "SELECT COUNT(*) FROM sync_staged_events") == 1
    assert (
        scalar(store, "SELECT COUNT(*) FROM sync_staged_events WHERE body LIKE '%forgotten%'") == 0
    )
    assert store.sync.suppressed_count(batch.batch_id) == 1
    receipt = store.sync.publish_batch(ctx(), batch.batch_id, NOW)
    assert receipt.events_new == 1


@pytest.mark.anyio
async def test_an_item_erased_while_its_batch_waits_is_skipped_at_publication(
    store: Store, manifest: DeletionManifest
) -> None:
    """Staged before the owner erased it elsewhere: publication skips it (it must not roll the
    whole batch back, or the cursor would never advance) and reports the drop."""
    pages: dict[str | None, FakePage | CursorExpired] = {
        None: FakePage((FakeItem("m1", "first synthetic mail"), FakeItem("m2", "second")), "p2"),
        "p2": FakePage((FakeItem("m3", "third"),), final_token="tok-1"),
    }
    provider = FakeProvider(pages)
    ctx_ = ctx()
    fingerprint = provider.query_fingerprint()
    batch = store.sync.begin_batch(ctx_, CONN, fingerprint, NOW)
    first = await provider.fetch_page(batch, None, None)
    assert isinstance(first, ProviderPage)
    batch = store.sync.stage_page(ctx_, batch.batch_id, first, NOW, requested_page=None)
    assert batch.staged_items == 2

    # The owner erases m1 meanwhile (another process, or a restore plus a forget).
    manifest.record_event_erased(OWNER, CONN, "m1", "1", NOW)
    last = await provider.fetch_page(batch, None, "p2")
    assert isinstance(last, ProviderPage)
    batch = store.sync.stage_page(ctx_, batch.batch_id, last, NOW, requested_page="p2")
    receipt = store.sync.publish_batch(ctx_, batch.batch_id, NOW)

    assert (receipt.events_new, receipt.events_duplicate) == (2, 0)
    assert receipt.cursor.version == 1
    assert [e.provider_id for e in store.events.list_events(ctx_)] == ["m2", "m3"]
    assert store.sync.suppressed_count(batch.batch_id) == 1
    assert scalar(store, "SELECT COUNT(*) FROM sync_staged_events") == 0


# --- D4.19e: the manifest kinds for owner memory (reader part) ---------------------------------


SKILL_MD = "\n".join(
    ["---", "name: seat-help", "description: Use when seats come up", "---", "Ask which seat.", ""]
)


def _memory_world(store: Store) -> tuple[str, str, str]:
    """A note derived from a stored message, and a chat skill; returns (note id, skill id, name)."""
    source = add(store, "msg-note-source", "synthetic: I like window seats")
    clock = VirtualClock(NOW)
    saved = OwnerNotes(store, clock).save(
        ctx(),
        kind=NoteKind.NOTE,
        text="Likes window seats",
        source=NoteSource.MODEL_FROM_MESSAGE,
        turn_id="t1",
        derived_from=(f"event:{source.event_id}",),
    )
    skill = SkillRegistry(store, clock).write_chat_skill(
        ctx(),
        SKILL_MD,
        turn_id="t2",
        tainted=False,
    )
    return saved.note.note_id, skill.skill.skill_id, skill.skill.name


def test_a_manifest_with_the_memory_kinds_opens_and_reapplies(
    store: Store, manifest: DeletionManifest, manifest_path: Path, keyring: MemoryBackend
) -> None:
    note_id, skill_id, name = _memory_world(store)
    # Nothing writes these kinds yet in this commit: put the lines in by the manifest's own
    # append, as a later writer will.
    manifest._append(  # pyright: ignore[reportPrivateUsage]
        [
            (EntryKind.NOTE_FORGOTTEN, manifest.note_digest(OWNER, note_id)),
            (EntryKind.CHAT_SKILL_REMOVED, manifest.chat_skill_digest(OWNER, skill_id)),
            (
                EntryKind.NOTE_TEXT_FORGOTTEN,
                manifest.note_text_digest(OWNER, "evt_x", "likes window seats"),
            ),
        ],
        NOW,
    )
    raw = manifest_path.read_text(encoding="utf-8")
    assert "window" not in raw and note_id not in raw and skill_id not in raw

    reopened = open_deletion_manifest(manifest_path, SecretStore(keyring))
    assert reopened.is_note_forgotten(OWNER, note_id)
    assert reopened.is_chat_skill_removed(OWNER, skill_id)
    assert reopened.is_note_text_forgotten(OWNER, "evt_x", "likes window seats")
    assert not reopened.is_note_text_forgotten(OWNER, "evt_y", "likes window seats")
    assert reopened.unusable_entries == 0

    result = reapply_deletions(store, reopened, RuntimeMode.FIXTURE, NOW)

    assert (result.notes_forgotten, result.skills_removed) == (1, 1)
    with store.db.reader() as conn:
        assert conn.execute("SELECT COUNT(*) FROM owner_notes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM chat_skills").fetchone()[0] == 0
    assert name == "seat-help"
    again = reapply_deletions(store, reopened, RuntimeMode.FIXTURE, NOW)
    assert (again.notes_forgotten, again.skills_removed) == (0, 0)


# --- D4.19e: recording what the owner forgot or removed ----------------------------------------


def _notes(store: Store) -> OwnerNotes:
    return OwnerNotes(store, VirtualClock(NOW))


def _kinds(path: Path) -> list[str]:
    return [str(row["kind"]) for row in lines(path)]


def test_forgetting_a_note_records_its_id_and_one_text_line_per_source_without_the_text(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    note_id, _, _ = _memory_world(store)
    _notes(store).forget(ctx(), note_id, turn_id="t_forget")

    assert _kinds(manifest_path).count("note_forgotten") == 1
    assert _kinds(manifest_path).count("note_text_forgotten") == 1
    raw = manifest_path.read_text(encoding="utf-8")
    assert "window" not in raw and note_id not in raw and "msg-note-source" not in raw
    assert manifest.is_note_forgotten(OWNER, note_id)
    assert not manifest.is_note_forgotten(OwnerId("owner_b"), note_id)  # keyed per owner


def test_removing_a_chat_skill_records_its_id_and_scrubs_the_text(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    _, skill_id, name = _memory_world(store)
    SkillRegistry(store, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t_rm")

    assert _kinds(manifest_path).count("chat_skill_removed") == 1
    assert manifest.is_chat_skill_removed(OWNER, skill_id)
    assert "seat" not in manifest_path.read_text(encoding="utf-8")


def test_forget_twice_recorded_once(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    note_id, _, _ = _memory_world(store)
    notes = _notes(store)
    notes.forget(ctx(), note_id, turn_id="t1")
    before = lines(manifest_path)

    with pytest.raises(PaError) as caught:
        notes.forget(ctx(), note_id, turn_id="t2")  # already gone
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert manifest.record_note_forgotten(OWNER, note_id, ["evt_x"], "likes", NOW) is True
    assert manifest.record_note_forgotten(OWNER, note_id, ["evt_x"], "likes", NOW) is False

    assert lines(manifest_path)[: len(before)] == before
    assert _kinds(manifest_path).count("note_forgotten") == 1


class ProcessDied(BaseException):  # not an error: the process is gone
    pass


def _die_in_transaction(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process dies after the manifest append and before the database transaction commits."""

    def dies(*_args: object, **_kwargs: object) -> object:
        raise ProcessDied

    monkeypatch.setattr(store.writer, "transaction", dies)


def test_a_busy_manifest_stops_the_forget_before_anything_changes(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    """Write-ahead: the lines are appended first, so a busy file raises `source_unavailable`, the
    note and the skill still exist with their text and history, and a retry succeeds."""
    note_id, skill_id, name = _memory_world(store)
    notes, registry = _notes(store), SkillRegistry(store, VirtualClock(NOW))
    manifest._lock_timeout_s = 0.3  # pyright: ignore[reportPrivateUsage]
    with manifest_file_lock(manifest_path, timeout_s=5.0):
        with pytest.raises(PaError) as caught:
            notes.forget(ctx(), note_id, turn_id="t1")
        assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
        with pytest.raises(PaError) as caught:
            registry.remove_chat_skill(ctx(), name, turn_id="t2")
        assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE

    assert [n.text for n in notes.list(ctx())] == ["Likes window seats"]
    assert [h.op for h in notes.history(ctx(), note_id)] == ["save"]
    assert notes.history(ctx(), note_id)[0].after_text == "Likes window seats"
    assert [k.name for k in registry.chat_skills(ctx())] == [name]
    assert [h.op for h in registry.chat_skill_history(ctx())] == ["create"]
    assert not manifest.is_note_forgotten(OWNER, note_id)
    assert not manifest_path.exists() or manifest_path.read_bytes() == b""

    notes.forget(ctx(), note_id, turn_id="t3")  # the retry after release
    registry.remove_chat_skill(ctx(), name, turn_id="t4")
    assert notes.list(ctx()) == () and registry.chat_skills(ctx()) == ()
    assert manifest.is_note_forgotten(OWNER, note_id)
    assert manifest.is_chat_skill_removed(OWNER, skill_id)


def test_a_manifest_that_does_not_verify_fails_the_forget_and_changes_nothing(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    note_id, _, name = _memory_world(store)
    manifest.record_event_erased(OWNER, CONN, "msg-x", "1", NOW)  # a file with lines to damage
    with manifest_path.open("ab") as handle:
        handle.write(b"this is not a manifest line" + bytes([10]))

    with pytest.raises(PaError) as caught:
        _notes(store).forget(ctx(), note_id, turn_id="t1")
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert [n.note_id for n in _notes(store).list(ctx())] == [note_id]
    assert [h.op for h in _notes(store).history(ctx(), note_id)] == ["save"]

    with pytest.raises(PaError) as caught:
        SkillRegistry(store, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t2")
    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert [k.name for k in SkillRegistry(store, VirtualClock(NOW)).chat_skills(ctx())] == [name]


def test_a_crash_after_the_append_leaves_the_lines_and_a_restore_removes_the_note(
    store: Store, manifest: DeletionManifest, manifest_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note_id, skill_id, name = _memory_world(store)
    with monkeypatch.context() as patch:
        _die_in_transaction(store, patch)
        with pytest.raises(ProcessDied):
            _notes(store).forget(ctx(), note_id, turn_id="t1")
        with pytest.raises(ProcessDied):
            SkillRegistry(store, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t2")

    # The database is unchanged, the manifest already lists both (the owner asked to forget).
    assert [n.note_id for n in _notes(store).list(ctx())] == [note_id]
    assert _kinds(manifest_path).count("note_forgotten") == 1
    assert _kinds(manifest_path).count("note_text_forgotten") == 1
    assert manifest.is_chat_skill_removed(OWNER, skill_id)

    result = reapply_deletions(store, manifest, RuntimeMode.FIXTURE, NOW)  # what a restore runs

    assert (result.notes_forgotten, result.skills_removed) == (1, 1)
    assert _notes(store).list(ctx()) == ()
    assert SkillRegistry(store, VirtualClock(NOW)).chat_skills(ctx()) == ()


def test_a_retried_forget_after_a_crash_succeeds_and_records_nothing_twice(
    store: Store, manifest: DeletionManifest, manifest_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note_id, skill_id, name = _memory_world(store)
    with monkeypatch.context() as patch:
        _die_in_transaction(store, patch)
        with pytest.raises(ProcessDied):
            _notes(store).forget(ctx(), note_id, turn_id="t1")
        with pytest.raises(ProcessDied):
            SkillRegistry(store, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t2")
    before = lines(manifest_path)

    _notes(store).forget(ctx(), note_id, turn_id="t3")
    SkillRegistry(store, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t4")

    assert _notes(store).list(ctx()) == ()
    assert lines(manifest_path) == before  # the retry appended nothing
    assert manifest.is_chat_skill_removed(OWNER, skill_id)


def test_reconcile_rebuilds_the_id_lines_from_history_as_a_safety_net(
    tmp_path: Path, manifest: DeletionManifest, manifest_path: Path
) -> None:
    """A database that forgot a note and removed a skill without a manifest (an older build)."""
    with open_store(tmp_path / "plain.db", now=NOW) as plain:
        register(plain, CONN)
        note_id, skill_id, name = _memory_world(plain)
        _notes(plain).forget(ctx(), note_id, turn_id="t1")
        SkillRegistry(plain, VirtualClock(NOW)).remove_chat_skill(ctx(), name, turn_id="t2")
        assert reconcile_manifest(plain, manifest, NOW) > 0
    assert manifest.is_note_forgotten(OWNER, note_id)
    assert manifest.is_chat_skill_removed(OWNER, skill_id)
    assert _kinds(manifest_path).count("note_forgotten") == 1


def test_after_a_reopen_the_same_message_cannot_save_the_forgotten_fact_again(
    tmp_path: Path, manifest_path: Path, keyring: MemoryBackend
) -> None:
    """A normal reopen (not only reconcile): the guard reads the manifest file, so the lines the
    forget appended first are there."""
    path = tmp_path / "reopen.db"
    item = _fact("Likes window seats")
    with open_store(
        path, now=NOW, deletion_manifest=open_deletion_manifest(manifest_path, SecretStore(keyring))
    ) as first:
        register(first, CONN)
        message = add(first, "msg-fact-1", "synthetic: I like window seats")
        notes = _notes(first)
        save_owner_facts(notes, ctx(), [item], event_id=message.event_id, turn_id="facts_1")
        (note,) = notes.list(ctx())
        notes.forget(ctx(), note.note_id, turn_id="t_forget")

    reopened = open_deletion_manifest(manifest_path, SecretStore(keyring))
    with open_store(path, now=NOW, deletion_manifest=reopened) as second:
        notes = _notes(second)
        again = save_owner_facts(notes, ctx(), [item], event_id=message.event_id, turn_id="facts_2")
        assert (again.saved, again.skipped) == (0, 1)
        assert notes.list(ctx()) == ()


def test_a_note_edited_while_its_lines_are_written_is_refused_and_a_retry_blocks_the_new_text(
    store: Store, manifest: DeletionManifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    note_id, _, _ = _memory_world(store)
    notes = _notes(store)
    (event_ref,) = notes.sources_of(ctx(), note_id)
    event_id = event_ref.removeprefix("event:")
    real = manifest.record_note_forgotten

    def edit_then_record(*args: object, **kwargs: object) -> bool:
        # The owner edits the note while the forget waits for the manifest.
        notes.update(
            ctx(),
            note_id,
            text="Likes aisle seats",
            turn_id="t_edit",
            source=NoteSource.OWNER_STATED,
        )
        return real(*args, **kwargs)  # type: ignore[arg-type]  # forwards the caller's arguments

    with monkeypatch.context() as patch:
        patch.setattr(manifest, "record_note_forgotten", edit_then_record)
        with pytest.raises(PaError) as caught:
            notes.forget(ctx(), note_id, turn_id="t1")
    assert caught.value.category is ErrorCategory.STALE_REVISION
    assert [n.text for n in notes.list(ctx())] == ["Likes aisle seats"]  # nothing was deleted
    assert notes.history(ctx(), note_id)[-1].op != "forget"

    notes.forget(ctx(), note_id, turn_id="t2")  # the retry lists the new text

    assert notes.list(ctx()) == ()
    again = save_owner_facts(
        notes, ctx(), [_fact("Likes aisle seats")], event_id=EventId(event_id), turn_id="facts_9"
    )
    assert (again.saved, again.skipped) == (0, 1)


def test_a_skill_removed_and_written_again_between_the_read_and_the_transaction_survives(
    store: Store, manifest: DeletionManifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, old_id, name = _memory_world(store)
    registry = SkillRegistry(store, VirtualClock(NOW))
    real = manifest.record_chat_skill_removed

    def swap_then_record(*args: object, **kwargs: object) -> bool:
        with store.writer.transaction() as conn:
            conn.execute("DELETE FROM chat_skills WHERE skill_id = ?", (old_id,))
        registry.write_chat_skill(ctx(), SKILL_MD, turn_id="t_new", tainted=False)
        return real(*args, **kwargs)  # type: ignore[arg-type]  # forwards the caller's arguments

    with monkeypatch.context() as patch:
        patch.setattr(manifest, "record_chat_skill_removed", swap_then_record)
        with pytest.raises(PaError) as caught:
            registry.remove_chat_skill(ctx(), name, turn_id="t1")
    assert caught.value.category is ErrorCategory.STALE_REVISION
    (survivor,) = registry.chat_skills(ctx())
    assert survivor.name == name and survivor.skill_id != old_id


def test_listed_live_note_erased_on_open(
    tmp_path: Path, manifest_path: Path, keyring: MemoryBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The transaction fails after the append: the manifest lists a note that still exists, and
    the real `open_store` removes it on the next start."""
    path = tmp_path / "open.db"
    with open_store(
        path, now=NOW, deletion_manifest=open_deletion_manifest(manifest_path, SecretStore(keyring))
    ) as first:
        register(first, CONN)
        note_id, _, _ = _memory_world(first)
        with monkeypatch.context() as patch:
            _die_in_transaction(first, patch)
            with pytest.raises(ProcessDied):
                _notes(first).forget(ctx(), note_id, turn_id="t1")
        assert [n.note_id for n in _notes(first).list(ctx())] == [note_id]

    reopened = open_deletion_manifest(manifest_path, SecretStore(keyring))
    with open_store(path, now=NOW, deletion_manifest=reopened) as second:
        assert _notes(second).list(ctx()) == ()


def _fact(text: str) -> OwnerFactItem:
    return OwnerFactItem(kind="note", key=FactKey.OTHER, text=text)


def test_a_forgotten_fact_is_not_saved_again_from_the_same_message(
    store: Store, manifest: DeletionManifest, manifest_path: Path
) -> None:
    notes = _notes(store)
    source = add(store, "msg-fact-1", "synthetic: I like window seats")
    saved = save_owner_facts(
        notes, ctx(), [_fact("Likes window seats")], event_id=source.event_id, turn_id="facts_1"
    )
    assert saved.saved == 1
    (note,) = notes.list(ctx())
    notes.forget(ctx(), note.note_id, turn_id="t_forget")

    again = save_owner_facts(
        notes, ctx(), [_fact("Likes window seats")], event_id=source.event_id, turn_id="facts_2"
    )
    # Folding is structural: case, Unicode form, spacing and end punctuation, never wording.
    reworded = save_owner_facts(
        notes, ctx(), [_fact("  LIKES window   seats. ")], event_id=source.event_id, turn_id="f3"
    )

    assert (again.saved, again.skipped) == (0, 1)
    assert (reworded.saved, reworded.skipped) == (0, 1)
    assert notes.list(ctx()) == ()
    assert "window" not in manifest_path.read_text(encoding="utf-8")


def test_restating_forgotten_fact_in_new_message_saves_it(store: Store) -> None:
    notes = _notes(store)
    first = add(store, "msg-fact-1", "synthetic: I like window seats")
    save_owner_facts(
        notes, ctx(), [_fact("Likes window seats")], event_id=first.event_id, turn_id="facts_1"
    )
    (note,) = notes.list(ctx())
    notes.forget(ctx(), note.note_id, turn_id="t_forget")

    second = add(store, "msg-fact-2", "synthetic: I like window seats again")
    out = save_owner_facts(
        notes, ctx(), [_fact("Likes window seats")], event_id=second.event_id, turn_id="facts_2"
    )

    assert (out.saved, out.skipped) == (1, 0)
    assert [n.text for n in notes.list(ctx())] == ["Likes window seats"]


def test_reapplying_a_note_line_leaves_the_same_history_as_forgetting_it(
    store: Store, manifest: DeletionManifest
) -> None:
    """The reapply path goes through the registered eraser, which is `OwnerNotes.forget`."""
    notes = _notes(store)
    first = add(store, "msg-parity-1", "synthetic one")
    second = add(store, "msg-parity-2", "synthetic two")
    served, restored = (
        notes.save(
            ctx(),
            kind=NoteKind.NOTE,
            text=text,
            source=NoteSource.MODEL_FROM_MESSAGE,
            turn_id="t0",
            derived_from=(f"event:{event.event_id}",),
        ).note
        for text, event in (("Parityword one", first), ("Parityword two", second))
    )
    notes.update(
        ctx(), restored.note_id, text="Parityword three", turn_id="t1",
        source=NoteSource.OWNER_STATED,
    )  # fmt: skip
    notes.forget(ctx(), served.note_id, turn_id="t_forget")
    manifest.record_note_forgotten(OWNER, restored.note_id, (), "", NOW)

    result = reapply_deletions(store, manifest, RuntimeMode.FIXTURE, NOW)

    assert result.notes_forgotten == 1
    assert notes.list(ctx()) == ()
    last = notes.history(ctx(), restored.note_id)[-1]
    reference = notes.history(ctx(), served.note_id)[-1]
    assert (
        (last.op, last.kind, last.before_text, last.after_text)
        == (
            reference.op,
            reference.kind,
            reference.before_text,
            reference.after_text,
        )
        == ("forget", NoteKind.NOTE, None, None)
    )
    for note_id in (served.note_id, restored.note_id):
        assert all(
            h.before_text is None and h.after_text is None for h in notes.history(ctx(), note_id)
        )


def test_a_listed_note_with_no_registered_eraser_fails_closed_and_changes_nothing(
    store: Store, manifest: DeletionManifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    note_id, _, _ = _memory_world(store)
    manifest.record_note_forgotten(OWNER, note_id, (), "", NOW)
    monkeypatch.setattr(deletion_manifest, "_NOTE_ERASER", None)

    with pytest.raises(PaError) as caught:
        reapply_deletions(store, manifest, RuntimeMode.FIXTURE, NOW)

    assert caught.value.category is ErrorCategory.VERIFIER_FAILED
    assert [n.note_id for n in _notes(store).list(ctx())] == [note_id]


def test_importing_the_john_entry_point_registers_the_note_eraser() -> None:
    """A clean interpreter, so no other test's imports can satisfy it. If the entry point stopped
    reaching `pa.memory.notes`, every restore or start with a listed note would fail closed."""
    import subprocess
    import sys

    code = chr(10).join(
        [
            "import pa.app as app",
            "from pa.ops import deletion_manifest as d",
            "try:",
            "    app.main(['--help'])",
            "except SystemExit:",
            "    pass",
            "assert d._NOTE_ERASER is not None",
            "print('registered')",
        ]
    )
    done = subprocess.run(  # noqa: S603  # the test interpreter and a fixed script
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0 and "registered" in done.stdout, done.stderr


@pytest.mark.anyio
async def test_staging_and_publishing_a_page_stat_the_manifest_a_constant_number_of_times(
    store: Store, manifest: DeletionManifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    stats = 0
    real = manifest._stat_size

    def counting() -> int:
        nonlocal stats
        stats += 1
        return real()

    monkeypatch.setattr(manifest, "_stat_size", counting)
    manifest.record_event_erased(OWNER, CONN, "m3", "1", NOW)

    async def run(count: int, token: str) -> tuple[int, int]:
        items = tuple(FakeItem(f"{token}{i}", f"synthetic mail {token}{i}") for i in range(count))
        provider = FakeProvider({None: FakePage(items, final_token=token)})
        batch = store.sync.begin_batch(ctx(), CONN, provider.query_fingerprint(), NOW)
        page = await provider.fetch_page(batch, None, None)
        assert isinstance(page, ProviderPage)
        before = stats
        batch = store.sync.stage_page(ctx(), batch.batch_id, page, NOW, requested_page=None)
        staged = stats - before
        store.sync.publish_batch(ctx(), batch.batch_id, NOW)
        return staged, stats - before - staged

    small = await run(2, "a")
    large = await run(40, "b")

    assert small[0] <= 2 and small[1] <= 2
    assert large == small  # forty items cost no more stats than two


def test_a_forget_made_inside_a_batch_is_refused_at_once(
    store: Store, manifest: DeletionManifest
) -> None:
    with manifest.batch():
        assert not manifest.is_forgotten(OWNER, CONN, "late", "1")
        manifest.record_event_erased(OWNER, CONN, "late", "1", NOW)
        assert manifest.is_forgotten(OWNER, CONN, "late", "1")
        assert manifest.is_object_forgotten(OWNER, CONN, "late")


def test_the_high_water_mark_is_per_keyring_namespace(
    store: Store, manifest_path: Path, keyring: MemoryBackend, tmp_path: Path
) -> None:
    """A dev instance sharing the keyring with a personal one must not meet its mark."""
    event = add(store, "msg-1", "synthetic text one")
    erase_event_body(store, ctx(), event.event_id)  # the fixture's store wrote a mark
    dev_manifest = tmp_path / "dev" / "deletion-manifest.jsonl"
    dev_store = SecretStore(keyring, service_name_for(tmp_path / "dev", RuntimeMode.FIXTURE))

    with pytest.raises(PaError):  # the bug: one shared namespace met the other's mark
        open_deletion_manifest(dev_manifest, SecretStore(keyring))
    fresh = open_deletion_manifest(dev_manifest, dev_store)

    assert fresh.highest_sequence == 0  # nothing recorded yet in its own namespace
    assert not fresh.has_event(OWNER, CONN, "msg-1", "1")
