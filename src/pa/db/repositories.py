"""Connection and source-event repositories (intake half of the store).

Every call takes a `TrustedContext`. Owner scope is enforced twice: writes compare the record's
owner to the context's, and every read filters by the context's owner, so another owner's rows
look absent rather than forbidden. Repositories return the core records.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    LOCAL_OWNER_CONNECTION_ID,
    LOCAL_OWNER_PROVIDER,
    OWNER_COMMAND_PROVIDER_PREFIX,
    Connection,
    ConnectionState,
    EventKind,
    JobState,
    RetentionState,
    RetractionResult,
    SourceEvent,
    SourceHead,
    TrustedChannel,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import (
    connection_from_row,
    event_from_row,
    head_from_row,
    opt_to_text,
    to_text,
)
from pa.db.connection import Database

if TYPE_CHECKING:
    from pa.ops.deletion_manifest import DeletionManifest


def body_ref_for(owner_id: OwnerId, body_hash: str) -> str:
    """Default `body_ref`: names the `source_bodies` row, which is keyed per owner."""
    return f"body:{owner_id}:{body_hash}"


def _same_principal(stored: str, verified: str) -> bool:
    """Accounts compare case-insensitively and without padding; an empty one never matches."""
    wanted = verified.strip().casefold()
    return bool(wanted) and stored.strip().casefold() == wanted


def _binding_delete_id(
    conn: sqlite3.Connection, revision: SourceEvent, head_event_id: EventId
) -> EventId | None:
    """The recorded delete of `revision`'s object that binds it, or None (D3.16).

    The head delete is asked first. A delete recorded as refused (not by the author) never
    binds, and a delete with no sender (Gmail) binds unconditionally. The ingest module is
    imported here for the same cycle reason as in `_advance_head`."""
    from pa.ingest.retraction import delete_binds

    rows = conn.execute(
        "SELECT d.event_id, d.author_handle FROM source_events d"
        " WHERE d.owner_id = ? AND d.connection_id = ? AND d.provider_id = ?"
        " AND d.event_kind = ?"
        " AND NOT EXISTS (SELECT 1 FROM refused_deletes f WHERE f.owner_id = d.owner_id"
        " AND f.event_id = d.event_id)"
        " ORDER BY d.event_id = ? DESC, d.seq",
        (
            revision.owner_id,
            revision.connection_id,
            revision.provider_id,
            EventKind.DELETE.value,
            head_event_id,
        ),
    ).fetchall()
    for row in rows:
        if row["author_handle"] is None or delete_binds(
            row["author_handle"],
            revision.author_handle,
            revision.from_me,
            revision.provider_principal,
        ):
            return EventId(row["event_id"])
    return None


class ConnectionRepository:
    def __init__(self, db: Database, deletion_manifest: DeletionManifest | None = None) -> None:
        self._db = db
        self._manifest = deletion_manifest
        self._identities: dict[tuple[str, str], tuple[str, str]] = {}
        if deletion_manifest is not None:
            # The manifest keys erased events by account as well as by connection ID (D2.9); it
            # learns a connection's provider and principal from here.
            deletion_manifest.attach_directory(self.identity_of)

    def identity_of(self, owner_id: str, connection_id: str) -> tuple[str, str] | None:
        """(provider, provider principal) of a stored connection, in any state, or None when it
        is unknown. Meant for the deletion manifest. A row never changes either value, so a
        found answer is cached; an unreadable database fails closed instead of answering None."""
        key = (owner_id, connection_id)
        cached = self._identities.get(key)
        if cached is not None:
            return cached
        try:
            with self._db.reader() as conn:
                row = conn.execute(
                    "SELECT provider, provider_principal FROM connections"
                    " WHERE owner_id = ? AND connection_id = ?",
                    key,
                ).fetchone()
        except sqlite3.Error:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "the connection directory cannot be read"
            ) from None
        if row is None:
            return None
        identity = (row["provider"], row["provider_principal"])
        self._identities[key] = identity
        return identity

    def register_connection(
        self, ctx: TrustedContext, connection: Connection, now: datetime
    ) -> None:
        """Create a connection (and the owner row on first use). An existing ID is an error."""
        if connection.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "connection belongs to another owner")
        stamp = to_text(now)
        with self._db.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, stamp),
            )
            try:
                conn.execute(
                    "INSERT INTO connections (connection_id, owner_id, provider,"
                    " provider_principal, state, generation, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        connection.connection_id,
                        connection.owner_id,
                        connection.provider,
                        connection.provider_principal,
                        connection.state.value,
                        connection.generation,
                        stamp,
                        stamp,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(ErrorCategory.INVALID_INPUT, "connection already exists") from exc

    def get_connection(self, ctx: TrustedContext, connection_id: ConnectionId) -> Connection | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE owner_id = ? AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
        return None if row is None else connection_from_row(row)

    def list_connections(
        self,
        ctx: TrustedContext,
        *,
        provider: str | None = None,
        include_forgotten: bool = False,
        include_local: bool = False,
    ) -> tuple[Connection, ...]:
        """The owner's connections, oldest first. A consent flow reads the stored principal here
        before it resumes anything. Forgotten ones are hidden unless asked for. The local owner
        connection (H1a-2) is the interface's identity, not a source, so it is hidden unless
        `include_local` is set (doctor and the repository itself)."""
        sql = "SELECT * FROM connections WHERE owner_id = ?"
        params: list[str] = [ctx.owner_id]
        if provider is not None:
            sql += " AND provider = ?"
            params.append(provider)
        if not include_forgotten:
            sql += " AND state <> ?"
            params.append(ConnectionState.FORGOTTEN.value)
        if not include_local:
            sql += " AND provider <> ?"
            params.append(LOCAL_OWNER_PROVIDER)
        with self._db.reader() as conn:
            rows = conn.execute(sql + " ORDER BY created_at, connection_id", params).fetchall()
        return tuple(connection_from_row(row) for row in rows)

    def set_connection_state(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        state: ConnectionState,
        now: datetime,
        *,
        expected: ConnectionState | None = None,
        verified_principal: str | None = None,
    ) -> Connection:
        """Change state. A real change bumps the generation and, in the same transaction,
        cancels the connection's pending and leased jobs, so work created under the old
        generation can neither start nor commit its result (AD-3, plan 24.8): a worker still
        running one gets STALE_REVISION from `complete`. Setting the same state changes nothing.
        Forgetting also erases the connection's sources and their derivatives (migration 010).
        The local owner connection (H1a-2) refuses any change (`permission_denied`).

        `expected` makes the change a compare-and-set on the stored state: an owner command
        that read "paused" must not resume a connection revoked in the meantime, so a
        different stored state is `stale_revision` and nothing changes.

        Forgotten is terminal (D2.9): forgetting erased the connection's sources and its sync
        position, so moving it out of `forgotten` would present an empty shell as the old
        account. Any other target is `permission_denied`; the owner consents again as a new
        connection. `verified_principal` is for a re-consent: the account the provider has just
        verified. When it differs from the stored one nothing changes (`permission_denied`), so
        another account can never inherit this connection's cursor, aliases or evidence; it gets
        a new connection through `register_connection`. The check runs before the same-state
        shortcut, so a mismatch is never reported as success."""
        with self._db.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM connections WHERE owner_id = ? AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown connection")
            if (
                row["provider"] == LOCAL_OWNER_PROVIDER
                or connection_id == LOCAL_OWNER_CONNECTION_ID
            ) and row["state"] != state.value:
                # Forgetting is terminal and erases owner-wide corpora; pausing or revoking would
                # silence the app and the terminal. The interface identity never changes state.
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED,
                    "the local owner connection cannot change state",
                )
            if (
                row["state"] == ConnectionState.FORGOTTEN.value
                and state is not ConnectionState.FORGOTTEN
            ):
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED,
                    "a forgotten connection cannot be reactivated; consent again as a new "
                    "connection",
                )
            if expected is not None and row["state"] != expected.value:
                raise PaError(
                    ErrorCategory.STALE_REVISION,
                    f"connection is {row['state']}, not {expected.value}",
                )
            if verified_principal is not None and not _same_principal(
                row["provider_principal"], verified_principal
            ):
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED,
                    "the verified account is a different account from this connection's; "
                    "consent again as a new connection",
                )
            if row["state"] == state.value:
                return connection_from_row(row)
            conn.execute(
                "UPDATE connections SET state = ?, generation = generation + 1, updated_at = ?"
                " WHERE owner_id = ? AND connection_id = ?",
                (state.value, to_text(now), ctx.owner_id, connection_id),
            )
            conn.execute(
                "UPDATE jobs SET state = ?, lease_owner = NULL, lease_until = NULL"
                " WHERE owner_id = ? AND connection_id = ? AND state IN (?, ?)",
                (
                    JobState.CANCELLED.value,
                    ctx.owner_id,
                    connection_id,
                    JobState.PENDING.value,
                    JobState.LEASED.value,
                ),
            )
            if state is ConnectionState.FORGOTTEN:
                # The workflow and observation corpora carry no event and no connection, so
                # the triggers above never reach them; they come from the owner's own requests
                # and go with any forget of the owner's data, in this transaction (D5.6f).
                # Vectors follow by cascade and the full-text copy by trigger.
                # The pages of the owner's trusted web sites (D5.7) are the same kind of text,
                # and the same rule applies: the sites are unregistered (the triggers of
                # migration 028 erase their chunks and page rows), and any reference chunk no
                # site accounts for goes with them. This is `ReferenceIndex.forget_all` in SQL;
                # the repository cannot import the web package.
                conn.execute("DELETE FROM web_sites WHERE owner_id = ?", (ctx.owner_id,))
                conn.execute(
                    "DELETE FROM retrieval_chunks WHERE owner_id = ?"
                    " AND corpus IN ('workflow', 'observation', 'reference')",
                    (ctx.owner_id,),
                )
                # Regions that replays kept for honing are page text too (D5.6c).
                conn.execute(
                    "DELETE FROM workflow_step_snapshots WHERE owner_id = ?", (ctx.owner_id,)
                )
            updated = conn.execute(
                "SELECT * FROM connections WHERE owner_id = ? AND connection_id = ?",
                (ctx.owner_id, connection_id),
            ).fetchone()
        if state is ConnectionState.FORGOTTEN:
            # A busy result is recorded by the writer (maintenance flag) and retried at close.
            self._db.writer.checkpoint()
            # Last, as in `erase_event_body`: the external record follows the commit and the scrub.
            if self._manifest is not None:
                # The tombstones keep provider_id and revision, which is what the account-keyed
                # lines are made from (a crash before this is repaired by reconcile on open).
                with self._db.reader() as conn:
                    held = [
                        (r["provider_id"], r["revision"])
                        for r in conn.execute(
                            "SELECT provider_id, revision FROM source_events"
                            " WHERE owner_id = ? AND connection_id = ? ORDER BY seq",
                            (ctx.owner_id, connection_id),
                        )
                    ]
                self._manifest.record_connection_forgotten(
                    ctx.owner_id, connection_id, now, events=held
                )
        return connection_from_row(updated)


class EventRepository:
    def __init__(self, db: Database, deletion_manifest: DeletionManifest | None = None) -> None:
        self._db = db
        self._manifest = deletion_manifest

    def record_source_event(self, ctx: TrustedContext, event: SourceEvent, body: str) -> bool:
        """Store one event and its body in one transaction; True if it was new.

        Redelivery of the same (owner, connection, provider_id, revision) with the same content
        is a no-op returning False. The same identity with different content is an error and
        changes nothing: a revision is immutable, an edit is a new revision.

        The object's current-revision head moves in this same transaction, and a delete that
        becomes the head retracts the object's earlier revisions and their dependents here too
        (`pa.ingest.retraction`), so no crash can leave an event without its head.
        """
        with self._db.writer.transaction() as conn:
            return self._record_in(conn, ctx, event, body)

    def record_source_event_in(
        self, conn: sqlite3.Connection, ctx: TrustedContext, event: SourceEvent, body: str
    ) -> bool:
        """`record_source_event` inside the caller's writer transaction, for a caller that must
        write something else atomically with the event (D5.6f: the cancelled job that keeps an
        event the application staged from being routed to triage). Same checks, same result."""
        return self._record_in(conn, ctx, event, body)

    def record_owner_command_event(
        self, conn: sqlite3.Connection, ctx: TrustedContext, event: SourceEvent, body: str
    ) -> bool:
        """Store an owner command's own text as evidence inside the caller's writer transaction
        (so the event, its body and the caller's other rows stay atomic). Only this method may
        write the reserved owner-command provider prefix; `record_source_event` refuses it.

        Only an owner channel may write it. This mirrors `require_owner_channel` inline, because
        importing it from `pa.memory` would be a cycle."""
        if ctx.channel not in (TrustedChannel.CLI, TrustedChannel.OWNER_CHAT):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this write requires an owner channel")
        return self._record_in(conn, ctx, event, body, owner_command=True)

    def _record_in(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        event: SourceEvent,
        body: str,
        *,
        owner_command: bool = False,
    ) -> bool:
        """The body of `record_source_event`, for a caller that already holds the writer's
        transaction (bulk fixtures, sync publication, the owner-command path); it does
        everything the public method does.

        The owner-command provider prefix is reserved: only the owner-command path, which sets
        `owner_command`, may write it, so no adapter or provider can label its messages as owner
        commands and hide them from search."""
        if event.provider_id.startswith(OWNER_COMMAND_PROVIDER_PREFIX) != owner_command:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "the owner-command provider prefix is reserved for owner commands",
            )
        if event.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "event belongs to another owner")
        if content_hash(body) != event.content_hash:
            raise PaError(ErrorCategory.INVALID_INPUT, "body does not match the content hash")
        if event.event_kind is EventKind.DELETE and body != "":
            # A delete only says "this object is gone". Refusing text here, at the one intake, is
            # what makes it safe for a delete to pass the erased-object rule (below): a delete can
            # never be used to carry erased or new text past it.
            raise PaError(ErrorCategory.INVALID_INPUT, "a delete carries no text")
        self._require_live_connection(conn, ctx.owner_id, event)
        existing = conn.execute(
            "SELECT content_hash, from_me, forwarded, quoted_message_id, event_kind, author_handle"
            " FROM source_events"
            " WHERE owner_id = ? AND connection_id = ? AND provider_id = ? AND revision = ?",
            (ctx.owner_id, event.connection_id, event.provider_id, event.revision),
        ).fetchone()
        if existing is not None:
            if (
                existing["content_hash"] != event.content_hash
                or (
                    bool(existing["from_me"]),
                    bool(existing["forwarded"]),
                    existing["quoted_message_id"],
                )
                != (event.from_me, event.forwarded, event.quoted_message_id)
                # A delete's sender is part of its identity (only an author can delete): the same
                # revision from another sender must fail loudly, never pass as a duplicate of a
                # refused delete and so hide the author's real one.
                or (
                    event.event_kind is EventKind.DELETE
                    and existing["event_kind"] == EventKind.DELETE.value
                    and existing["author_handle"] != event.author_handle
                )
            ):
                raise PaError(
                    ErrorCategory.INVALID_INPUT,
                    "this revision was already stored with different content",
                )
            return False
        self._refuse_forgotten(event, conn)
        self._insert_body(conn, event, body)
        try:
            seq = self._insert_event_row(conn, event)
        except sqlite3.IntegrityError as exc:
            # The identity check above passed, so the clash is the event_id itself.
            raise PaError(ErrorCategory.INVALID_INPUT, "event_id is already used") from exc
        if not owner_command:
            self._advance_head(conn, event, seq)
        return True

    @staticmethod
    def _advance_head(conn: sqlite3.Connection, event: SourceEvent, seq: int) -> None:
        """Set the object's head in the caller's transaction (AD-27 item 6).

        The head moves forward only by `SourceHead.yields_to`. A delete that becomes the head
        retracts the object's earlier revisions and their dependents; a revision that cannot
        replace a delete head is retracted on arrival. The ingest module is imported here, not
        at the top, because it depends on the stores that depend on this module.

        A chat delete names its sender (`author_handle`), and only the author of a revision can
        delete it: a delete from anyone else, whether it arrives after the message or before it,
        is stored and recorded as refused (`refused_deletes`) or loses to the message, and
        retracts nothing. A delete with no author (Gmail, from the owner's own mailbox) binds
        unconditionally. An edit follows the same rule: it becomes the head only when it
        is by the author of its original message (an edit that arrives before the original is
        not checked: nothing to compare with yet).
        """
        from pa.ingest.retraction import (
            delete_binds,
            retract_late_arrival_in,
            retract_object_in,
        )

        row = conn.execute(
            "SELECT * FROM source_heads WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ?",
            (event.owner_id, event.connection_id, event.provider_id),
        ).fetchone()
        head = None if row is None else head_from_row(row)
        if event.event_kind in (EventKind.DELETE, EventKind.EDIT) and (
            event.author_handle is not None
        ):
            # An edit is judged against the original only: edits, refused ones included, are
            # stored history and never prove who wrote the message.
            is_edit = event.event_kind is EventKind.EDIT
            existing = conn.execute(
                "SELECT event_id, author_handle, from_me, provider_principal FROM source_events"
                " WHERE owner_id = ? AND connection_id = ? AND provider_id = ?"
                " AND event_kind <> ? AND event_kind <> ? AND event_id <> ?",
                (
                    event.owner_id,
                    event.connection_id,
                    event.provider_id,
                    EventKind.DELETE.value,
                    EventKind.EDIT.value if is_edit else EventKind.DELETE.value,
                    event.event_id,
                ),
            ).fetchall()
            # Revisions that exist and none is by the sender: someone else's revoke.
            if existing and not any(
                delete_binds(
                    event.author_handle, r["author_handle"], r["from_me"], r["provider_principal"]
                )
                for r in existing
            ):
                if is_edit:
                    # History only: retracted on arrival, like a late arrival, so a stranger's
                    # text never reaches triage, search or the model. The original is the
                    # retracting event; nothing can depend on the edit yet.
                    retract_late_arrival_in(conn, event, EventId(existing[0]["event_id"]))
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO refused_deletes (owner_id, event_id, reason,"
                        " recorded_at) VALUES (?, ?, 'delete_not_by_author', ?)",
                        (event.owner_id, event.event_id, to_text(event.observed_at)),
                    )
                return
        replaces_unbound_delete = False
        binding_delete: EventId | None = None
        if (
            head is not None
            and head.event_kind is EventKind.DELETE
            and event.event_kind is not EventKind.DELETE
        ):
            # The head is only the latest delete: a stranger's delete can sit over the author's
            # (delete over delete). So every recorded delete of the object is asked, not just
            # the head. A delete by someone other than this revision's author (a revoke that
            # arrived before the message it names) does not bind it, and the revision becomes
            # the head only when no recorded delete binds it (D3.16).
            binding_delete = _binding_delete_id(conn, event, head.event_id)
            replaces_unbound_delete = binding_delete is None
        if head is not None and not replaces_unbound_delete and not head.yields_to(event):
            if head.event_kind is EventKind.DELETE and event.event_kind is not EventKind.DELETE:
                retract_late_arrival_in(conn, event, binding_delete or head.event_id)
            return
        conn.execute(
            "INSERT INTO source_heads (owner_id, connection_id, provider_id, event_id,"
            " event_kind, revision_authority, source_revision_at, head_seq, observed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (owner_id, connection_id, provider_id) DO UPDATE SET"
            " event_id = excluded.event_id, event_kind = excluded.event_kind,"
            " revision_authority = excluded.revision_authority,"
            " source_revision_at = excluded.source_revision_at, head_seq = excluded.head_seq,"
            " observed_at = excluded.observed_at",
            (
                event.owner_id,
                event.connection_id,
                event.provider_id,
                event.event_id,
                event.event_kind.value,
                event.revision_authority.value,
                opt_to_text(event.source_revision_at),
                seq,
                to_text(event.observed_at),
            ),
        )
        if event.event_kind is EventKind.DELETE:
            try:
                retract_object_in(conn, event)
            except PaError as exc:
                if exc.category is not ErrorCategory.INVALID_INPUT:
                    raise
                # Sync publication quarantines an `invalid_input` event and publishes the rest,
                # which for a delete would leave the deleted text retrievable and move the cursor
                # past it. A delete that cannot be applied must stop the publication (it rolls
                # back and is retried), so it leaves under another category.
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    "a provider delete could not be applied; nothing was stored",
                ) from exc

    def is_listed_forgotten(
        self, event: SourceEvent, conn: sqlite3.Connection | None = None
    ) -> bool:
        """True when this revision must not be stored: the external deletion manifest lists it,
        its connection or its provider object (any revision, under this connection or the same
        account), or the owner erased another revision of the same provider object in this
        database. The object rules keep a Gmail message whose label is lost and regained (a new
        revision) from bringing erased text back; the manifest's one holds on a restored database
        too, the database's only for what it still records. The same revision erased here is not
        matched: its tombstone is a plain duplicate. An empty delete is never suppressed by an
        object rule.

        A caller inside a write transaction passes its `conn`. Without it every event opened a
        read connection of its own (pragmas and a schema parse, milliseconds each) while the
        transaction held the single writer: a 2,000-event publication held it for 20 to 48 s."""
        manifest = self._manifest
        if manifest is not None and manifest.is_forgotten(
            event.owner_id, event.connection_id, event.provider_id, event.revision
        ):
            return True
        if event.event_kind is EventKind.DELETE and event.content_hash == content_hash(""):
            # A delete only removes content, so an erased sibling must not stop it: the author's
            # revoke of an original the owner erased still has to retract the live edit. Only an
            # empty one: a delete that carries text is refused at intake and is treated here as
            # the content it carries.
            return False
        if manifest is not None and manifest.is_object_forgotten(
            event.owner_id, event.connection_id, event.provider_id
        ):
            # A provider can re-add an erased object as a revision no per-revision line matches
            # (D2.9). This holds on a database that never held the erased row, which the
            # database-side rule below cannot see.
            return True
        query = (
            "SELECT 1 FROM source_events WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND retention = ? AND revision <> ? LIMIT 1"
        )
        bound = (
            event.owner_id,
            event.connection_id,
            event.provider_id,
            RetentionState.ERASED.value,
            event.revision,
        )
        if conn is not None:
            return conn.execute(query, bound).fetchone() is not None
        with self._db.reader() as reader:
            return reader.execute(query, bound).fetchone() is not None

    def is_identity_forgotten(
        self, owner_id: OwnerId, connection_id: ConnectionId, provider_id: str, revision: str
    ) -> bool:
        """The same manifest question by key, for an item that has no event to hand (a revision
        an adapter rejected): was it erased, or was its connection forgotten?"""
        manifest = self._manifest
        return manifest is not None and manifest.is_forgotten(
            owner_id, connection_id, provider_id, revision
        )

    def is_rejected_object_forgotten(
        self,
        owner_id: OwnerId,
        connection_id: ConnectionId,
        provider_id: str,
        revision: str,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """Whether an item an adapter rejected belongs to something the owner erased.

        A rejected item has no event, and its revision is made up by the adapter (a log sequence,
        say), so it can never equal the revision that was erased. It is matched by provider object
        instead: the manifest's object rule, and any erased revision of that object in this
        database. A poison edit of an erased message then leaves no row behind, which would
        record that the message existed (D3.20b)."""
        if self.is_identity_forgotten(owner_id, connection_id, provider_id, revision):
            return True
        manifest = self._manifest
        if manifest is not None and manifest.is_object_forgotten(
            owner_id, connection_id, provider_id
        ):
            return True
        query = (
            "SELECT 1 FROM source_events WHERE owner_id = ? AND connection_id = ?"
            " AND provider_id = ? AND retention = ? LIMIT 1"
        )
        bound = (owner_id, connection_id, provider_id, RetentionState.ERASED.value)
        if conn is not None:  # the caller's write transaction, as in `is_listed_forgotten`
            return conn.execute(query, bound).fetchone() is not None
        with self._db.reader() as reader:
            return reader.execute(query, bound).fetchone() is not None

    def _refuse_forgotten(self, event: SourceEvent, conn: sqlite3.Connection) -> None:
        """Intake check against the external deletion manifest (AD-27 item 8): a revision the
        owner erased, or one from a forgotten connection, is never stored again, whatever
        restored or re-consented database receives it. A tombstone still in this database is a
        plain duplicate and never reaches this check."""
        if self.is_listed_forgotten(event, conn):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "forgotten source: the owner erased it")

    @staticmethod
    def _require_live_connection(
        conn: sqlite3.Connection, owner_id: OwnerId, event: SourceEvent
    ) -> None:
        row = conn.execute(
            "SELECT state, generation FROM connections WHERE owner_id = ? AND connection_id = ?",
            (owner_id, event.connection_id),
        ).fetchone()
        if row is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown connection for this owner")
        if row["state"] != ConnectionState.ACTIVE.value:
            raise PaError(ErrorCategory.PERMISSION_DENIED, f"connection is {row['state']}")
        if row["generation"] != event.connection_generation:
            raise PaError(
                ErrorCategory.STALE_REVISION,
                f"event carries generation {event.connection_generation}, "
                f"connection is at {row['generation']}",
            )

    @staticmethod
    def _insert_body(conn: sqlite3.Connection, event: SourceEvent, body: str) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO source_bodies (owner_id, content_hash, body) VALUES (?, ?, ?)",
            (event.owner_id, event.content_hash, body),
        )

    @staticmethod
    def _insert_event_row(conn: sqlite3.Connection, event: SourceEvent) -> int:
        """Insert the event and return its intake `seq`."""
        cursor = conn.execute(
            "INSERT INTO source_events (event_id, owner_id, connection_id, connection_generation,"
            " provider_id, revision, revision_authority, event_kind, provider_principal,"
            " resource_id, author_handle, occurrence_key, source_created_at, source_revision_at,"
            " anchor_json, observed_at, content_hash, body_ref, retention, origin_action_id,"
            " from_me, forwarded, quoted_message_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.event_id,
                event.owner_id,
                event.connection_id,
                event.connection_generation,
                event.provider_id,
                event.revision,
                event.revision_authority.value,
                event.event_kind.value,
                event.provider_principal,
                event.resource_id,
                event.author_handle,
                event.occurrence_key,
                opt_to_text(event.source_created_at),
                opt_to_text(event.source_revision_at),
                event.anchor.model_dump_json(),
                to_text(event.observed_at),
                event.content_hash,
                event.body_ref or body_ref_for(event.owner_id, event.content_hash),
                event.retention.value,
                event.origin_action_id,
                int(event.from_me),
                int(event.forwarded),
                event.quoted_message_id,
            ),
        )
        if cursor.lastrowid is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "event row was not stored")
        return cursor.lastrowid

    def get_event(self, ctx: TrustedContext, event_id: EventId) -> SourceEvent | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM source_events WHERE owner_id = ? AND event_id = ?",
                (ctx.owner_id, event_id),
            ).fetchone()
        return None if row is None else event_from_row(row)

    def find_event(
        self,
        ctx: TrustedContext,
        connection_id: ConnectionId,
        provider_id: str,
        revision: str,
    ) -> SourceEvent | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM source_events WHERE owner_id = ? AND connection_id = ?"
                " AND provider_id = ? AND revision = ?",
                (ctx.owner_id, connection_id, provider_id, revision),
            ).fetchone()
        return None if row is None else event_from_row(row)

    def list_events(self, ctx: TrustedContext) -> tuple[SourceEvent, ...]:
        """All of the owner's events in intake order."""
        with self._db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM source_events WHERE owner_id = ? ORDER BY seq", (ctx.owner_id,)
            ).fetchall()
        return tuple(event_from_row(row) for row in rows)

    def get_body(self, ctx: TrustedContext, event_id: EventId) -> str | None:
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT b.body FROM source_events e JOIN source_bodies b"
                " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
                " WHERE e.owner_id = ? AND e.event_id = ? AND e.retention = ?"
                " AND e.body_ref IS NOT 'dropped'",
                (ctx.owner_id, event_id, RetentionState.RETAINED.value),
            ).fetchone()
        return None if row is None else row["body"]

    # --- heads and retractions -------------------------------------------------------------

    def get_head(
        self, ctx: TrustedContext, connection_id: ConnectionId, provider_id: str
    ) -> SourceHead | None:
        """The current revision of one provider object, or None when nothing was stored."""
        with self._db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM source_heads WHERE owner_id = ? AND connection_id = ?"
                " AND provider_id = ?",
                (ctx.owner_id, connection_id, provider_id),
            ).fetchone()
        return None if row is None else head_from_row(row)

    def is_retracted(self, ctx: TrustedContext, event_id: EventId) -> bool:
        """True for a revision of a deleted object: stored, never retrieved or used again."""
        return event_id in self.retracted_ids(ctx, (event_id,))

    def retracted_ids(
        self, ctx: TrustedContext, event_ids: Sequence[EventId]
    ) -> frozenset[EventId]:
        """Which of `event_ids` are retracted, in one read."""
        if not event_ids:
            return frozenset()
        marks = ", ".join("?" for _ in event_ids)
        with self._db.reader() as conn:
            rows = conn.execute(
                "SELECT event_id FROM source_retractions WHERE owner_id = ?"  # noqa: S608 - marks holds only "?" placeholders
                f" AND event_id IN ({marks})",
                (ctx.owner_id, *event_ids),
            ).fetchall()
        return frozenset(EventId(row["event_id"]) for row in rows)

    def retraction_for(
        self, ctx: TrustedContext, delete_event_id: EventId
    ) -> RetractionResult | None:
        """What a stored delete retracted and did; None if the event is not one of this owner's
        deletes."""
        from pa.ingest.retraction import retraction_result

        with self._db.reader() as conn:
            return retraction_result(conn, ctx.owner_id, delete_event_id)
