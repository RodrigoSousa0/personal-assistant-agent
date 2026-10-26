"""Gmail read adapter: a `SourceAdapter` over a narrow `GmailApi` (D3.3; AD-3, H-14).

The adapter only reads. It lists a mailbox (rebuild) or replays Gmail history from a
`historyId` (incremental), fetches the messages it keeps and reports provider-normalized
events. It never decides obligations, never sends or drafts, never retries (the runner decides)
and never touches the database. The live HTTP `GmailApi` with OAuth is owner-gated (D3.6); the
types here are this module's own frozen dataclasses whose field names mirror the REST resources.

Message text is untrusted. Event kind, author and times come from transport fields only; the
body is stored as text and nothing in it is read as an instruction.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Protocol

from pa.core.canonical import content_hash, payload_hash, stable_key
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    SYNC_PAGE_MAX_ITEMS,
    AnchorProvenance,
    CursorExpired,
    EventKind,
    ProviderPage,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError

GMAIL_PROVIDER = "gmail"
GMAIL_BODY_MAX_BYTES = 64 * 1024
GMAIL_TRUNCATION_MARKER = "\n[truncated: message exceeded 64 KiB]"
# Gmail messages are immutable, so an added message has one revision. A deletion is its own
# revision: it cannot share "1" with the stored message because its (empty) content differs, and
# the event store rejects two contents under one identity.
REVISION_ADDED = "1"
REVISION_DELETED = "deleted"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TOKEN_SEPARATOR = "."  # noqa: S105  # joins a page position, not a credential


# --- the narrow API this adapter reads through -------------------------------------------------


class GmailApiError(Exception):
    """Any failure of the Gmail API call itself (the adapter reports it as source_unavailable)."""


class GmailHistoryExpired(GmailApiError):
    """The `startHistoryId` is too old: Gmail answers HTTP 404 and the mailbox must be relisted."""


class GmailMessageNotFound(GmailApiError):
    """The message was deleted between listing and fetching."""


@dataclass(frozen=True, slots=True)
class GmailMessageRef:
    """`users.messages` stub, as a listing or a history record carries it before the fetch.
    Empty `label_ids` means the API did not say (a plain listing never does)."""

    id: str
    thread_id: str
    label_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GmailMessageList:
    messages: tuple[GmailMessageRef, ...]
    next_page_token: str | None
    history_id: str


@dataclass(frozen=True, slots=True)
class GmailHistoryRecord:
    messages_added: tuple[GmailMessageRef, ...] = ()
    messages_deleted: tuple[GmailMessageRef, ...] = ()


@dataclass(frozen=True, slots=True)
class GmailHistoryPage:
    history: tuple[GmailHistoryRecord, ...]
    next_page_token: str | None
    history_id: str


@dataclass(frozen=True, slots=True)
class GmailMessage:
    """`users.messages.get` reduced to the plain-text part. `from_` is the raw From header."""

    id: str
    thread_id: str
    internal_date_ms: int
    from_: str
    to: tuple[str, ...]
    subject: str
    body: str
    label_ids: tuple[str, ...]
    history_id: str
    # The sender's zone when the provider reveals one; never defaulted.
    zone: str | None = None


class GmailApi(Protocol):
    """The three read calls the adapter needs. A live implementation is owner-gated."""

    async def list_messages(
        self, label_ids: Sequence[str], page_token: str | None
    ) -> GmailMessageList: ...

    async def list_history(self, start_history_id: str, page_token: str | None) -> GmailHistoryPage:
        """Raises `GmailHistoryExpired` when Gmail answers 404 for `start_history_id`."""
        ...

    async def get_message(self, message_id: str) -> GmailMessage:
        """Raises `GmailMessageNotFound` when the message is gone."""
        ...


# --- normalization -----------------------------------------------------------------------------


def instant_from_ms(internal_date_ms: int) -> datetime:
    """Aware UTC instant for a Gmail `internalDate`; integer arithmetic keeps it exact."""
    return _EPOCH + timedelta(milliseconds=internal_date_ms)


def message_text(subject: str, body: str) -> str:
    """Subject, a blank line, then the plain-text body, capped at `GMAIL_BODY_MAX_BYTES`.
    A cut text ends with `GMAIL_TRUNCATION_MARKER` so the truncation is visible, never silent."""
    text = f"{subject}\n\n{body}"
    encoded = text.encode("utf-8")
    if len(encoded) <= GMAIL_BODY_MAX_BYTES:
        return text
    room = GMAIL_BODY_MAX_BYTES - len(GMAIL_TRUNCATION_MARKER.encode("utf-8"))
    # errors="ignore" drops a code point cut in half by the byte limit.
    return encoded[:room].decode("utf-8", errors="ignore") + GMAIL_TRUNCATION_MARKER


def sender_address(from_header: str) -> str | None:
    """The bare, lower-cased address of a From header, or None when it holds no address."""
    address = parseaddr(from_header)[1].strip().lower()
    return address if "@" in address else None


def _join_page_token(anchor_history: str | None, api_token: str) -> str:
    """The runner stores one opaque page token per batch. A rebuild also has to carry the first
    listing's historyId to its last page, so a resumed run (a new process) still has it."""
    return f"{anchor_history or ''}{_TOKEN_SEPARATOR}{api_token}"


