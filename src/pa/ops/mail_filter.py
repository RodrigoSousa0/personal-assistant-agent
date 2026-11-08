"""Retract stored Gmail mail the filter would have left out (D3.x).

Two cases share one path. The owner excludes a sender: every stored message from that sender or
domain is retracted. The owner runs the one-time re-check: headers were not stored before the
filter existed, so the pending, untriaged messages are asked for their headers again
(`format=metadata`, no body, paced) and the bulk ones are retracted.

*Retracted* means the existing retraction path (`pa.ingest.retraction`): a DELETE revision under
the message's own provider ID is stored, which hides the message from windows, retrieval and
context, cancels its pending triage job and flags obligations that cite it. The body is then
erased (`erase_event_body`), so the text is gone and not only hidden. The DELETE carries the
revision `filtered:<reason>`, so repeating the act is a duplicate and changes nothing, and the
caller never needs a second pass to be safe.

Nothing here reads a body or text: the decision is the structural gate of `gmail_filter`, and
the owner's sender list.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

import anyio

from pa.connectors.base import RateLimited
from pa.connectors.gmail import (
    GMAIL_PROVIDER,
    GmailHeaderApi,
    GmailMessageNotFound,
    GmailMessageUnusable,
    sender_address,
)
from pa.connectors.gmail_filter import BulkReason, classify_bulk, excluded_by
from pa.core.canonical import content_hash, stable_key
from pa.core.ids import ConnectionId, EventId
from pa.core.models import (
    AnchorProvenance,
    Connection,
    ConnectionState,
    EventKind,
    RetentionState,
    RevisionAuthority,
    SourceEvent,
    TemporalAnchor,
    TemporalPrecision,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import erase_event_body
from pa.db.store import Store

__all__ = [
    "FILTERED_REVISION_PREFIX",
    "RecheckResult",
    "SenderRetraction",
    "StoredMail",
    "finish_erasures",
    "recheck_stored_bulk",
    "retract_filtered",
    "retract_sender",
    "stored_mail",
]

_LOG = logging.getLogger(__name__)
FILTERED_REVISION_PREFIX = "filtered:"
RECHECK_GETS_PER_SECOND = 10.0
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class StoredMail:
    """One stored, live Gmail message: identity and sender handle, never text."""

    event_id: EventId
    connection_id: ConnectionId
    provider_id: str
    author: str | None


def _gmail_connections(store: Store, ctx: TrustedContext) -> tuple[Connection, ...]:
    return tuple(
        c
        for c in store.connections.list_connections(ctx, provider=GMAIL_PROVIDER)
        if c.state is ConnectionState.ACTIVE
    )


def stored_mail(
    store: Store, ctx: TrustedContext, connection: Connection, *, untriaged_only: bool
) -> tuple[StoredMail, ...]:
    """The connection's messages that are current, retained and not retracted. With
    `untriaged_only`, only those whose triage has not reached a final state (no closed window
    whose job succeeded, failed or was cancelled): the mail a re-check can still keep out of the
    model's reading."""
    sql = (
        "SELECT e.event_id, e.connection_id, e.provider_id, e.author_handle FROM source_events e"
        " JOIN source_heads h ON h.owner_id = e.owner_id AND h.event_id = e.event_id"
        " WHERE e.owner_id = ? AND e.connection_id = ? AND e.event_kind = ? AND e.retention = ?"
        " AND NOT EXISTS (SELECT 1 FROM source_retractions r WHERE r.owner_id = e.owner_id"
        " AND r.event_id = e.event_id)"
    )
    if untriaged_only:
        sql += (
            " AND NOT EXISTS (SELECT 1 FROM window_events m"
            " JOIN conversation_windows w ON w.owner_id = m.owner_id AND w.window_id = m.window_id"
            " JOIN jobs t ON t.owner_id = w.owner_id AND t.kind = 'triage_window'"
            " AND t.source_event_id = (SELECT x.event_id FROM window_events x"
            " WHERE x.window_id = w.window_id ORDER BY x.position DESC LIMIT 1)"
            " WHERE m.owner_id = e.owner_id AND m.event_id = e.event_id AND w.state = 'closed'"
            " AND t.state IN ('succeeded', 'failed', 'cancelled'))"
        )
    with store.db.reader() as conn:
        rows = conn.execute(
            sql + " ORDER BY e.seq",
            (ctx.owner_id, connection.connection_id, EventKind.EMAIL.value, "retained"),
        ).fetchall()
    return tuple(
        StoredMail(
            EventId(r["event_id"]),
            ConnectionId(r["connection_id"]),
            r["provider_id"],
            r["author_handle"],
        )
        for r in rows
    )


def _filtered_delete(
    template: SourceEvent, reason: BulkReason, connection: Connection, now: datetime
) -> SourceEvent:
    revision = FILTERED_REVISION_PREFIX + reason.value
    digest = stable_key(
        "event", template.owner_id, connection.connection_id, template.provider_id, revision
    )  # fmt: skip
    return SourceEvent(
        event_id=EventId("evt_" + digest[7:39]),
        owner_id=template.owner_id,
        connection_id=connection.connection_id,
        connection_generation=connection.generation,
        provider_id=template.provider_id,
        revision=revision,
        revision_authority=RevisionAuthority.PROVIDER_ORDERED,
        event_kind=EventKind.DELETE,
        provider_principal=template.provider_principal,
        resource_id=template.resource_id,
        author_handle=None,
        source_created_at=None,
        anchor=TemporalAnchor(
            precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
        ),
        observed_at=now,
        content_hash=content_hash(""),
    )


