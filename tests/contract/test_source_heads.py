"""D3.12 acceptance 5 and 8: the current-revision head of a provider object (AD-27 item 6).

The ordering rule is a pure method (`SourceHead.yields_to`), tested without a database; the
repository tests then show that the head is written in the same transaction as the event, moves
only forward and treats a delete as a head. Synthetic ids and text only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    OWNER_COMMAND_PROVIDER_PREFIX,
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RevisionAuthority,
    RuntimeMode,
    SourceEvent,
    SourceHead,
    TemporalAnchor,
    TemporalPrecision,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.repositories import EventRepository
from pa.db.store import Store, open_store
from pa.ingest.retraction import delete_binds

OWNER = OwnerId("owner_heads")
OTHER_OWNER = OwnerId("owner_heads_other")
CHAT = ConnectionId("conn_heads_chat")
OTHER_CHAT = ConnectionId("conn_heads_other_chat")
OTHER_OWNER_CHAT = ConnectionId("conn_heads_other_owner")
T0 = datetime(2026, 10, 26, 9, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
PROVIDER = RevisionAuthority.PROVIDER_ORDERED


def ctx(owner: OwnerId = OWNER) -> TrustedContext:
    return issue_trusted_context(owner, TrustedChannel.FIXTURE, RuntimeMode.FIXTURE)


def event(
    provider_id: str,
    revision: str,
    kind: EventKind = EventKind.MESSAGE,
    *,
    at: int = 0,
    revised: int | None = None,
    authority: RevisionAuthority = PROVIDER,
    owner: OwnerId = OWNER,
    connection: ConnectionId = CHAT,
    **flags: Any,
) -> tuple[SourceEvent, str]:
    """An event published `at` minutes after T0; `revised` is the provider's own revision time
    in minutes after T0 (None when the provider gives none, as a revoke or a chat message)."""
    body = "" if kind is EventKind.DELETE else f"synthetic text {provider_id} {revision}"
    return (
        SourceEvent(
            event_id=EventId(f"evt_{owner}_{connection}_{provider_id}_{revision}"),
            owner_id=owner,
            connection_id=connection,
            connection_generation=1,
            provider_id=provider_id,
            revision=revision,
            revision_authority=authority,
            event_kind=kind,
            provider_principal="principal_1",
            resource_id="thread_1",
            source_revision_at=None if revised is None else T0 + revised * MINUTE,
            anchor=TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=T0,
                zone="Europe/Brussels",
            ),
            observed_at=T0 + at * MINUTE,
            content_hash=content_hash(body),
            **flags,
        ),
        body,
    )


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    opened = open_store(tmp_path / "heads.db")
    for owner, connection in (
        (OWNER, CHAT),
        (OWNER, OTHER_CHAT),
        (OTHER_OWNER, OTHER_OWNER_CHAT),
    ):
        opened.connections.register_connection(
            ctx(owner),
            Connection(
                connection_id=connection,
                owner_id=owner,
                provider="chat_fixture",
                provider_principal="principal_1",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            T0,
        )
    yield opened
    opened.close()


def put(store: Store, item: tuple[SourceEvent, str]) -> bool:
    return store.events.record_source_event(ctx(item[0].owner_id), *item)


def head_id(
    store: Store, provider_id: str, connection: ConnectionId = CHAT, owner: OwnerId = OWNER
) -> EventId | None:
    head = store.events.get_head(ctx(owner), connection, provider_id)
    return None if head is None else head.event_id


def count(store: Store, table: str) -> int:
    with store.db.reader() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed names


# --- the ordering rule, without a database --------------------------------------------------------


def head_of(*args: Any, **kwargs: Any) -> SourceHead:
    stored, _ = event(*args, **kwargs)
    return SourceHead(
        owner_id=stored.owner_id,
        connection_id=stored.connection_id,
        provider_id=stored.provider_id,
        event_id=stored.event_id,
        event_kind=stored.event_kind,
        revision_authority=stored.revision_authority,
        source_revision_at=stored.source_revision_at,
        head_seq=1,
        observed_at=stored.observed_at,
    )


@pytest.mark.parametrize(
    "authority", [RevisionAuthority.PROVIDER_ORDERED, RevisionAuthority.TIMESTAMP_ORDERED]
)
def test_a_revision_with_an_older_provider_time_never_replaces_a_newer_head(
    authority: RevisionAuthority,
) -> None:
    head = head_of("obj", "r2", revised=10, authority=authority)
    older, _ = event("obj", "r1", at=5, revised=3, authority=authority)
    newer, _ = event("obj", "r3", at=5, revised=11, authority=authority)
    same_time, _ = event("obj", "r2b", at=5, revised=10, authority=authority)
    assert head.yields_to(older) is False
    assert head.yields_to(newer) is True
    assert head.yields_to(same_time) is True  # a tie goes to the later publication


def test_unordered_revisions_follow_publication_order_even_against_their_timestamps() -> None:
    head = head_of("obj", "r2", revised=10, authority=RevisionAuthority.UNORDERED)
    older, _ = event("obj", "r1", revised=3, authority=RevisionAuthority.UNORDERED)
    assert head.yields_to(older) is True


def test_opaque_revision_tokens_are_never_compared() -> None:
    """An ETag or digest sorts either way; only a provider time or the kind can order."""
    head = head_of("obj", "zzzz")
    candidate, _ = event("obj", "aaaa")
    assert head.yields_to(candidate) is True  # publication order, not lexical order


def test_without_provider_times_a_delete_is_terminal_and_a_late_edit_cannot_replace_it() -> None:
    head = head_of("obj", "revoked", EventKind.DELETE)
    late_edit, _ = event("obj", "e2", EventKind.EDIT)
    late_message, _ = event("obj", "m0")
    another_delete, _ = event("obj", "revoked_again", EventKind.DELETE)
    assert head.yields_to(late_edit) is False
    assert head.yields_to(late_message) is False
    assert head.yields_to(another_delete) is True


def test_an_email_published_after_a_delete_restores_the_object() -> None:
    """A message can lose a Gmail label and regain it; chat messages cannot be un-revoked."""
    head = head_of("obj", "deleted", EventKind.DELETE)
    readded, _ = event("obj", "readded:42", EventKind.EMAIL)
    assert head.yields_to(readded) is True


def test_a_delete_replaces_a_head_that_has_a_provider_time() -> None:
    head = head_of("obj", "r2", revised=10)
    delete, _ = event("obj", "gone", EventKind.DELETE)  # a revoke carries no revision time
    assert head.yields_to(delete) is True


# --- the head in the store -----------------------------------------------------------------------


def test_the_first_event_of_an_object_is_its_head_with_its_intake_sequence(store: Store) -> None:
    first = event("obj", "r1")
    assert put(store, first) is True
    head = store.events.get_head(ctx(), CHAT, "obj")
    assert head is not None
    assert (head.event_id, head.event_kind) == (first[0].event_id, EventKind.MESSAGE)
    with store.db.reader() as conn:
        seq = conn.execute(
            "SELECT seq FROM source_events WHERE event_id = ?", (first[0].event_id,)
        ).fetchone()[0]
    assert head.head_seq == seq


def test_a_newer_revision_moves_the_head_forward(store: Store) -> None:
    put(store, event("obj", "r1", revised=1))
    second = event("obj", "r2", EventKind.EDIT, at=1, revised=2)
    put(store, second)
    assert head_id(store, "obj") == second[0].event_id


def test_an_older_provider_ordered_revision_published_late_is_stored_but_does_not_move_the_head(
    store: Store,
) -> None:
    newer = event("obj", "r2", EventKind.EDIT, at=0, revised=20)
    older = event("obj", "r1", at=1, revised=5)  # published after, but revised before
    put(store, newer)
    assert put(store, older) is True  # still history
    assert head_id(store, "obj") == newer[0].event_id
    assert count(store, "source_events") == 2


def test_a_redelivered_older_revision_is_a_duplicate_and_leaves_the_head_alone(
    store: Store,
) -> None:
    old = event("obj", "r1", revised=1)
    new = event("obj", "r2", EventKind.EDIT, at=1, revised=2)
    put(store, old)
    put(store, new)
    assert put(store, old) is False
    assert head_id(store, "obj") == new[0].event_id


def test_a_delete_becomes_the_head(store: Store) -> None:
    put(store, event("obj", "r1", revised=1))
    delete = event("obj", "gone", EventKind.DELETE, at=2)
    put(store, delete)
    head = store.events.get_head(ctx(), CHAT, "obj")
    assert head is not None and head.event_id == delete[0].event_id
    assert head.event_kind is EventKind.DELETE


def test_an_edit_published_after_a_delete_does_not_replace_it_and_is_retracted(
    store: Store,
) -> None:
    put(store, event("obj", "r1"))
    delete = event("obj", "gone", EventKind.DELETE, at=1)
    put(store, delete)
    late = event("obj", "r2", EventKind.EDIT, at=2)
    assert put(store, late) is True
    assert head_id(store, "obj") == delete[0].event_id
    assert store.events.is_retracted(ctx(), late[0].event_id) is True


def test_unordered_publication_lets_a_later_message_replace_a_delete_head(store: Store) -> None:
    """Documented: when order cannot be proved the later publication wins. The earlier revisions
    stay retracted; the newcomer is the object's current revision and is not."""
    first = event("obj", "r1", authority=RevisionAuthority.UNORDERED)
    delete = event("obj", "gone", EventKind.DELETE, at=1, authority=RevisionAuthority.UNORDERED)
    again = event("obj", "r2", at=2, authority=RevisionAuthority.UNORDERED)
    for item in (first, delete, again):
        put(store, item)
    assert head_id(store, "obj") == again[0].event_id
    assert store.events.is_retracted(ctx(), first[0].event_id) is True
    assert store.events.is_retracted(ctx(), again[0].event_id) is False