def _split_page_token(page: str | None) -> tuple[str | None, str | None]:
    if page is None:
        return None, None
    anchor, separator, api_token = page.partition(_TOKEN_SEPARATOR)
    if not separator or not api_token:
        raise PaError(ErrorCategory.INVALID_INPUT, "malformed gmail page token")
    return (anchor or None), api_token


class GmailAdapter:
    """Satisfies `SourceAdapter` for one owner, one connection and one label filter."""

    provider = GMAIL_PROVIDER

    def __init__(
        self,
        api: GmailApi,
        *,
        owner_id: OwnerId,
        connection_id: ConnectionId,
        mailbox: str,
        labels: Sequence[str] = ("INBOX",),
        clock: Clock | None = None,
    ) -> None:
        if not labels:
            raise PaError(ErrorCategory.INVALID_INPUT, "a Gmail adapter needs a label filter")
        self._api = api
        self._owner_id = owner_id
        self._connection_id = connection_id
        self._mailbox = mailbox
        self._labels = tuple(sorted(set(labels)))
        self._clock = clock or SystemClock()

    def query_fingerprint(self) -> str:
        return payload_hash({"provider": GMAIL_PROVIDER, "labels": list(self._labels)})

    async def fetch_page(
        self, batch: SyncBatch, token: str | None, page: str | None
    ) -> ProviderPage | CursorExpired:
        if batch.owner_id != self._owner_id or batch.connection_id != self._connection_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "batch belongs to another connection")
        try:
            if token is None:
                return await self._rebuild_page(batch, page)
            return await self._incremental_page(batch, token, page)
        except GmailHistoryExpired:
            return CursorExpired(provider_status=404)
        except PaError:
            raise
        except Exception as exc:
            # Provider text can carry mail content, so only the exception type is kept.
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, f"gmail api failed ({type(exc).__name__})"
            ) from exc

    # --- rebuild: list the mailbox, fetch each kept message --------------------------------

    async def _rebuild_page(self, batch: SyncBatch, page: str | None) -> ProviderPage:
        anchor_history, api_token = _split_page_token(page)
        listing = await self._api.list_messages(self._labels, api_token)
        self._require_progress(api_token, listing.next_page_token, len(listing.messages))
        if len(listing.messages) > SYNC_PAGE_MAX_ITEMS:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail listing page is too large")
        # Replay starts from the first listing's historyId: changes made while the listing runs
        # are picked up by the next incremental run, and a replayed message is a duplicate.
        anchor_history = anchor_history or listing.history_id
        items = await self._staged_added(batch, self._selected(listing.messages))
        if listing.next_page_token is None:
            return ProviderPage(items=items, final_token=anchor_history)
        return ProviderPage(
            items=items, next_page=_join_page_token(anchor_history, listing.next_page_token)
        )

    # --- incremental: replay history from the cursor's historyId ---------------------------

    async def _incremental_page(
        self, batch: SyncBatch, token: str, page: str | None
    ) -> ProviderPage:
        _, api_token = _split_page_token(page)
        history = await self._api.list_history(token, api_token)
        added = [m for record in history.history for m in record.messages_added]
        deleted = [m for record in history.history for m in record.messages_deleted]
        self._require_progress(api_token, history.next_page_token, len(added) + len(deleted))
        items = (
            *await self._staged_added(batch, self._selected(added)),
            *self._staged_deleted(batch, self._selected(deleted)),
        )
        if len(items) > SYNC_PAGE_MAX_ITEMS:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail history page is too large")
        if history.next_page_token is None:
            return ProviderPage(items=items, final_token=history.history_id)
        return ProviderPage(items=items, next_page=_join_page_token(None, history.next_page_token))

    # --- selection and normalization -------------------------------------------------------

    @staticmethod
    def _require_progress(requested: str | None, upcoming: str | None, count: int) -> None:
        """A page that names the page it was asked for would be fetched again forever, so it is
        an error (an empty one is the case that matters; one with items cannot be trusted
        either)."""
        if upcoming is not None and upcoming == requested:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE,
                "gmail returned a page that repeats its own token"
                + (" with no items" if count == 0 else ""),
            )

    def _in_filter(self, label_ids: Iterable[str]) -> bool:
        return set(self._labels) <= set(label_ids)

    def _selected(self, refs: Iterable[GmailMessageRef]) -> tuple[GmailMessageRef, ...]:
        """Selection before ingestion: a stub that names labels outside the filter is dropped
        before its body is fetched. Empty labels mean "not said" (a plain listing is already
        filtered server-side), not "outside". Each message ID appears once."""
        seen: set[str] = set()
        kept: list[GmailMessageRef] = []
        for ref in refs:
            if ref.id in seen or (ref.label_ids and not self._in_filter(ref.label_ids)):
                continue
            seen.add(ref.id)
            kept.append(ref)
        return tuple(kept)

    async def _staged_added(
        self, batch: SyncBatch, refs: Sequence[GmailMessageRef]
    ) -> tuple[StagedEvent, ...]:
        staged: list[StagedEvent] = []
        for ref in refs:
            try:
                message = await self._api.get_message(ref.id)
            except GmailMessageNotFound:
                # Deleted since it was listed: history reports the deletion, so skipping the
                # fetch loses nothing and the batch need not fail on a race.
                continue
            if not self._in_filter(message.label_ids):
                continue  # a stub without labels turned out to be outside the filter
            staged.append(self._added_event(batch, message))
        return tuple(staged)

    def _staged_deleted(
        self, batch: SyncBatch, refs: Sequence[GmailMessageRef]
    ) -> tuple[StagedEvent, ...]:
        return tuple(self._deleted_event(batch, ref) for ref in refs)

    def _added_event(self, batch: SyncBatch, message: GmailMessage) -> StagedEvent:
        text = message_text(message.subject, message.body)
        sent_at = instant_from_ms(message.internal_date_ms)
        return StagedEvent(
            event=self._event(
                batch,
                provider_id=message.id,
                revision=REVISION_ADDED,
                kind=EventKind.EMAIL,
                thread_id=message.thread_id,
                author=sender_address(message.from_),
                sent_at=sent_at,
                zone=message.zone,
                text=text,
            ),
            body=text,
        )

    def _deleted_event(self, batch: SyncBatch, ref: GmailMessageRef) -> StagedEvent:
        return StagedEvent(
            event=self._event(
                batch,
                provider_id=ref.id,
                revision=REVISION_DELETED,
                kind=EventKind.DELETE,
                thread_id=ref.thread_id,
                author=None,
                sent_at=None,
                zone=None,
                text="",
            ),
            body="",
        )

    def _event(
        self,
        batch: SyncBatch,
        *,
        provider_id: str,
        revision: str,
        kind: EventKind,
        thread_id: str,
        author: str | None,
        sent_at: datetime | None,
        zone: str | None,
        text: str,
    ) -> SourceEvent:
        observed_at = self._clock.now()
        # The ID is a function of the event identity, so a replayed message is the same event.
        digest = stable_key(
            "event", batch.owner_id, batch.connection_id, provider_id, revision
        )  # fmt: skip
        if sent_at is None:
            # A deletion carries no message timestamp; the anchor records that it is unknown.
            anchor = TemporalAnchor(
                precision=TemporalPrecision.UNKNOWN, provenance=AnchorProvenance.UNKNOWN
            )
        else:
            anchor = TemporalAnchor(
                precision=TemporalPrecision.INSTANT,
                provenance=AnchorProvenance.PROVIDER_TIMESTAMP,
                at=sent_at,
                zone=zone,
            )
        return SourceEvent(
            event_id=EventId("evt_" + digest[7:39]),
            owner_id=batch.owner_id,
            connection_id=batch.connection_id,
            connection_generation=batch.connection_generation,
            provider_id=provider_id,
            revision=revision,
            revision_authority=RevisionAuthority.PROVIDER_ORDERED,
            event_kind=kind,
            provider_principal=self._mailbox,
            resource_id=thread_id,
            author_handle=author,
            source_created_at=sent_at,
            anchor=anchor,
            observed_at=observed_at,
            content_hash=content_hash(text),
        )
