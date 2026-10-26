"""Gmail read adapter: a `SourceAdapter` over a narrow `GmailApi` (D3.3; AD-3, H-14).

The adapter only reads. It lists a mailbox (rebuild) or replays Gmail history from a
`historyId` (incremental), fetches the messages it keeps and reports provider-normalized
events. It never decides obligations, never sends or drafts, never retries (the runner decides)
and never touches the database. The live HTTP `GmailApi` with OAuth is owner-gated (D3.6); the
types here are this module's own frozen dataclasses whose field names mirror the REST resources.

Message text is untrusted, and so is the From header: it is a header any sender can write, not
a transport fact. Event kind, time and thread come from provider fields; the author is the From
address, except that the owner's own address counts only on a message Gmail labels SENT, so an
inbound email cannot pass as owner-authored. The body is stored as text and nothing in it is read
as an instruction. Every ID is checked against a strict pattern before it can become a
`provider_id`, and every history ID is decimal before it can become a cursor token.

Not replayed (deferred): `labelsAdded` and `labelsRemoved` history records. A message that gains
or loses the filter label after the cursor is not seen until the next rebuild.
"""

from __future__ import annotations

import re
import unicodedata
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
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_SURROGATES = re.compile("[\ud800-\udfff]")
_HISTORY_ID_MAX_DIGITS = 20
_OFFSET_MAX_DIGITS = 9
_API_TOKEN_MAX_CHARS = 2048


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


def clean_text(text: str) -> str:
    """Replace lone surrogates with U+FFFD. They cannot be encoded as UTF-8, so one in a body
    would otherwise fail the hash or the insert for the whole batch; replacing keeps the
    message and shows the damage instead of dropping it silently."""
    return _SURROGATES.sub("�", text)


def message_text(subject: str, body: str) -> str:
    """Subject, a blank line, then the plain-text body, capped at `GMAIL_BODY_MAX_BYTES`.
    A cut text ends with `GMAIL_TRUNCATION_MARKER` so the truncation is visible, never silent."""
    text = clean_text(f"{subject}\n\n{body}")
    encoded = text.encode("utf-8")
    if len(encoded) <= GMAIL_BODY_MAX_BYTES:
        return text
    room = GMAIL_BODY_MAX_BYTES - len(GMAIL_TRUNCATION_MARKER.encode("utf-8"))
    # errors="ignore" drops a code point cut in half by the byte limit.
    return encoded[:room].decode("utf-8", errors="ignore") + GMAIL_TRUNCATION_MARKER


def sender_address(from_header: str) -> str | None:
    """The bare, lower-cased address of a From header, or None when it holds no address or the
    address has control, format (Cf, which includes bidi controls) or whitespace characters,
    which could make one handle look like another."""
    address = parseaddr(clean_text(from_header))[1].strip().lower()
    if "@" not in address:
        return None
    for char in address:
        if char.isspace() or unicodedata.category(char).startswith("C"):
            return None
    return address


def _invalid(what: str) -> PaError:
    # Never echoes the offending value: it is provider or mail content.
    return PaError(ErrorCategory.INVALID_INPUT, f"gmail {what} is invalid")


def _check_id(value: object, what: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise _invalid(what)
    return value


def _check_history_id(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isdecimal()
        or not 1 <= len(value) <= _HISTORY_ID_MAX_DIGITS
    ):
        raise _invalid("history id")
    return value


def _check_api_token(value: str | None) -> str | None:
    """An API page token is opaque but is embedded in this module's own token, so it must be
    printable text of sane length."""
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= _API_TOKEN_MAX_CHARS
        or any(unicodedata.category(c).startswith("C") for c in value)
    ):
        raise _invalid("page token")
    return value


