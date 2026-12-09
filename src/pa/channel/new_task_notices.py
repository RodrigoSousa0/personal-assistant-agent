"""The owner is told once when a message becomes an obligation (D3.14b item 6).

Triage never sends anything. The supervisor's outbox pass calls `deliver_new_task_notices`, which
finds the owner's obligations that were created recently and have no notice yet, and sends each
one short `notify_owner` message (a code-only sentence, then the cleaned task title) through the
ordinary effects gateway: `ActionService`
proposes it, `Outbox` dispatches it, the receipt verifier checks it. Nothing here talks to
Telegram directly and nothing opens a model call, so a stopped model never delays a notice.

Idempotence. The intent key names the obligation and the revision it was noticed at, and the scan
leaves out every obligation that already has a `new_task` notice, so a re-delivered source
message (which only links to the existing obligation), a restart or a second pass sends nothing
new. A notice that is `ready` or `known_not_sent` is still found, so a crash between proposing
and sending, or a provably unsent message, is retried (at most `MAX_ATTEMPTS` times). An
`unknown` outcome is never sent again.

The look-back bounds the scan: an obligation older than `LOOKBACK` is not announced late, because
the reminder digest and `/tasks` already cover it.

Flood cap (D3.17). At most `PA_NEW_TASK_NOTICES_PER_HOUR` (default 10) notices go out in any
rolling hour, so a burst of third-party invitations cannot turn the control chat into a stream.
When the cap is reached with obligations still waiting, one content-free line, "+N more new tasks,
see /tasks", is sent (at most one per hour) and those N obligations count as announced by it: they
get no notice of their own, and `/tasks` lists them. Obligations created after that line are
announced normally once the cap frees up. An hour therefore holds at most N + 1 messages from
this module. A channel that keeps refusing the line gets at most `MAX_ATTEMPTS` dispatch attempts
of it per hour, however often the "+N" changes.

Catch-up grouping (TGUX). After a restart or a long pause the first sync can turn a backlog into
many obligations at once, and one notice each was a burst of messages on the owner's phone. When
`GROUP_MIN` or more obligations wait in one pass and the cap has room, they get one summary
message instead (`render_new_task_group`: a count, then each title and due day, `/tasks`), which
counts as one message against the cap and covers every obligation it lists, exactly like the
overflow line (an obligation created at or before a delivered summary is never announced again).
The summary has no buttons and no approval: an approval request is its own template and path
(`pa.ops.prepare`) and is never folded into it. One or two waiting obligations still get their own
notice with buttons.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from pa.actions.adapters import OwnerChannelAdapter, send_hold
from pa.actions.notice_buttons import ButtonKind, with_buttons
from pa.actions.outbox import Outbox
from pa.actions.proposals import ActionService
from pa.channel.notifications import (
    MAX_ATTEMPTS,
    notice_buttons,
    notify_owner_payload,
    resume_stored_notice,
)
from pa.channel.owner_text import GLYPHS, Mark, Marker, Styled, StyledBuilder, label
from pa.channel.phone_link import phone_task_link, phone_tasks_link
from pa.channel.previews import MAX_GROUP_LINES, render_new_task_group, render_new_task_notice
from pa.core.clock import Clock
from pa.core.ids import ConnectionId
from pa.core.models import (
    ActionPayload,
    ActionState,
    DispatchOutcome,
    DispatchResult,
    LinkOutcome,
    ObligationState,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.obligations import ObligationRepository
from pa.db.store import Store
from pa.memory.source_labels import source_name
from pa.ops.config import Settings

NEW_TASK_TEMPLATE = "new_task"
OVERFLOW_TEMPLATE = "new_task_overflow"
GROUP_TEMPLATE = "new_task_group"
GROUP_MIN = 3  # this many waiting at once become one summary message
LOOKBACK = timedelta(hours=24)
MAX_PER_PASS = 10
CAP_WINDOW = timedelta(hours=1)

_WHERE = (
    " FROM obligations o JOIN obligation_events e"
    " ON e.owner_id = o.owner_id AND e.obligation_id = o.obligation_id AND e.reason = ?"
    " WHERE o.owner_id = ? AND o.state IN (?, ?) AND e.recorded_at >= ? AND e.recorded_at <= ?"
    # An obligation whose source the owner erased is not announced: its text is gone.
    " AND NOT EXISTS (SELECT 1 FROM obligation_redactions d WHERE d.owner_id = o.owner_id"
    " AND d.obligation_id = o.obligation_id)"
    " AND NOT EXISTS (SELECT 1 FROM actions a WHERE a.owner_id = o.owner_id"
    " AND a.obligation_id = o.obligation_id AND a.capability = 'notify_owner'"
    " AND json_extract(a.payload_json, '$.arguments.template') = ?"
    # Still to send: proposed but not dispatched, or provably not sent (bounded retries).
    " AND NOT (a.state IN (?, ?) AND a.attempts < ?))"
    # Folded into an overflow line or a catch-up summary that went out after it was created.
    " AND NOT EXISTS (SELECT 1 FROM actions v WHERE v.owner_id = o.owner_id"
    " AND v.capability = 'notify_owner'"
    " AND json_extract(v.payload_json, '$.arguments.template') IN (?, ?)"
    " AND v.state IN (?, ?) AND v.created_at >= e.recorded_at)"
)
_FIND = "SELECT o.obligation_id" + _WHERE + " ORDER BY e.recorded_at, o.obligation_id LIMIT ?"
# Messages of two templates (the same one twice for one) that went out (or may have) since a
# time. A notice still `ready` or provably unsent has not reached the owner and does not use the
# cap.
_SENT_SINCE = (
    "SELECT COUNT(*) FROM actions WHERE owner_id = ? AND capability = 'notify_owner'"
    " AND json_extract(payload_json, '$.arguments.template') IN (?, ?) AND state IN (?, ?, ?)"
    " AND created_at > ?"
)
# A catch-up summary uses the cap like a notice: the cap counts messages.
_CAPPED = (NEW_TASK_TEMPLATE, GROUP_TEMPLATE)
# Dispatch attempts of the overflow line since a time, whatever their outcome and whichever action
# they belong to: a changing "+N" makes a new action each time, so the bound counts attempts, not
# actions.
_OVERFLOW_ATTEMPTS = (
    "SELECT COUNT(*) FROM dispatch_attempts t JOIN actions a"
    " ON a.owner_id = t.owner_id AND a.action_id = t.action_id"
    " WHERE t.owner_id = ? AND a.capability = 'notify_owner'"
    " AND json_extract(a.payload_json, '$.arguments.template') = ? AND t.claimed_at > ?"
)


@dataclass(frozen=True, slots=True)
class NewTaskReport:
    """Counts only; never an ID or any text. `folded` is the number of obligations announced by
    the one overflow line instead of a notice of their own; `grouped` the number announced by a
    catch-up summary."""

    delivered: int = 0
    unknown: int = 0
    known_not_sent: int = 0
    deferred: int = 0
    failed: int = 0
    folded: int = 0
    grouped: int = 0
    skipped_recovery: bool = False
    # The owner channel asked not to be used now (a flood wait, a blocked chat): the pass sent
    # and proposed nothing, so no action and no attempt was touched.
    held: bool = False


def render_new_task_overflow(waiting: int, language: str | None = None) -> Styled:
    """The one message that stands for every notice the hourly cap held back. A number and a
    command, nothing the sources said.

        🆕 +3 more new tasks

        /tasks
    """
    noun = label("more_new_task" if waiting == 1 else "more_new_tasks", language)
    builder = StyledBuilder().add(f"{GLYPHS[Marker.NEW][0]} ")
    builder.add(f"+{waiting} {noun}", Mark.STRONG)
    return builder.add("\n\n").add("/tasks", Mark.CODE).build()


def _scope(ctx: TrustedContext, now: datetime) -> tuple[object, ...]:
    """The parameters of `_WHERE`, in order."""
    return (
        LinkOutcome.CREATED.value,
        ctx.owner_id,
        ObligationState.PROPOSED.value,
        ObligationState.ACTIVE.value,
        to_text(now - LOOKBACK),
        to_text(now),
        NEW_TASK_TEMPLATE,
        ActionState.READY.value,
        ActionState.KNOWN_NOT_SENT.value,
        MAX_ATTEMPTS,
        OVERFLOW_TEMPLATE,
        GROUP_TEMPLATE,
        ActionState.CONFIRMED.value,
        ActionState.UNKNOWN.value,
    )


def _sent_in_window(
    store: Store, ctx: TrustedContext, templates: tuple[str, str], now: datetime
) -> int:
    with store.db.reader() as conn:
        row = conn.execute(
            _SENT_SINCE,
            (
                ctx.owner_id,
                *templates,
                ActionState.CONFIRMED.value,
                ActionState.UNKNOWN.value,
                ActionState.DISPATCHING.value,
                to_text(now - CAP_WINDOW),
            ),
        ).fetchone()
    return int(row[0])


def _find(store: Store, ctx: TrustedContext, now: datetime, limit: int) -> list[str]:
    """The oldest `limit` waiting obligations (a negative limit: all of them), from one read."""
    with store.db.reader() as conn:
        rows = conn.execute(_FIND, (*_scope(ctx, now), limit)).fetchall()
    return [row["obligation_id"] for row in rows]


def _attempts(store: Store, ctx: TrustedContext, template: str, now: datetime) -> int:
    """Dispatch attempts of one template's messages in the last hour, whatever the action."""
    with store.db.reader() as conn:
        row = conn.execute(
            _OVERFLOW_ATTEMPTS, (ctx.owner_id, template, to_text(now - CAP_WINDOW))
        ).fetchone()
    return int(row[0])


