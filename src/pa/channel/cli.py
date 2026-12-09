"""The CLI owner channel: `pa inbox|status|tasks|why|approve|deny|reissue` (AD-27 owner decision 1).

The CLI is the testing channel and the permanent fallback when the remote channel is down. It is
not a second implementation of the commands: every verb except `inbox` builds the same command
text the owner would type in the control chat, runs it through the strict `OwnerRouter` grammar
and hands the result to `OwnerCommandHandler` with `TrustedChannel.CLI`. Approvals therefore go
through `ApprovalService` with the exact action ID, payload hash and one-use nonce, and
`pa approve` has no shortcut around them.

`inbox` is the one read that has no chat command. It lists the approvals still waiting, in the
chat's own `/approve <action_id> <payload_hash> <nonce>` form. The database keeps only the
nonce's SHA-256 (the clear nonce lives in the approval-request notice and is redacted once that
notice was sent), so the line can be shown only while the unsent request still holds it; the
recovered nonce is checked against the stored hash before it is printed. Otherwise the item says
where the owner already has the line.

`reissue` is the other verb with no chat command: when the line is gone, it issues a new nonce
for one action still awaiting approval, kills the old one and prints the new approve line once.
It is reachable only from here, never from the chat router, a tool or the model.
"""

from __future__ import annotations

