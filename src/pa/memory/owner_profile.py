"""The owner's profile rows from older databases: erasure and the owner-answer sweep (D4.11).

The chat agent no longer records profile facts (its owner notes replaced them), but a database
written earlier may still hold `preference.profile.*` facts and `owner-profile` memory pages, and
`/forget chat` must reach them. This module keeps that reach: the predicate prefix, the page
sweep, the owner-answer sweep and `OwnerProfile.forget_chat`, which erases the conversation and
sweeps the rest.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId
from pa.core.models import TrustedContext
from pa.db.retention import Swept
from pa.db.store import Store
from pa.memory.conversation import ConversationLog
from pa.memory.evidence import require_owner_channel

if TYPE_CHECKING:
    from pa.ops.forget_preview import ErasurePreview, ForgetOutcome, Held

PROFILE_PREDICATE_PREFIX = "preference.profile."
PAGE_ID = "owner-profile"

_PROFILE_PAGES_WHERE = "owner_id = ? AND (page_id = ? OR page_id GLOB ?)"

# John's answers were sent as notify_owner actions. A settled send dropped its text already; one
# still unsent (known_not_sent, which the gateway may retry) is cancelled by the sweep and loses
# its text, and any other copy is cleared too. An answer in flight keeps its state, as every
# erasure does.
_OWNER_ANSWERS_WHERE = (
    "owner_id = ? AND redacted = 0 AND capability = 'notify_owner'"
    " AND state <> 'dispatching'"
    " AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'"
)


def sweep_profile_pages(conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool) -> Swept:
    """The profile pages (`owner-profile`, `owner-profile-N`): a backstop for a page the triggers
    left stale, so none stays readable. With `apply` the update runs as it always did; without it
    the same pages are read as `(page_id,)` keys and nothing is written."""
    params = (ctx.owner_id, PAGE_ID, f"{PAGE_ID}-[0-9]*")
    if apply:
        return Swept(
            conn.execute(
                "UPDATE memory_pages SET state = 'erased', page_json = NULL WHERE "  # noqa: S608 - constant
                + _PROFILE_PAGES_WHERE,
                params,
            ).rowcount
        )
    keys = tuple(
        (r["page_id"],)
        for r in conn.execute(
            "SELECT page_id FROM memory_pages WHERE " + _PROFILE_PAGES_WHERE,  # noqa: S608 - constant
            params,
        )
    )
    return Swept(len(keys), keys)


def sweep_owner_answers(conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool) -> Swept:
    """Every owner answer notice that is not in flight: cancelled when unsent, redacted in every
    state. The sweep is broader than the triggers' (F24) and stays so. Without `apply` the same
    rows are read as `(action_id, state)` keys and nothing is written."""
    if apply:
        return Swept(
            conn.execute(
                "UPDATE actions SET state = CASE WHEN state IN ('proposed', 'awaiting_approval',"  # noqa: S608 - constant
                " 'ready', 'known_not_sent') THEN 'cancelled' ELSE state END,"
                " payload_json = NULL, preview = NULL, redacted = 1 WHERE " + _OWNER_ANSWERS_WHERE,
                (ctx.owner_id,),
            ).rowcount
        )
    keys = tuple(
        (r["action_id"], r["state"])
        for r in conn.execute(
            "SELECT action_id, state FROM actions WHERE " + _OWNER_ANSWERS_WHERE,  # noqa: S608 - constant
            (ctx.owner_id,),
        )
    )
    return Swept(len(keys), keys)


class OwnerProfile:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        log: ConversationLog,
        *,
        control_connection_id: ConnectionId,
        owner_entity: EntityId,
        held: Held | None = None,
        also_connection_ids: tuple[ConnectionId, ...] = (),
    ) -> None:
        # `clock`, `control_connection_id` and `also_connection_ids` are accepted for the callers
        # that build this class; only the store, the log, the entity and `held` are used now.
        # `held`: how many held confirmations a chat forget would also take away (AD-38 S12); a
        # call that passes its own `held` overrides it. None: a forget counts none.
        self._held = held
        self._store = store
        self._log = log
        self._entity = owner_entity

    @property
    def owner_entity(self) -> EntityId:
        """The owner's own entity: the only subject a profile fact is about."""
        return self._entity

    # --- erasure ---------------------------------------------------------------------------

    def preview_forget_chat(
        self, ctx: TrustedContext, *, held: Held | None = None
    ) -> ErasurePreview:
        """What `/forget chat` would reach, as counts, without changing anything. A thin
        delegate: the dry run lives in `pa.ops.forget_preview`, so the transports that build this
        class do not change."""
        from pa.ops.forget_preview import preview_forget_chat

        require_owner_channel(ctx)
        return preview_forget_chat(self._store, ctx, held=held if held is not None else self._held)

    def forget_chat_checked(
        self, ctx: TrustedContext, *, held: Held | None = None
    ) -> ForgetOutcome:
        """`/forget chat confirm`: preview again, run `forget_chat` unchanged, read back."""
        from pa.ops.forget_preview import forget_chat_checked

        require_owner_channel(ctx)
        return forget_chat_checked(
            self._store, ctx, self, held=held if held is not None else self._held
        )

    def forget_chat(self, ctx: TrustedContext) -> int:
        """`/forget chat`: erase the conversation, the owner's chat messages, the facts and the
        profile page derived from them. Returns the number of messages erased.

        The messages go through the existing erasure path; the triggers then remove the turns,
        replies and index entries and null the facts and the pages that cited them. The page
        sweep below is a backstop for a page the triggers left stale, so none stays readable."""
        require_owner_channel(ctx)
        erased = self._log.forget_all(ctx)
        with self._store.writer.transaction() as conn:
            sweep_profile_pages(conn, ctx, apply=True)
            sweep_owner_answers(conn, ctx, apply=True)
        # The freed pages of the scrubbed rows must not keep the text either.
        self._store.writer.checkpoint()
        return erased