def _source(store: Store, ctx: TrustedContext, event_id: str) -> str | None:
    """The display name of the provider an obligation's first evidence came from ("WhatsApp"),
    read from the connection's code-set provider, never from the event's text; None when the
    event or its connection is gone."""
    with store.db.reader() as conn:
        row = conn.execute(
            "SELECT c.provider FROM source_events e JOIN connections c"
            " ON c.owner_id = e.owner_id AND c.connection_id = e.connection_id"
            " WHERE e.owner_id = ? AND e.event_id = ?",
            (ctx.owner_id, event_id),
        ).fetchone()
    return None if row is None else source_name(row["provider"])


_Send = Callable[[ActionPayload, str], DispatchResult | None]


def deliver_new_task_notices(
    ctx: TrustedContext,
    store: Store,
    adapter: OwnerChannelAdapter,
    clock: Clock,
    *,
    per_hour: int | None = None,
    data_dir: Path | None = None,
    group_min: int = GROUP_MIN,
) -> NewTaskReport:
    """Send the notice for every obligation created in the look-back that has none yet, within
    the hourly cap; fold what the cap holds back into one "+N more" line. One obligation's
    failure never stops the pass. Blocking: call it from a worker thread.

    `per_hour` is the cap; None reads `PA_NEW_TASK_NOTICES_PER_HOUR` (default 10). `group_min`
    waiting obligations or more go out as one catch-up summary."""
    if store.recovery.is_recovering():
        return NewTaskReport(skipped_recovery=True)  # nothing is sent during a recovery fence
    if send_hold(adapter) is not None:
        return NewTaskReport(held=True)  # the pass costs nothing and the notices stay due
    cap = Settings().new_task_notices_per_hour if per_hour is None else per_hour
    if cap < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "the new-task notice cap must be positive")
    now = clock.now()
    slots = max(0, cap - _sent_in_window(store, ctx, _CAPPED, now))
    # One read: the whole waiting set decides between a summary and single notices.
    waiting = _find(store, ctx, now, -1) if slots else []
    found = waiting[: min(slots, MAX_PER_PASS)]
    obligations = ObligationRepository(store.db)
    actions = ActionService(store)
    outbox = Outbox(store)
    counts = {"delivered": 0, "unknown": 0, "known_not_sent": 0, "deferred": 0, "failed": 0}

    def tally(result: DispatchResult) -> None:
        if result.outcome is DispatchOutcome.CONFIRMED:
            counts["delivered"] += 1
        elif result.outcome is DispatchOutcome.UNKNOWN:
            counts["unknown"] += 1
        elif result.attempt >= MAX_ATTEMPTS:
            # Out of attempts: the scan no longer finds this notice, so it is never sent. That is
            # a failure the owner's health line must name, not one more "provably not sent".
            counts["failed"] += 1
        else:
            counts["known_not_sent"] += 1

    def send(
        payload: ActionPayload, intent_key: str, plain: tuple[ActionPayload, ...] = ()
    ) -> DispatchResult | None:
        """Propose and dispatch one message; None when nothing was sent from here. `plain` is the
        same notice without buttons: a notice stored before buttons existed has the same intent
        and other content, so it is resumed as it was stored."""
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
                return outbox.dispatch(ctx, action_id, adapter, now)
            if proposed.state is ActionState.KNOWN_NOT_SENT:
                return outbox.retry_known_not_sent(ctx, action_id, adapter, now)
            return None  # confirmed, in flight or unresolved: nothing to send from here
        except PaError as exc:
            if exc.category is ErrorCategory.AMBIGUOUS:
                # Another text is stored under this intent (a phone link that appeared, vanished
                # or changed): resume the stored notice as stored.
                try:
                    resumed = resume_stored_notice(
                        ctx, store, outbox, adapter, now, intent_key=intent_key, payload=payload
                    )
                except PaError:
                    counts["deferred"] += 1
                    return None
                if resumed is not None:
                    return resumed[1]
                if plain:
                    return send(plain[0], intent_key, plain[1:])
            if exc.category in {
                ErrorCategory.SOURCE_UNAVAILABLE,  # the control connection is not active
                ErrorCategory.KNOWN_NOT_SENT,  # held by recovery: nothing was written
            }:
                counts["deferred"] += 1
            else:
                counts["failed"] += 1
            return None

    if len(waiting) >= group_min:
        grouped = _send_group(store, ctx, adapter, now, waiting, send, data_dir)
        if grouped is not None:
            result, covered = grouped
            tally(result)
            return NewTaskReport(
                delivered=counts["delivered"],
                unknown=counts["unknown"],
                known_not_sent=counts["known_not_sent"],
                failed=counts["failed"],
                grouped=covered,
            )
        return NewTaskReport(deferred=counts["deferred"] or 1, failed=counts["failed"])
    for obligation_id in found:
        obligation = obligations.get_obligation(ctx, obligation_id)
        if obligation is None:
            continue
        intent_key = f"new_task:{obligation.obligation_id}:{obligation.revision}"
        # An invitation is decided with accept or dismiss (the /accept and /dismiss service), a
        # task that is already the owner's gets done and later; both get why.
        kinds = (
            (ButtonKind.ACCEPT, ButtonKind.DISMISS, ButtonKind.WHY)
            if obligation.state is ObligationState.PROPOSED
            else (ButtonKind.DONE, ButtonKind.LATER, ButtonKind.WHY)
        )
        notice = render_new_task_notice(
            obligation,
            phone_link=phone_task_link(data_dir, obligation.obligation_id),
            source=_source(store, ctx, obligation.evidence[0].source_event_id),
        )
        payload = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=notice.text,
            template=NEW_TASK_TEMPLATE,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            format=notice.format(),
        )
        buttoned = with_buttons(payload, notice_buttons(ctx.owner_id, intent_key, kinds))
        # An older build stored this notice without buttons, or without its style: those come
        # next, so it is resumed as it was stored.
        bare = notify_owner_payload(
            ctx.owner_id,
            target=adapter.chat_id,
            text=notice.text,
            template=NEW_TASK_TEMPLATE,
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
        )
        result = send(buttoned, intent_key, (payload, bare))
        if result is not None:
            tally(result)
    folded = _fold_overflow(store, ctx, adapter, now, cap, send)
    return NewTaskReport(
        delivered=counts["delivered"],
        unknown=counts["unknown"],
        known_not_sent=counts["known_not_sent"],
        deferred=counts["deferred"],
        failed=counts["failed"],
        folded=folded,
    )


