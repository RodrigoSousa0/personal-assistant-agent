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

Scale and privacy (AD-27 owner decision 3 and item 7). The first sync is bounded to the last
`window_days` (90 by default) and leaves out the Promotions and Social categories, through a query
built here from a fixed vocabulary (never from free text). Both are part of the query fingerprint,
so changing either starts a clean rebuild; `coverage_start` tells the runtime which mail is not
ingested. The `messages.get` calls of one page run under a bounded semaphore (6 by default, 1 to 8)
and are staged in listing order. `getProfile` is read once per rebuild: the anchor then travels in
the page token.

Label replay: history is requested with `labelAdded` and `labelRemoved` as well. A message that
gains a selected label is fetched and staged as EMAIL under a new revision derived from its
history ID (`readded:<id>`), so a re-add after a label loss replaces the DELETE head; one that
loses a selected label is staged as a DELETE revision, which the routing slice treats as a
retraction (the text stays for audit; it is no longer used). Label changes on a message in an
excluded category are ignored, and so are added messages in one.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from typing import Protocol, TypeGuard

import anyio

from pa.connectors.base import RateLimited
from pa.connectors.gmail_filter import (
    NO_BULK_HEADERS,
    BulkHeaders,
    BulkReason,
    FilterCounters,
    SenderExclusions,
    classify_bulk,
    excluded_by,
)
from pa.core.canonical import content_hash, payload_hash, stable_key
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import (
    SYNC_BATCH_MAX_BYTES,
    SYNC_BATCH_MAX_ITEMS,
    SYNC_PAGE_MAX_ITEMS,
    AnchorProvenance,
    CursorExpired,
    EventKind,
    ProviderPage,
    QuarantineReason,
    RejectedItem,
    RevisionAuthority,
    SourceEvent,
    StagedEvent,
    SyncBatch,
    TemporalAnchor,
    TemporalPrecision,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.sync import COVERAGE_GAP_PREFIX, staged_size

GMAIL_PROVIDER = "gmail"
# The one quarantine row that records "mail older than what was ingested exists": a rebuild that
# met the batch cap stopped listing here (newest mail comes first) and published what fit. It names
# no message, so it is content-free; its reason is `over_size`, a staging limit. It is never
# released, because no real event shares its ID, so the gap stays visible in the sync state.
GMAIL_COVERAGE_GAP_ID = f"{COVERAGE_GAP_PREFIX}rebuild-cap"
GMAIL_COVERAGE_GAP_REVISION = "rebuild-cap"
GMAIL_BODY_MAX_BYTES = 64 * 1024
GMAIL_TRUNCATION_MARKER = "\n[truncated: message exceeded 64 KiB]"
# Gmail messages are immutable, so an added message has one revision. A deletion is its own
# revision: it cannot share "1" with the stored message because its (empty) content differs, and
# the event store rejects two contents under one identity.
REVISION_ADDED = "1"
REVISION_DELETED = "deleted"
# A message that gains a selected label in history gets a revision of its own, built from the
# message's history ID at the fetch (the ID of the change that last touched it, which for a
# re-add is the labelAdded record). Without it the re-add would repeat revision "1", a duplicate
# of the stored original, and the DELETE head left by the label loss would never be replaced:
# the message would stay retracted for good (D3.12). A rebuild, which lists the message as
# currently labelled, still stages "1".
REVISION_READDED_PREFIX = "readded:"
# Each label loss is a DELETE revision of its own (`lost:<history ID of the read that reported
# it>`). A second loss after a re-add must not repeat the first one's revision, which would be
# a duplicate: no head move, no retraction, and the re-added text would stay retrievable. A
# provider deletion (`messagesDeleted`) keeps the stable REVISION_DELETED: the message cannot
# come back, so repeating it is harmless.
REVISION_LOST_PREFIX = "lost:"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_SURROGATES = re.compile("[\ud800-\udfff]")
_HISTORY_ID_MAX_DIGITS = 20
_OFFSET_MAX_DIGITS = 9
_API_TOKEN_MAX_CHARS = 2048

DEFAULT_WINDOW_DAYS = 90
MAX_WINDOW_DAYS = 3650
# Two reads at a time: six in parallel tripped Google's undocumented cap on concurrent requests on
# every retry of a real first rebuild, which then never finished.
DEFAULT_CONCURRENCY = 2
# `messages.get` costs 5 quota units against 250 a second per user, so the rate is not the binding
# limit; this one keeps a rebuild from bursting. Wired where adapters are built for real use
# (`ops.sources`); an adapter built without it reads unpaced, as the fake-backed tests do.
DEFAULT_GETS_PER_SECOND = 10.0
# Reads are idempotent GETs, so a page may pause and repeat the reads a rate limit cut short. At
# most this many times per page; a longer wait is the sync runner's own backoff between slices.
BACKOFF_SECONDS = (2.0, 4.0, 8.0)
RETRY_AFTER_CAP_S = 60.0
_LOG = logging.getLogger(__name__)
MIN_CONCURRENCY = 1
MAX_CONCURRENCY = 8
# Gmail inbox-category labels and the `category:` search operator values they correspond to.
# The query is built from this table only, so no caller text can reach it.
GMAIL_CATEGORY_OPERATORS: dict[str, str] = {
    "CATEGORY_PERSONAL": "primary",
    "CATEGORY_SOCIAL": "social",
    "CATEGORY_PROMOTIONS": "promotions",
    "CATEGORY_UPDATES": "updates",
    "CATEGORY_FORUMS": "forums",
}
DEFAULT_EXCLUDE_CATEGORIES = ("CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL")


# --- the narrow API this adapter reads through -------------------------------------------------


class GmailApiError(Exception):
    """Any failure of the Gmail API call itself (the adapter reports it as source_unavailable)."""


class GmailHistoryExpired(GmailApiError):
    """The `startHistoryId` is too old: Gmail answers HTTP 404 and the mailbox must be relisted."""


class GmailMessageNotFound(GmailApiError):
    """The message was deleted between listing and fetching."""


class GmailMessageUnusable(GmailApiError):
    """The message resource arrived but cannot be read: more MIME parts or levels than the client
    allows, or a shape that is not a message. It is that one message's problem, not the
    provider's, so the adapter sets it aside (a quarantine row) instead of failing the page, which
    would pin the source to the page that lists it (D3.20b B4). Carries no message text."""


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
class GmailLabelChange:
    """`labelsAdded[]` or `labelsRemoved[]` of a history record: the message with its labels
    after the change, and the labels that were added or removed."""

    message: GmailMessageRef
    label_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GmailHistoryRecord:
    messages_added: tuple[GmailMessageRef, ...] = ()
    messages_deleted: tuple[GmailMessageRef, ...] = ()
    labels_added: tuple[GmailLabelChange, ...] = ()
    labels_removed: tuple[GmailLabelChange, ...] = ()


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
    # The list and automation headers the bulk gate reads (`pa.connectors.gmail_filter`).
    bulk: BulkHeaders = NO_BULK_HEADERS


@dataclass(frozen=True, slots=True)
class GmailHeaders:
    """`users.messages.get` with `format=metadata`: the From header and the bulk-gate headers
    only, no body. What the one-time re-check of stored mail reads."""

    id: str
    from_: str
    label_ids: tuple[str, ...]
    bulk: BulkHeaders


class GmailHeaderApi(Protocol):
    """The metadata read of the stored-mail re-check. Separate from `GmailApi` so the adapter's
    contract is unchanged."""

    async def get_message_headers(self, message_id: str) -> GmailHeaders:
        """Raises `GmailMessageNotFound` when the message is gone."""
        ...


class GmailApi(Protocol):
    """The three read calls the adapter needs. A live implementation is owner-gated."""

    async def list_messages(
        self,
        label_ids: Sequence[str],
        page_token: str | None,
        *,
        query: str | None = None,
        need_anchor: bool = True,
    ) -> GmailMessageList:
        """`query` is a Gmail search string built by the adapter. `need_anchor=False` lets the
        implementation skip reading the history anchor (the result's `history_id` is then
        empty): the adapter asks for it on the first page of a rebuild only."""
        ...

    async def list_history(self, start_history_id: str, page_token: str | None) -> GmailHistoryPage:
        """Raises `GmailHistoryExpired` when Gmail answers 404 for `start_history_id`."""
        ...

    async def get_message(self, message_id: str) -> GmailMessage:
        """Raises `GmailMessageNotFound` when the message is gone and `GmailMessageUnusable`
        when it cannot be read."""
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


def with_coverage_gap(rejected: tuple[RejectedItem, ...]) -> tuple[RejectedItem, ...]:
    """The rejected items of a page that ended at the batch cap, plus the coverage-gap row.

    A page holds at most `SYNC_PAGE_MAX_ITEMS` rejected items, and the gap row must always fit:
    were the page already full of them, the model would refuse the page and the rebuild would be
    abandoned, which is the loop the cap exists to end. The overflow is dropped from the end. What
    it names is mail the cap leaves out anyway, and the gap row records exactly that."""
    gap = RejectedItem(
        provider_id=GMAIL_COVERAGE_GAP_ID,
        revision=GMAIL_COVERAGE_GAP_REVISION,
        reason=QuarantineReason.OVER_SIZE,
    )
    return (*rejected[: SYNC_PAGE_MAX_ITEMS - 1], gap)


def _rejected(message_id: str, revision: str) -> RejectedItem:
    """A message set aside: identifiers and a reason, never a subject, sender or error text."""
    return RejectedItem(
        provider_id=message_id, revision=revision, reason=QuarantineReason.INVALID_ITEM
    )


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


Sleep = Callable[[float], Awaitable[None]]


def _is_failure(result: object) -> TypeGuard[Exception]:
    """An error that is not a message's own answer (gone or unusable stays in its slot)."""
    return isinstance(result, Exception) and not isinstance(
        result, (GmailMessageNotFound, GmailMessageUnusable)
    )


def _is_rate_limit(error: Exception) -> bool:
    return isinstance(error, PaError) and error.category is ErrorCategory.RATE_LIMITED


class _GetPace:
    """A token bucket of one token that refills at `rate` a second: each read takes the next free
    slot and waits for it, so reads are at least `1 / rate` apart however many are in flight. The
    slot is reserved before the wait, so concurrent tasks line up instead of waking together.
    Time comes from the injected clock and the wait from the injected `sleep`."""

    def __init__(self, rate: float, clock: Clock, sleep: Sleep) -> None:
        self._interval = 1.0 / rate
        self._clock = clock
        self._sleep = sleep
        self._next = clock.monotonic()

    async def wait(self) -> None:
        now = self._clock.monotonic()
        slot = max(now, self._next)
        self._next = slot + self._interval
        if slot > now:
            await self._sleep(slot - now)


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
        window_days: int = DEFAULT_WINDOW_DAYS,
        exclude_categories: Sequence[str] = DEFAULT_EXCLUDE_CATEGORIES,
        exclusions: SenderExclusions | None = None,
        counters: FilterCounters | None = None,
        concurrency: int = DEFAULT_CONCURRENCY,
        get_rate: float | None = None,
        sleep: Sleep | None = None,
        clock: Clock | None = None,
        batch_max_items: int = SYNC_BATCH_MAX_ITEMS,
        batch_max_bytes: int = SYNC_BATCH_MAX_BYTES,
    ) -> None:
        if not labels:
            raise PaError(ErrorCategory.INVALID_INPUT, "a Gmail adapter needs a label filter")
        if isinstance(window_days, bool) or not 1 <= window_days <= MAX_WINDOW_DAYS:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"gmail window_days must be between 1 and {MAX_WINDOW_DAYS}",
            )
        if isinstance(concurrency, bool) or not MIN_CONCURRENCY <= concurrency <= MAX_CONCURRENCY:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"gmail concurrency must be between {MIN_CONCURRENCY} and {MAX_CONCURRENCY}",
            )
        if any(category not in GMAIL_CATEGORY_OPERATORS for category in exclude_categories):
            # The vocabulary is fixed: a category outside it would be free text in the query.
            raise PaError(ErrorCategory.INVALID_INPUT, "gmail exclude category is not known")
        self._api = api
        self._owner_id = owner_id
        self._connection_id = connection_id
        self._mailbox = mailbox
        self._labels = tuple(sorted(set(labels)))
        self._window_days = window_days
        self._excluded = tuple(sorted(set(exclude_categories)))
        self._exclusions = exclusions
        self._counters = counters
        if get_rate is not None and not 0 < get_rate <= 50:
            raise PaError(ErrorCategory.INVALID_INPUT, "gmail get_rate must be in (0, 50]")
        self._concurrency = concurrency
        self._clock = clock or SystemClock()
        self._sleep: Sleep = sleep or anyio.sleep
        self._pace = None if get_rate is None else _GetPace(get_rate, self._clock, self._sleep)
        # Pauses taken because Google asked for fewer reads, over this adapter's life (a count,
        # for the log and for tests; never an ID).
        self.backoffs = 0
        if batch_max_items < 1 or batch_max_bytes < 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "gmail batch caps must be positive")
        # The store's caps by default. A rebuild stops here instead of running into them.
        self.batch_max_items = batch_max_items
        self.batch_max_bytes = batch_max_bytes

    def query_fingerprint(self) -> str:
        """Window and exclusions are part of what was synced, so changing them must not reuse a
        cursor: a different fingerprint starts a clean rebuild."""
        return payload_hash(
            {
                "provider": GMAIL_PROVIDER,
                "labels": list(self._labels),
                "window_days": self._window_days,
                "exclude_categories": list(self._excluded),
            }
        )

    @property
    def search_query(self) -> str:
        """The code-built `q` of a rebuild listing, e.g. `newer_than:90d -category:promotions`.
        It is made of the validated window and the fixed category vocabulary only."""
        parts = [f"newer_than:{self._window_days}d"]
        parts.extend(f"-category:{GMAIL_CATEGORY_OPERATORS[c]}" for c in self._excluded)
        return " ".join(parts)

    @property
    def coverage_start(self) -> datetime:
        """The start of the ingested window (aware UTC): mail before it is a visible coverage
        gap, not ingested. It is measured from the clock now, which is when a rebuild lists."""
        return self._clock.now().astimezone(UTC) - timedelta(days=self._window_days)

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
        # The anchor is read with the first page only; later pages carry it in the token.
        listing = await self._api.list_messages(
            self._labels,
            position.api_token,
            query=self.search_query,
            need_anchor=position.anchor is None,
        )
        upcoming = _check_api_token(listing.next_page_token)
        self._require_progress(position.api_token, upcoming, len(listing.messages))
        if len(listing.messages) > SYNC_PAGE_MAX_ITEMS:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail listing page is too large")
        # Replay starts from the first listing's historyId: changes made while the listing runs
        # are picked up by the next incremental run, and a replayed message is a duplicate.
        anchor = position.anchor or _check_history_id(listing.history_id)
        refs = self._in_labels(self._unique(self._checked(listing.messages)))
        # The batch cap (D3.20b S2). Over it the store abandons the batch and the next run fetches
        # every message again, every cycle. The listing is newest first, so stopping at the cap
        # keeps the newest mail: nothing beyond it is fetched, the page ends at the anchor (the
        # incremental run that follows replays what changed after the rebuild began) and one
        # quarantine row records that older mail was not ingested.
        room = max(self.batch_max_items - batch.staged_items, 0)
        capped = len(refs) > room
        items, rejected = await self._staged_added(batch, refs[:room])
        items, over_bytes = self._within_bytes(batch, items)
        total = batch.staged_items + len(items)  # rejected items are not staged rows
        capped = capped or over_bytes or (upcoming is not None and total >= self.batch_max_items)
        if capped:
            return ProviderPage(
                items=items, final_token=anchor, rejected=with_coverage_gap(rejected)
            )
        if upcoming is None:
            return ProviderPage(items=items, final_token=anchor, rejected=rejected)
        return ProviderPage(
            items=items, next_page=_Position(anchor, 0, upcoming).encode(), rejected=rejected
        )

    def _within_bytes(
        self, batch: SyncBatch, items: tuple[StagedEvent, ...]
    ) -> tuple[tuple[StagedEvent, ...], bool]:
        """The leading items whose size fits the batch's byte budget, and whether any was cut."""
        used = batch.staged_bytes
        for index, item in enumerate(items):
            used += staged_size(item.body, item.event)
            if used > self.batch_max_bytes:
                return items[:index], True
        return items, False

    # --- incremental: replay history from the cursor's historyId ---------------------------

    async def _incremental_page(
        self, batch: SyncBatch, token: str, position: _Position
    ) -> ProviderPage:
        history = await self._api.list_history(token, position.api_token)
        history_id = _check_history_id(history.history_id)
        upcoming = _check_api_token(history.next_page_token)
        records = history.history
        changed = [c for r in records for c in (*r.labels_added, *r.labels_removed)]
        seen = self._checked(
            [
                *(m for r in records for m in (*r.messages_added, *r.messages_deleted)),
                *(c.message for c in changed),
            ]
        )
        self._require_progress(position.api_token, upcoming, len(seen))
        # One ordered list of work, cut into pages before any body is fetched.
        work = self._history_work(records)
        stop = position.offset + SYNC_PAGE_MAX_ITEMS
        window = work[position.offset : stop]
        added, rejected = await self._staged_added(
            batch,
            [ref for is_add, ref, _ in window if is_add],
            readded={ref.id for is_add, ref, gained in window if is_add and gained},
        )
        items = (
            *added,
            *(
                self._deleted_event(
                    batch,
                    ref,
                    f"{REVISION_LOST_PREFIX}{history_id}" if via_label else REVISION_DELETED,
                )
                for is_add, ref, via_label in window
                if not is_add
            ),
        )
        if stop < len(work):
            return ProviderPage(
                items=items,
                next_page=_Position(None, stop, position.api_token).encode(),
                rejected=rejected,
            )
        if upcoming is not None:
            return ProviderPage(
                items=items, next_page=_Position(None, 0, upcoming).encode(), rejected=rejected
            )
        return ProviderPage(items=items, final_token=history_id, rejected=rejected)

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
        return [ref for ref in refs if self._added_is_wanted(ref)]

    def _in_excluded_category(self, label_ids: Iterable[str]) -> bool:
        return not set(self._excluded).isdisjoint(label_ids)

    def _history_work(
        self, records: Sequence[GmailHistoryRecord]
    ) -> list[tuple[bool, GmailMessageRef, bool]]:
        """The final disposition of each message in the replayed window: True fetches and stages
        it as EMAIL, False stages a DELETE revision. The last change wins, so a message added
        and then archived or deleted in the same window is never fetched. Adds come first, then
        deletes, each in order of first appearance, so paging is deterministic.

        A provider deletion is an erasure signal and is never dropped by the label filter. A
        label change counts only when it touches a selected label, and none counts on a message
        in an excluded category."""
        final: dict[str, tuple[bool, GmailMessageRef, bool]] = {}
        for record in records:
            for ref in record.messages_added:
                if self._added_is_wanted(ref):
                    final[ref.id] = (True, ref, False)
            for ref in record.messages_deleted:
                final[ref.id] = (False, ref, False)
            for change in record.labels_added:
                # An empty `label_ids` on the message means "not said": the fetch decides.
                if self._touches_selection(change) and self._added_is_wanted(change.message):
                    final[change.message.id] = (True, change.message, True)
            for change in record.labels_removed:
                # Gmail reports a message with no labels left as an empty list, so empty cannot
                # mean "not said" here: a removed selected label with the filter unmet is a loss.
                ref = change.message
                if (
                    self._touches_selection(change)
                    and not self._in_excluded_category(ref.label_ids)
                    and not self._in_filter(ref.label_ids)
                ):
                    final[ref.id] = (False, ref, True)
        return [
            *(entry for entry in final.values() if entry[0]),
            *(entry for entry in final.values() if not entry[0]),
        ]

    def _touches_selection(self, change: GmailLabelChange) -> bool:
        return not set(self._labels).isdisjoint(change.label_ids)

    def _added_is_wanted(self, ref: GmailMessageRef) -> bool:
        if self._in_excluded_category(ref.label_ids):
            return False
        return not ref.label_ids or self._in_filter(ref.label_ids)

    async def _fetch_all(
        self, refs: Sequence[GmailMessageRef]
    ) -> list[GmailMessage | GmailMessageNotFound | GmailMessageUnusable]:
        """`messages.get` for every ref, at most `concurrency` in flight and at most `get_rate` a
        second, results in the order of `refs`. A message that is gone or unusable is that
        message's answer and is kept in its slot without stopping the others. Any other failure
        is kept in its slot and stops tasks that have not started; the first one in listing order
        is raised and nothing is retried for it.

        A rate limit is the exception (reads are idempotent): the reads that have not finished
        wait (the provider's `Retry-After` up to a minute, else 2, 4, 8 s) and run again, at most
        three times, while the answers already in hand are kept. Then it is raised as it is, and
        the sync runner's own backoff takes over. Only `Exception` is caught, so cancellation still
        propagates."""
        results: list[GmailMessage | GmailMessageNotFound | GmailMessageUnusable | Exception | None]
        results = [None] * len(refs)
        pending = list(range(len(refs)))
        for attempt in range(len(BACKOFF_SECONDS) + 1):
            await self._fetch_pass(refs, pending, results)
            errors = [r for r in results if _is_failure(r)]
            if not errors:
                break
            hard = next((e for e in errors if not _is_rate_limit(e)), None)
            if hard is not None or attempt == len(BACKOFF_SECONDS):
                # The first failure in listing order, as the sequential loop raised it.
                raised = hard or errors[0]
                if isinstance(raised, RateLimited):
                    raised.backoffs = attempt  # what the activity log reports
                raise raised
            pause = self._backoff_seconds(errors, attempt)
            self.backoffs += 1
            _LOG.info(
                "gmail messages.get rate limited: backoff %d of %d, waiting %.1f s, %d reads left",
                attempt + 1,
                len(BACKOFF_SECONDS),
                pause,
                sum(1 for r in results if r is None or _is_failure(r)),
            )
            await self._sleep(pause)
            pending = [i for i, r in enumerate(results) if r is None or _is_failure(r)]
            for index in pending:
                results[index] = None
        fetched: list[GmailMessage | GmailMessageNotFound | GmailMessageUnusable] = []
        for result in results:
            if isinstance(result, (GmailMessageNotFound, GmailMessageUnusable)):
                fetched.append(result)
            elif isinstance(result, Exception):
                raise result
            elif result is not None:
                fetched.append(result)
        return fetched

    @staticmethod
    def _backoff_seconds(errors: Sequence[Exception], attempt: int) -> float:
        asked = [
            e.retry_after_s
            for e in errors
            if isinstance(e, RateLimited) and e.retry_after_s is not None
        ]
        if asked:
            return min(max(asked), RETRY_AFTER_CAP_S)
        return BACKOFF_SECONDS[attempt]

    async def _fetch_pass(
        self,
        refs: Sequence[GmailMessageRef],
        pending: Sequence[int],
        results: list[
            GmailMessage | GmailMessageNotFound | GmailMessageUnusable | Exception | None
        ],
    ) -> None:
        limiter = anyio.Semaphore(self._concurrency)
        failed = anyio.Event()

        async def fetch(index: int) -> None:
            async with limiter:
                if failed.is_set():
                    return
                try:
                    if self._pace is not None:
                        await self._pace.wait()
                    results[index] = await self._api.get_message(refs[index].id)
                except (GmailMessageNotFound, GmailMessageUnusable) as exc:
                    results[index] = exc
                except Exception as exc:
                    results[index] = exc
                    failed.set()

        async with anyio.create_task_group() as group:
            for index in pending:
                group.start_soon(fetch, index)

    async def _staged_added(
        self,
        batch: SyncBatch,
        refs: Sequence[GmailMessageRef],
        readded: Collection[str] = frozenset(),
    ) -> tuple[tuple[StagedEvent, ...], tuple[RejectedItem, ...]]:
        """The staged messages and the ones set aside. A message that cannot be used (the client's
        bounds, a date or zone out of range, an answer for another ID) becomes a content-free
        `RejectedItem` under the ID it was listed with, so one poison message cannot end the
        batch and be met again on every run (D3.20b B4). Provider or transport failures still
        raise: they say nothing about one message."""
        staged: list[StagedEvent] = []
        rejected: list[RejectedItem] = []
        left_out: dict[BulkReason, int] = {}
        # Read once per page, and before any message is judged: a list that cannot be read stops
        # the page (fail closed) rather than staging mail the owner may have excluded.
        excluded_senders = frozenset() if self._exclusions is None else self._exclusions.read()
        for ref, message in zip(refs, await self._fetch_all(refs), strict=True):
            if isinstance(message, GmailMessageNotFound):
                # Deleted since it was listed: history reports the deletion, so skipping the
                # fetch loses nothing and the batch need not fail on a race.
                continue
            revision = REVISION_READDED_PREFIX + "unusable" if ref.id in readded else REVISION_ADDED
            if isinstance(message, GmailMessageUnusable):
                rejected.append(_rejected(ref.id, revision))
                continue
            if not self._in_filter(message.label_ids):
                continue  # a stub without labels turned out to be outside the filter
            if self._in_excluded_category(message.label_ids):
                continue  # the listing's exclusion is server-side; this is the second check
            if message.id != ref.id:
                # The provider answered for another message: set aside under the listed ID,
                # never the one it made up.
                rejected.append(_rejected(ref.id, revision))
                continue
            reason = self._left_out(message, excluded_senders)
            if reason is not None:
                # Not staged, body dropped here: only the reason is counted.
                left_out[reason] = left_out.get(reason, 0) + 1
                continue
            try:
                if ref.id in readded:
                    revision = REVISION_READDED_PREFIX + _check_history_id(message.history_id)
                staged.append(self._added_event(batch, message, revision))
            except PaError as exc:
                if exc.category is not ErrorCategory.INVALID_INPUT:
                    raise
                rejected.append(_rejected(ref.id, revision))
            except (ValueError, TypeError, OverflowError):
                # One malformed message (date out of range, bad zone, ...): its text is not
                # surfaced and no cause is chained.
                rejected.append(_rejected(ref.id, revision))
        if self._counters is not None:
            self._counters.record(left_out)
        return tuple(staged), tuple(rejected)

    def _left_out(
        self, message: GmailMessage, excluded_senders: frozenset[str]
    ) -> BulkReason | None:
        """Why this message is not read, or None. The owner's own sent mail is never left out; the
        test is the one that makes a message owner-authored (From is the mailbox and Gmail labels
        it SENT), so an inbound message cannot claim the exemption by writing the owner's
        address."""
        address = sender_address(message.from_)
        if address is not None and address == self._mailbox.lower() and "SENT" in message.label_ids:
            return None
        if excluded_by(address, excluded_senders):
            return BulkReason.EXCLUDED_SENDER
        return classify_bulk(message.bulk)

    def _added_event(
        self, batch: SyncBatch, message: GmailMessage, revision: str = REVISION_ADDED
    ) -> StagedEvent:
        _check_id(message.id, "message id")
        _check_id(message.thread_id, "thread id")
        text = message_text(message.subject, message.body)
        sent_at = instant_from_ms(message.internal_date_ms)
        return StagedEvent(
            event=self._event(
                batch,
                provider_id=message.id,
                revision=revision,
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

    def _deleted_event(
        self, batch: SyncBatch, ref: GmailMessageRef, revision: str = REVISION_DELETED
    ) -> StagedEvent:
        return StagedEvent(
            event=self._event(
                batch,
                provider_id=ref.id,
                revision=revision,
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
