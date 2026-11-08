"""An in-memory `GmailApi` for tests: a synthetic mailbox with a Gmail-shaped history log.

Synthetic data only, no network and no credentials. Like Gmail it numbers every change with a
rising `historyId`, lists messages and history in pages, answers 404 for history older than a
floor, and fails to fetch a deleted message. `on_call` runs before each API call so a test can
pause the connection between pages; `get_calls` records every body fetch so a test can prove a
message was never fetched. A listing normally carries no labels (like the real one); a fake
built with `label_stubs=True` or `ignore_label_filter=True` lets a test check that the adapter
also filters on its own side. `ignore_query=True` lists regardless of `q`, for tests that need
a message the window would leave out (a poisoned date).

D3.10: the listing honours the two query forms the adapter builds, `newer_than:<n>d` (against a
fixed fake "now") and `-category:<name>`, and rejects any other term, so an adapter bug cannot
pass as a working query. `profile_calls` counts anchor reads, `max_in_flight` measures how many
`get_message` calls overlapped, and `latency` makes each one take that many seconds.
`add_label` and `remove_label` write `labelsAdded` and `labelsRemoved` history records.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import replace

import anyio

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
from pa.connectors.gmail_filter import NO_BULK_HEADERS, BulkHeaders

FAKE_BASE_MS = 1_792_000_000_000  # 2026-10-14, synthetic
FAKE_STEP_MS = 60_000
_DAY_MS = 86_400_000
FAKE_NOW_MS = FAKE_BASE_MS + 12 * _DAY_MS  # 2026-10-26: the "now" `newer_than` counts back from
_CATEGORY_LABELS = {
    "primary": "CATEGORY_PERSONAL",
    "social": "CATEGORY_SOCIAL",
    "promotions": "CATEGORY_PROMOTIONS",
    "updates": "CATEGORY_UPDATES",
    "forums": "CATEGORY_FORUMS",
}
_NEWER_THAN = re.compile(r"newer_than:(\d{1,4})d")
_NOT_CATEGORY = re.compile(r"-category:([a-z]+)")

CallHook = Callable[[str], None]


class FakeGmailApi:
    def __init__(
        self,
        *,
        page_size: int = 100,
        label_stubs: bool = False,
        ignore_label_filter: bool = False,
        ignore_query: bool = False,
        history_script: Mapping[str | None, GmailHistoryPage] | None = None,
        fail_with: Exception | None = None,
        on_call: CallHook | None = None,
        latency: float = 0.0,
        now_ms: int = FAKE_NOW_MS,
        unusable_ids: Collection[str] = (),
    ) -> None:
        self.page_size = page_size
        self.label_stubs = label_stubs
        self.ignore_label_filter = ignore_label_filter
        self.ignore_query = ignore_query
        self.history_script = None if history_script is None else dict(history_script)
        self.fail_with = fail_with
        self.on_call = on_call
        self.latency = latency
        self.now_ms = now_ms
        # Messages the live client would refuse to read (over its part or nesting bound).
        self.unusable_ids = frozenset(unusable_ids)
        self.history_id = 1000
        self.profile_calls = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.list_queries: list[str | None] = []
        self.history_floor = 0
        self.get_calls: list[str] = []
        self.header_calls: list[str] = []
        self.list_calls: list[tuple[tuple[str, ...], str | None]] = []
        self.history_calls: list[tuple[str, str | None]] = []
        self._messages: dict[str, GmailMessage] = {}
        self._log: list[tuple[int, GmailHistoryRecord]] = []
        self._count = 0
        self._order: list[str] = []

    # --- mailbox changes (test setup) ------------------------------------------------------

    def add_message(
        self,
        message_id: str,
        *,
        subject: str = "Synthetic subject",
        body: str = "Synthetic body.",
        labels: Sequence[str] = ("INBOX",),
        from_: str = "Sender Example <sender@example.test>",
        to: Sequence[str] = ("owner@example.test",),
        internal_date_ms: int | None = None,
        zone: str | None = None,
        bulk: BulkHeaders = NO_BULK_HEADERS,
    ) -> GmailMessage:
        self._count += 1
        self.history_id += 1
        message = GmailMessage(
            id=message_id,
            thread_id=f"thr_{message_id}",
            internal_date_ms=internal_date_ms
            if internal_date_ms is not None
            else FAKE_BASE_MS + self._count * FAKE_STEP_MS,
            from_=from_,
            to=tuple(to),
            subject=subject,
            body=body,
            label_ids=tuple(labels),
            history_id=str(self.history_id),
            zone=zone,
            bulk=bulk,
        )
        self._messages[message_id] = message
        if message_id not in self._order:
            self._order.append(message_id)
        self._log.append(
            (self.history_id, GmailHistoryRecord(messages_added=(self._ref(message),)))
        )
        return message

    def set_bulk(self, message_id: str, bulk: BulkHeaders) -> None:
        """Give a message list headers after it was first read: mail stored before the gate
        existed, which only a headers read can reveal as bulk. Writes no history record."""
        self._messages[message_id] = replace(self._messages[message_id], bulk=bulk)

    def delete_message(self, message_id: str) -> None:
        message = self._messages.pop(message_id)
        self.history_id += 1
        self._log.append(
            (self.history_id, GmailHistoryRecord(messages_deleted=(self._ref(message),)))
        )

    def add_label(self, message_id: str, label: str) -> None:
        self._change_labels(message_id, label, added=True)

    def remove_label(self, message_id: str, label: str) -> None:
        self._change_labels(message_id, label, added=False)

    def _change_labels(self, message_id: str, label: str, *, added: bool) -> None:
        old = self._messages[message_id]
        labels = (*old.label_ids, label) if added else tuple(x for x in old.label_ids if x != label)
        self.history_id += 1
        message = replace(old, label_ids=labels, history_id=str(self.history_id))
        self._messages[message_id] = message
        change = GmailLabelChange(message=self._ref(message), label_ids=(label,))
        record = (
            GmailHistoryRecord(labels_added=(change,))
            if added
            else GmailHistoryRecord(labels_removed=(change,))
        )
        self._log.append((self.history_id, record))

    def expire_history_before(self, history_id: int) -> None:
        """Gmail keeps history for about a week; older start IDs answer 404."""
        self.history_floor = history_id

    # --- GmailApi --------------------------------------------------------------------------

    async def list_messages(
        self,
        label_ids: Sequence[str],
        page_token: str | None,
        *,
        query: str | None = None,
        need_anchor: bool = True,
    ) -> GmailMessageList:
        self.list_calls.append((tuple(label_ids), page_token))
        self.list_queries.append(query)
        self._enter("list_messages")
        if need_anchor:
            self.profile_calls += 1
        wanted = set(label_ids)
        keep = self._query_filter(None if self.ignore_query else query)
        # The token is the last message ID listed, like a key cursor: a message deleted after
        # it was listed does not shift the next page. `_order` keeps deleted IDs, so a token
        # naming a deleted message still has a position.
        after = 0 if page_token is None else self._order.index(page_token) + 1
        eligible = [
            self._messages[i]
            for i in self._order[after:]
            if i in self._messages
            and (self.ignore_label_filter or wanted <= set(self._messages[i].label_ids))
            and keep(self._messages[i])
        ]
        window = eligible[: self.page_size]
        more = len(eligible) > self.page_size
        return GmailMessageList(
            messages=tuple(self._ref(m, force_labels=False) for m in window),
            next_page_token=window[-1].id if more else None,
            history_id=str(self.history_id) if need_anchor else "",
        )

    async def list_history(self, start_history_id: str, page_token: str | None) -> GmailHistoryPage:
        self.history_calls.append((start_history_id, page_token))
        self._enter("list_history")
        if self.history_script is not None:
            return self.history_script[page_token]
        if int(start_history_id) < self.history_floor:
            raise GmailHistoryExpired("startHistoryId is too old")
        records = [record for number, record in self._log if number > int(start_history_id)]
        start = int(page_token or 0)
        window = records[start : start + self.page_size]
        more = start + self.page_size < len(records)
        return GmailHistoryPage(
            history=tuple(window),
            next_page_token=str(start + self.page_size) if more else None,
            history_id=str(self.history_id),
        )

    async def get_message(self, message_id: str) -> GmailMessage:
        self.get_calls.append(message_id)
        self._enter("get_message")
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.latency:
                await anyio.sleep(self.latency)
            if message_id in self.unusable_ids:
                raise GmailMessageUnusable
            try:
                return self._messages[message_id]
            except KeyError:
                raise GmailMessageNotFound(message_id) from None
        finally:
            self.in_flight -= 1

    async def get_message_headers(self, message_id: str) -> GmailHeaders:
        """The metadata read (`GmailHeaderApi`); `header_calls` records it so a test can prove no
        body fetch happened."""
        self.header_calls.append(message_id)
        self._enter("get_message_headers")
        try:
            message = self._messages[message_id]
        except KeyError:
            raise GmailMessageNotFound(message_id) from None
        return GmailHeaders(message.id, message.from_, message.label_ids, message.bulk)

    # --- internals -------------------------------------------------------------------------

    def _query_filter(self, query: str | None) -> Callable[[GmailMessage], bool]:
        """The messages a `q` of `newer_than:<n>d` and `-category:<name>` terms lets through."""
        if not query:
            return lambda _message: True
        oldest_ms = 0
        excluded: set[str] = set()
        for term in query.split():
            newer = _NEWER_THAN.fullmatch(term)
            category = _NOT_CATEGORY.fullmatch(term)
            if newer is not None:
                oldest_ms = max(oldest_ms, self.now_ms - int(newer.group(1)) * _DAY_MS)
            elif category is not None and category.group(1) in _CATEGORY_LABELS:
                excluded.add(_CATEGORY_LABELS[category.group(1)])
            else:
                raise ValueError(f"the fake does not understand the query term {term!r}")
        return lambda m: m.internal_date_ms >= oldest_ms and excluded.isdisjoint(m.label_ids)

    def _enter(self, name: str) -> None:
        if self.on_call is not None:
            self.on_call(name)
        if self.fail_with is not None:
            raise self.fail_with

    def _ref(self, message: GmailMessage, *, force_labels: bool = True) -> GmailMessageRef:
        with_labels = force_labels or self.label_stubs
        return GmailMessageRef(
            id=message.id,
            thread_id=message.thread_id,
            label_ids=message.label_ids if with_labels else (),
        )