def test_heads_are_per_object_connection_and_owner(store: Store) -> None:
    a = event("obj", "r1")
    b = event("obj", "r1", connection=OTHER_CHAT)
    c = event("obj", "r1", owner=OTHER_OWNER, connection=OTHER_OWNER_CHAT)
    d = event("obj_2", "r1")
    for item in (a, b, c, d):
        put(store, item)
    assert head_id(store, "obj") == a[0].event_id
    assert head_id(store, "obj", OTHER_CHAT) == b[0].event_id
    assert head_id(store, "obj", OTHER_OWNER_CHAT, OTHER_OWNER) == c[0].event_id
    assert head_id(store, "obj_2") == d[0].event_id
    # Another owner cannot read this owner's head.
    assert store.events.get_head(ctx(OTHER_OWNER), CHAT, "obj") is None


def test_an_owner_command_event_is_not_a_provider_object_and_has_no_head(store: Store) -> None:
    command = event(f"{OWNER_COMMAND_PROVIDER_PREFIX}cmd_1", "1")
    with store.writer.transaction() as conn:
        store.events.record_owner_command_event(
            conn,
            issue_trusted_context(OWNER, TrustedChannel.CLI, RuntimeMode.FIXTURE),
            *command,
        )
    assert count(store, "source_events") == 1 and count(store, "source_heads") == 0


