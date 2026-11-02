"""Which of John AI's notices an owner question was a swipe-reply to (D4.17a, AD-30).

A swipe-reply in the control chat quotes one earlier message. When that message is one John AI
sent (a reminder, a new-task notice, an answer), the reply is the owner talking about it, and
"done" means that notice's task. Three facts make that work, and each is a fact of the transport
and the database, never a reading of the owner's words:

1. the router accepts a quote only when it names a message John AI itself sent;
2. the loop records which message the stored question quoted (`QuotedReplies.record`);
3. the quoted message resolves through the action receipt (`sent_messages`, by
   `ActionService.find_by_sent_message`) to the notice's `task_ref`.

**Where it is kept.** A question row has no column for the quote (and a migration is out of
reach for this slice), so the link is a replay-style receipt in `owner_command_receipts`, the
table that already holds content-free transport keys: `quote`, connection, chat, the question's
provider message ID and the quoted provider message ID. Message IDs only, no text; the table's
30-day pruning bounds it, and a question older than that is not answered any more anyway.

A reply to a forwarded message, to a message John AI did not send, or to a notice about no task
gives no context: `task_ref_for_question` returns None and the question is just a question.
"""

from __future__ import annotations

from pa.actions.proposals import ActionService
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.db.codec import to_text
from pa.db.store import Store

QUOTE_KEY_TAG = "quote"
_SEP = "\x1f"
_MAX_KEY = 512


def quoted_provider_id(chat_id: str, quoted_message_id: str) -> str:
    """The `chat:message` form in which `sent_messages` stores a message, from the bare message
    number a Telegram reply carries."""
    return quoted_message_id if ":" in quoted_message_id else f"{chat_id}:{quoted_message_id}"


def _question_prefix(connection_id: str, chat_id: str, provider_message_id: str) -> str:
    return _SEP.join((QUOTE_KEY_TAG, connection_id, chat_id, provider_message_id, ""))


class QuotedReplies:
    """Records and reads the quote of a stored owner question."""

    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def record(
        self,
        ctx: TrustedContext,
        *,
        connection_id: str,
        chat_id: str,
        provider_message_id: str,
        quoted_message_id: str | None,
    ) -> bool:
        """Remember that the question `provider_message_id` quoted a message. Idempotent: a
        redelivered question records nothing twice. Returns whether a quote is on record after
        the call. `None`, `"unknown"` (a reply of some other kind) and a key that cannot fit are
        not recorded."""
        if quoted_message_id is None or quoted_message_id == "unknown":
            return False
        quoted = quoted_provider_id(chat_id, quoted_message_id)
        key = _question_prefix(connection_id, chat_id, provider_message_id) + quoted
        if len(key) > _MAX_KEY:
            return False
        with self._store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owner_command_receipts (owner_id, message_key, recorded_at)"
                " VALUES (?, ?, ?)",
                (ctx.owner_id, key, to_text(self._clock.now())),
            )
        return True

    def quoted(
        self, ctx: TrustedContext, *, connection_id: str, chat_id: str, provider_message_id: str
    ) -> str | None:
        """The provider message ID the question quoted, or None if it quoted nothing."""
        prefix = _question_prefix(connection_id, chat_id, provider_message_id)
        # A key range, not a substring test: the primary key (owner, key) answers it by index.
        upper = prefix[:-1] + chr(ord(_SEP) + 1)
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT message_key FROM owner_command_receipts WHERE owner_id = ?"
                " AND message_key >= ? AND message_key < ? ORDER BY message_key LIMIT 1",
                (ctx.owner_id, prefix, upper),
            ).fetchone()
        return None if row is None else str(row["message_key"])[len(prefix) :]


def task_ref_for_question(
    ctx: TrustedContext,
    store: Store,
    clock: Clock,
    *,
    connection_id: str,
    chat_id: str,
    provider_message_id: str,
) -> str | None:
    """The task the notice that this stored question quoted is about, or None.

    None for a question that quoted nothing, quoted a message John AI did not send, or quoted a
    notice that is about no task (an answer, a digest). D4.17b's context pack calls this and
    renders the result as owner context ("the owner replied to the notice about <task>")."""
    quoted = QuotedReplies(store, clock).quoted(
        ctx, connection_id=connection_id, chat_id=chat_id, provider_message_id=provider_message_id
    )
    if quoted is None:
        return None
    notice = ActionService(store).find_by_sent_message(ctx, connection_id, chat_id, quoted)
    return None if notice is None else notice.task_ref
