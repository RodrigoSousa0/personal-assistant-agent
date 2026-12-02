"""The live `GmailApi`: read-only Gmail REST calls over httpx (D1.4; D3.3 seam, H-4, H-7).

It implements the same narrow protocol as `FakeGmailApi` and nothing more: `messages.list`,
`messages.get`, `history.list` and, for the history anchor, `users.getProfile`. There is no send,
draft, modify or delete call and the token carries no scope that could make one work.

Every failure is typed and carries a status or an exception class, never a response body (the
body can hold mail text). A rejected token is dropped from memory so the next call refreshes it;
nothing is retried here, because the runner owns retry policy. Message content passes through to
the adapter and is stored nowhere by this module.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from email.utils import getaddresses
from html.parser import HTMLParser
from typing import cast
from urllib.parse import quote

import httpx

from pa.connectors.gmail import (
    GmailHeaders,
    GmailHistoryExpired,
    GmailHistoryPage,
    GmailHistoryRecord,
    GmailLabelChange,
    GmailMessage,
    GmailMessageList,
    GmailMessageNotFound,
    GmailMessageRef,
    GmailMessageUnusable,
)
from pa.connectors.gmail_filter import BULK_HEADER_NAMES, bulk_headers_from
from pa.connectors.google_auth import AccessTokenSource, google_get
from pa.core.results import ErrorCategory, PaError

GMAIL_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_PAGE_SIZE = 100
_SERVICE = "gmail api"
_MAX_PART_DEPTH = 20
_MAX_PARTS = 500
_CHARSET = re.compile(r"charset\s*=\s*\"?([A-Za-z0-9._:-]+)", re.IGNORECASE)

type JsonObject = dict[str, object]


@dataclass(frozen=True, slots=True)
class GmailProfile:
    """`users.getProfile`: the mailbox address and its current history anchor."""

    email_address: str = field(repr=False)
    history_id: str


def _malformed() -> PaError:
    return PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gmail api answered with an unexpected shape")


def _obj(value: object) -> JsonObject:
    if not isinstance(value, dict):
        raise _malformed()
    return cast("JsonObject", value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise _malformed()
    return value


def _optional_str(value: object) -> str | None:
    return None if value is None else _str(value)


def _items(value: object) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _malformed()
    return cast("list[object]", value)


def _ref(value: object) -> GmailMessageRef:
    message = _obj(value)
    labels = tuple(_str(label) for label in _items(message.get("labelIds")))
    return GmailMessageRef(
        id=_str(message.get("id")), thread_id=_str(message.get("threadId")), label_ids=labels
    )


def _label_change(value: object) -> GmailLabelChange:
    """`labelsAdded[]` / `labelsRemoved[]`: the message (with its labels after the change) and
    the labels that changed."""
    change = _obj(value)
    return GmailLabelChange(
        message=_ref(change.get("message")),
        label_ids=tuple(_str(label) for label in _items(change.get("labelIds"))),
    )


def _history_id(value: object) -> str:
    # The API sends it as a decimal string; the adapter validates the digits.
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return _str(value)


# --- body extraction ---------------------------------------------------------------------------


class _TextFromHtml(HTMLParser):
    """Visible text only: script and style content is dropped and block tags break lines."""

    _BREAKS = frozenset({"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Sequence[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in self._BREAKS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in self._BREAKS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self._parts).splitlines())
        collapsed: list[str] = []
        for line in lines:
            if line or (collapsed and collapsed[-1]):
                collapsed.append(line)
        return "\n".join(collapsed).strip()


def _headers(part: JsonObject) -> dict[str, str]:
    found: dict[str, str] = {}
    for entry in _items(part.get("headers")):
        header = _obj(entry)
        found.setdefault(_str(header.get("name")).lower(), _str(header.get("value")))
    return found


def _all_headers(part: JsonObject) -> dict[str, list[str]]:
    """Every occurrence of every header, in order, for the bulk gate (a repeated header must not
    hide behind its first copy)."""
    found: dict[str, list[str]] = {}
    for entry in _items(part.get("headers")):
        header = _obj(entry)
        found.setdefault(_str(header.get("name")).lower(), []).append(_str(header.get("value")))
    return found


def _decode_part(part: JsonObject) -> str | None:
    body = _obj(part.get("body", {}))
    data = body.get("data")
    if not isinstance(data, str) or not data:
        return None
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        raise _malformed() from None
    match = _CHARSET.search(_headers(part).get("content-type", ""))
    charset = "utf-8"
    if match is not None:
        try:
            charset = codecs.lookup(match.group(1)).name
        except LookupError:
            charset = "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        # codecs.lookup also accepts non-text codecs (zlib, hex, rot13, idna); one such label
        # must not fail the whole page, so the part is read as UTF-8 instead.
        return raw.decode("utf-8", errors="replace")


def extract_text(payload: JsonObject) -> str:
    """The text/plain parts joined, else the text/html parts reduced to visible text. Parts with
    a filename are attachments and are skipped; the walk is bounded in depth and count."""
    plain: list[str] = []
    html: list[str] = []
    seen = 0
    stack: list[tuple[JsonObject, int]] = [(payload, 0)]
    while stack:
        part, depth = stack.pop()
        seen += 1
        if depth > _MAX_PART_DEPTH or seen > _MAX_PARTS:
            raise _malformed()
        children = _items(part.get("parts"))
        if children:
            stack.extend((_obj(child), depth + 1) for child in reversed(children))
            continue
        if part.get("filename"):
            continue
        mime = _optional_str(part.get("mimeType")) or ""
        text = _decode_part(part)
        if text is None:
            continue
        if mime.lower().startswith("text/plain"):
            # A blank plain part (a lone newline some senders add) must not hide the HTML body.
            if text.strip():
                plain.append(text)
        elif mime.lower().startswith("text/html"):
            converter = _TextFromHtml()
            converter.feed(text)
            converter.close()
            html.append(converter.text())
    return "\n".join(plain if plain else html)


def _message(body: JsonObject) -> GmailMessage:
    payload = _obj(body.get("payload"))
    headers = _headers(payload)
    internal_date = _str(body.get("internalDate"))
    if not internal_date.isascii() or not internal_date.isdecimal():
        raise _malformed()
    return GmailMessage(
        id=_str(body.get("id")),
        thread_id=_str(body.get("threadId")),
        internal_date_ms=int(internal_date),
        from_=headers.get("from", ""),
        to=tuple(address for _, address in getaddresses([headers.get("to", "")]) if address),
        subject=headers.get("subject", ""),
        body=extract_text(payload),
        label_ids=tuple(_str(label) for label in _items(body.get("labelIds"))),
        history_id=_history_id(body.get("historyId")),
        # The sender's zone is not a provider field; it is never guessed.
        zone=None,
        bulk=bulk_headers_from(_all_headers(payload)),
    )


def _message_headers(body: JsonObject) -> GmailHeaders:
    payload = _obj(body.get("payload"))
    headers = _headers(payload)
    return GmailHeaders(
        id=_str(body.get("id")),
        from_=headers.get("from", ""),
        label_ids=tuple(_str(label) for label in _items(body.get("labelIds"))),
        bulk=bulk_headers_from(_all_headers(payload)),
    )


# --- the client --------------------------------------------------------------------------------


class HttpGmailApi:
    """Satisfies `GmailApi`. `page_size` bounds `maxResults` for listings (at most 100)."""

    def __init__(
        self,
        tokens: AccessTokenSource,
        client: httpx.AsyncClient,
        *,
        page_size: int = MAX_PAGE_SIZE,
    ) -> None:
        if not 1 <= page_size <= MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        self._tokens = tokens
        self._client = client
        self._page_size = page_size

    async def _get(
        self,
        path: str,
        params: list[tuple[str, str]],
        *,
        call: str,
        passthrough: frozenset[int] = frozenset(),
    ) -> httpx.Response:
        return await google_get(
            self._client,
            self._tokens,
            _SERVICE,
            f"{GMAIL_BASE}{path}",
            params=params,
            passthrough=passthrough,
            call=call,
        )

    @staticmethod
    def _json(response: httpx.Response) -> JsonObject:
        try:
            return _obj(response.json())
        except ValueError:
            raise _malformed() from None

    async def get_profile(self) -> GmailProfile:
        body = self._json(await self._get("/profile", [], call="getProfile"))
        return GmailProfile(
            email_address=_str(body.get("emailAddress")),
            history_id=_history_id(body.get("historyId")),
        )

    async def list_messages(
        self,
        label_ids: Sequence[str],
        page_token: str | None,
        *,
        query: str | None = None,
        need_anchor: bool = True,
    ) -> GmailMessageList:
        # The listing carries no historyId, so the anchor is read first: anything that changes
        # while the listing runs is then replayed by the next incremental run, never missed.
        # Later pages of one rebuild already hold it in their token, so the adapter skips it.
        history_id = (await self.get_profile()).history_id if need_anchor else ""
        params = [("labelIds", label) for label in label_ids]
        if query is not None:
            params.append(("q", query))
        params.append(("maxResults", str(self._page_size)))
        if page_token is not None:
            params.append(("pageToken", page_token))
        body = self._json(await self._get("/messages", params, call="messages.list"))
        return GmailMessageList(
            messages=tuple(_ref(item) for item in _items(body.get("messages"))),
            next_page_token=_optional_str(body.get("nextPageToken")),
            history_id=history_id,
        )

    async def list_history(self, start_history_id: str, page_token: str | None) -> GmailHistoryPage:
        params = [
            ("startHistoryId", start_history_id),
            ("historyTypes", "messageAdded"),
            ("historyTypes", "messageDeleted"),
            ("historyTypes", "labelAdded"),
            ("historyTypes", "labelRemoved"),
            ("maxResults", str(self._page_size)),
        ]
        if page_token is not None:
            params.append(("pageToken", page_token))
        response = await self._get(
            "/history", params, call="history.list", passthrough=frozenset({404})
        )
        if response.status_code == 404:
            raise GmailHistoryExpired
        body = self._json(response)
        records: list[GmailHistoryRecord] = []
        for entry in _items(body.get("history")):
            record = _obj(entry)
            records.append(
                GmailHistoryRecord(
                    messages_added=tuple(
                        _ref(_obj(item).get("message"))
                        for item in _items(record.get("messagesAdded"))
                    ),
                    messages_deleted=tuple(
                        _ref(_obj(item).get("message"))
                        for item in _items(record.get("messagesDeleted"))
                    ),
                    labels_added=tuple(
                        _label_change(item) for item in _items(record.get("labelsAdded"))
                    ),
                    labels_removed=tuple(
                        _label_change(item) for item in _items(record.get("labelsRemoved"))
                    ),
                )
            )
        return GmailHistoryPage(
            history=tuple(records),
            next_page_token=_optional_str(body.get("nextPageToken")),
            history_id=_history_id(body.get("historyId")),
        )

    async def get_message(self, message_id: str) -> GmailMessage:
        response = await self._get(
            f"/messages/{quote(message_id, safe='')}",
            [("format", "full")],
            call="messages.get",
            passthrough=frozenset({404}),
        )
        if response.status_code == 404:
            raise GmailMessageNotFound
        body = self._json(response)  # a body that does not decode is a transient failure
        try:
            return _message(body)
        except PaError:
            # The resource decoded but is not a message this client can read (shape, part count,
            # nesting). That is this message's problem: the adapter quarantines it, where a
            # provider failure would pin the source to the page that lists it (D3.20b B4).
            raise GmailMessageUnusable from None

    async def get_message_headers(self, message_id: str) -> GmailHeaders:
        """`messages.get` with `format=metadata` and only the headers the bulk gate reads: no
        body part is returned, so the one-time re-check of stored mail never fetches text."""
        response = await self._get(
            f"/messages/{quote(message_id, safe='')}",
            [("format", "metadata"), *(("metadataHeaders", name) for name in BULK_HEADER_NAMES)],
            call="messages.get",
            passthrough=frozenset({404}),
        )
        if response.status_code == 404:
            raise GmailMessageNotFound
        try:
            return _message_headers(self._json(response))
        except PaError:
            raise GmailMessageUnusable from None
