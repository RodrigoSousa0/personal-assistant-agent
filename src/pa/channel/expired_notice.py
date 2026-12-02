"""The owner is told once when an approval ran out before it could be sent (Audit4-16).

`dispatch_approved` settles an approval whose window passed before its pass as `approval_expired`
and never sends it. Without this notice the owner who approved near the end of the window would
see nothing happen. The text is fixed and names nothing (no action, no payload); it goes through
the same gateway as the other fixed notices, keyed on the action ID, so a repeat proposes the same
intent, finds it settled and sends nothing.
"""

from __future__ import annotations

from collections.abc import Sequence

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.channel.consent_notice import (
    _send as send_notice,  # pyright: ignore[reportPrivateUsage] - the shared propose-and-dispatch step
)
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import GLYPHS, Marker, Styled, StyledBuilder, label
from pa.core.clock import Clock
from pa.core.models import TrustedContext
from pa.core.results import ErrorCategory
from pa.db.store import Store

EXPIRED_NOTICE_TEMPLATE = "approval_expired"
# Notices sent by one pass at most; the rest wait for the next pass.
MAX_PER_PASS = 5

_RETRY_LATER = frozenset({ErrorCategory.SOURCE_UNAVAILABLE, ErrorCategory.KNOWN_NOT_SENT})


def render_expired_notice(language: str | None = None) -> Styled:
    return (
        StyledBuilder()
        .add(f"{GLYPHS[Marker.UNKNOWN][0]} {label('approval_expired_ask_again', language)}")
        .build()
    )


def deliver_expired_notices(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    action_ids: Sequence[str],
) -> tuple[str, ...]:
    """Send one notice for each action ID; returns the IDs still to tell (the channel is held,
    recovery is running, or the gateway deferred). Blocking: call it from a worker thread."""
    if not action_ids:
        return ()
    if store.recovery.is_recovering() or send_hold(adapter) is not None:
        return tuple(action_ids)
    notice = render_expired_notice()
    now = clock.now()
    later: list[str] = []
    for position, action_id in enumerate(dict.fromkeys(action_ids)):
        if position >= MAX_PER_PASS:
            later.append(action_id)
            continue
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=notice.text,
            template=EXPIRED_NOTICE_TEMPLATE,
            format=notice.format(),
        )
        _, category = send_notice(
            ctx, store, adapter, payload, f"{EXPIRED_NOTICE_TEMPLATE}:{action_id}", now
        )
        if category in _RETRY_LATER:
            later.append(action_id)
    return tuple(later)
