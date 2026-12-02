"""Seeded simulation of sync, publication, quarantine and retraction (T1).

Two parts. A scripted fake chat provider keeps a ground truth (an append-only change log) and a
crash-injecting writer simulates process death at a transaction boundary. `Sim` drives the real
`SyncRunner`, repositories and erasure paths through a list of `Step`s, checks the invariants
after every step, and checks the liveness ones once the faults are cleared (`settle`).

The oracle is state-level and independent of the code under test: it compares the database with
the provider's log and with the owner's own actions (what was erased, which sender deleted), and
it never re-implements the publication loop. Every `Step` carries its parameters, so a step list
can be shrunk (`ddmin`) and replayed without the random generator.

Synthetic data only. Texts carry a unique token (`zq00042`) so an absence assertion is evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import shutil
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.connectors.sync import SYNC_STAGING_MAX_AGE, SyncRunner
from pa.core.canonical import content_hash, payload_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    CursorExpired,
    EventKind,
    ProviderPage,
    PublishReceipt,
    QuarantineReason,
    RejectedItem,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.connection import Database, connect
from pa.db.retention import erase_event_body
from pa.db.store import Store, open_store
from pa.db.writer import Writer
from pa.memory.chunk_index import ChunkIndex
from pa.ops.deletion_manifest import DeletionManifest
from pa.ops.recovery import instance_file

OWNER = OwnerId("owner_sim")
CONN = ConnectionId("conn_sim")
PRINCIPAL = "principal_sim"
T0 = datetime(2026, 10, 26, 8, tzinfo=UTC)
PAGE_SIZE = 3
OBJECTS = tuple(f"o{n}" for n in range(8))
MANIFEST_KEY = bytes.fromhex("1f" * 32)
FINGERPRINT = payload_hash({"provider": "sim_chat", "query": "sim"})

# Authors. "owner" objects are written from the owner's own account: their author is the
# connection principal, whatever handle form the bridge reports for the sender.
AUTHOR_KINDS: dict[str, tuple[str, bool]] = {
    "alice": ("alice", False),
    "bob": ("bob", False),
    "owner": ("owner_lid", True),
}
ALLOWED_FAILURES = frozenset(
    {
        ErrorCategory.SOURCE_UNAVAILABLE,
        ErrorCategory.RATE_LIMITED,
        ErrorCategory.INVALID_INPUT,
        ErrorCategory.PERMISSION_DENIED,
        ErrorCategory.STALE_REVISION,
    }
)
# Mirrors `pa.db.sync`: the breaker thresholds are a documented product rule, restated here so a
# change to them is a deliberate edit to the test as well.
BREAKER_MAX = 50
BREAKER_MIN = 5

Ident = tuple[str, str]


class InvariantViolation(AssertionError):
    """An invariant failed; the message names it (I1..I9) and the step that exposed it."""


class ProcessDied(BaseException):
    """The simulated process death. A BaseException so no `except Exception` in the code under
    test can swallow it, as nothing swallows a real kill."""


# --- ground truth ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Entry:
    """One change the provider reports. `idx` is its position in the log (the cursor space)."""

    idx: int
    obj: str
    rev: str
    kind: str  # message | edit | delete | rejected
    text: str
    author: str
    from_me: bool
    tag: str  # normal | poison | readd | rejected

    @property
    def ident(self) -> Ident:
        return (self.obj, self.rev)

    @property
    def token(self) -> str:
        return self.text.split(" ", 1)[0]


@dataclass(frozen=True, slots=True)
class Step:
    """One simulation step. All parameters are explicit, so a step list replays without the
    generator and a step that names a missing object is a no-op (what keeps shrinking sound)."""

    kind: str
    obj: str = ""
    arg: str = ""
    n: int = 0

    def label(self) -> str:
        parts = [self.kind, *(p for p in (self.obj, self.arg) if p)]
        if self.n:
            parts.append(str(self.n))
        return ":".join(parts)


def format_steps(steps: Sequence[Step]) -> str:
    return "\n".join(f"  {i:2d}. {step.label()}" for i, step in enumerate(steps))


def steps_digest(steps: Sequence[Step]) -> str:
    """Stable fingerprint of a step list, for the cross-platform determinism test."""
    return hashlib.sha256("|".join(step.label() for step in steps).encode()).hexdigest()[:16]


def _staged(entry: Entry, batch: SyncBatch) -> StagedEvent:
    event = SourceEvent(
        event_id=EventId(f"evt_{entry.idx:05d}"),
        owner_id=batch.owner_id,
        connection_id=batch.connection_id,
        connection_generation=batch.connection_generation,
        provider_id=entry.obj,
        revision=entry.rev,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind(entry.kind),
        provider_principal=PRINCIPAL,
        resource_id=f"thread_{entry.obj}",
        author_handle=entry.author,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.INSTANT,
            provenance=AnchorProvenance.CONVENTION,
            at=T0,
            zone="Europe/Brussels",
        ),
        observed_at=T0 + timedelta(seconds=entry.idx),
        content_hash=content_hash(entry.text),
        from_me=entry.from_me,
    )
    return StagedEvent(event=event, body=entry.text)


class SimProvider:
    """A `SourceAdapter` over an append-only log. The cursor token is a log position; the page
    token carries the position and the snapshot size, so a resumed or re-fetched page is the same
    page and entries appended mid-batch wait for the next batch."""

    provider = "sim_chat"

    def __init__(self, page_size: int = PAGE_SIZE) -> None:
        self.log: list[Entry] = []
        self.page_size = page_size
        self.epoch = 0  # a token from an older epoch is one the provider no longer accepts
        self.faults: list[tuple[int, str]] = []  # (fetches to let through first, fault)
        self.modes: list[str] = []
        self.hook: Callable[[int], None] | None = None
        self.fetches = 0

    def query_fingerprint(self) -> str:
        return FINGERPRINT

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        self.fetches += 1
        if self.hook is not None:
            self.hook(self.fetches)
        if self.faults:
            skip, kind = self.faults[0]
            if skip <= 0:
                self.faults.pop(0)
                _raise_fault(kind)
            self.faults[0] = (skip - 1, kind)
        if token is not None and token_epoch(token) < self.epoch:
            return CursorExpired(provider_status=410)
        if page is None:
            pos, snap = (0 if token is None else position(token)), len(self.log)
        else:
            first, second = page.split(":")
            pos, snap = int(first), int(second)
        end = min(pos + self.page_size, snap)
        entries = self.log[pos:end]
        mode = self.modes.pop(0) if self.modes else ""
        if mode == "overlap":  # the previous page comes again with this one
            entries = self.log[max(0, pos - self.page_size) : end]
        elif mode == "reverse":
            entries = entries[::-1]
        elif mode == "rotate":  # the oldest change of the page arrives last
            entries = entries[1:] + entries[:1]
        items = tuple(_staged(e, batch) for e in entries if e.kind != "rejected")
        rejected = tuple(
            RejectedItem(provider_id=e.obj, revision=e.rev, reason=QuarantineReason.INVALID_ITEM)
            for e in entries
            if e.kind == "rejected"
        )
        if end >= snap:
            return ProviderPage(items=items, rejected=rejected, final_token=f"{snap}e{self.epoch}")
        return ProviderPage(items=items, rejected=rejected, next_page=f"{end}:{snap}")


def position(token: str) -> int:
    """The log position a cursor token stands for (tokens are `<position>e<epoch>`)."""
    return int(token.split("e")[0])


def token_epoch(token: str) -> int:
    return int(token.split("e")[1])


def _raise_fault(kind: str) -> None:
    if kind == "unavailable":
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "provider is down")
    if kind == "rate_limited":
        raise PaError(ErrorCategory.RATE_LIMITED, "slow down")
    if kind == "invalid":
        raise PaError(ErrorCategory.INVALID_INPUT, "provider refused the request")
    if kind == "permission":
        raise PaError(ErrorCategory.PERMISSION_DENIED, "provider revoked access")
    raise RuntimeError("connection reset by peer")  # an untyped failure: a dropped page


FAULTS = ("unavailable", "rate_limited", "invalid", "permission", "exception")


# --- crash injection --------------------------------------------------------------------------


class CrashingWriter(Writer):
    """A writer whose Nth transaction from `arm` dies: before its commit (the transaction is
    rolled back, as if the process was killed mid-write) or right after it (committed, but the
    caller never sees the result). Wrapped around the open store's own connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__(conn)
        self.transactions = 0
        self._target: int | None = None
        self._before_commit = True

    def arm(self, after: int, *, before_commit: bool) -> None:
        self._target = self.transactions + max(after, 1)
        self._before_commit = before_commit

    def disarm(self) -> None:
        self._target = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.transactions += 1
        fire = self._target == self.transactions
        with super().transaction() as conn:
            yield conn
            if fire and self._before_commit:
                self._target = None
                raise ProcessDied("died before the commit")
        if fire:
            self._target = None
            raise ProcessDied("died after the commit")