def test_a_revision_republished_with_other_flags_is_refused_not_merged(store: Store) -> None:
    put(store, event("obj", "r1"))
    with pytest.raises(PaError) as caught:
        put(store, event("obj", "r1", from_me=True))
    assert caught.value.category is ErrorCategory.INVALID_INPUT


# --- acceptance 8: the event and its head are one transaction ----------------------------------


def test_a_fault_after_the_event_record_leaves_neither_the_event_nor_a_head(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = event("obj", "r1")

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected fault between the event record and the head write")

    monkeypatch.setattr(EventRepository, "_advance_head", fail)
    with pytest.raises(RuntimeError, match="injected fault"):
        put(store, item)
    assert (count(store, "source_events"), count(store, "source_bodies")) == (0, 0)
    assert count(store, "source_heads") == 0

    monkeypatch.undo()
    assert put(store, item) is True  # nothing was left half-written to collide with
    assert head_id(store, "obj") == item[0].event_id


def test_a_fault_inside_a_delete_retraction_rolls_back_the_delete_and_its_head(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = event("obj", "r1")
    put(store, first)
    delete = event("obj", "gone", EventKind.DELETE, at=1)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("injected fault during retraction")

    monkeypatch.setattr("pa.ingest.retraction._flag_obligations", fail)
    with pytest.raises(RuntimeError, match="injected fault"):
        put(store, delete)
    assert head_id(store, "obj") == first[0].event_id  # the head did not move
    assert count(store, "source_events") == 1
    assert count(store, "source_retractions") == 0
    assert store.events.is_retracted(ctx(), first[0].event_id) is False


def test_the_head_row_cannot_exist_without_its_event(store: Store) -> None:
    put(store, event("obj", "r1"))
    with store.writer.transaction() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO source_heads (owner_id, connection_id, provider_id, event_id,"
            " event_kind, revision_authority, head_seq, observed_at)"
            " VALUES (?, ?, 'ghost', 'evt_missing', 'message', 'provider_ordered', 1,"
            " '2026-10-26T09:00:00.000000Z')",
            (OWNER, CHAT),
        )


def test_a_late_edit_with_a_provider_time_still_cannot_replace_a_chat_delete() -> None:
    """The terminal-delete rule is checked before any time comparison, so a timestamp the sender
    could choose cannot resurrect a revoked message."""
    head = head_of("obj", "revoked", EventKind.DELETE)
    late_edit, _ = event("obj", "e2", EventKind.EDIT, at=5, revised=500)
    timestamped_head = head_of("obj", "revoked", EventKind.DELETE, revised=1)
    assert head.yields_to(late_edit) is False
    assert timestamped_head.yields_to(late_edit) is False


@pytest.mark.parametrize(
    ("sender", "author", "from_me", "binds"),
    [
        ("alice", "alice", False, True),  # the author's own revoke
        ("mallory", "alice", False, False),  # anyone else, including a group admin
        ("principal", "owner_lid", True, True),  # the owner's own message, by the principal
        ("mallory", "owner_lid", True, False),
        ("alice", None, False, False),  # an unknown author is never bound (fail safe)
        ("principal", "alice", False, False),  # from_me is not set, so the principal is no author
    ],
)
def test_a_chat_delete_binds_only_the_revisions_its_sender_authored(
    sender: str, author: str | None, from_me: bool, binds: bool
) -> None:
    assert delete_binds(sender, author, from_me, "principal") is binds