def _fold_overflow(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    now: datetime,
    cap: int,
    send: _Send,
) -> int:
    """When the hourly cap is spent and obligations still wait, send the one "+N more" line (at
    most one per hour) and return N. The line names no obligation and carries no source text.

    The waiting set is read at `now`, the same instant the line is stamped with, so exactly the
    obligations counted are the ones the line covers (`_WHERE` leaves out an obligation created
    at or before a delivered line)."""
    if cap - _sent_in_window(store, ctx, _CAPPED, now) > 0:
        return 0
    # One read gives both the count and the first ID, so a dismissal or erasure between two reads
    # can neither empty the list under the count nor make the line count what it does not cover.
    waiting_ids = _find(store, ctx, now, -1)
    if not waiting_ids or (
        _sent_in_window(store, ctx, (OVERFLOW_TEMPLATE, OVERFLOW_TEMPLATE), now) > 0
    ):
        return 0
    # A refusing channel is not hammered: the changing "+N" is a new action each time, so the
    # bound is on attempts in the hour, like the per-notice bound.
    if _attempts(store, ctx, OVERFLOW_TEMPLATE, now) >= MAX_ATTEMPTS:
        return 0
    waiting = len(waiting_ids)
    line = render_new_task_overflow(waiting)
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=line.text,
        template=OVERFLOW_TEMPLATE,
        format=line.format(),
    )
    first = waiting_ids[0]
    sent = send(payload, f"new_task_overflow:{first}:{waiting}")
    if sent is None:
        return 0
    # An unknown outcome is never sent again, so it covers the obligations like a confirmed one.
    return 0 if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT else waiting


