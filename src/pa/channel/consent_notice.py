"""The owner is told once when Google keeps refusing one source (D3.20b S4).

`john status` already says "Google no longer accepts the saved sign-in" after a failed run, but
nothing reaches the owner who is not looking, and the connection stays active while the hourly
retry goes on. This module sends one fixed notice through the ordinary effects gateway
(`ActionService` proposes it, `Outbox` dispatches it, the receipt verifier checks it) for each
Google source whose last failure has been `permission_denied` for `CONSENT_FAILURE_RUNS` runs in a
row.

Nothing here reads a provider, opens a model call or decides anything about an obligation. The
text is fixed: it names the source (Gmail or Calendar), says that Google refused the sign-in or
the access, and gives the command that renews the sign-in. It does not say the sign-in expired: a
403 can also mean the API is not enabled or the calendar is no longer shared. It names nothing the
provider, a message or an account said, and it is not translated.

Once per episode and per source. The intent key is `google_consent:<connection id>:<time of that
connection's last successful publication>`. While its failures last that time does not move, so a
later pass proposes the same intent, finds it already settled and sends nothing; a healthy Gmail
that syncs every five minutes cannot reset a failing Calendar, because each connection is keyed on
its own history. A source that publishes again moves its own time, so its next refusal is a new
episode and is announced again. A source that never published is keyed `never`. A run that only
made progress (a rebuild still staging) does not move the time, so a refusal that follows it
belongs to the same episode. A notice that is `ready` or `known_not_sent` is retried (at most
`MAX_ATTEMPTS`, by the gateway), and an `unknown` outcome is never sent again.

Wiring (not done here, because `ops/runtime.py` belongs to another slice): call
`deliver_consent_notice(ctx, store, channel.adapter, clock)` from the supervisor's outbox pass,
next to `deliver_new_task_notices`, in the same worker thread. It is cheap when nothing fails.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.notifications import notify_owner_payload
from pa.channel.owner_text import GLYPHS, Mark, Marker, Styled, StyledBuilder, label
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    ConnectionState,
    DispatchOutcome,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.ops.install import owner_command

CONSENT_NOTICE_TEMPLATE = "google_consent"
# Runs in a row. One failed run is a hiccup (a clock, a stale token); two is a pattern.
CONSENT_FAILURE_RUNS = 2
# Connections announced by one pass at most: a few Google sources exist, and a bound keeps a
# corrupt state from becoming a stream of messages.
MAX_PER_PASS = 5
# The name the owner knows each source by. Fixed text, never taken from the provider.
SOURCE_NAMES = {"gmail": "Gmail", "google_calendar": "Google Calendar"}

_AFFECTED = (
    "SELECT c.connection_id, c.provider, MAX(s.last_success_at) AS last_success"
    " FROM source_sync_state s JOIN connections c"
    " ON c.owner_id = s.owner_id AND c.connection_id = s.connection_id"
    " WHERE s.owner_id = ? AND c.provider IN (?, ?) AND c.state = ?"
    " GROUP BY c.connection_id, c.provider"
    " HAVING SUM(s.last_failure_category = ? AND s.consecutive_failures >= ?) > 0"
    " ORDER BY c.connection_id LIMIT ?"
)


@dataclass(frozen=True, slots=True)
class ConsentNoticeReport:
    """Counts only; never an ID or any text."""

    affected: int = 0
    delivered: int = 0
    unknown: int = 0
    known_not_sent: int = 0
    deferred: int = 0
    failed: int = 0
    skipped_recovery: bool = False
    # The owner channel asked not to be used now (a flood wait, a blocked chat): nothing was
    # proposed and no attempt was touched.
    held: bool = False


def render_consent_notice(provider: str, language: str | None = None) -> Styled:
    """The one message for a source: its name, what happened and the command. Nothing the
    provider said, and no claim about why.

        \u26a0\ufe0f Gmail: sign in again
        Google refused the sign-in or access.

        john onboard google
    """
    name = SOURCE_NAMES[provider]
    builder = StyledBuilder().add(f"{GLYPHS[Marker.UNKNOWN][0]} ")
    builder.add(f"{name}: {label('sign_in_again', language)}", Mark.STRONG)
    builder.add(f"\n{label('refused_access', language)}\n\n")
    return builder.add(owner_command("onboard", "google"), Mark.CODE).build()


def deliver_consent_notice(
    ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
) -> ConsentNoticeReport:
    """Send the notice for each Google source refused for `CONSENT_FAILURE_RUNS` runs, once per
    episode. Blocking: call it from a worker thread."""
    if store.recovery.is_recovering():
        return ConsentNoticeReport(skipped_recovery=True)  # nothing is sent during a fence
    with store.db.reader() as conn:
        found = conn.execute(
            _AFFECTED,
            (
                ctx.owner_id,
                *SOURCE_NAMES,
                ConnectionState.ACTIVE.value,
                ErrorCategory.PERMISSION_DENIED.value,
                CONSENT_FAILURE_RUNS,
                MAX_PER_PASS,
            ),
        ).fetchall()
    if not found:
        return ConsentNoticeReport()
    if send_hold(adapter) is not None:
        return ConsentNoticeReport(affected=len(found), held=True)
    now = clock.now()
    counts = {"delivered": 0, "unknown": 0, "known_not_sent": 0, "deferred": 0, "failed": 0}
    for row in found:
        notice = render_consent_notice(row["provider"])
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=notice.text,
            template=CONSENT_NOTICE_TEMPLATE,
            format=notice.format(),
        )
        last_success = row["last_success"] if row["last_success"] is not None else "never"
        intent_key = f"{CONSENT_NOTICE_TEMPLATE}:{row['connection_id']}:{last_success}"
        outcome, category = _send(ctx, store, adapter, payload, intent_key, now)
        if outcome is DispatchOutcome.CONFIRMED:
            counts["delivered"] += 1
        elif outcome is DispatchOutcome.UNKNOWN:
            counts["unknown"] += 1
        elif outcome is DispatchOutcome.KNOWN_NOT_SENT:
            counts["known_not_sent"] += 1
        elif category in _DEFERRED:
            counts["deferred"] += 1
        elif category is not None:
            counts["failed"] += 1
    return ConsentNoticeReport(
        affected=len(found),
        delivered=counts["delivered"],
        unknown=counts["unknown"],
        known_not_sent=counts["known_not_sent"],
        deferred=counts["deferred"],
        failed=counts["failed"],
    )


_DEFERRED = frozenset(
    {
        ErrorCategory.SOURCE_UNAVAILABLE,  # the control connection is not active
        ErrorCategory.KNOWN_NOT_SENT,  # held by recovery: nothing was written
    }
)


def _send(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    payload: ActionPayload,
    intent_key: str,
    now: datetime,
) -> tuple[DispatchOutcome | None, ErrorCategory | None]:
    """Propose and dispatch one message. `(None, None)` when nothing was sent from here, because
    this episode's notice is already confirmed, in flight or unresolved."""
    actions, outbox = ActionService(store), Outbox(store)
    try:
        proposed = actions.propose(
            ctx,
            payload,
            intent_key=intent_key,
            now=now,
            target_connection_id=ConnectionId(adapter.connection_id),
        )
        action_id = proposed.proposal.action_id
        if proposed.state is ActionState.READY:
            return outbox.dispatch(ctx, action_id, adapter, now).outcome, None
        if proposed.state is ActionState.KNOWN_NOT_SENT:
            return outbox.retry_known_not_sent(ctx, action_id, adapter, now).outcome, None
        return None, None
    except PaError as exc:
        return None, exc.category