import argparse
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pa.actions.approvals import ApprovalService
from pa.actions.proposals import StoredAction, action_from_row, nonce_digest
from pa.channel.commands import (
    CommandResult,
    OwnerCommandHandler,
    OwnerCommandServices,
    clean_line,
    local_time,
    owner_sentence,
)
from pa.channel.owner_router import InMemorySeenMessages, OwnerChannelConfig, OwnerRouter
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock, SystemClock
from pa.core.ids import ConnectionId, EntityId, OwnerId
from pa.core.models import (
    ActionState,
    ApprovalMode,
    CapabilityId,
    OwnerCommand,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store, open_store
from pa.memory.feedback import FeedbackService
from pa.ops.install import owner_command

CLI_VERBS = ("inbox", "status", "tasks", "why", "approve", "deny", "reissue")
APPROVE_NOTE = (
    "The nonce is one-use, bound to the payload hash and valid for 10 minutes. It appears in "
    "your shell history."
)
APPROVE_HELP = (
    "Approve an action after you have seen it. Give the approval ID and John AI asks for the last "
    "four characters of its code, or paste the three values of the approve line that "
    "`john inbox` shows. The code is one-use and valid for 10 minutes."
)
MAX_INBOX_ITEMS = 10
MAX_PREVIEW_CHARS = 200

# The CLI's own place in the router's trust model: it is not a chat, so these names exist only
# to satisfy the config and can match nothing a provider sends.
_CLI_HANDLE = "cli"
_CLI_CONNECTION = ConnectionId("cli")
# `/correct` is not a CLI verb, so the owner entity is never used; a name that cannot be an ID
# produced by `new_id` makes any accidental use fail loudly instead of writing a fact.
_NO_ENTITY = EntityId("cli_has_no_correction_subject")

_APPROVE_LINE = re.compile(
    r"^Approve: (?P<line>/approve (?P<action_id>\S+) (?P<payload_hash>\S+) (?P<nonce>\S+))$",
    re.MULTILINE,
)
_APPROVAL_REQUEST = "approval_request"
_UNSENT_NOTICE_STATES = (
    ActionState.PROPOSED,
    ActionState.READY,
    ActionState.KNOWN_NOT_SENT,
)


@dataclass(frozen=True, slots=True)
class InboxItem:
    action_id: str
    preview: str
    expires_at: datetime
    # The exact chat line, or None when the clear nonce is no longer held anywhere.
    approve_line: str | None


@dataclass(frozen=True, slots=True)
class Inbox:
    items: tuple[InboxItem, ...]
    hidden: int
    expired: int


@dataclass(frozen=True, slots=True)
class CliResult:
    exit_code: int
    text: str


def read_inbox(store: Store, ctx: TrustedContext, now: datetime) -> Inbox:
    """The owner's approvals that are still open at `now`, soonest expiry first, and how many
    were left unanswered past their window (those are counted, never listed). Only the exact
    one-use approvals: a `confirm_token` action is a held chat change, listed and answered on the
    confirmations list, so it is not shown (or opened as an approval card) here as well."""
    with store.db.reader() as conn:
        conn.execute("BEGIN")
        waiting = [
            action_from_row(row)
            for row in conn.execute(
                "SELECT * FROM actions WHERE owner_id = ? AND state = ? AND expires_at > ?"
                " AND redacted = 0 AND approval_mode = ? ORDER BY expires_at, action_id",
                (
                    ctx.owner_id,
                    ActionState.AWAITING_APPROVAL.value,
                    to_text(now),
                    ApprovalMode.EXACT.value,
                ),
            ).fetchall()
        ]
        expired = conn.execute(
            "SELECT COUNT(*) FROM actions WHERE owner_id = ? AND state = ? AND expires_at <= ?"
            " AND approval_mode = ?",
            (
                ctx.owner_id,
                ActionState.AWAITING_APPROVAL.value,
                to_text(now),
                ApprovalMode.EXACT.value,
            ),
        ).fetchone()[0]
        notices = [
            action_from_row(row)
            for row in conn.execute(
                "SELECT * FROM actions WHERE owner_id = ? AND capability = ? AND redacted = 0"
                " AND state IN (?, ?, ?)",
                (
                    ctx.owner_id,
                    CapabilityId.NOTIFY_OWNER.value,
                    *(s.value for s in _UNSENT_NOTICE_STATES),
                ),
            ).fetchall()
        ]
    lines = _request_lines(notices)
    shown = waiting[:MAX_INBOX_ITEMS]
    return Inbox(
        items=tuple(
            InboxItem(
                action_id=action.action_id,
                preview=clean_line(action.preview or "", MAX_PREVIEW_CHARS),
                expires_at=action.expires_at,
                approve_line=_verified_line(action, lines.get(action.action_id, ())),
            )
            for action in shown
        ),
        hidden=len(waiting) - len(shown),
        expired=expired,
    )


def _request_lines(notices: list[StoredAction]) -> dict[str, tuple[re.Match[str], ...]]:
    """The `Approve:` lines of unsent approval-request notices, by the action they name."""
    found: dict[str, list[re.Match[str]]] = {}
    for notice in notices:
        payload = notice.payload
        if payload is None or payload.arguments.get("template") != _APPROVAL_REQUEST:
            continue
        text = payload.arguments.get("text")
        if not isinstance(text, str):
            continue
        for match in _APPROVE_LINE.finditer(text):
            found.setdefault(match["action_id"], []).append(match)
    return {key: tuple(matches) for key, matches in found.items()}


def _verified_line(action: StoredAction, candidates: tuple[re.Match[str], ...]) -> str | None:
    """A recovered line is shown only if it is the one this action expects: the payload hash
    and the SHA-256 of the nonce must both match what is stored."""
    for match in candidates:
        if match["payload_hash"] == action.payload_hash and (
            action.nonce_hash is not None and nonce_digest(match["nonce"]) == action.nonce_hash
        ):
            return match["line"]
    return None


def render_inbox(inbox: Inbox) -> str:
    if not inbox.items:
        lines = ["No actions awaiting approval."]
    else:
        lines = [f"Awaiting approval ({len(inbox.items) + inbox.hidden}):"]
        for item in inbox.items:
            lines.append(f"{item.action_id}: {item.preview}")
            lines.append(f"  valid until {local_time(item.expires_at)}")
            if item.approve_line is None:
                lines.append(
                    "  the one-use nonce is not stored; use the approval request already sent"
                    " to the control chat, or run `john reissue "
                    f"{item.action_id}` for a new approve line"
                )
            else:
                lines.append(f"  approve: {item.approve_line}")
                lines.append("           (john approve takes the three values after /approve)")
            lines.append(f"  deny:    /deny {item.action_id}   (john deny {item.action_id})")
        if inbox.hidden:
            lines.append(f"+{inbox.hidden} more")
    if inbox.expired:
        lines.append(f"Expired and not shown: {inbox.expired}")
    return "\n".join(lines)


def error_line(exc: PaError) -> str:
    """One plain line for a refused verb: a registered owner sentence as written (the update
    sentence), else the category and the message once (never `str(exc)`, which repeats it)."""
    return owner_sentence(exc) or f"{exc.category.value}: {exc.failure.message}"


class OwnerCli:
    """One CLI session over an open store. The owner and clock are trusted runtime values."""

    def __init__(
        self,
        store: Store,
        owner_id: OwnerId,
        clock: Clock,
        mode: RuntimeMode = RuntimeMode.FIXTURE,
    ) -> None:
        self._store = store
        self._clock = clock
        self._ctx = issue_trusted_context(owner_id, TrustedChannel.CLI, mode)
        self._config = OwnerChannelConfig(
            owner_id=owner_id,
            owner_handle=_CLI_HANDLE,
            control_chat_id=_CLI_HANDLE,
            control_connection_id=_CLI_CONNECTION,
            channel=TrustedChannel.CLI,
        )
        # Every invocation is a fresh message, so replay protection has nothing to protect and
        # nothing is written to the durable receipts.
        self._router = OwnerRouter(self._config, InMemorySeenMessages(), clock)
        self._handler = OwnerCommandHandler(
            ApprovalService(store),
            OwnerCommandServices(
                store=store,
                feedback=FeedbackService(store, clock),
                channel=self._config,
                owner_entity=_NO_ENTITY,
            ),
        )

    def inbox(self) -> CliResult:
        return CliResult(0, render_inbox(read_inbox(self._store, self._ctx, self._clock.now())))

    def reissue(self, action_id: str) -> CliResult:
        """A new approve line for one action awaiting approval. The nonce appears in this result
        only; the database keeps its hash."""
        try:
            issued = ApprovalService(self._store).reissue(self._ctx, action_id, self._clock.now())
        except PaError as exc:
            return CliResult(1, error_line(exc))
        return CliResult(
            0,
            "\n".join(
                (
                    f"Reissued {issued.action_id}. The previous nonce no longer works.",
                    f"Valid until {local_time(issued.expires_at)} (Europe/Brussels).",
                    f"Approve: /approve {issued.action_id} {issued.payload_hash} {issued.nonce}",
                    "(john approve takes the three values after /approve. " + APPROVE_NOTE + ")",
                )
            ),
        )

    def command(self, text: str) -> CliResult:
        """Run `text` as an owner command. A refusal is the typed category and its fixed
        message, exit code 1."""
        try:
            return CliResult(0, self._run(text).reply)
        except PaError as exc:
            return CliResult(1, error_line(exc))

    def _run(self, text: str) -> CommandResult:
        now = self._clock.now()
        message = InboundMessage(
            connection_id=self._config.control_connection_id,
            provider_message_id=f"cli_{uuid.uuid4().hex}",
            chat_id=self._config.control_chat_id,
            sender_handle=self._config.owner_handle,
            sent_at=now,
            text=text,
        )
        routed = self._router.route(message)
        if not isinstance(routed, OwnerCommand):
            # Unreachable with the config above; refuse rather than run anything.
            raise PaError(ErrorCategory.PERMISSION_DENIED, "not an owner command")
        return self._handler.handle(self._ctx, routed, now)


def command_text(args: argparse.Namespace) -> str:
    """The chat command a CLI verb stands for. The router, not this function, validates it."""
    match args.command:
        case "status":
            return "/status"
        case "tasks":
            return "/tasks"
        case "why":
            return f"/why {args.obligation_id}"
        case "deny":
            return f"/deny {args.action_id}"
        case _:
            return f"/approve {args.action_id} {args.payload_hash} {args.nonce}"


def add_owner_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the verbs on the top-level parser (`pa inbox`, `pa approve`, ...)."""
    helps = {
        "inbox": "the approvals waiting for you",
        "status": "is everything working: run state, model, sources, tasks",
        "tasks": "your open tasks and the ones John AI proposes",
        "why": "why a task exists: evidence and next step",
        "approve": "approve an action after you have seen it",
        "deny": "refuse an action",
        "reissue": "a new approval code, when the old one is lost",
    }
    for verb in CLI_VERBS:
        description = (
            APPROVE_HELP if verb == "approve" else helps[verb][:1].upper() + helps[verb][1:] + "."
        )
        sub = commands.add_parser(
            verb,
            help=helps[verb],
            description=description,
            epilog="`john inbox` shows the exact line." if verb == "approve" else None,
        )
        sub.add_argument(
            "--db", type=Path, help="SQLite file to use (default: from PA_DATA_DIR and PA_MODE)"
        )
        sub.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
        if verb == "why":
            sub.add_argument("obligation_id", metavar="task", help="the task ID or its start")
        if verb == "tasks":
            sub.add_argument("--all", action="store_true", help="list every task, not the first")
        if verb in {"approve", "deny", "reissue"}:
            sub.add_argument("action_id", metavar="approval", help="the approval ID")
        if verb == "approve":
            sub.add_argument(
                "payload_hash",
                metavar="hash",
                nargs="?",
                help="the second value of the approve line (sha256:...)",
            )
            sub.add_argument(
                "nonce",
                metavar="code",
                nargs="?",
                help="the one-use code, the third value (kept in shell history)",
            )


def run_owner_cli(
    args: argparse.Namespace,
    emit: Callable[[str], None],
    clock: Clock | None = None,
) -> int:
    """`john inbox|status|tasks|why|approve|deny|reissue` with `--db` or `--owner`. Never creates a
    database. Messages name `john`, whichever name the process was started under."""
    db, owner = args.db, args.owner
    # The mode only titles `/status` ("Status (personal mode)"), as in the chat. Imported here
    # because the runtime imports this package's neighbours.
    from pydantic import ValidationError

    from pa.ops.config import Settings
    from pa.ops.runtime import database_path

    try:
        settings = Settings()
    except ValidationError:
        settings = None
    mode = RuntimeMode.FIXTURE if settings is None else settings.mode
    if db is None or not owner:
        # The same defaults as `pa run`: the database from PA_DATA_DIR and PA_MODE, the owner
        # from PA_RUN_OWNER.
        if settings is None:
            emit(
                f"{owner_command(args.command)}: the settings are not valid; "
                "fix .env or pass --db and --owner"
            )
            return 1
        db = db if db is not None else database_path(settings)
        owner = owner or settings.run_owner
    if not owner:
        emit(f"{owner_command(args.command)}: set PA_RUN_OWNER or pass --owner")
        return 1
    if not db.is_file():
        emit("no database at that path; nothing was created")
        return 1
    if args.command == "approve" and not (args.payload_hash and args.nonce):
        emit(
            f"{owner_command('approve')} with --db or --owner needs all three values of the "
            "approve line"
        )
        return 2
    try:
        with open_store(db) as store:
            cli = OwnerCli(store, OwnerId(owner), clock or SystemClock(), mode)
            if args.command == "inbox":
                result = cli.inbox()
            elif args.command == "reissue":
                result = cli.reissue(args.action_id)
            else:
                result = cli.command(command_text(args))
    except PaError as exc:
        emit(error_line(exc))
        return 1
    emit(result.text)
    return result.exit_code
