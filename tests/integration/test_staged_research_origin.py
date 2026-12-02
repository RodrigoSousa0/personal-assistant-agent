"""DR1a-2 part B: `_staged_research_of` reads the shared erasure view instead of its own copy of
migration 037's rule (acceptance items 1, 3 and 6; item 2 is `test_migration_037.py`, which runs
the real `/forget chat` path on the 040 schema).

Every fixture is synthetic.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    Connection,
    ConnectionState,
    LinkOutcome,
    ObligationLinkCommand,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.db.connection import SUPPORTED_SCHEMA_VERSION, connect, schema_version
from pa.db.retention import (
    _staged_research_of,  # pyright: ignore[reportPrivateUsage]
    erase_event_body,
)
from pa.db.staged_research import research_event_ids
from pa.db.store import Store, open_store
from pa.obligations.service import ObligationService
from pa.ops.backup import BackupRecord, restore_backup, sidecar_path
from pa.ops.deletion_manifest import open_deletion_manifest
from pa.ops.secrets import SecretStore
from tests.integration.test_backup_restore import MemoryBackend
from tests.integration.test_migration_029 import _at  # pyright: ignore[reportPrivateUsage]
from tests.integration.test_migration_037 import (
    EVENTS,
    OWNER,
    SHAPES,
    STAMP,  # pyright: ignore[reportPrivateUsage]
)
from tests.integration.test_migration_040 import (
    _build_039,  # pyright: ignore[reportPrivateUsage]
    _event,  # pyright: ignore[reportPrivateUsage]
    _obligation,  # pyright: ignore[reportPrivateUsage]
    _ref,  # pyright: ignore[reportPrivateUsage]
    _seed_lookalikes,  # pyright: ignore[reportPrivateUsage]
    _upgrade,  # pyright: ignore[reportPrivateUsage]
)

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
SYNTHETIC_REVISIONS = 3  # more than one, so the revision range of the research IDs is exercised


@pytest.fixture
def twins(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    """The twin databases of migration 040's tests: one seeded at 039 (every evidence shape and
    look-alike), one a byte-for-byte copy migrated to 040."""
    at_39 = _build_039(tmp_path / "twin39.db")
    _seed_lookalikes(at_39)
    with closing(sqlite3.connect(tmp_path / "twin40.db")) as copy:
        at_39.backup(copy)
    at_40 = connect(tmp_path / "twin40.db")
    _upgrade(at_40)
    yield at_39, at_40
    at_39.close()
    at_40.close()


def _ctx() -> TrustedContext:
    return issue_trusted_context(OwnerId(OWNER), TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def _oracle(conn: sqlite3.Connection, event_id: str, row: sqlite3.Row) -> list[str]:
    """Migration 037's SQL as `_staged_research_of` carried it before DR1a-2, kept here as the
    reference: the inline GLOB rule, read on the database that still has no `origin` column."""
    obligations = conn.execute(
        "SELECT obligation_id, revision FROM obligations WHERE owner_id = ? AND ("
        " (connection_id = ? AND resource_id = ?"
        "  AND NOT (json_array_length(obligations.evidence_json) > 0 AND NOT EXISTS ("
        "   SELECT 1 FROM json_each(obligations.evidence_json) AS owned"
        "   WHERE NOT (coalesce(json_extract(owned.value, '$.provider_id'), '')"
        "    GLOB 'owner_command:task:*'))))"
        " OR EXISTS ("
        "  SELECT 1 FROM json_each(obligations.evidence_json) AS evidence"
        "  WHERE json_extract(evidence.value, '$.source_event_id') = ?))",
        (OWNER, row["connection_id"], row["resource_id"], event_id),
    ).fetchall()
    found: list[str] = []
    for obligation in obligations:
        for revision in range(1, int(obligation["revision"]) + 1):
            _, search_id, read_id = research_event_ids(OWNER, obligation["obligation_id"], revision)
            found.extend((search_id, read_id))
    return found


def _event_row(conn: sqlite3.Connection, event_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM source_events WHERE event_id = ?", (event_id,)).fetchone()
    assert row is not None
    return row


def _obligation_of(research_id: str, candidates: set[str]) -> str:
    """Which obligation a research event ID belongs to, for a readable failure."""
    for obligation_id in sorted(candidates):
        for revision in range(1, SYNTHETIC_REVISIONS + 1):
            if research_id in research_event_ids(OWNER, obligation_id, revision)[1:]:
                return f"{obligation_id}@{revision}"
    return research_id


# --- item 1: retention equivalence --------------------------------------------------------------


@pytest.mark.parametrize("erased_event", sorted(event for event, _ in EVENTS.values()))
def test_staged_research_of_selects_at_040_what_037s_sql_selects_at_039(
    twins: tuple[sqlite3.Connection, sqlite3.Connection], erased_event: str
) -> None:
    at_39, at_40 = twins
    for conn in twins:
        conn.row_factory = sqlite3.Row
        conn.execute("UPDATE obligations SET revision = ?", (SYNTHETIC_REVISIONS,))

    expected = _oracle(at_39, erased_event, _event_row(at_39, erased_event))
    actual = _staged_research_of(
        at_40, _ctx(), EventId(erased_event), _event_row(at_40, erased_event)
    )

    obligations = {s.obligation_id for s in SHAPES}
    assert sorted(actual) == sorted(expected), (
        sorted(_obligation_of(i, obligations) for i in set(actual) - set(expected)),
        sorted(_obligation_of(i, obligations) for i in set(expected) - set(actual)),
    )
    # Not vacuous: every event reaches something (at least the obligation that cites it, or its
    # chat's extracted obligations) across all revisions.
    assert expected


def test_the_owner_task_is_the_one_row_the_chat_clause_leaves_out(
    twins: tuple[sqlite3.Connection, sqlite3.Connection],
) -> None:
    """The oracle comparison above would pass if both sides took everything. Erasing a message of
    the control chat that no obligation cites takes the extracted obligations and never the
    owner's tasks."""
    _, at_40 = twins
    at_40.row_factory = sqlite3.Row
    reached = set(
        _staged_research_of(
            at_40, _ctx(), EventId("evt_chat_erased"), _event_row(at_40, "evt_chat_erased")
        )
    )
    owner_task = set(research_event_ids(OWNER, "obl_owner_task", 1)[1:])
    extracted = set(research_event_ids(OWNER, "obl_chat_message", 1)[1:])
    assert extracted <= reached
    assert not owner_task & reached


