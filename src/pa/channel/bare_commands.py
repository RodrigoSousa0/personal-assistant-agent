"""What John AI says to a command sent without its argument (D11.3a, review fix S2).

An owner types `/done` bare, or the app sends `/pause` bare to list the choices, and ten
commands need an argument (the Telegram menu lists only commands that take none). The router
refuses a bare one like any malformed command; `OwnerChannelLoop` asks this module first, so the
owner gets the exact next command and the IDs to use instead of "I did not understand".

Rules:

- Only the word decides: the text matched the whole message (`/done`, nothing else), and the loop
  asks only after the router refused it as malformed, which it does after every owner, replay,
  forward, quote and edit check. A repeat, a forward or a stranger never reaches this. The one
  other shapes are `/snooze <id>` (an ID and no time), which gets the same guidance as a bare
  `/snooze` with the ID not repeated back, and `/sites add`, `/sites remove` and `/sites confirm`
  without their argument (`/sites` alone is the list, so it is never bare). Registered hosts are
  the owner's own, typed by the owner; they are the only sites text shown.
- The reply is code-authored. Task lines carry the ID, the state and the due date (the `/tasks`
  line without its title), so a title or any source text never appears here and
  `PA_TELEGRAM_MINIMAL_REPLIES` loses nothing.
- An action waiting for approval is named by its ID only; the payload hash and the nonce are
  never read, so the approval line cannot leak from here.
- It reads only the paired owner's own records through the same services `/tasks` and `/status`
  use. If a read fails, the reply is the usage sentence alone.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from pa.channel.commands import MAX_PROPOSED_SHOWN, MAX_TASKS_SHOWN, due_text
from pa.channel.owner_text import GLYPHS, Marker, task_handle
from pa.cli.voice import source_name
from pa.core.models import ConnectionState, Obligation, ObligationState, TrustedContext
from pa.core.results import PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.obligations.service import COMPLETABLE_STATES, ObligationService, is_open
from pa.web.registry import SiteRegistry

__all__ = ["BARE_COMMANDS", "bare_command_reply"]

# The router commands that need an argument, answered with their choices when one arrives bare
# (typed, or sent by the app to list them). `/start`, `/help`, `/new`, `/status` and `/tasks` take
# none.
BARE_COMMANDS = frozenset(
    {"accept", "dismiss", "done", "snooze", "why", "approve", "deny", "correct", "pause", "resume"}
)
_BARE = re.compile(r"/([a-z]+)")
# `/snooze <id>` with no time: the ID is a charset-bound token and is never echoed.
_SNOOZE_WITHOUT_TIME = re.compile(r"/snooze #?[A-Za-z0-9_.-]{1,128}")
_SITES_WITHOUT_ARGUMENT = re.compile(r"/sites (add|remove|confirm)")
MAX_SITES_SHOWN = 10
MAX_ACTIONS_SHOWN = 5
MAX_CONNECTIONS_SHOWN = 10


def _line(word: str, obligation: Obligation) -> str:
    """`/done #seed_1 \u00b7 2026-10-27 10:00`: the command the owner can copy as it stands, the
    due date, and a marker for a task that waits for the owner. No title."""
    marker = (
        " " + GLYPHS[Marker.WAITING][0] if obligation.state is ObligationState.WAITING_USER else ""
    )
    return (
        f"/{word} {task_handle(obligation.obligation_id)} \u00b7 {due_text(obligation.due)}{marker}"
    )


def _tasks(
    ctx: TrustedContext,
    store: Store,
    word: str,
    *,
    states: frozenset[ObligationState] | None,
    cap: int,
) -> list[str] | None:
    """Command lines for the states asked (None: every open one), or None when the read failed."""
    try:
        found = [
            o
            for o in ObligationService(store).list_obligations(ctx)
            if (o.state in states if states is not None else is_open(o.state))
        ]
    except (PaError, sqlite3.Error):
        return None
    found.sort(key=lambda o: o.obligation_id)
    lines = [_line(word, o) for o in found[:cap]]
    if len(found) > cap:
        lines.append(f"+{len(found) - cap} more, send /tasks")
    return lines


def _waiting_actions(
    ctx: TrustedContext, store: Store, now: datetime, prefix: str
) -> list[str] | None:
    """IDs of actions that wait for the owner's approval and have not expired, each after
    `prefix` (`/deny ` for a command the owner can copy, nothing for the bare ID)."""
    try:
        with store.db.reader() as conn:
            rows = conn.execute(
                "SELECT action_id FROM actions WHERE owner_id = ? AND state = 'awaiting_approval'"
                " AND expires_at > ? ORDER BY created_at DESC LIMIT ?",
                (ctx.owner_id, to_text(now), MAX_ACTIONS_SHOWN),
            ).fetchall()
    except sqlite3.Error:
        return None
    return [f"{prefix}{row['action_id']}" for row in rows]


def _connections(
    ctx: TrustedContext, store: Store, state: ConnectionState, word: str
) -> list[str] | None:
    try:
        found = [c for c in store.connections.list_connections(ctx) if c.state is state]
    except (PaError, sqlite3.Error):
        return None
    lines = [
        f"/{word} {c.connection_id} \u00b7 {source_name(c.provider)}"
        for c in found[:MAX_CONNECTIONS_SHOWN]
    ]
    if len(found) > MAX_CONNECTIONS_SHOWN:
        lines.append(f"+{len(found) - MAX_CONNECTIONS_SHOWN} more, send /status")
    return lines


def _with_list(head: str, lines: list[str] | None, *, none: str, tip: str = "") -> str:
    """`head`, a blank line, then the candidates one per line; `none` when there are none; the
    head alone when the read failed. `tip` follows the head when there is something to tap."""
    if lines is None:
        return head
    if not lines:
        return f"{head}\n\n{none}"
    return "\n".join([f"{head} {tip}".rstrip(), "", *lines])


def _sites_hosts(ctx: TrustedContext, store: Store) -> list[str] | None:
    try:
        stats = SiteRegistry(store).stats(ctx)
    except (PaError, sqlite3.Error):
        return None
    lines = [f"{item.site.host} ({item.pages} pages)" for item in stats[:MAX_SITES_SHOWN]]
    if len(stats) > MAX_SITES_SHOWN:
        lines.append(f"+{len(stats) - MAX_SITES_SHOWN} more, send /sites")
    return lines


def _sites_reply(verb: str, ctx: TrustedContext, store: Store) -> str:
    match verb:
        case "add":
            return (
                "To add a trusted web site, send /sites add <url>, for example "
                "/sites add https://docs.example.org/guide.\n\n"
                "John AI shows what it would read and a code. Nothing is added until you send "
                "/sites confirm <code>."
            )
        case "remove":
            return _with_list(
                "To remove a trusted site and erase what John AI read from it, send "
                "/sites remove <host>.",
                _sites_hosts(ctx, store),
                none="No site is registered. Send /sites to see the list.",
            )
        case _:
            return (
                "To confirm, send /sites confirm <code> with the code from John AI's last "
                "/sites add or /sites remove message.\n\nA code works once, for ten minutes."
            )


def bare_command_reply(text: str, ctx: TrustedContext, store: Store, now: datetime) -> str | None:
    """The reply to a message that is exactly one of `BARE_COMMANDS`, else None."""
    sites = _SITES_WITHOUT_ARGUMENT.fullmatch(text)
    if sites is not None:
        return _sites_reply(sites.group(1), ctx, store)
    found = _BARE.fullmatch(text)
    if _SNOOZE_WITHOUT_TIME.fullmatch(text):
        word = "snooze"
    elif found is None or found.group(1) not in BARE_COMMANDS:
        return None
    else:
        word = found.group(1)
    proposed = frozenset({ObligationState.PROPOSED})
    tap = "Tap a line to copy it."
    match word:
        case "accept" | "dismiss":
            verb = "keep" if word == "accept" else "drop"
            return _with_list(
                f"Send /{word} <id> to {verb} a proposed task.",
                _tasks(ctx, store, word, states=proposed, cap=MAX_PROPOSED_SHOWN),
                none="Nothing is proposed right now. Send /tasks to see your tasks.",
                tip=tap,
            )
        case "done":
            return _with_list(
                "Send /done <id> to finish a task.",
                _tasks(ctx, store, word, states=COMPLETABLE_STATES, cap=MAX_TASKS_SHOWN),
                none="There is no open task to finish. Send /tasks to see your tasks.",
                tip=tap,
            )
        case "snooze":
            return _with_list(
                "Send /snooze <id> <when> to move a reminder, for example "
                "/snooze <id> tomorrow 9am or /snooze <id> in 2 hours.",
                _tasks(
                    ctx,
                    store,
                    word,
                    states=frozenset({ObligationState.ACTIVE}),
                    cap=MAX_TASKS_SHOWN,
                ),
                none="There is no active task to snooze. Send /tasks to see your tasks.",
                tip="Tap a line, then add when.",
            )
        case "why":
            return _with_list(
                "Send /why <id> to see the evidence behind a task.",
                _tasks(ctx, store, word, states=None, cap=MAX_TASKS_SHOWN),
                none="There is no task yet. Send /tasks to see your tasks.",
                tip=tap,
            )
        case "approve":
            return _with_list(
                "Approving needs the whole Approve line from the approval request John AI sent "
                "you: /approve <action id> <hash> <nonce>. Tap that line in the request to copy "
                "it, then send it as it is.",
                _waiting_actions(ctx, store, now, ""),
                none="Nothing waits for your approval right now.",
            )
        case "deny":
            return _with_list(
                "Send /deny <action id> to refuse a prepared change.",
                _waiting_actions(ctx, store, now, "/deny "),
                none="Nothing waits for your approval right now.",
                tip=tap,
            )
        case "correct":
            return (
                "To correct something John AI got wrong, send /correct followed by your words "
                "on one line.\n\n"
                "For example: /correct my dentist appointment moved to Tuesday."
            )
        case "pause":
            return _with_list(
                "Send /pause <connection id> to stop John AI reading a source.",
                _connections(ctx, store, ConnectionState.ACTIVE, word),
                none="No connection is active right now. Send /status to see them.",
                tip=tap,
            )
        case _:
            return _with_list(
                "Send /resume <connection id> to let John AI read a paused source again.",
                _connections(ctx, store, ConnectionState.PAUSED, word),
                none="No connection is paused right now. Send /status to see them.",
                tip=tap,
            )
