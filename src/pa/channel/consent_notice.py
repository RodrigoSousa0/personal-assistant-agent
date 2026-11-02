"""The owner is told once when Google keeps refusing the saved sign-in (D3.20b S4).

`john status` already says "Google no longer accepts the saved sign-in" after a failed run, but
nothing reaches the owner who is not looking, and the connection stays active while the hourly
retry goes on. This module sends one fixed notice through the ordinary effects gateway
(`ActionService` proposes it, `Outbox` dispatches it, the receipt verifier checks it) when a Google
source's last failure has been `permission_denied` for `CONSENT_FAILURE_RUNS` runs in a row.

Nothing here reads a provider, opens a model call or decides anything about an obligation. The
text is fixed: it names the command that fixes the problem and nothing the provider, a message or
an account said. It is not translated, so it is the same for every owner.

Once per episode. The intent key is `google_consent:<time of the last healthy Google sync>`. While
the failures last that time does not move, so a later pass proposes the same intent, finds it
already settled and sends nothing. A Google source that syncs again moves the time, so the next
loss of consent is a new episode and is announced again. If one source recovers while another
still fails, the time moves and the one that still fails is announced once more; that is rare and
correct, since it is a different situation. A notice that is `ready` or `known_not_sent` is
retried (at most `MAX_ATTEMPTS`, by the gateway), and an `unknown` outcome is never sent again.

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
GOOGLE_PROVIDERS = ("gmail", "google_calendar")

# Two providers, so two placeholders (kept literal: no SQL is built from text).
_AFFECTED = (
    "SELECT COUNT(*) FROM source_sync_state s JOIN connections c"
    " ON c.owner_id = s.owner_id AND c.connection_id = s.connection_id"
    " WHERE s.owner_id = ? AND c.provider IN (?, ?) AND c.state = ?"
    " AND s.last_failure_category = ? AND s.consecutive_failures >= ?"
)
# The last time any Google source synced cleanly: the episode's identity.
_LAST_HEALTHY = (
    "SELECT MAX(s.last_success_at) FROM source_sync_state s JOIN connections c"
    " ON c.owner_id = s.owner_id AND c.connection_id = s.connection_id"
    " WHERE s.owner_id = ? AND c.provider IN (?, ?) AND c.state <> ?"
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


def render_consent_notice() -> str:
    """The one message. A fixed sentence and the command, nothing the provider said."""
    return f"Google sign-in expired. Run {owner_command('onboard', 'google')} to sign in again."


def deliver_consent_notice(
    ctx: TrustedContext, store: Store, adapter: OwnerChannelAdapter, clock: Clock
) -> ConsentNoticeReport:
    """Send the notice when a Google source has been refused for `CONSENT_FAILURE_RUNS` runs, at
    most once per episode. Blocking: call it from a worker thread."""
    if store.recovery.is_recovering():
        return ConsentNoticeReport(skipped_recovery=True)  # nothing is sent during a fence
    with store.db.reader() as conn:
        affected = int(
            conn.execute(
                _AFFECTED,
                (
                    ctx.owner_id,
                    *GOOGLE_PROVIDERS,
                    ConnectionState.ACTIVE.value,
                    ErrorCategory.PERMISSION_DENIED.value,
                    CONSENT_FAILURE_RUNS,
                ),
            ).fetchone()[0]
        )
        if not affected:
            return ConsentNoticeReport()
        healthy = conn.execute(
            _LAST_HEALTHY, (ctx.owner_id, *GOOGLE_PROVIDERS, ConnectionState.FORGOTTEN.value)
        ).fetchone()[0]
    if send_hold(adapter) is not None:
        return ConsentNoticeReport(affected=affected, held=True)
    now = clock.now()
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=render_consent_notice(),
        template=CONSENT_NOTICE_TEMPLATE,
    )
    intent_key = f"{CONSENT_NOTICE_TEMPLATE}:{healthy if healthy is not None else 'never'}"
    outcome, category = _send(ctx, store, adapter, payload, intent_key, now)
    return ConsentNoticeReport(
        affected=affected,
        delivered=int(outcome is DispatchOutcome.CONFIRMED),
        unknown=int(outcome is DispatchOutcome.UNKNOWN),
        known_not_sent=int(outcome is DispatchOutcome.KNOWN_NOT_SENT),
        deferred=int(category in _DEFERRED),
        failed=int(category is not None and category not in _DEFERRED),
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