# --- item 3: restore of a backup taken at 039 --------------------------------------------------

RESTORE_OWNER = "owner_040_restore"
RESTORE_CONN = "conn_040_restore"
RESTORE_CHAT = "chat_040_restore"
TASK_EVENT = "evt_restore_task"
TASK_PROVIDER = "owner_command:task:restore"
MESSAGE_EVENT = "evt_restore_message"
EXTRACTED_EVENT = "evt_restore_extracted"
LOOKALIKE_EVENT = "evt_restore_lookalike"


class _Install:
    """One synthetic installation, as `test_backup_restore.Env` builds it."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.secrets = SecretStore(MemoryBackend())
        self.db = folder / "pa.db"
        self.manifest_path = folder / "deletion-manifest.jsonl"

    def manifest(self):
        return open_deletion_manifest(self.manifest_path, self.secrets)

    def restore(self, backup: Path) -> None:
        restore_backup(
            backup,
            self.db,
            deletion_manifest_path=self.manifest_path,
            secret_store=self.secrets,
            mode=RuntimeMode.FIXTURE,
            now=NOW + timedelta(seconds=1),  # not the backup's own instant
        )


def _backup_at_039(install: _Install) -> Path:
    """A database file frozen at schema 039 with an owner task, an extracted obligation, a
    look-alike and a mixed obligation of one chat, then copied as a signed backup. `create_backup`
    needs a Store, which would migrate the file; the sidecar is written the way it writes it."""
    folder = install.folder / "backups"
    folder.mkdir()
    source = install.folder / "frozen039.db"
    conn = _at(source, 39)
    try:
        conn.execute("INSERT INTO owners VALUES (?, ?)", (RESTORE_OWNER, STAMP))
        conn.execute(
            "INSERT INTO connections VALUES (?, ?, 'fixture', 'principal', 'active', 1, ?, ?)",
            (RESTORE_CONN, RESTORE_OWNER, STAMP, STAMP),
        )
        for event_id, provider in (
            (TASK_EVENT, TASK_PROVIDER),
            (MESSAGE_EVENT, "owner_command:chat:m1"),
            (EXTRACTED_EVENT, "tg:1"),
            (LOOKALIKE_EVENT, "tg:owner_command:task:aa"),
        ):
            _event(conn, RESTORE_OWNER, RESTORE_CONN, event_id, provider, RESTORE_CHAT)
        evidence = {
            "obl_task": [_ref(TASK_EVENT, TASK_PROVIDER)],
            "obl_extracted": [_ref(EXTRACTED_EVENT, "tg:1")],
            "obl_lookalike": [_ref(LOOKALIKE_EVENT, "tg:owner_command:task:aa")],
            "obl_mixed": [_ref(TASK_EVENT, TASK_PROVIDER), _ref(MESSAGE_EVENT, "tg:1")],
        }
        for n, (obligation_id, refs) in enumerate(evidence.items(), start=1):
            _obligation(conn, RESTORE_OWNER, RESTORE_CONN, obligation_id, RESTORE_CHAT, refs, n)
        conn.commit()
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()
    backup = folder / "20261027T120000000000Z.db"
    shutil.copyfile(source, backup)
    manifest = install.manifest()
    record = BackupRecord(
        schema_version=39,
        instance_id="",
        sha256=hashlib.sha256(backup.read_bytes()).hexdigest(),
        created_at="2026-10-27T12:00:00.000000Z",
        deletion_manifest_sequence=manifest.highest_sequence,
        cursors=(),
    ).signed(manifest)
    sidecar_path(backup).write_text(record.to_json(), encoding="utf-8")
    return backup


def _origins(db: Path) -> dict[str, str]:
    conn = sqlite3.connect(db)
    try:
        return dict(conn.execute("SELECT obligation_id, origin FROM obligations"))
    finally:
        conn.close()


def _titles(store: Store) -> dict[str, str]:
    with store.db.reader() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT obligation_id, title FROM obligations")}


EXPECTED_ORIGINS = {
    "obl_task": "owner",
    "obl_extracted": "source",
    "obl_lookalike": "source",
    "obl_mixed": "source",  # mixed evidence is not the owner's task
}


@pytest.fixture
def backup_at_039(tmp_path: Path) -> Iterator[tuple[_Install, Path]]:
    install = _Install(tmp_path / "install")
    yield install, _backup_at_039(install)


def test_restoring_a_backup_taken_at_039_gives_every_row_its_origin_and_forget_chat_keeps_the_task(
    backup_at_039: tuple[_Install, Path],
) -> None:
    """No live database: `Database(building)` migrates the copy to 040 and the backfill sets each
    row's origin; the chat erasure afterwards redacts the source rows and keeps the owner's."""
    install, backup = backup_at_039
    assert not install.db.exists()

    install.restore(backup)

    assert _origins(install.db) == EXPECTED_ORIGINS
    with open_store(install.db, now=NOW, deletion_manifest=install.manifest()) as store:
        owner = issue_trusted_context(
            OwnerId(RESTORE_OWNER), TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE
        )
        with store.db.reader() as conn:
            assert schema_version(conn) == SUPPORTED_SCHEMA_VERSION
        # A chat message is erased: the chat-wide clause redacts the source rows of the chat and
        # skips the owner's task, which the erased message does not cite.
        erase_event_body(store, owner, EventId(MESSAGE_EVENT))
        titles = _titles(store)
    assert titles["obl_task"] != "Source erased"
    assert titles["obl_extracted"] == "Source erased"
    assert titles["obl_lookalike"] == "Source erased"
    assert titles["obl_mixed"] == "Source erased"


def test_a_restore_over_a_live_database_already_at_040_keeps_the_same_origins(
    backup_at_039: tuple[_Install, Path],
) -> None:
    install, backup = backup_at_039
    with open_store(install.db, now=NOW, deletion_manifest=install.manifest()) as live:
        assert live is not None  # a fresh live database at the current schema (040)

    install.restore(backup)

    assert _origins(install.db) == EXPECTED_ORIGINS


def test_a_live_database_at_039_gives_the_restart_refusal(
    backup_at_039: tuple[_Install, Path],
) -> None:
    from pa.core.results import PaError

    install, backup = backup_at_039
    conn = _at(install.db, 39)
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.close()
    with pytest.raises(PaError) as refused:
        install.restore(backup)
    assert refused.value.owner_visible
    assert not install.db.with_name(install.db.name + ".restoring").exists()
    assert _origins_absent(install.db)


def _origins_absent(db: Path) -> bool:
    """The refusal left the live file at 039: no `origin` column was added to it."""
    conn = sqlite3.connect(db)
    try:
        return "origin" not in {r[1] for r in conn.execute("PRAGMA table_info(obligations)")}
    finally:
        conn.close()


# --- item 6: duplicate delivery -----------------------------------------------------------------

DUP_OWNER = OwnerId("owner_dup")
DUP_T0 = datetime(2026, 10, 24, 17, 2, tzinfo=UTC)


def _dup_ctx() -> TrustedContext:
    return issue_trusted_context(DUP_OWNER, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


class _Recording:
    """The real service behind the triage job, remembering what the job asked it to do."""

    def __init__(self, service: ObligationService) -> None:
        self.service = service
        self.commands: list[ObligationLinkCommand] = []
        self.results: list[LinkOutcome] = []

    def create_or_link(self, ctx: TrustedContext, command: ObligationLinkCommand):
        self.commands.append(command)
        result = self.service.create_or_link(ctx, command)
        self.results.append(result.outcome)
        return result


@pytest.fixture
def dup_store(tmp_path: Path) -> Iterator[Store]:
    with open_store(tmp_path / "dup.db") as opened:
        opened.connections.register_connection(
            _dup_ctx(),
            Connection(
                owner_id=DUP_OWNER,
                connection_id=ConnectionId(f"conn_{DUP_OWNER}"),
                provider="fixture",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            DUP_T0,
        )
        yield opened


def _table_counts(store: Store) -> dict[str, int]:
    with store.db.reader() as conn:
        return {
            t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608 - fixed names
            for t in ("obligations", "obligation_events", "obligation_links", "jobs", "runs")
        }


@pytest.mark.anyio
async def test_the_same_triage_window_processed_twice_creates_and_cancels_nothing(
    dup_store: Store,
) -> None:
    """The command is recomputed from the stored model answer by `derive_command` and never
    stored: the job's second pass over the same window hands the service the same command, the
    service answers UNCHANGED and no row changes. A fresh job over the finished window makes no
    model call."""
    from tests.integration import test_triage_job as triage

    window = triage.add(dup_store, "Sim Natal", handle="owner_handle", owner=DUP_OWNER)
    linker = _Recording(ObligationService(dup_store))
    clock = VirtualClock(DUP_T0 + timedelta(hours=1))

    async def run() -> int:
        async def respond(messages: object, info: object):
            from pydantic_ai.messages import ModelResponse, TextPart
            from pydantic_ai.usage import RequestUsage

            calls.append(1)
            return ModelResponse(
                parts=[TextPart(triage.answer())],
                usage=RequestUsage(input_tokens=400, output_tokens=70),
            )

        from pydantic_ai.models.function import FunctionModel

        calls: list[int] = []
        await triage.process_triage_jobs(
            _dup_ctx(),
            dup_store,
            FunctionModel(
                respond,
                model_name="synthetic-triage",
                profile={"supports_thinking": True, "supports_json_schema_output": True},
            ),
            linker,
            frozenset({"owner_handle"}),
            clock,
            "triage_worker",
            timedelta(minutes=5),
        )
        return len(calls)

    assert window is not None
    assert await run() == 1
    assert linker.results == [LinkOutcome.CREATED]
    first_command = linker.commands[0]
    after_first = _table_counts(dup_store)
    assert after_first["obligations"] == 1

    # The same window again, as a duplicate delivery of its command would present it.
    again = linker.service.create_or_link(_dup_ctx(), first_command)
    assert again.outcome is LinkOutcome.UNCHANGED
    assert _table_counts(dup_store) == after_first
    # A second pass of the worker finds no job for the window and asks the model nothing.
    assert await run() == 0
    assert _table_counts(dup_store) == after_first
    assert linker.results == [LinkOutcome.CREATED]