def finish_erasures(store: Store, ctx: TrustedContext) -> int:
    """Erase the body of every Gmail message that a `filtered:` DELETE already retracted but whose
    text is still stored. `retract_filtered` writes the DELETE and the erasure in two
    transactions, so a crash between them leaves a retracted message with its text; nothing else
    selects a retracted message again. Idempotent, returns how many were finished."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT e.event_id FROM source_events e"
            " JOIN connections c ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
            " JOIN source_retractions r ON r.owner_id = e.owner_id AND r.event_id = e.event_id"
            " JOIN source_events d ON d.owner_id = r.owner_id"
            " AND d.event_id = r.retracted_by_event_id"
            " WHERE e.owner_id = ? AND c.provider = ? AND e.retention = ?"
            " AND d.revision LIKE ? AND e.event_kind = ? ORDER BY e.seq",
            (
                ctx.owner_id,
                GMAIL_PROVIDER,
                RetentionState.RETAINED.value,
                FILTERED_REVISION_PREFIX + "%",
                EventKind.EMAIL.value,
            ),
        ).fetchall()
    finished = 0
    for row in rows:
        erase_event_body(store, ctx, EventId(row["event_id"]))
        finished += 1
    return finished


def retract_filtered(
    store: Store,
    ctx: TrustedContext,
    connection: Connection,
    mail: StoredMail,
    reason: BulkReason,
    now: datetime,
) -> bool:
    """Retract one stored message and erase its body. False when it was already gone."""
    template = store.events.get_event(ctx, mail.event_id)
    if template is None or template.retention is RetentionState.ERASED:
        return False
    store.events.record_source_event(ctx, _filtered_delete(template, reason, connection, now), "")
    erase_event_body(store, ctx, mail.event_id)
    return True


@dataclass(frozen=True, slots=True)
class SenderRetraction:
    removed: int
    # Gmail connections that are paused or disconnected: the store refuses writes for them, so
    # mail already stored from them was left as it is.
    untouched_connections: int = 0


def retract_sender(
    store: Store, ctx: TrustedContext, entry: str, now: datetime, mailboxes: Iterable[str] = ()
) -> SenderRetraction:
    """Retract every stored Gmail message from the excluded address or domain `entry`. The
    owner's own address is never touched, whatever the entry says. A retraction a crash cut
    short is finished first."""
    finish_erasures(store, ctx)
    own = {m.lower() for m in mailboxes}
    done = 0
    live = _gmail_connections(store, ctx)
    untouched = len(store.connections.list_connections(ctx, provider=GMAIL_PROVIDER)) - len(live)
    for connection in live:
        own_here = own | {connection.provider_principal.lower()}
        for mail in stored_mail(store, ctx, connection, untriaged_only=False):
            if mail.author is None or mail.author in own_here:
                continue
            if excluded_by(mail.author, {entry}) and retract_filtered(
                store, ctx, connection, mail, BulkReason.EXCLUDED_SENDER, now
            ):
                done += 1
    return SenderRetraction(done, untouched)


@dataclass(frozen=True, slots=True)
class RecheckResult:
    checked: int = 0
    retracted: int = 0
    gone: int = 0
    # The read stopped early (Google asked for fewer reads); running it again continues, because
    # what was already retracted is no longer selected.
    stopped_rate_limited: bool = False
    api_calls: int = 0


async def recheck_stored_bulk(
    store: Store,
    ctx: TrustedContext,
    api: GmailHeaderApi,
    *,
    now: Callable[[], datetime],
    get_rate: float = RECHECK_GETS_PER_SECOND,
    sleep: Sleep = anyio.sleep,
    limit: int | None = None,
) -> RecheckResult:
    """Ask Gmail for the headers of the pending, untriaged stored messages, one call each at
    `get_rate` a second, and retract the bulk ones. The cost is one `messages.get` with
    `format=metadata` (5 quota units) per message, and no body is fetched. Re-running it
    re-reads only the messages that are still stored and untriaged, never a retracted one."""
    if not 0 < get_rate <= 50:
        raise PaError(ErrorCategory.INVALID_INPUT, "get_rate must be in (0, 50]")
    finish_erasures(store, ctx)
    pause = 1.0 / get_rate
    checked = retracted = gone = calls = 0
    for connection in _gmail_connections(store, ctx):
        for mail in stored_mail(store, ctx, connection, untriaged_only=True):
            if limit is not None and calls >= limit:
                return RecheckResult(checked, retracted, gone, False, calls)
            if calls:
                await sleep(pause)
            calls += 1
            try:
                headers = await api.get_message_headers(mail.provider_id)
            except RateLimited:
                return RecheckResult(checked, retracted, gone, True, calls)
            except GmailMessageNotFound:
                gone += 1  # history reports its deletion
                continue
            except GmailMessageUnusable:
                continue
            if headers.id != mail.provider_id:
                continue  # the provider answered for another message: never act on it
            checked += 1
            own = connection.provider_principal.lower()
            address = sender_address(headers.from_)
            if address == own and "SENT" in headers.label_ids:
                continue
            reason = classify_bulk(headers.bulk)
            if reason is not None and retract_filtered(store, ctx, connection, mail, reason, now()):
                retracted += 1
    _LOG.info("gmail bulk re-check: %d read, %d retracted", checked, retracted)
    return RecheckResult(checked, retracted, gone, False, calls)