def _send_group(
    store: Store,
    ctx: TrustedContext,
    adapter: OwnerChannelAdapter,
    now: datetime,
    waiting_ids: list[str],
    send: _Send,
    data_dir: Path | None,
) -> tuple[DispatchResult, int] | None:
    """Send one catch-up summary for every waiting obligation; the dispatch result and how many
    it covers (0 when it was provably not sent), or None when nothing was sent from here.

    `waiting_ids` was read at `now`, the instant the summary is stamped with, so it covers exactly
    the obligations it lists, as the overflow line does. A channel that keeps refusing it gets at
    most `MAX_ATTEMPTS` dispatch attempts in the hour, however the waiting set changes."""
    if _attempts(store, ctx, GROUP_TEMPLATE, now) >= MAX_ATTEMPTS:
        return None
    repository = ObligationRepository(store.db)
    # Only the listed ones are read; the rest are counted.
    shown = (repository.get_obligation(ctx, i) for i in waiting_ids[:MAX_GROUP_LINES])
    listed = [o for o in shown if o is not None]
    if not listed:
        return None
    summary = render_new_task_group(
        listed, phone_link=phone_tasks_link(data_dir), total=len(waiting_ids)
    )
    payload = notify_owner_payload(
        ctx.owner_id,
        target=adapter.chat_id,
        text=summary.text,
        template=GROUP_TEMPLATE,
        format=summary.format(),
    )
    sent = send(payload, f"new_task_group:{waiting_ids[0]}:{len(waiting_ids)}")
    if sent is None:
        return None
    # An unknown outcome is never sent again, so it covers the obligations like a confirmed one.
    return sent, 0 if sent.outcome is DispatchOutcome.KNOWN_NOT_SENT else len(waiting_ids)
