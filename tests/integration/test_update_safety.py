"""DR1c (finding F8): no schema upgrade under a running John AI, and a backup before every one.

Real databases in `tmp_path`, a dict-backed fake keyring and real subprocesses where the point is
"another process". A database "at version 35" is a current one whose last `schema_version` row was
deleted: migration 036 is data only, so re-running it is the real upgrade step. Nothing touches
the Credential Manager, the runtime data folder or the network.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.channel import commands
from pa.core.ids import EventId
from pa.core.models import RuntimeMode
from pa.core.results import ErrorCategory, PaError
from pa.db import connection as connection_module
from pa.db.connection import (
    SUPPORTED_SCHEMA_VERSION,
    UPDATE_BACKUP_TEXT,
    UPDATE_RESTART_TEXT,
    Database,
    connect,
    load_migrations,
    migrate,
)
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.ops import backup as backup_module
from pa.ops.backup import (
    backup_before_upgrade,
    create_backup,
    list_backups,
    sidecar_path,
    verify_backup,
)
from pa.ops.config import Settings
from pa.ops.engine import has_wal_reset_fix, version_tuple
from pa.ops.paths import InstanceBusy
from pa.ops.runtime import RuntimeParts, open_runtime_store
from pa.ops.sources import SourceRegistry
from tests.integration.d6_support import build_world, ctx
from tests.integration.schema_support import downgrade_newest
from tests.integration.test_backup_restore import Env, scalar

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[2]
OLD = SUPPORTED_SCHEMA_VERSION - 1  # the version before the newest migration

RESTART_EN = (
    "John AI was updated. If John AI is running, close it (or sign out of Windows and back in). "
    "Then start it with `john run`; it backs up your data before it finishes the update."
)
BACKUP_EN = (
    "John AI could not back up your data before updating it, so nothing was changed. Run "
    "`john doctor`."
)

HOLDER = """
import sys
from pathlib import Path
from pa.db.connection import connect
from pa.ops.backup import instance_lock

path = Path(sys.argv[1])
with instance_lock(path):
    print("locked", flush=True)
    for _ in sys.stdin:
        conn = connect(path, read_only=True)
        try:
            print(conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0], flush=True)
        finally:
            conn.close()
"""

# On an engine older than the supported one (Ubuntu's 3.45.1), erasing an event body leaves the
# backup's FTS5 index failing `PRAGMA integrity_check`, so the verifier refuses the backup. The
# supported build (3.53.1, Windows and uv's Python) passes; `john doctor` already warns that an
# older engine is for synthetic data only.
SUPPORTED_ENGINE = pytest.mark.skipif(
    not has_wal_reset_fix(version_tuple(sqlite3.sqlite_version)),
    reason="FTS5 index after erasure needs the supported SQLite (3.53.1)",
)


STARTER = """
import sys, time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from pa.core.models import RuntimeMode
from pa.ops.config import Settings
from pa.ops.runtime import RuntimeParts, open_runtime_store
from pa.ops.secrets import SecretStore
from pa.ops.sources import SourceRegistry

class Backend:
    viable = True
    def __init__(self):
        self.items = {}
    def get_password(self, service, username):
        return self.items.get((service, username))
    def set_password(self, service, username, password):
        self.items[(service, username)] = password
    def delete_password(self, service, username):
        self.items.pop((service, username), None)

data, name = Path(sys.argv[1]), sys.argv[2]
settings = Settings(_env_file=None, mode=RuntimeMode.FIXTURE, data_dir=data)
parts = RuntimeParts(registry=SourceRegistry(settings), secrets=SecretStore(Backend()))
(data / (name + ".ready")).write_text("1")
while not (data / "go").exists():
    time.sleep(0.01)
with ExitStack() as stack:
    try:
        open_runtime_store(settings, parts, data / "pa.db", stack, datetime.now(UTC))
    except Exception as exc:
        (data / (name + ".result")).write_text(type(exc).__name__ + ": " + str(exc)[:300])
    else:
        (data / (name + ".result")).write_text("opened")
        while not (data / "release").exists():
            time.sleep(0.01)