@dataclass(frozen=True, slots=True)
class _Position:
    """Where a batch is: the rebuild's anchor historyId, how many items of the API page were
    already emitted (an oversized history page is split), and the API's own page token."""

    anchor: str | None = None
    offset: int = 0
    api_token: str | None = None

    def encode(self) -> str:
        """The runner keeps one opaque page token per batch, so a resumed run (a new process)
        has to find all of this in it."""
        return f"{self.anchor or ''}.{self.offset}.{self.api_token or ''}"

    @classmethod
    def decode(cls, page: str | None) -> _Position:
        if page is None:
            return cls()
        anchor, first, rest = page.partition(".")
        offset, second, api_token = rest.partition(".")
        if not first or not second or not offset.isascii() or not offset.isdecimal():
            raise _invalid("page token")
        if len(offset) > _OFFSET_MAX_DIGITS:
            raise _invalid("page token")
        return cls(
            anchor=_check_history_id(anchor) if anchor else None,
            offset=int(offset),
            api_token=_check_api_token(api_token or None),
        )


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
            position = _Position.decode(page)
            if token is None:
                return await self._rebuild_page(batch, position)
            return await self._incremental_page(batch, _check_history_id(token), position)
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

    async def _rebuild_page(self, batch: SyncBatch, position: _Position) -> ProviderPage:
        listing = await self._api.list_messages(self._labels, position.api_token)
        upcoming = _check_api_token(listing.next_page_token)
        self._require_progress(position.api_token, upcoming, len(listing.messages))
        if len(listing.messages) > SYNC_PAGE_MAX_ITEMS:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail listing page is too large")
        # Replay starts from the first listing's historyId: changes made while the listing runs
        # are picked up by the next incremental run, and a replayed message is a duplicate.
        anchor = position.anchor or _check_history_id(listing.history_id)
        refs = self._unique(self._checked(listing.messages))
        items = await self._staged_added(batch, self._in_labels(refs))
        if upcoming is None:
            return ProviderPage(items=items, final_token=anchor)
        return ProviderPage(items=items, next_page=_Position(anchor, 0, upcoming).encode())

    # --- incremental: replay history from the cursor's historyId ---------------------------

    async def _incremental_page(
        self, batch: SyncBatch, token: str, position: _Position
    ) -> ProviderPage:
        history = await self._api.list_history(token, position.api_token)
        history_id = _check_history_id(history.history_id)
        upcoming = _check_api_token(history.next_page_token)
        added = self._checked(m for record in history.history for m in record.messages_added)
        deleted = self._checked(m for record in history.history for m in record.messages_deleted)
        self._require_progress(position.api_token, upcoming, len(added) + len(deleted))
        # One ordered list of work, cut into pages before any body is fetched. Deletions are
        # erasure signals, so the label filter never drops one.
        work: list[tuple[bool, GmailMessageRef]] = [
            *((True, ref) for ref in self._in_labels(self._unique(added))),
            *((False, ref) for ref in self._unique(deleted)),
        ]
        stop = position.offset + SYNC_PAGE_MAX_ITEMS
        window = work[position.offset : stop]
        items = (
            *await self._staged_added(batch, [ref for is_add, ref in window if is_add]),
            *(self._deleted_event(batch, ref) for is_add, ref in window if not is_add),
        )
        if stop < len(work):
            return ProviderPage(
                items=items, next_page=_Position(None, stop, position.api_token).encode()
            )
        if upcoming is not None:
            return ProviderPage(items=items, next_page=_Position(None, 0, upcoming).encode())
        return ProviderPage(items=items, final_token=history_id)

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

    @staticmethod
    def _checked(refs: Iterable[GmailMessageRef]) -> list[GmailMessageRef]:
        """Every ID is checked before anything is fetched or staged. A provider ID is later
        used as a `provider_id`, whose reserved prefixes (`owner_command:`) must never be
        reachable from provider text."""
        checked = list(refs)
        for ref in checked:
            _check_id(ref.id, "message id")
            _check_id(ref.thread_id, "thread id")
        return checked

    @staticmethod
    def _unique(refs: Iterable[GmailMessageRef]) -> list[GmailMessageRef]:
        seen: set[str] = set()
        unique: list[GmailMessageRef] = []
        for ref in refs:
            if ref.id not in seen:
                seen.add(ref.id)
                unique.append(ref)
        return unique

    def _in_filter(self, label_ids: Iterable[str]) -> bool:
        return set(self._labels) <= set(label_ids)

    def _in_labels(self, refs: Iterable[GmailMessageRef]) -> list[GmailMessageRef]:
        """Selection before ingestion: a stub that names labels outside the filter is dropped
        before its body is fetched. Empty labels mean "not said" (a plain listing is already
        filtered server-side), not "outside"."""
        return [ref for ref in refs if not ref.label_ids or self._in_filter(ref.label_ids)]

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
            if message.id != ref.id:
                raise _invalid("message id")  # the provider answered for another message
            try:
                staged.append(self._added_event(batch, message))
            except PaError:
                raise
            except (ValueError, TypeError, OverflowError) as exc:
                # One malformed message (date out of range, bad zone, ...) must not surface the
                # provider's text; the batch ends as invalid input.
                raise _invalid("message") from exc
        return tuple(staged)

    def _added_event(self, batch: SyncBatch, message: GmailMessage) -> StagedEvent:
        _check_id(message.id, "message id")
        _check_id(message.thread_id, "thread id")
        text = message_text(message.subject, message.body)
        sent_at = instant_from_ms(message.internal_date_ms)
        return StagedEvent(
            event=self._event(
                batch,
                provider_id=message.id,
                revision=REVISION_ADDED,
                kind=EventKind.EMAIL,
                thread_id=message.thread_id,
                author=self._author(message),
                sent_at=sent_at,
                zone=message.zone,
                text=text,
            ),
            body=text,
        )

    def _author(self, message: GmailMessage) -> str | None:
        """The From header is a header, not a transport fact: anyone can write the owner's
        address in it. Triage treats the owner's handle as owner-authored, so the mailbox's own
        address counts as the author only on a message Gmail itself labels SENT."""
        address = sender_address(message.from_)
        if address is not None and address == self._mailbox.lower():
            return address if "SENT" in message.label_ids else None
        return address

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