def open_sim_store(path: Path, manifest: DeletionManifest) -> Store:
    """The production open (migrations, identity, manifest reconcile), then the crash writer.

    `synchronous = OFF` on the writer's connection: the crash is simulated in process, so fsync
    adds nothing the test could observe and only makes the run slower on a CI disk."""
    store = open_store(path, deletion_manifest=manifest)
    conn: sqlite3.Connection = store.db.writer._conn  # the connection the repositories share
    conn.execute("PRAGMA synchronous = OFF")
    store.db.writer = CrashingWriter(conn)
    return store


@contextmanager
def shared_reader_connections() -> Iterator[None]:
    """For the length of the block, every `Database.reader()` yields one read-only connection per
    database (opened by the production `connect`) instead of a new one per call.

    SQLite re-parses the schema, a hundred tables, triggers and FTS tables, on every new
    connection, about 6 ms; with hundreds of reads per seed that was most of the run time. The SQL,
    the `query_only` setting and the autocommit snapshots are the same; only the open cost goes.
    The connection is closed with the database."""
    real_close = Database.close

    @contextmanager
    def reader(self: Database) -> Iterator[sqlite3.Connection]:
        shared: sqlite3.Connection | None = self.__dict__.get("_sim_reader")
        if shared is None:
            shared = self.__dict__["_sim_reader"] = connect(self.path, read_only=True)
        yield shared

    def close(self: Database) -> None:
        shared: sqlite3.Connection | None = self.__dict__.pop("_sim_reader", None)
        if shared is not None:
            shared.close()
        real_close(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Database, "reader", reader)
        patch.setattr(Database, "close", close)
        yield


def sim_ctx() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE)