"""


# --- fixtures and helpers -----------------------------------------------------------------------


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "absent"


def files_of(db: Path) -> tuple[str, str]:
    return sha(db), sha(db.with_name(db.name + "-wal"))


def settings_of(env: Env) -> Settings:
    return Settings(_env_file=None, mode=RuntimeMode.FIXTURE, data_dir=env.data)  # pyright: ignore[reportCallIssue] - _env_file is a runtime-only pydantic-settings argument


def parts_of(env: Env) -> RuntimeParts:
    return RuntimeParts(registry=SourceRegistry(settings_of(env)), secrets=env.secrets)


def runtime_open(env: Env, stack: ExitStack, now: datetime = NOW) -> tuple[Store, object, bool]:
    return open_runtime_store(settings_of(env), parts_of(env), env.db, stack, now)


def versions(db: Path) -> list[int]:
    with closing(sqlite3.connect(db)) as conn:
        return [r[0] for r in conn.execute("SELECT version FROM schema_version ORDER BY version")]


def table_counts(db: Path, tables: tuple[str, ...]) -> dict[str, int]:
    return {t: scalar(db, f"SELECT COUNT(*) FROM {t}") for t in tables}  # noqa: S608 - fixed names


COUNTED = ("connections", "source_events", "source_bodies")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path / "install")


HELD: dict[Path, sqlite3.Connection] = {}


def release_holder(env: Env) -> None:
    """Close the connection that keeps the -wal in place (Windows cannot replace an open file)."""
    held = HELD.pop(env.db, None)
    if held is not None:
        held.close()


@pytest.fixture
def pending(env: Env) -> Iterator[Env]:
    """A populated installation one migration behind (OLD), with commits still in its -wal.

    The held connection keeps the -wal in place (a last close would checkpoint it), so a test
    can prove a refused upgrade left both files byte for byte as they were."""
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:  # a non-empty deletion manifest, so its sequence means something
        erase_event_body(store, ctx(), EventId("evt_1"))
    holder = sqlite3.connect(env.db, isolation_level=None)
    holder.execute("PRAGMA wal_autocheckpoint = 0")
    downgrade_newest(holder)
    assert env.db.with_name(env.db.name + "-wal").stat().st_size > 0
    assert versions(env.db)[-1] == OLD
    HELD[env.db] = holder
    yield env
    release_holder(env)


@pytest.fixture
def plain_pending(env: Env) -> Iterator[Env]:
    """Version 35 with an empty deletion manifest: another process, with a key of its own, can
    open it (the manifest is only read once a key has to match existing lines)."""
    open_store(env.db).close()
    holder = sqlite3.connect(env.db, isolation_level=None)
    downgrade_newest(holder)
    yield env
    holder.close()


class Holder:
    """Another real process holding the instance lock of `db` (and reading it from there)."""

    def __init__(self, db: Path) -> None:
        self.process = subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script
            [sys.executable, "-c", HOLDER, str(db)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            cwd=REPO,
        )
        assert self.process.stdout is not None
        assert self.process.stdout.readline().strip() == "locked"

    def version(self) -> int:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write("ping\n")
        self.process.stdin.flush()
        return int(self.process.stdout.readline())

    def close(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        self.process.wait(timeout=30)


@pytest.fixture
def lock_spy(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    original = backup_module.instance_lock

    def spy(db_path: Path) -> object:
        calls.append(db_path)
        return original(db_path)

    for module in list(sys.modules.values()):
        if module is not None and vars(module).get("instance_lock") is original:
            monkeypatch.setattr(module, "instance_lock", spy)
    return calls


def assert_restart_refusal(caught: pytest.ExceptionInfo[PaError]) -> None:
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert caught.value.failure.message == RESTART_EN
    assert caught.value.owner_visible is True


def assert_backup_refusal(caught: pytest.ExceptionInfo[PaError]) -> None:
    assert caught.value.category is ErrorCategory.SOURCE_UNAVAILABLE
    assert caught.value.failure.message == BACKUP_EN
    assert caught.value.owner_visible is True


# --- 1, 2: a pending upgrade is refused by every opener except open_runtime_store ----------------


def test_open_store_refuses_a_pending_upgrade_while_another_process_holds_the_lock(
    pending: Env,
) -> None:
    holder = Holder(pending.db)
    try:
        assert holder.version() == OLD
        before = files_of(pending.db)

        with pytest.raises(PaError) as caught:
            open_store(pending.db, now=NOW, deletion_manifest=pending.manifest())

        assert_restart_refusal(caught)
        assert versions(pending.db)[-1] == OLD
        assert files_of(pending.db) == before
        assert not pending.backups.exists() or not list(pending.backups.iterdir())
        assert holder.version() == OLD  # the running copy's readers were never disturbed
    finally:
        holder.close()


def test_open_store_still_refuses_with_no_holder_only_the_runtime_store_upgrades(
    pending: Env,
) -> None:
    with pytest.raises(PaError) as caught:
        open_store(pending.db)
    assert_restart_refusal(caught)
    assert versions(pending.db)[-1] == OLD

    with ExitStack() as stack:
        runtime_open(pending, stack)
    assert versions(pending.db)[-1] == SUPPORTED_SCHEMA_VERSION


# --- 3, 4: the upgrade takes a restorable backup first ------------------------------------------


@SUPPORTED_ENGINE
def test_the_runtime_store_backs_up_first_then_migrates_and_logs_only_the_versions(
    pending: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[list[Path]] = []
    real = connection_module.migrate

    def watch(conn: sqlite3.Connection) -> None:
        seen.append(list_backups(pending.backups))
        real(conn)

    monkeypatch.setattr(connection_module, "migrate", watch)
    caplog.set_level(logging.INFO)

    with ExitStack() as stack:
        runtime_open(pending, stack)

    (taken,) = seen[0]  # a backup file existed at the moment the migration began
    assert taken.name.endswith("Z.db") and sidecar_path(taken).is_file()
    assert verify_backup(taken, deletion_manifest=pending.manifest()).record.schema_version == OLD
    assert scalar(taken, "SELECT MAX(version) FROM schema_version") == OLD
    assert versions(pending.db)[-1] == SUPPORTED_SCHEMA_VERSION
    lines = [r.getMessage() for r in caplog.records if "upgrade" in r.getMessage()]
    assert len(lines) == 1
    assert str(OLD) in lines[0] and str(SUPPORTED_SCHEMA_VERSION) in lines[0]
    assert str(pending.data) not in lines[0] and "evt_" not in lines[0]


@SUPPORTED_ENGINE
def test_that_backup_restores_with_the_same_rows_and_reopening_migrates_once(pending: Env) -> None:
    rows_before = table_counts(pending.db, COUNTED)
    assert all(rows_before.values()), rows_before
    with ExitStack() as stack:
        runtime_open(pending, stack)
    (taken,) = list_backups(pending.backups)
    record = verify_backup(taken, deletion_manifest=pending.manifest()).record
    live_sequence = pending.manifest().highest_sequence
    assert 0 < record.deletion_manifest_sequence <= live_sequence

    release_holder(pending)
    result = pending.restore(taken, now=NOW + timedelta(minutes=1))

    assert result.backup_instance_id == record.instance_id
    assert table_counts(pending.db, COUNTED) == rows_before
    # The building copy migrates as before (item 11), so the installed file is current and its
    # version rows are one per version, never two.
    assert versions(pending.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    with ExitStack() as stack:
        runtime_open(pending, stack, NOW + timedelta(minutes=2))
    assert versions(pending.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))


# --- 5: a failed backup changes nothing ---------------------------------------------------------


def _refused_without_a_change(env: Env, caught: pytest.ExceptionInfo[PaError]) -> None:
    assert_backup_refusal(caught)
    assert versions(env.db)[-1] == OLD


def test_a_backup_folder_that_cannot_be_made_stops_the_upgrade_and_changes_nothing(
    pending: Env,
) -> None:
    pending.backups.write_text("not a folder", encoding="utf-8")  # mkdir cannot succeed
    before = files_of(pending.db)
    with ExitStack() as stack, pytest.raises(PaError) as caught:
        runtime_open(pending, stack)
    _refused_without_a_change(pending, caught)
    assert files_of(pending.db) == before


def test_a_timestamp_collision_stops_the_upgrade_and_changes_nothing(pending: Env) -> None:
    pending.backups.mkdir()
    (pending.backups / f"{backup_module._stamp(NOW)}.db").write_bytes(b"earlier")  # pyright: ignore[reportPrivateUsage]
    before = files_of(pending.db)
    with ExitStack() as stack, pytest.raises(PaError) as caught:
        runtime_open(pending, stack)
    _refused_without_a_change(pending, caught)
    assert files_of(pending.db) == before


def test_a_backup_folder_inside_the_repository_is_refused_with_the_backup_sentence(
    pending: Env,
) -> None:
    db = Database(pending.db, migrate=False)
    store = Store(db, pending.manifest())
    before = files_of(pending.db)
    try:
        with pytest.raises(PaError) as caught:
            backup_before_upgrade(store, REPO / "dr1c-backups-never-made", now=NOW, keep=7)
    finally:
        store.close()
    _refused_without_a_change(pending, caught)
    assert files_of(pending.db) == before
    assert not (REPO / "dr1c-backups-never-made").exists()


def test_a_store_without_its_manifest_cannot_take_the_upgrade_backup(pending: Env) -> None:
    db = Database(pending.db, migrate=False)
    store = Store(db)  # no deletion manifest
    before = files_of(pending.db)
    try:
        with pytest.raises(PaError) as caught:
            backup_before_upgrade(store, pending.backups, now=NOW, keep=7)
    finally:
        store.close()
    _refused_without_a_change(pending, caught)
    assert files_of(pending.db) == before


# --- 6, 7, 8: nothing pending ------------------------------------------------------------------


def test_a_new_empty_database_is_migrated_by_both_openers_with_no_backup(env: Env) -> None:
    open_store(env.db).close()
    assert versions(env.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))

    other = Env(env.data / "other")
    other.db.parent.mkdir(parents=True, exist_ok=True)
    other.db.write_bytes(b"")  # an empty file is new, not pending
    with ExitStack() as stack:
        runtime_open(other, stack)
    assert versions(other.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    assert not env.backups.exists() and not other.backups.exists()


def test_a_current_database_opens_beside_a_holder_with_no_lock_call_and_no_backup(
    env: Env, lock_spy: list[Path]
) -> None:
    open_store(env.db).close()
    holder = Holder(env.db)
    try:
        before = files_of(env.db)
        store = open_store(env.db, now=NOW, deletion_manifest=env.manifest())
        store.close()
        # The database a `john status`, session, program or Telegram opener reads is this one.
        as_reader = Database(env.db, migrate=False)
        try:
            assert as_reader.pending is None
            with as_reader.reader() as conn:
                assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == (
                    SUPPORTED_SCHEMA_VERSION
                )
        finally:
            as_reader.close()
        assert holder.version() == SUPPORTED_SCHEMA_VERSION
        assert lock_spy == []
        assert not env.backups.exists()
        assert sha(env.db) == before[0]
    finally:
        holder.close()


def test_a_newer_database_is_refused_as_before_with_no_lock_and_no_backup(
    env: Env, lock_spy: list[Path]
) -> None:
    open_store(env.db).close()
    with closing(sqlite3.connect(env.db)) as conn:
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
            (SUPPORTED_SCHEMA_VERSION + 1, "2026-11-18T09:00:00.000000Z"),
        )
        conn.commit()
    with pytest.raises(PaError, match="newer than this code supports") as caught:
        open_store(env.db)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert lock_spy == []
    with ExitStack() as stack, pytest.raises(PaError, match="newer than this code") as caught:
        runtime_open(env, stack)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert not env.backups.exists()


# --- 9: two starts at once ---------------------------------------------------------------------


def test_two_john_run_starts_at_once_exactly_one_backs_up_and_migrates(plain_pending: Env) -> None:
    pending = plain_pending
    pending.data.mkdir(parents=True, exist_ok=True)
    names = ("first", "second")
    processes = [
        subprocess.Popen(  # noqa: S603 - this interpreter, a fixed script
            [sys.executable, "-c", STARTER, str(pending.data), name], cwd=REPO
        )
        for name in names
    ]
    try:
        deadline = time.monotonic() + 60
        while not all((pending.data / f"{n}.ready").exists() for n in names):
            assert time.monotonic() < deadline, "a starter never got ready"
            time.sleep(0.05)
        (pending.data / "go").write_text("1")  # the barrier: both leave together
        while not all((pending.data / f"{n}.result").exists() for n in names):
            assert time.monotonic() < deadline, "a starter never finished"
            time.sleep(0.05)
        results = sorted((pending.data / f"{n}.result").read_text() for n in names)
        (pending.data / "release").write_text("1")
        for process in processes:
            process.wait(timeout=60)
    finally:
        (pending.data / "release").write_text("1")
        for process in processes:
            if process.poll() is None:
                process.kill()

    assert [r.split(":")[0] for r in results] == [InstanceBusy.__name__, "opened"], results
    assert versions(pending.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    (taken,) = list_backups(pending.backups)
    assert scalar(taken, "SELECT MAX(version) FROM schema_version") == OLD


# --- 10: a migration that raises -----------------------------------------------------------------


def test_a_migration_that_raises_rolls_back_keeps_the_backup_and_a_retry_succeeds(
    pending: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = load_migrations()
    broken = (
        *real[:-1],
        type(real[-1])(
            real[-1].version,
            real[-1].name,
            "PRAGMA legacy_alter_table = ON;\nCREATE TABLE dr1c_probe (x);\n"
            "INSERT INTO no_such_table VALUES (1);\n",
        ),
    )
    with monkeypatch.context() as patch:
        patch.setattr(connection_module, "load_migrations", lambda: broken)
        with ExitStack() as stack, pytest.raises(sqlite3.Error):
            runtime_open(pending, stack)
        probe = connect(pending.db)
        try:
            with pytest.raises(sqlite3.Error):
                migrate(probe)
            assert probe.execute("PRAGMA legacy_alter_table").fetchone()[0] == 0
        finally:
            probe.close()
    assert versions(pending.db)[-1] == OLD
    assert scalar(pending.db, "SELECT COUNT(*) FROM sqlite_master WHERE name='dr1c_probe'") == 0
    assert len(list_backups(pending.backups)) == 1

    with ExitStack() as stack:
        runtime_open(pending, stack, NOW + timedelta(seconds=5))

    assert versions(pending.db) == list(range(1, SUPPORTED_SCHEMA_VERSION + 1))
    # The retry finds the first attempt's backup still a copy of this exact state, so it adds none.
    assert len(list_backups(pending.backups)) == 1


def _broken_last_migration() -> tuple[object, ...]:
    real = load_migrations()
    return (
        *real[:-1],
        type(real[-1])(
            real[-1].version,
            real[-1].name,
            "INSERT INTO no_such_table VALUES (1);\n",
        ),
    )


def test_a_crash_looping_start_makes_one_pre_upgrade_backup_and_keeps_the_older_ones(
    pending: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    older: list[Path] = []
    db = Database(pending.db, migrate=False)
    store = Store(db, pending.manifest())
    try:
        for days in range(6, 0, -1):  # six daily backups, the oldest first
            older.append(create_backup(store, pending.backups, now=NOW - timedelta(days=days)).path)
    finally:
        store.close()
    # The state moves on, so the older backups no longer cover it. A raw write, not today's code:
    # the database is one migration behind, and current code must never run against it (DR1c).
    with closing(sqlite3.connect(pending.db)) as conn:
        conn.execute("UPDATE source_events SET observed_at = observed_at WHERE event_id = 'evt_2'")
        conn.commit()
    broken = _broken_last_migration()
    monkeypatch.setattr(connection_module, "load_migrations", lambda: broken)

    for attempt in range(2):
        with ExitStack() as stack, pytest.raises(sqlite3.Error):
            runtime_open(pending, stack, NOW + timedelta(seconds=attempt))

    found = list_backups(pending.backups)
    assert len(found) == 7  # six older plus exactly one pre-upgrade backup, not eight
    assert all(path in found for path in older)
    assert versions(pending.db)[-1] == OLD


# --- 11: restore -------------------------------------------------------------------------------


@SUPPORTED_ENGINE
def test_restore_migrates_its_building_copy_but_never_the_live_file(env: Env) -> None:
    world = build_world(env.data)
    world.store.close()
    with env.open() as store:
        erase_event_body(store, ctx(), EventId("evt_1"))
        current = create_backup(store, env.backups, now=NOW).path
    holder = sqlite3.connect(env.db, isolation_level=None)
    holder.execute("PRAGMA wal_autocheckpoint = 0")
    downgrade_newest(holder)
    try:
        before = files_of(env.db)
        with pytest.raises(PaError) as caught:
            env.restore(current, now=NOW + timedelta(minutes=1))
        assert_restart_refusal(caught)
        assert files_of(env.db) == before  # the live file was not migrated, nor replaced
        assert not list(env.data.glob("*.restoring*"))
    finally:
        holder.close()


# --- 13: the sentences ----------------------------------------------------------------------------


def test_both_sentences_are_fixed_english_text_naming_no_path_or_account() -> None:
    assert UPDATE_RESTART_TEXT == RESTART_EN
    assert UPDATE_BACKUP_TEXT == BACKUP_EN
    for text in (RESTART_EN, BACKUP_EN):
        assert not any(mark in text for mark in ("\\", ":/", "C:", "@", ".db", "AppData"))
    assert {RESTART_EN, BACKUP_EN} <= commands.OWNER_SENTENCES


def test_an_unreadable_newest_sidecar_does_not_block_the_upgrade_backup(env: Env) -> None:
    with env.open() as store:
        first = create_backup(store, env.backups, now=NOW)
        sidecar_path(first.path).write_text('{"format_version": 3}', encoding="utf-8")
        taken = backup_before_upgrade(store, env.backups, now=NOW + timedelta(hours=1))
    assert taken is not None
    assert len(list_backups(env.backups)) == 2
