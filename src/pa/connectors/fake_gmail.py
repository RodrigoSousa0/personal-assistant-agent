"""An in-memory `GmailApi` for tests: a synthetic mailbox with a Gmail-shaped history log.

Synthetic data only, no network and no credentials. Like Gmail it numbers every change with a
rising `historyId`, lists messages and history in pages, answers 404 for history older than a
floor, and fails to fetch a deleted message. `on_call` runs before each API call so a test can
pause the connection between pages; `get_calls` records every body fetch so a test can prove a
message was never fetched. A listing normally carries no labels (like the real one); a fake
built with `label_stubs=True` or `ignore_label_filter=True` lets a test check that the adapter
also filters on its own side.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from pa.connectors.gmail import (
    GmailHistoryExpired,
    GmailHistoryPage,
    GmailHistoryRecord,
    GmailMessage,
    GmailMessageList,
    GmailMessageNotFound,
    GmailMessageRef,
)

FAKE_BASE_MS = 1_792_000_000_000  # 2026-10-14, synthetic
FAKE_STEP_MS = 60_000

CallHook = Callable[[str], None]


class FakeGmailApi:
    def __init__(
        self,
        *,
        page_size: int = 100,
        label_stubs: bool = False,
        ignore_label_filter: bool = False,
        history_script: Mapping[str | None, GmailHistoryPage] | None = None,
        fail_with: Exception | None = None,
        on_call: CallHook | None = None,
    ) -> None:
        self.page_size = page_size
        self.label_stubs = label_stubs
        self.ignore_label_filter = ignore_label_filter
        self.history_script = None if history_script is None else dict(history_script)
        self.fail_with = fail_with
        self.on_call = on_call
        self.history_id = 1000
        self.history_floor = 0
        self.get_calls: list[str] = []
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
        )
        self._messages[message_id] = message
        if message_id not in self._order:
            self._order.append(message_id)
        self._log.append(
            (self.history_id, GmailHistoryRecord(messages_added=(self._ref(message),)))
        )
        return message

    def delete_message(self, message_id: str) -> None:
        message = self._messages.pop(message_id)
        self.history_id += 1
        self._log.append(
            (self.history_id, GmailHistoryRecord(messages_deleted=(self._ref(message),)))
        )

    def expire_history_before(self, history_id: int) -> None:
        """Gmail keeps history for about a week; older start IDs answer 404."""
        self.history_floor = history_id

    # --- GmailApi --------------------------------------------------------------------------

    async def list_messages(
        self, label_ids: Sequence[str], page_token: str | None
    ) -> GmailMessageList:
        self.list_calls.append((tuple(label_ids), page_token))
        self._enter("list_messages")
        wanted = set(label_ids)
        # The token is the last message ID listed, like a key cursor: a message deleted after
        # it was listed does not shift the next page. `_order` keeps deleted IDs, so a token
        # naming a deleted message still has a position.
        after = 0 if page_token is None else self._order.index(page_token) + 1
        eligible = [
            self._messages[i]
            for i in self._order[after:]
            if i in self._messages
            and (self.ignore_label_filter or wanted <= set(self._messages[i].label_ids))
        ]
        window = eligible[: self.page_size]
        more = len(eligible) > self.page_size
        return GmailMessageList(
            messages=tuple(self._ref(m, force_labels=False) for m in window),
            next_page_token=window[-1].id if more else None,
            history_id=str(self.history_id),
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
        try:
            return self._messages[message_id]
        except KeyError:
            raise GmailMessageNotFound(message_id) from None

    # --- internals -------------------------------------------------------------------------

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