def build_template(path: Path) -> None:
    """A migrated database with the owner and one active connection, copied for every run
    (applying nineteen migrations per seed would dominate the run time)."""
    with open_store(path) as store:
        store.connections.register_connection(
            sim_ctx(),
            Connection(
                connection_id=CONN,
                owner_id=OWNER,
                provider="sim_chat",
                provider_principal=PRINCIPAL,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )


# --- the simulation ---------------------------------------------------------------------------


@dataclass(slots=True)
class Outcome:
    receipt: PublishReceipt | None = None
    error: PaError | None = None


def _binds(delete_author: str, target_author: str, target_from_me: bool) -> bool:
    """Only a message's author can delete it; the owner's own messages are authored by the
    connection principal. The product rule, stated here from the plan and not from the code."""
    return delete_author == target_author or (target_from_me and delete_author == PRINCIPAL)


class Sim:
    def __init__(self, workdir: Path, template: Path, *, seed: int = 0) -> None:
        workdir.mkdir(parents=True, exist_ok=True)
        self.db_path = workdir / "sim.db"
        shutil.copyfile(template, self.db_path)
        shutil.copyfile(instance_file(template), instance_file(self.db_path))
        self.manifest_path = workdir / "manifest.jsonl"
        self.seed = seed
        self.rng = random.Random(seed)  # noqa: S311 - retry jitter and nothing else
        self.provider = SimProvider()
        self.ctx = sim_ctx()
        self.now = T0
        self.step_no = -1
        self.current = ""
        self._loop = asyncio.new_event_loop()
        # ground truth and what the owner did
        self.objects: dict[str, tuple[str, bool]] = {}
        self.counters: dict[str, int] = {}
        self.erased: set[Ident] = set()
        self.object_snapshot: dict[str, set[str]] = {}
        self.forgotten = False
        # D2.9: forgotten is terminal. Consenting again registers a NEW connection for the
        # same account, and the manifest must refuse every identity the old one held.
        self.conn_id = CONN
        self.epoch = 0
        self.refused: set[Ident] = set()
        self.pending_conn: ConnectionId | None = None
        self.pending_erase: Ident | None = None
        # what has been observed in the database
        self.known: set[Ident] = set()
        self.seen_batches: set[str] = set()
        self.published_in: dict[Ident, str] = {}
        self.last_token = 0
        self.pending: Outcome | None = None
        self.last_outcome: Outcome | None = None
        self.crashes = 0
        self.store: Store
        self.runner: SyncRunner
        self._open()

    # --- lifecycle ---------------------------------------------------------------------------

    def _open(self) -> None:
        manifest = DeletionManifest(self.manifest_path, MANIFEST_KEY)
        self.store = open_sim_store(self.db_path, manifest)
        self.runner = SyncRunner(self.store.sync, self.store.jobs, rng=self.rng)

    def close(self) -> None:
        with suppress(Exception):
            self.store.close()
        self._loop.close()

    def restart(self) -> None:
        with suppress(Exception):
            self.store.close()
        self._open()

    @property
    def writer(self) -> CrashingWriter:
        writer = self.store.db.writer
        assert isinstance(writer, CrashingWriter)
        return writer

    # --- driving -----------------------------------------------------------------------------

    def execute(self, step: Step) -> None:
        self.step_no += 1
        self.current = step.label()
        self.now += timedelta(minutes=1)
        try:
            getattr(self, f"_do_{step.kind}")(step)
        except ProcessDied:
            self._after_crash()
        self.check()

    def run_steps(self, steps: Sequence[Step]) -> None:
        for step in steps:
            self.execute(step)

    def _after_crash(self) -> None:
        self.crashes += 1
        self.restart()
        if self.pending_erase is not None:
            self._learn_erased(self.pending_erase)
        self._adopt_pending_connection()

    def fail(self, invariant: str, message: str) -> InvariantViolation:
        return InvariantViolation(
            f"[{invariant}] {message} (step {self.step_no}: {self.current or 'settle'})"
        )

    # --- provider operations (ground truth) --------------------------------------------------

    def _append(self, obj: str, rev_prefix: str, kind: str, text: str, tag: str = "normal") -> None:
        author, from_me = self.objects[obj]
        count = self.counters.get(obj, 0) + 1
        self.counters[obj] = count
        idx = len(self.provider.log)
        body = "" if kind in ("delete", "rejected") else text.replace("{tok}", f"zq{idx:05d}")
        self.provider.log.append(
            Entry(idx, obj, f"{rev_prefix}{count}", kind, body, author, from_me, tag)
        )

    def _do_add(self, step: Step) -> None:
        if step.obj in self.objects or step.arg not in AUTHOR_KINDS:
            return
        self.objects[step.obj] = AUTHOR_KINDS[step.arg]
        self._append(step.obj, "r", "message", "{tok} synthetic note on " + step.obj)

    def _do_edit(self, step: Step) -> None:
        if step.obj in self.objects:
            self._append(step.obj, "r", "edit", "{tok} synthetic edit of " + step.obj)

    def _delete_author(self, obj: str, by_author: bool, n: int) -> str:
        author, from_me = self.objects[obj]
        if by_author:
            return PRINCIPAL if (from_me and n % 2) else author
        others = [h for h in ("alice", "bob", "mallory") if h != author]
        return others[n % len(others)]

    def _do_delete(self, step: Step) -> None:
        if step.obj not in self.objects:
            return
        author = self._delete_author(step.obj, step.arg == "author", step.n)
        count = self.counters.get(step.obj, 0) + 1
        self.counters[step.obj] = count
        self.provider.log.append(
            Entry(
                len(self.provider.log), step.obj, f"d{count}", "delete", "", author, False, "normal"
            )
        )

    def _do_readd(self, step: Step) -> None:
        pool = [
            e
            for e in self.provider.log
            if e.obj == step.obj and e.tag in ("normal", "readd") and e.kind != "rejected"
        ]
        if pool:
            e = pool[step.n % len(pool)]
            self.provider.log.append(
                Entry(
                    len(self.provider.log),
                    e.obj,
                    e.rev,
                    e.kind,
                    e.text,
                    e.author,
                    e.from_me,
                    "readd",
                )
            )

    def _poison(self, obj: str) -> None:
        targets = [e for e in self.provider.log if e.obj == obj and e.kind in ("message", "edit")]
        if not targets:
            return
        e = targets[-1]
        idx = len(self.provider.log)
        text = f"zq{idx:05d} conflicting rewrite of {obj}"
        self.provider.log.append(
            Entry(idx, e.obj, e.rev, e.kind, text, e.author, e.from_me, "poison")
        )

    def _do_poison(self, step: Step) -> None:
        self._poison(step.obj)

    def _do_burst(self, step: Step) -> None:
        """A mass of conflicting rewrites at once: a provider or adapter fault, not poison."""
        hit = 0
        for obj in OBJECTS:
            if hit >= step.n:
                break
            if any(e.obj == obj and e.kind in ("message", "edit") for e in self.provider.log):
                self._poison(obj)
                hit += 1

    def _do_reject(self, step: Step) -> None:
        if step.obj in self.objects:
            self._append(step.obj, "x", "rejected", "", tag="rejected")

    def _do_fault(self, step: Step) -> None:
        self.provider.faults.append((step.n, step.arg))

    def _do_deliver(self, step: Step) -> None:
        self.provider.modes.append(step.arg)

    def _do_expire(self, step: Step) -> None:
        self.provider.epoch += 1

    def _do_timejump(self, step: Step) -> None:
        self.now += SYNC_STAGING_MAX_AGE + timedelta(hours=1)

    # --- owner and process operations --------------------------------------------------------

    def conn_state(self) -> tuple[str, int]:
        with self.store.db.reader() as c:
            row = c.execute(
                "SELECT state, generation FROM connections"
                " WHERE owner_id = ? AND connection_id = ?",
                (OWNER, self.conn_id),
            ).fetchone()
        return row["state"], row["generation"]

    def _set_state(self, state: ConnectionState, *, only_from: Sequence[str] = ()) -> None:
        current, _ = self.conn_state()
        if current == state.value or (only_from and current not in only_from):
            return
        self.store.connections.set_connection_state(self.ctx, self.conn_id, state, self.now)

    def _do_pause(self, step: Step) -> None:
        self._set_state(ConnectionState.PAUSED, only_from=("active",))

    def _do_revoke(self, step: Step) -> None:
        self._set_state(ConnectionState.REVOKED, only_from=("active", "paused"))

    def _do_resume(self, step: Step) -> None:
        self._set_state(ConnectionState.ACTIVE, only_from=("paused", "revoked"))

    def _do_forget(self, step: Step) -> None:
        self._set_state(ConnectionState.FORGOTTEN)

    def _do_reconsent(self, step: Step) -> None:
        """The owner consents to the same account again: a new connection ID (D2.9)."""
        if self.conn_state()[0] != "forgotten":
            return
        new_id = ConnectionId(f"conn_sim_{self.epoch + 1}")
        self.pending_conn = new_id
        self.store.connections.register_connection(
            self.ctx,
            Connection(
                connection_id=new_id,
                owner_id=OWNER,
                provider="sim_chat",
                provider_principal=PRINCIPAL,
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            self.now,
        )
        self._adopt_pending_connection()

    def _adopt_pending_connection(self) -> None:
        """Switch the simulation to the new connection once the database confirms it exists (a
        crash may have landed before the registration committed). What the old connection held
        is refused for the account from now on, so it becomes the set no text may come back
        from."""
        new_id, self.pending_conn = self.pending_conn, None
        if new_id is None:
            return
        with self.store.db.reader() as c:
            found = c.execute(
                "SELECT 1 FROM connections WHERE owner_id = ? AND connection_id = ?",
                (OWNER, new_id),
            ).fetchone()
        if found is None:
            return
        self.refused |= self.known
        self.known = set()
        self.erased = set()
        self.object_snapshot = {}
        self.published_in = {}
        self.last_token = 0
        self.forgotten = False
        self.epoch += 1
        self.conn_id = new_id

    def _do_restart(self, step: Step) -> None:
        self.restart()

    def _do_crash(self, step: Step) -> None:
        self.writer.arm(step.n, before_commit=step.arg != "after")

    def _do_erase(self, step: Step) -> None:
        with self.store.db.reader() as c:
            rows = c.execute(
                "SELECT event_id, revision FROM source_events WHERE owner_id = ?"
                " AND connection_id = ? AND provider_id = ? AND event_kind <> 'delete'"
                " AND retention = 'retained' ORDER BY seq",
                (OWNER, self.conn_id, step.obj),
            ).fetchall()
        if not rows:
            return
        row = rows[step.n % len(rows)]
        self.pending_erase = (step.obj, row["revision"])
        erase_event_body(self.store, self.ctx, EventId(row["event_id"]))
        self._learn_erased(self.pending_erase)

    def _learn_erased(self, ident: Ident) -> None:
        """Record an erasure the owner made, once the database confirms it (a crash may have
        landed before the commit, in which case nothing was erased)."""
        with self.store.db.reader() as c:
            row = c.execute(
                "SELECT retention FROM source_events WHERE owner_id = ? AND connection_id = ?"
                " AND provider_id = ? AND revision = ?",
                (OWNER, self.conn_id, *ident),
            ).fetchone()
        self.pending_erase = None
        if row is None or row["retention"] != "erased":
            return
        obj = ident[0]
        self.object_snapshot.setdefault(obj, {rev for (o, rev) in self.known if o == obj})
        self.erased.add(ident)

    def _do_index(self, step: Step) -> None:
        with self.store.db.reader() as c:
            ids = [
                EventId(r["event_id"])
                for r in c.execute("SELECT event_id FROM source_events ORDER BY seq LIMIT 200")
            ]
        ChunkIndex(self.store).index_personal(self.ctx, ids)

    def _interrupt(self, step: Step) -> Callable[[int], None] | None:
        """The owner or the provider acts between two pages of one run."""
        if not step.arg:
            return None
        done = False

        def hook(fetch_no: int) -> None:
            nonlocal done
            if done or fetch_no < max(step.n, 1):
                return
            done = True
            op = Step(step.arg, step.obj, "" if step.arg != "delete" else "author", 0)
            if step.arg == "edit":
                op = Step("edit", step.obj)
            getattr(self, f"_do_{op.kind}")(op)

        return hook

    def _do_run(self, step: Step) -> None:
        self._run_once(self._interrupt(step))

    # --- running the sync --------------------------------------------------------------------

    def _run_once(self, hook: Callable[[int], None] | None = None) -> Outcome:
        self.provider.hook = hook
        self.provider.fetches = 0
        outcome = Outcome()
        try:
            outcome.receipt = self._loop.run_until_complete(
                self.runner.run_once(self.ctx, self.provider, self.conn_id, self.now)
            )
        except PaError as exc:
            outcome.error = exc
        except Exception as exc:  # the runner must only ever raise typed errors
            raise self.fail("I9", f"run_once leaked {type(exc).__name__}: {exc}") from exc
        finally:
            self.provider.hook = None
        self.pending = outcome
        self.last_outcome = outcome
        return outcome

    def settle(self) -> None:
        """Clear every fault and run until the sync caught up with the provider. With nothing
        left to go wrong, a source that stays behind must say why (I9)."""
        self.provider.faults.clear()
        self.provider.modes.clear()
        self.writer.disarm()
        state, _ = self.conn_state()
        if state in ("paused", "revoked"):
            self._set_state(ConnectionState.ACTIVE)
        self.step_no += 1
        self.current = "settle"
        for _ in range(40):
            if self.conn_state()[0] == "forgotten":
                break
            self.now += timedelta(minutes=2)
            self._run_once()
            self.check()
            if self._caught_up() and not self._open_batches():
                break
        self.check(quiescent=True)

    def _caught_up(self) -> bool:
        with self.store.db.reader() as c:
            cursor = self._cursor(c)
        return cursor is not None and position(cursor["token"]) == len(self.provider.log)

    def _open_batches(self) -> int:
        with self.store.db.reader() as c:
            return c.execute(
                "SELECT COUNT(*) FROM sync_batches WHERE state IN ('staging', 'complete')"
            ).fetchone()[0]

    # --- reading -----------------------------------------------------------------------------

    def _cursor(self, c: sqlite3.Connection) -> sqlite3.Row | None:
        return c.execute(
            "SELECT * FROM source_cursors WHERE owner_id = ? AND connection_id = ?"
            " AND query_fingerprint = ?",
            (OWNER, self.conn_id, FINGERPRINT),
        ).fetchone()

    def stored(self) -> dict[Ident, dict[str, Any]]:
        with self.store.db.reader() as c:
            return self._events(c)

    def _events(self, c: sqlite3.Connection) -> dict[Ident, dict[str, Any]]:
        rows = c.execute(
            "SELECT seq, event_id, provider_id, revision, event_kind, content_hash, retention,"
            " author_handle, from_me FROM source_events WHERE owner_id = ? AND connection_id = ?"
            " ORDER BY seq",
            (OWNER, self.conn_id),
        ).fetchall()
        found = {(r["provider_id"], r["revision"]): dict(r) for r in rows}
        if len(found) != len(rows):
            raise self.fail("I2", "two events stored for one (connection, provider ID, revision)")
        return found

    def quarantine(self) -> dict[Ident, dict[str, Any]]:
        with self.store.db.reader() as c:
            return self._quarantine(c)

    def _quarantine(self, c: sqlite3.Connection) -> dict[Ident, dict[str, Any]]:
        rows = c.execute(
            "SELECT q.*, (SELECT b.rowid FROM sync_batches b WHERE b.batch_id = q.batch_id)"
            " AS batch_order FROM sync_quarantine q WHERE q.owner_id = ? AND q.connection_id = ?",
            (OWNER, self.conn_id),
        ).fetchall()
        return {(r["provider_id"], r["revision"]): dict(r) for r in rows}

    # --- the invariants ----------------------------------------------------------------------

    def check(self, *, quiescent: bool = False) -> None:
        with self.store.db.reader() as c:
            events = self._events(c)
            conn_row = c.execute(
                "SELECT state, generation FROM connections"
                " WHERE owner_id = ? AND connection_id = ?",
                (OWNER, self.conn_id),
            ).fetchone()
            state, generation = conn_row["state"], conn_row["generation"]
            if state == "forgotten":
                self.forgotten = True
            self._observe(c, events)
            cursor = self._cursor(c)
            self._i3_cursor(c, cursor)
            self._i4_staged(c, state, generation, quiescent)
            self._i1_coverage(c, events, cursor)
            self._i5_erasure(c, events)
            self._i6_retraction(c, events)
            self._i7_quarantine(c, events)
            outcome, self.pending = self.pending, None
            if outcome is not None:
                self._outcome(c, outcome, cursor)
            if quiescent:
                self._i9_liveness(c, cursor)

    def _observe(self, c: sqlite3.Connection, events: dict[Ident, dict[str, Any]]) -> None:
        """Events appear only with a publication; remember which batch published each."""
        published = [
            r["batch_id"]
            for r in c.execute("SELECT batch_id FROM sync_batches WHERE state = 'published'")
        ]
        fresh_batches = [b for b in published if b not in self.seen_batches]
        fresh_events = [i for i in events if i not in self.known]
        if len(fresh_batches) > 1:
            raise self.fail("I3", "one step published more than one batch")
        if fresh_events and not fresh_batches:
            raise self.fail("I3", f"events appeared without a publication: {fresh_events}")
        for ident in fresh_events:
            self.published_in[ident] = fresh_batches[0]
        self.known.update(fresh_events)
        self.seen_batches.update(fresh_batches)

    def _i3_cursor(self, c: sqlite3.Connection, cursor: sqlite3.Row | None) -> None:
        """The cursor is exactly the last published batch's position, and never ahead of the
        provider's log: it moved only with a publication."""
        last = c.execute(
            "SELECT published_version, final_token FROM sync_batches WHERE owner_id = ?"
            " AND connection_id = ? AND query_fingerprint = ? AND state = 'published'"
            " ORDER BY rowid DESC LIMIT 1",
            (OWNER, self.conn_id, FINGERPRINT),
        ).fetchone()
        if cursor is None:
            if last is not None and not self.forgotten:
                raise self.fail("I3", "a batch published but there is no cursor")
            self.last_token = 0
            return
        if last is None:
            raise self.fail("I3", "a cursor exists with no published batch behind it")
        if (cursor["version"], cursor["token"]) != (last["published_version"], last["final_token"]):
            raise self.fail(
                "I3",
                f"cursor v{cursor['version']}@{cursor['token']} is not the last published batch"
                f" v{last['published_version']}@{last['final_token']}",
            )
        token = position(cursor["token"])
        if token > len(self.provider.log):
            raise self.fail("I3", f"cursor {token} is ahead of the provider's log")
        if token < self.last_token:
            raise self.fail("I3", f"cursor went back from {self.last_token} to {token}")
        self.last_token = token

    def _i4_staged(
        self, c: sqlite3.Connection, state: str, generation: int, quiescent: bool
    ) -> None:
        rows = c.execute(
            "SELECT DISTINCT b.batch_id, b.state, b.connection_generation FROM sync_staged_events s"
            " JOIN sync_batches b ON b.owner_id = s.owner_id AND b.batch_id = s.batch_id"
        ).fetchall()
        for row in rows:
            if row["state"] not in ("staging", "complete"):
                raise self.fail("I4", f"staged text left behind by a {row['state']} batch")
            if row["connection_generation"] != generation or state != "active":
                raise self.fail(
                    "I4", f"staged text kept for a generation that moved or a {state} connection"
                )
        if self.forgotten and state == "forgotten" and rows:
            raise self.fail("I4", "staged text left behind by a forgotten connection")
        cursor = self._cursor(c)
        if (
            quiescent
            and rows
            and cursor is not None
            and position(cursor["token"]) == len(self.provider.log)
        ):
            raise self.fail("I4", "staged text left behind after the sync caught up")

    def _i1_coverage(
        self, c: sqlite3.Connection, events: dict[Ident, dict[str, Any]], cursor: sqlite3.Row | None
    ) -> None:
        """Every change the cursor has passed is stored, quarantined with a record, or was
        suppressed because the owner erased the object. Nothing is lost behind the cursor."""
        if cursor is None or self.forgotten:
            return
        rows = self._quarantine(c)
        erased_objects = {obj for (obj, _rev), e in events.items() if e["retention"] == "erased"}
        # D3.14b: intake asks the manifest about the whole object, so any later revision of an
        # object a forgotten connection of this account held is refused too, not only the
        # identities it held.
        refused_objects = {obj for obj, _rev in self.refused}
        for entry in self.provider.log[: position(cursor["token"])]:
            stored = events.get(entry.ident)
            q = rows.get(entry.ident)
            if entry.ident in self.refused or (
                entry.kind != "delete" and entry.obj in refused_objects
            ):
                continue  # held by a forgotten connection of this account: refused
            if entry.kind == "rejected":
                # D3.20b: a reject names its object by provider ID, so once the owner erased the
                # object its reject rows are removed with it and a later reject leaves none.
                if q is None and entry.obj not in erased_objects:
                    raise self.fail("I1", f"rejected item {entry.ident} left no quarantine row")
                continue
            if stored is not None and stored["content_hash"] == content_hash(entry.text):
                continue
            if entry.kind != "delete" and entry.obj in erased_objects:
                continue  # the owner erased this object: its other revisions are never stored
            if stored is not None:
                if stored["retention"] == "erased":
                    continue
                if q is None or q["reason"] != QuarantineReason.CONFLICTING_CONTENT.value:
                    raise self.fail(
                        "I1", f"conflicting revision {entry.ident} was dropped without a record"
                    )
                continue
            raise self.fail("I1", f"change {entry.idx} {entry.ident} is behind the cursor but lost")

    def _tokens_of(self, idents: set[Ident]) -> set[str]:
        # A delete has no text, so no token: an empty one would match every row.
        return {e.token for e in self.provider.log if e.ident in idents and e.text}

    def _i5_erasure(self, c: sqlite3.Connection, events: dict[Ident, dict[str, Any]]) -> None:
        # Every text the provider ever sent for an erased revision must be gone from the stores
        # that outlive a batch. The staged copies are held to the erased event's own text: a
        # conflicting rewrite of the same revision that is still staged is a separate finding
        # (see test_known_findings.py), not something the random run should keep tripping on.
        stored_hash = {i: events[i]["content_hash"] for i in self.erased if i in events}
        own = {
            e.token
            for e in self.provider.log
            if e.ident in stored_hash and content_hash(e.text) == stored_hash[e.ident]
        }
        everything = {e.token for e in self.provider.log if e.text} if self.forgotten else set()
        forbidden = everything | self._tokens_of(self.erased) | self._tokens_of(self.refused)
        for ident in self.refused & set(events):
            raise self.fail("I5", f"{ident} came back through the new connection")
        for ident in self.erased:
            row = events.get(ident)
            if row is None or row["retention"] != "erased":
                raise self.fail("I5", f"erased {ident} is retained again or gone")
        if self.forgotten:
            live = [i for i, e in events.items() if e["retention"] != "erased"]
            if live:
                raise self.fail("I5", f"forgotten connection still holds {live}")
        for obj, before in self.object_snapshot.items():
            for (o, rev), e in events.items():
                if o == obj and e["event_kind"] != "delete" and rev not in before:
                    raise self.fail("I5", f"revision {rev} of erased object {obj} was stored")
        # D3.14b: an under-refusal of a sibling revision shows here. Nothing but a delete may be
        # stored for an object a forgotten connection of this account held, and an object with an
        # erased revision keeps no live revision of any kind.
        refused_objects = {obj for obj, _rev in self.refused}
        erased_objects = {obj for (obj, _rev), e in events.items() if e["retention"] == "erased"}
        for (obj, rev), e in events.items():
            if e["event_kind"] == "delete":
                continue
            if obj in refused_objects:
                raise self.fail("I5", f"revision {rev} of refused object {obj} was stored")
            if obj in erased_objects and e["retention"] != "erased":
                raise self.fail("I5", f"revision {rev} of erased object {obj} is still live")
        if not forbidden:
            return
        found = self._find_text(c, forbidden, own | everything | self._tokens_of(self.refused))
        if found:
            raise self.fail("I5", f"erased text came back in {found}")

    @staticmethod
    def _find_text(c: sqlite3.Connection, tokens: set[str], staged_tokens: set[str]) -> list[str]:
        where: list[str] = []
        sources = {
            "source_bodies": ("SELECT body FROM source_bodies", tokens),
            "retrieval_documents": ("SELECT body FROM retrieval_documents", tokens),
            "retrieval_chunks": ("SELECT header || ' ' || text FROM retrieval_chunks", tokens),
            "sync_staged_events": ("SELECT body FROM sync_staged_events", staged_tokens),
            "sync_quarantine": (
                "SELECT provider_id || revision || coalesce(content_hash, '') FROM sync_quarantine",
                tokens,
            ),
        }
        for name, (sql, wanted) in sources.items():
            if wanted and any(t in row[0] for row in c.execute(sql) for t in wanted):
                where.append(name)
        match = " OR ".join(sorted(tokens))
        for fts in ("evidence_fts", "retrieval_chunks_fts"):
            hit = c.execute(f"SELECT 1 FROM {fts} WHERE {fts} MATCH ? LIMIT 1", (match,)).fetchone()  # noqa: S608 - fixed table names
            if hit is not None:
                where.append(fts)
        return where

    def _i6_retraction(self, c: sqlite3.Connection, events: dict[Ident, dict[str, Any]]) -> None:
        """What a delete retracts follows the author, and a retracted revision is not
        retrievable by any path."""
        by_id = {e["event_id"]: e for e in events.values()}
        retracted = {
            r["event_id"]: r["retracted_by_event_id"]
            for r in c.execute("SELECT event_id, retracted_by_event_id FROM source_retractions")
            if r["event_id"] in by_id
        }
        for event_id, by in retracted.items():
            target, delete = by_id[event_id], by_id.get(by)
            if (
                delete is None
                or delete["event_kind"] != "delete"
                or delete["provider_id"] != target["provider_id"]
                or not _binds(
                    delete["author_handle"], target["author_handle"], bool(target["from_me"])
                )
            ):
                raise self.fail(
                    "I6",
                    f"{target['provider_id']} {target['revision']} was retracted by a delete"
                    " its author did not send",
                )
        heads = c.execute(
            "SELECT h.provider_id, d.author_handle FROM source_heads h JOIN source_events d"
            " ON d.owner_id = h.owner_id AND d.event_id = h.event_id"
            " WHERE h.owner_id = ? AND h.connection_id = ? AND h.event_kind = 'delete'",
            (OWNER, self.conn_id),
        ).fetchall()
        for head in heads:
            for e in events.values():
                if (
                    e["provider_id"] == head["provider_id"]
                    and e["event_kind"] != "delete"
                    and _binds(head["author_handle"], e["author_handle"], bool(e["from_me"]))
                    and e["event_id"] not in retracted
                ):
                    raise self.fail(
                        "I6",
                        f"head of {head['provider_id']} is its author's delete but"
                        f" {e['revision']} is retrievable",
                    )
        if not retracted:
            return
        seqs = {by_id[i]["seq"] for i in retracted}
        docs = {r[0] for r in c.execute("SELECT event_seq FROM retrieval_documents")}
        chunks = {r[0] for r in c.execute("SELECT event_id FROM retrieval_chunks")}
        if docs & seqs or chunks & set(retracted):
            raise self.fail("I6", "a retracted revision is still in the retrieval index")
        tokens = {
            e.token
            for e in self.provider.log
            if (e.obj, e.rev)
            in {(by_id[i]["provider_id"], by_id[i]["revision"]) for i in retracted}
            and e.text
        }
        if tokens:
            match = " OR ".join(sorted(tokens))
            for fts in ("evidence_fts", "retrieval_chunks_fts"):
                hit = c.execute(
                    f"SELECT 1 FROM {fts} WHERE {fts} MATCH ? LIMIT 1",  # noqa: S608 - fixed table names
                    (match,),
                ).fetchone()
                if hit is not None:
                    raise self.fail("I6", f"a retracted revision is still searchable in {fts}")

    def _i7_quarantine(self, c: sqlite3.Connection, events: dict[Ident, dict[str, Any]]) -> None:
        """A quarantine row stays open until a healthy later revision of the object is published
        by a LATER batch than the one that set the row aside (a row set aside by this very batch
        shows the object still has a refused revision, whatever the page order)."""
        order = {r[0]: r[1] for r in c.execute("SELECT batch_id, rowid FROM sync_batches")}
        for (obj, rev), row in self._quarantine(c).items():
            healed = any(
                o == obj and r != rev and order[self.published_in[(o, r)]] > row["batch_order"]
                for (o, r) in events
            )
            if healed != (row["released_at"] is not None):
                raise self.fail(
                    "I7",
                    f"quarantine row {obj} {rev} is {'released' if row['released_at'] else 'open'}"
                    f" but should be {'released' if healed else 'open'}",
                )

    # --- the outcome of one run (I8, I9) -----------------------------------------------------

    def _suspects_in_batch_range(self, c: sqlite3.Connection) -> int:
        """Log entries a newest batch could have found refused: a rejected item, or a revision
        with more than one content. An upper bound on its quarantine count."""
        batch = c.execute(
            "SELECT mode, final_token FROM sync_batches ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        cursor = self._cursor(c)
        start = 0 if batch["mode"] == "rebuild" or cursor is None else position(cursor["token"])
        end = position(batch["final_token"]) if batch["final_token"] else len(self.provider.log)
        contents: dict[Ident, set[str]] = {}
        for e in self.provider.log:
            contents.setdefault(e.ident, set()).add(e.text)
        window = self.provider.log[max(0, start - PAGE_SIZE) : end]
        return sum(1 for e in window if e.kind == "rejected" or len(contents[e.ident]) > 1)

    def _outcome(self, c: sqlite3.Connection, outcome: Outcome, cursor: sqlite3.Row | None) -> None:
        state_now = c.execute(
            "SELECT state FROM connections WHERE owner_id = ? AND connection_id = ?",
            (OWNER, self.conn_id),
        ).fetchone()["state"]
        sync_state = self.store.sync.get_sync_state(self.ctx, self.conn_id, FINGERPRINT)
        if outcome.error is not None:
            category = outcome.error.category
            if category not in ALLOWED_FAILURES:
                raise self.fail("I9", f"run_once raised an unexpected category {category.value}")
            if (
                category is not ErrorCategory.STALE_REVISION
                and state_now != "forgotten"
                and (
                    sync_state is None
                    or sync_state.last_failure_category is not category
                    or sync_state.consecutive_failures < 1
                )
            ):
                raise self.fail("I9", f"a {category.value} failure left no visible sync state")
            if "too many refused" in outcome.error.failure.message:
                suspects = self._suspects_in_batch_range(c)
                if suspects < BREAKER_MIN:
                    raise self.fail(
                        "I8", f"the breaker tripped with only {suspects} suspect changes in range"
                    )
        if state_now != "forgotten" and sync_state is not None:
            open_rows = [r for r in self._quarantine(c).values() if r["released_at"] is None]
            if sync_state.quarantined_count != len(open_rows):
                raise self.fail(
                    "I7",
                    f"sync state shows {sync_state.quarantined_count} quarantined,"
                    f" {len(open_rows)} rows are open",
                )
        if outcome.receipt is not None:
            batch = c.execute(
                "SELECT staged_items, mode FROM sync_batches WHERE batch_id = ?",
                (outcome.receipt.batch_id,),
            ).fetchone()
            # D3.20b: the breaker counts what the store refused, not what the adapter rejected
            # while staging, so the rows of rejected log entries are left out of the count.
            # Audit 4: a rebuild's new content under a stored revision keeps the stored text, so
            # it loses nothing and is outside the breaker too.
            rejected_idents = {e.ident for e in self.provider.log if e.kind == "rejected"}
            q = sum(
                1
                for ident, row in self._quarantine(c).items()
                if row["batch_id"] == outcome.receipt.batch_id
                and ident not in rejected_idents
                and not (batch["mode"] == "rebuild" and row["reason"] == "conflicting_content")
            )
            if q > BREAKER_MAX or (q >= BREAKER_MIN and 4 * q > batch["staged_items"]):
                raise self.fail("I8", f"published {q} refused of {batch['staged_items']} staged")
        if state_now != "forgotten":
            aged = c.execute(
                "SELECT COUNT(*) FROM sync_batches WHERE state IN ('staging', 'complete')"
                " AND updated_at < ?",
                (self._stamp(self.now - SYNC_STAGING_MAX_AGE),),
            ).fetchone()[0]
            if aged:
                raise self.fail("I4", "a batch with no progress for a day was not ended")

    @staticmethod
    def _stamp(value: datetime) -> str:
        return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def _i9_liveness(self, c: sqlite3.Connection, cursor: sqlite3.Row | None) -> None:
        """With every fault cleared the sync catches up, or fails visibly because the provider
        keeps sending a mass of refused items. Never silently stuck."""
        if self.conn_state()[0] == "forgotten":
            return
        log_size = len(self.provider.log)
        if cursor is not None and position(cursor["token"]) == log_size:
            sync_state = self.store.sync.get_sync_state(self.ctx, self.conn_id, FINGERPRINT)
            if sync_state is not None and sync_state.consecutive_failures:
                raise self.fail("I9", "caught up but the sync state still shows failures")
            return
        outcome = self.last_outcome
        error = None if outcome is None else outcome.error
        if error is None or "too many refused" not in error.failure.message:
            raise self.fail("I9", "the sync did not catch up and no failure explains it")
        if self._suspects_in_batch_range(c) < BREAKER_MIN:
            raise self.fail("I8", "stuck on a breaker trip without a mass of refused items")


# --- generation and shrinking -----------------------------------------------------------------

_WEIGHTS: tuple[tuple[str, int], ...] = (
    ("add", 100),
    ("edit", 80),
    ("delete", 60),
    ("readd", 40),
    ("poison", 50),
    ("reject", 25),
    ("burst", 8),
    ("fault", 60),
    ("deliver", 40),
    ("expire", 20),
    ("run", 300),
    ("crash", 30),
    ("restart", 10),
    ("pause", 30),
    ("resume", 30),
    ("revoke", 8),
    ("forget", 3),
    ("reconsent", 6),
    ("erase", 50),
    ("index", 30),
    ("timejump", 15),
)


def _pick(roll: int) -> str:
    for kind, weight in _WEIGHTS:
        if roll < weight:
            return kind
        roll -= weight
    raise AssertionError("the roll is below the total weight")


def generate_steps(seed: int, length: int = 28) -> list[Step]:
    """The step list for one seed. Only `random.Random(seed)` primitives with a stable
    sequence (`randrange`, `choice`) are used, so Windows and Ubuntu draw the same steps."""
    rng = random.Random(seed)  # noqa: S311 - a simulation seed, not a secret
    total = sum(w for _, w in _WEIGHTS)
    kinds = [k for k, _ in _WEIGHTS]
    steps = [Step("add", f"o{n}", rng.choice(tuple(AUTHOR_KINDS))) for n in range(3)]
    steps.append(Step("run"))
    while len(steps) < length:
        kind = _pick(rng.randrange(total))
        obj = f"o{rng.randrange(len(OBJECTS))}"
        assert kind in kinds
        if kind == "add":
            step = Step("add", obj, rng.choice(tuple(AUTHOR_KINDS)))
        elif kind == "delete":
            step = Step("delete", obj, rng.choice(("author", "author", "other")), rng.randrange(4))
        elif kind == "readd":
            step = Step("readd", obj, n=rng.randrange(6))
        elif kind == "burst":
            step = Step("burst", n=rng.randrange(6, 9))
        elif kind == "fault":
            step = Step("fault", arg=rng.choice(FAULTS), n=rng.randrange(3))
        elif kind == "deliver":
            step = Step("deliver", arg=rng.choice(("overlap", "reverse", "rotate")))
        elif kind == "crash":
            step = Step("crash", arg=rng.choice(("before", "after")), n=rng.randrange(1, 12))
        elif kind == "erase":
            step = Step("erase", obj, n=rng.randrange(4))
        elif kind == "run":
            if rng.randrange(4) == 0:
                step = Step(
                    "run",
                    obj,
                    rng.choice(("pause", "erase", "delete", "edit", "erase", "delete", "edit")),
                    rng.randrange(1, 4),
                )
            else:
                step = Step("run")
        elif kind in ("edit", "poison", "reject"):
            step = Step(kind, obj)
        else:
            step = Step(kind)
        steps.append(step)
    return steps


def simulate(steps: Sequence[Step], workdir: Path, template: Path, *, seed: int = 0) -> Sim:
    """Run a step list and settle. Raises `InvariantViolation` on the first failure; the sim is
    closed either way, so callers that want to inspect it use `Sim` directly."""
    sim = Sim(workdir, template, seed=seed)
    try:
        sim.run_steps(steps)
        sim.settle()
    finally:
        sim.close()
    return sim


def ddmin[T](items: Sequence[T], fails: Callable[[Sequence[T]], bool]) -> list[T]:
    """Delta debugging (Zeller): a minimal sublist for which `fails` is still true. `fails` must
    hold for `items`. Chunks are removed at growing granularity until no single removal keeps
    the failure."""
    current = list(items)
    n = 2
    while len(current) >= 2:
        size = max(len(current) // n, 1)
        chunks = [current[i : i + size] for i in range(0, len(current), size)]
        reduced = False
        for i in range(len(chunks)):
            complement = [x for j, chunk in enumerate(chunks) if j != i for x in chunk]
            if complement and fails(complement):
                current, n, reduced = complement, max(n - 1, 2), True
                break
        if not reduced:
            if n >= len(current):
                break
            n = min(n * 2, len(current))
    return current


def shrink(
    steps: Sequence[Step],
    make_dir: Callable[[], Path],
    template: Path,
    *,
    seed: int = 0,
) -> list[Step]:
    """The shortest step list that still violates an invariant."""

    def fails(candidate: Sequence[Step]) -> bool:
        try:
            simulate(candidate, make_dir(), template, seed=seed)
        except InvariantViolation:
            return True
        return False

    return ddmin(steps, fails)
