"""Owner router: tells a strict owner command from source content (plan 24.2, H-5, H-6).

Inputs are an `InboundMessage` (transport facts) and an `OwnerChannelConfig` from trusted runtime
configuration. The result is an `OwnerCommand`, an `ObligationDecision` (`/accept` and `/dismiss`
of an invited obligation, `/done` of an active one, `/snooze` of an active one's reminder),
`SourceContent`, or a raised `PaError`
(`AMBIGUOUS`, `PERMISSION_DENIED`, `INVALID_INPUT`). The command grammar is matched against the
whole text, so a command embedded in a longer message, quoted, forwarded or edited text never
becomes one. Rejection messages never echo the message text.

`/sites`, `/sites add <url> [prefix ...]`, `/sites remove <host>`, `/sites confirm <code>` and
`/sites refresh [host]` (D5.7) manage the owner's trusted web sites; they have their own result
type, `SitesRequest`, and are matched by the same whole-text, owner-only rules. A site is never
registered by the command itself: the service holds a proposal under a one-use code, and only
`/sites confirm <code>` from the same control chat applies it.

Plain words from the owner in the control chat are a question for John (D4.11): the router
returns an `OwnerQuestion`, or a `HelpRequest` for a greeting or an empty message. `/new` and
`/forget chat` (with `confirm`) have their own result type, like `/accept`. The router decides
only what the message is; storing a question and answering it are the loop's and the supervisor's.

A swipe-reply that quotes a message John AI itself sent (D4.17a) is the owner talking about that
notice: it is an `OwnerQuestion` (or the fixed help for a greeting), never a command, and a slash
line inside it is refused as before. A quote of anything else, a quote of an unknown kind, and
every forwarded, edited or deleted message stay refused. The quote is kept by the loop
(`pa.channel.reply_context`), not decided here.

The router also recognises the assistant's own sent messages by their stored provider IDs
(`AssistantEcho`), because the transport's `from_me` flag cannot tell them from the owner's own
typing (plan 24.7). The replay store can be durable (`DurableSeenMessages`) so a restart does not
let an old command run again.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pa.channel.reply_context import quoted_provider_id
from pa.connectors.base import InboundMessage
from pa.core.clock import Clock
from pa.core.ids import ActionId, ConnectionId, OwnerId
from pa.core.models import OwnerCommand, OwnerCommandKind, StepState, TrustedChannel
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store

_ID = r"[A-Za-z0-9_.-]{1,128}"
_NONCE = r"[A-Za-z0-9_-]{8,128}"
# A task is named by its ID or its short handle, `#` and six characters (D11.10); the handler
# (`commands._find_task`) resolves it among the owner's own tasks.
_TASK_REF = rf"#?{_ID}"
_HASH = r"sha256:[0-9a-f]{64}"
MAX_CORRECTION_CHARS = 1000
_BREAKS = r"\r\n\u2028\u2029\x85"  # any line break makes the message more than one line
# One line, starting with a non-space character, at most MAX_CORRECTION_CHARS long.
_FREE_TEXT = rf"[^{_BREAKS} ][^{_BREAKS}]{{0,{MAX_CORRECTION_CHARS - 1}}}"

# One entry per command; `fullmatch` on the untouched text: it starts at the first character,
# has single spaces between parts, and cannot span lines (no `.` and no `$` slack).
_GRAMMAR: tuple[tuple[OwnerCommandKind, re.Pattern[str]], ...] = (
    (OwnerCommandKind.STATUS, re.compile(r"/status")),
    (OwnerCommandKind.TASKS, re.compile(r"/tasks")),
    (OwnerCommandKind.WHY, re.compile(rf"/why (?P<argument>{_TASK_REF})")),
    (OwnerCommandKind.CORRECT, re.compile(rf"/correct (?P<argument>{_FREE_TEXT})")),
    (OwnerCommandKind.PAUSE, re.compile(rf"/pause (?P<argument>{_ID})")),
    # A task is resumed with a leading `#` or `obl_` (`/resume #h`, AD-37); every other token is a
    # source, as before. A connection whose ID starts with `obl_` is therefore reached by neither
    # reading of this rule: the line is the task form, and the task is not found.
    (OwnerCommandKind.RESUME, re.compile(rf"/resume (?!obl_)(?P<argument>{_ID})")),
    (OwnerCommandKind.DENY, re.compile(rf"/deny (?P<action_id>{_ID})")),
    (
        OwnerCommandKind.APPROVE,
        re.compile(rf"/approve (?P<action_id>{_ID}) (?P<payload_hash>{_HASH}) (?P<nonce>{_NONCE})"),
    ),
)


class ObligationDecisionKind(StrEnum):
    ACCEPT = "accept"
    DISMISS = "dismiss"
    COMPLETE = "done"
    SNOOZE = "snooze"
    # The owner's edits of a task and its steps (AD-37 section 2, TV2-a).
    DUE = "due"
    RENAME = "rename"
    REMIND = "remind"
    WAIT = "wait"
    RESUME = "resume"
    STEP = "step"
    PLAN = "plan"


# `/accept` and `/dismiss` act on an obligation the owner was only invited to, `/done` finishes
# one that is already theirs (D4.12) and `/snooze <id> <when>` moves its reminder (D11.3b). They
# have their own grammar and result type because `OwnerCommandKind` is a shared core enum; every
# router rule (owner handle, control chat, no forward or quote, no replay) applies before any of
# them is matched. The words after the ID of a snooze are one line of the owner's own text: the
# router only bounds them, and the handler reads them with the D4.10 resolver.
_DECISION_GRAMMAR: tuple[tuple[ObligationDecisionKind, re.Pattern[str]], ...] = (
    (ObligationDecisionKind.ACCEPT, re.compile(rf"/accept (?P<obligation_id>{_TASK_REF})")),
    (ObligationDecisionKind.DISMISS, re.compile(rf"/dismiss (?P<obligation_id>{_TASK_REF})")),
    (ObligationDecisionKind.COMPLETE, re.compile(rf"/done (?P<obligation_id>{_TASK_REF})")),
    (
        ObligationDecisionKind.SNOOZE,
        re.compile(rf"/snooze (?P<obligation_id>{_TASK_REF}) (?P<when>{_FREE_TEXT})"),
    ),
    # AD-37: the owner's edits of a task. Whole line, structure only: the words after the ID are
    # one line of the owner's own text that the handler bounds and reads (a time with the D4.10
    # resolver, a title or a step text as the owner's words), never the router.
    (
        ObligationDecisionKind.DUE,
        re.compile(rf"/due (?P<obligation_id>{_TASK_REF}) (?P<when>{_FREE_TEXT})"),
    ),
    (
        ObligationDecisionKind.RENAME,
        re.compile(rf"/rename (?P<obligation_id>{_TASK_REF}) (?P<text>{_FREE_TEXT})"),
    ),
    (
        ObligationDecisionKind.REMIND,
        re.compile(rf"/remind (?P<obligation_id>{_TASK_REF}) (?P<when>{_FREE_TEXT})"),
    ),
    (
        ObligationDecisionKind.WAIT,
        re.compile(rf"/wait (?P<obligation_id>{_TASK_REF}) until (?P<when>{_FREE_TEXT})"),
    ),
    (ObligationDecisionKind.WAIT, re.compile(rf"/wait (?P<obligation_id>{_TASK_REF})")),
    (
        ObligationDecisionKind.RESUME,
        re.compile(rf"/resume (?P<obligation_id>#{_ID}|obl_[A-Za-z0-9_.-]{{0,124}})"),
    ),
    (
        ObligationDecisionKind.STEP,
        re.compile(
            rf"/step (?P<obligation_id>{_TASK_REF}) (?P<number>[0-9]{{1,2}}) (?P<action>done|skip)"
        ),
    ),
    (
        ObligationDecisionKind.STEP,
        re.compile(rf"/step (?P<obligation_id>{_TASK_REF}) add (?P<text>{_FREE_TEXT})"),
    ),
    (ObligationDecisionKind.PLAN, re.compile(rf"/plan (?P<obligation_id>{_TASK_REF})")),
)

# What each kind of decision carries besides the task: the owner's words about when (read against
# the time the message itself was sent), or the owner's own text.
_NEEDS_WHEN = frozenset(
    {ObligationDecisionKind.SNOOZE, ObligationDecisionKind.DUE, ObligationDecisionKind.REMIND}
)
_STEP_ACTIONS = {"done": StepState.DONE, "skip": StepState.SKIPPED}

# `/help` takes no argument and changes nothing, so it is answered with fixed text by the loop and
# needs no command record; like `/accept` it has its own result type (core enum, see above). A bare
# `/start` is what Telegram sends when a new user opens the bot, so it gets the same help. With an
# argument (`/start <code>`) it stays unrecognised here: pairing handles it before the router.
_HELP = re.compile(r"/(?:help|start)")


class ConversationAction(StrEnum):
    NEW = "new"  # /new: start a fresh conversation session
    FORGET_ASK = "forget_ask"  # /forget chat: say what would be erased and how to confirm
    FORGET_CONFIRM = "forget_confirm"  # /forget chat confirm: erase the conversation
    STOP = "stop"  # /stop: end the turn being answered at its next model call (AD-38 H3)


# The confirmation is the exact line, so a casual "/forget chat" never erases anything.
_CONVERSATION_GRAMMAR: tuple[tuple[ConversationAction, re.Pattern[str]], ...] = (
    (ConversationAction.NEW, re.compile(r"/new")),
    (ConversationAction.FORGET_ASK, re.compile(r"/forget chat")),
    (ConversationAction.FORGET_CONFIRM, re.compile(r"/forget chat confirm")),
    (ConversationAction.STOP, re.compile(r"/stop")),
)

# `/skills` lists the skills John AI has (D4.17c). D11.7g brings `/skills <skill>` (one skill in
# detail) and `/skills enable|disable <skill>` back for the owner, without the old consent card: a
# skill adds no tool (AD-30 11.3). Deleting a skill is `john skills delete` on the owner's computer
# only, so it has no chat form here. A skill is named by one space-free token; the handler looks
# it up in a closed table, so the token is never a command.
_SKILLS = re.compile(r"/skills")


class SkillsAction(StrEnum):
    LIST = "list"  # /skills
    DETAIL = "detail"  # /skills <skill>
    ENABLE = "enable"  # /skills enable <skill>
    DISABLE = "disable"  # /skills disable <skill>
    LEARNING = "learning"  # /skills learning on|off: John AI drafting and testing workflows (AD-33)


_SKILL_NAME = r"[A-Za-z0-9_.-]{1,64}"
# The verbs come first and the bare name refuses them, so `/skills enable` alone is a malformed
# command (not the detail of a skill called "enable") and `/skills delete x` is unknown here.
_SKILLS_GRAMMAR: tuple[tuple[SkillsAction, re.Pattern[str]], ...] = (
    (SkillsAction.LIST, _SKILLS),
    (
        SkillsAction.ENABLE,
        re.compile(rf"/skills enable (?P<argument>{_SKILL_NAME}(?: v?[A-Za-z0-9_.-]{{1,32}})?)"),
    ),
    (SkillsAction.DISABLE, re.compile(rf"/skills disable (?P<argument>{_SKILL_NAME})")),
    (SkillsAction.LEARNING, re.compile(r"/skills learning (?P<argument>on|off)")),
    (
        SkillsAction.DETAIL,
        re.compile(rf"/skills (?!(?:enable|disable|delete|learning)$)(?P<argument>{_SKILL_NAME})"),
    ),
)


# `/workflows` (AD-35, D7.6e): the action workflows John AI learned. A workflow is named by one
# space-free token (its name or its ID); the service matches it exactly among the owner's own, so
# the token is never a command. The verbs come first and the bare name refuses them.
_WORKFLOWS = re.compile(r"/workflows")


class WorkflowsAction(StrEnum):
    LIST = "list"  # /workflows
    ALL = "all"  # /workflows all: with the archived ones
    DETAIL = "detail"  # /workflows <name>
    OFF = "off"  # /workflows off <name>
    ON = "on"  # /workflows on <name>
    DELETE = "delete"  # /workflows delete <name>
    PIN = "pin"  # /workflows pin <name>
    UNPIN = "unpin"  # /workflows unpin <name>


_WORKFLOW_NAME = r"[A-Za-z0-9_.-]{1,64}"
_WORKFLOWS_GRAMMAR: tuple[tuple[WorkflowsAction, re.Pattern[str]], ...] = (
    (WorkflowsAction.LIST, _WORKFLOWS),
    (WorkflowsAction.ALL, re.compile(r"/workflows all")),
    *(
        (verb, re.compile(rf"/workflows {verb.value} (?P<argument>{_WORKFLOW_NAME})"))
        for verb in (
            WorkflowsAction.OFF,
            WorkflowsAction.ON,
            WorkflowsAction.DELETE,
            WorkflowsAction.PIN,
            WorkflowsAction.UNPIN,
        )
    ),
    (
        WorkflowsAction.DETAIL,
        re.compile(
            rf"/workflows (?!(?:all|off|on|delete|pin|unpin)$)(?P<argument>{_WORKFLOW_NAME})"
        ),
    ),
)


class MemoryAction(StrEnum):
    SHOW = "show"  # /memory
    FORGET = "forget"  # /memory forget <id>: the preview, changes nothing (H5a, D3)
    FORGET_CONFIRM = "forget_confirm"  # /memory forget <id> confirm: forgets and reads back
    # H5b: the same note, and the owner's own messages it came from. The preview changes nothing.
    FORGET_SOURCES = "forget_sources"  # /memory forget <id> messages
    FORGET_SOURCES_CONFIRM = "forget_sources_confirm"  # /memory forget <id> messages confirm
    PIN = "pin"  # /memory pin <id>
    UNPIN = "unpin"  # /memory unpin <id>


# `/memory` (D11.12): the owner's saved memories, and forget, pin and unpin by ID. The ID is one
# space-free token (the short form the view shows, or the stored one); the handler resolves it
# among the owner's own notes, so it is never a command. Exporting is `john memory export`, on the
# owner's computer only.
_MEMORY_REF = r"#?[A-Za-z0-9_]{1,64}"
_MEMORY_GRAMMAR: tuple[tuple[MemoryAction, re.Pattern[str]], ...] = (
    (MemoryAction.SHOW, re.compile(r"/memory")),
    (MemoryAction.FORGET, re.compile(rf"/memory forget (?P<argument>{_MEMORY_REF})")),
    (
        MemoryAction.FORGET_CONFIRM,
        re.compile(rf"/memory forget (?P<argument>{_MEMORY_REF}) confirm"),
    ),
    (
        MemoryAction.FORGET_SOURCES,
        re.compile(rf"/memory forget (?P<argument>{_MEMORY_REF}) messages"),
    ),
    (
        MemoryAction.FORGET_SOURCES_CONFIRM,
        re.compile(rf"/memory forget (?P<argument>{_MEMORY_REF}) messages confirm"),
    ),
    (MemoryAction.PIN, re.compile(rf"/memory pin (?P<argument>{_MEMORY_REF})")),
    (MemoryAction.UNPIN, re.compile(rf"/memory unpin (?P<argument>{_MEMORY_REF})")),
)


class ToolsAction(StrEnum):
    """The Tools area (D11.7a/b): the hub, the source pages and the source actions."""

    HUB = "hub"  # /tools
    SOURCES = "sources"  # /sources
    SOURCE = "source"  # /sources <source>
    TEST = "test"  # /sources test <source>
    DISCONNECT = "disconnect"  # /sources disconnect <source>
    CONNECT = "connect"  # /sources connect <source>
    CONFIRM = "confirm"  # /sources confirm <code>
    SENDERS = "senders"  # /sources senders
    EXCLUDE_SENDER = "exclude_sender"  # /sources exclude-sender <address or @domain>
    INCLUDE_SENDER = "include_sender"  # /sources include-sender <address or @domain>
    MCP = "mcp"  # /mcp
    MCP_SERVER = "mcp_server"  # /mcp <server>
    MCP_DISABLE = "mcp_disable"  # /mcp disable <server> <tool>; the argument is "server tool"
    MCP_OFF = "mcp_off"  # /mcp off <server>
    # /mcp add|enable|on|review|try|forget (and a disable/off typed without its names): these
    # happen only on the owner's computer (AD-29). The argument is the verb alone, never the tail.
    MCP_LOCAL = "mcp_local"


_NAME = r"[A-Za-z0-9_.-]{1,64}"
# One space-free token per argument, matched against the whole line, as the sites grammar does.
# The verbs come before the bare `/sources <name>`, so a source cannot be named `test`.
_TOOLS_GRAMMAR: tuple[tuple[ToolsAction, re.Pattern[str]], ...] = (
    (ToolsAction.HUB, re.compile(r"/tools")),
    (ToolsAction.SOURCES, re.compile(r"/sources")),
    (ToolsAction.TEST, re.compile(rf"/sources test (?P<argument>{_NAME})")),
    (ToolsAction.DISCONNECT, re.compile(rf"/sources disconnect (?P<argument>{_NAME})")),
    (ToolsAction.CONNECT, re.compile(rf"/sources connect (?P<argument>{_NAME})")),
    (
        ToolsAction.CONFIRM,
        re.compile(r"/sources confirm (?P<argument>[A-Za-z0-9]{4}[- ]?[A-Za-z0-9]{4})"),
    ),
    (ToolsAction.SENDERS, re.compile(r"/sources senders")),
    # One space-free token, whole line. What it means (an address or a domain) is the service's
    # to judge; the length is capped so a line cannot carry a payload.
    (ToolsAction.EXCLUDE_SENDER, re.compile(r"/sources exclude-sender (?P<argument>\S{1,300})")),
    (ToolsAction.INCLUDE_SENDER, re.compile(r"/sources include-sender (?P<argument>\S{1,300})")),
    (ToolsAction.MCP, re.compile(r"/mcp")),
    (ToolsAction.MCP_DISABLE, re.compile(rf"/mcp disable (?P<argument>{_NAME} {_NAME})")),
    (ToolsAction.MCP_OFF, re.compile(rf"/mcp off (?P<argument>{_NAME})")),
    (
        ToolsAction.MCP_LOCAL,
        re.compile(
            r"/mcp (?P<argument>add|enable|on|review|try|forget|disable|off)(?: [^\r\n]{0,300})?"
        ),
    ),
    (ToolsAction.MCP_SERVER, re.compile(rf"/mcp (?P<argument>{_NAME})")),
    (ToolsAction.SOURCE, re.compile(rf"/sources (?P<argument>{_NAME})")),
)


class SitesAction(StrEnum):
    LIST = "list"
    ADD = "add"
    REMOVE = "remove"
    CONFIRM = "confirm"
    REFRESH = "refresh"


# `/sites` and its four verbs (D5.7). Every argument is one space-free token, so a URL, a host or a
# path prefix can neither carry a second command nor split across lines, and the whole line is
# matched. A prefix starts with a slash (so an option such as `--allow-http` is not one) and is at
# most 200 characters, a URL 2,048, a host 253, as the service's own limits say; what a token
# means (scheme, host, port, address range) is the service's to judge.
# The confirmation code is eight letters or digits, with an optional hyphen or space in the middle
# as it is shown (`ABCD-EFGH`).
_SITES_GRAMMAR: tuple[tuple[SitesAction, re.Pattern[str]], ...] = (
    (SitesAction.LIST, re.compile(r"/sites")),
    (
        SitesAction.ADD,
        re.compile(r"/sites add (?P<url>\S{1,2048})(?P<prefixes>(?: /\S{0,199}){0,7})"),
    ),
    (SitesAction.REMOVE, re.compile(r"/sites remove (?P<host>\S{1,253})")),
    (
        SitesAction.CONFIRM,
        re.compile(r"/sites confirm (?P<code>[A-Za-z0-9]{4}[- ]?[A-Za-z0-9]{4})"),
    ),
    (SitesAction.REFRESH, re.compile(r"/sites refresh(?: (?P<host>\S{1,253}))?")),
)


@dataclass(frozen=True, slots=True)
class OwnerChannelConfig:
    """Trusted runtime configuration: who the owner is and which chat, on which connection, is
    the control chat. A chat ID and handle are only unique within one provider connection, so
    the same strings arriving over another connection are never commands."""

    owner_id: OwnerId
    owner_handle: str
    control_chat_id: str
    control_connection_id: ConnectionId
    channel: TrustedChannel = TrustedChannel.OWNER_CHAT

    def __post_init__(self) -> None:
        # An empty handle would match any message with an empty sender.
        if not (
            self.owner_id
            and self.owner_handle
            and self.control_chat_id
            and self.control_connection_id
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "owner channel config is incomplete")


@dataclass(frozen=True, slots=True)
class ObligationDecision:
    """The owner's `/accept`, `/dismiss`, `/done`, `/snooze`, `/due`, `/rename`, `/remind`,
    `/wait`, `/resume`, `/step` or `/plan` of one obligation, built from transport facts: by the
    router for a command, or by the plain-language actions (D4.12) for an ID that code resolved
    from the owner's own message. The ID is the only thing the text supplies, except for the
    commands that carry the owner's own words: about when (`when`, with the time the message itself
    was sent, `sent_at`: the words are read against that time), a title or a step's text (`text`),
    and a step's number and new state (`step`, `step_state`)."""

    owner_id: OwnerId
    kind: ObligationDecisionKind
    channel: TrustedChannel
    provider_message_id: str
    received_at: datetime
    obligation_id: str
    when: str | None = None
    sent_at: datetime | None = None
    text: str | None = None
    step: int | None = None
    step_state: StepState | None = None

    def __post_init__(self) -> None:
        if not (self.owner_id and self.provider_message_id and self.obligation_id):
            raise PaError(ErrorCategory.INVALID_INPUT, "an obligation decision names its parts")
        kind = self.kind
        # `/wait` may or may not name a time; the three others always do. Whenever there are words
        # about when, the message time comes with them.
        timed = kind in _NEEDS_WHEN
        if (timed and self.when is None) or (
            not timed and kind is not ObligationDecisionKind.WAIT and self.when is not None
        ):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "only a snooze, due, remind or wait carries words about when",
            )
        if (self.when is not None) != (self.sent_at is not None):
            raise PaError(ErrorCategory.INVALID_INPUT, "words about when carry the message time")
        marks = self.step is not None
        if kind is ObligationDecisionKind.RENAME and self.text is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "a rename carries the new title")
        if kind is ObligationDecisionKind.STEP:
            if marks != (self.step_state is not None) or marks == (self.text is not None):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "a step is marked by number or added by text"
                )
        elif marks or self.step_state is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "only a step carries a step number")
        if self.text is not None and kind not in {
            ObligationDecisionKind.RENAME,
            ObligationDecisionKind.STEP,
        }:
            raise PaError(ErrorCategory.INVALID_INPUT, "only a rename or a step carries text")


@dataclass(frozen=True, slots=True)
class HelpRequest:
    """The owner sent `/help` in the control chat. Carries no text: the reply is fixed."""

    message: InboundMessage


@dataclass(frozen=True, slots=True)
class ConversationRequest:
    """The owner sent `/new` or `/forget chat [confirm]`. Carries no text: replies are fixed."""

    action: ConversationAction
    message: InboundMessage


@dataclass(frozen=True, slots=True)
class SkillsRequest:
    """The owner sent `/skills`, `/skills <skill>` or `/skills enable|disable <skill>`. `argument`
    is one space-free token naming a skill, or empty for the list."""

    message: InboundMessage
    action: SkillsAction = SkillsAction.LIST
    argument: str = ""


@dataclass(frozen=True, slots=True)
class WorkflowsRequest:
    """The owner sent `/workflows`, `/workflows <name>` or `/workflows off|on|delete|pin|unpin
    <name>`. `argument` is one space-free token, or empty for the list."""

    message: InboundMessage
    action: WorkflowsAction = WorkflowsAction.LIST
    argument: str = ""


@dataclass(frozen=True, slots=True)
class MemoryRequest:
    """The owner sent `/memory`, `/memory forget <id>`, `/memory pin <id>` or `/memory unpin <id>`.
    `argument` is one space-free token naming a memory, or empty for the view."""

    action: MemoryAction
    argument: str
    message: InboundMessage


@dataclass(frozen=True, slots=True)
class ToolsRequest:
    """The owner sent `/tools`, `/sources ...` or `/mcp ...` in the control chat. `argument` is
    one space-free token (a source name, a server name or a confirmation code), or empty; for
    `/mcp disable` it is two such tokens, a server and a tool, separated by one space. It names
    something; the handler looks it up in a closed table, so it is never a command."""

    action: ToolsAction
    argument: str
    message: InboundMessage


@dataclass(frozen=True, slots=True)
class SitesRequest:
    """The owner sent `/sites ...` in the control chat. `argument` is what follows `/sites`
    (`add <url> /docs`, `confirm ABCD-EFGH`, empty for the list): one line of the owner's own
    typing with no control or format character, which the sites service reads again against its
    own grammar and validates. Nothing here registers anything."""

    action: SitesAction
    argument: str
    message: InboundMessage


@dataclass(frozen=True, slots=True)
class OwnerQuestion:
    """Plain words from the paired owner in the control chat: a question for John, not a command.

    The text is the owner's own and still only text: it confers no approval and no identity. The
    message passed every router rule (owner handle, control chat, no forward, quote or edit, no
    replay) before this was built."""

    message: InboundMessage


@dataclass(frozen=True, slots=True)
class SourceContent:
    """The message is ordinary source text; pass it to intake."""

    message: InboundMessage


class SeenMessageStore(Protocol):
    def add_if_new(self, key: str) -> bool:
        """Record `key`; False if it was already recorded (atomic check-and-add)."""
        ...


class InMemorySeenMessages:
    """Process-local replay protection, for tests and one-shot fixture runs."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def add_if_new(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


MAX_MESSAGE_KEY_CHARS = 512  # the table's CHECK; `INSERT OR IGNORE` would hide a longer key


class DurableSeenMessages:
    """Replay store in `owner_command_receipts`: it survives a restart (plan 24.2).

    The key holds transport IDs only, never message text. Each check-and-add is its own short
    writer transaction, so two routers over one database cannot both accept the same message.
    """

    def __init__(self, store: Store, owner_id: OwnerId, clock: Clock) -> None:
        self._store = store
        self._owner_id = owner_id
        self._clock = clock

    def add_if_new(self, key: str) -> bool:
        if not key or len(key) > MAX_MESSAGE_KEY_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "message key is empty or too long")
        with self._store.writer.transaction() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO owner_command_receipts (owner_id, message_key, recorded_at)"
                " VALUES (?, ?, ?)",
                (self._owner_id, key, to_text(self._clock.now())),
            )
            return cursor.rowcount == 1


class SentMessageLookup(Protocol):
    def find(self, connection_id: str, chat_id: str, provider_message_id: str) -> ActionId | None:
        """The action that sent this provider message, or None if the assistant did not."""
        ...


class StoredSentMessages:
    """Reads the assistant's own sent-message IDs from `sent_messages`."""

    def __init__(self, store: Store, owner_id: OwnerId) -> None:
        self._store = store
        self._owner_id = owner_id

    def find(self, connection_id: str, chat_id: str, provider_message_id: str) -> ActionId | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT action_id FROM sent_messages WHERE owner_id = ? AND connection_id = ?"
                " AND chat_id = ? AND provider_message_id = ?",
                (self._owner_id, connection_id, chat_id, provider_message_id),
            ).fetchone()
        return None if row is None else ActionId(row["action_id"])


@dataclass(frozen=True, slots=True)
class AssistantEcho:
    """The transport echo of a message the assistant sent: neither a command nor source text."""

    message: InboundMessage
    action_id: ActionId


def _is_malformed_command(text: str) -> bool:
    """Text that was meant as a command: its first visible character is a slash (also the
    fullwidth one) after any leading space, byte-order mark or zero-width character. It gets the
    "did not understand" refusal, never a model."""
    for ch in text:
        if unicodedata.category(ch) in {"Zs", "Cc", "Cf", "Zl", "Zp"}:
            continue
        return ch in {"/", "\uff0f"}
    return False


class OwnerRouter:
    def __init__(
        self,
        config: OwnerChannelConfig,
        seen: SeenMessageStore,
        clock: Clock,
        sent: SentMessageLookup | None = None,
    ) -> None:
        self._config = config
        self._seen = seen
        self._clock = clock
        self._sent = sent

    def route(
        self, message: InboundMessage
    ) -> (
        OwnerCommand
        | ObligationDecision
        | HelpRequest
        | ConversationRequest
        | SkillsRequest
        | WorkflowsRequest
        | MemoryRequest
        | SitesRequest
        | ToolsRequest
        | OwnerQuestion
        | SourceContent
        | AssistantEcho
    ):
        config = self._config
        # First, before any owner, command or replay check: an echo of the assistant's own
        # message is recognised by its stored provider ID. `from_me` is not consulted, because
        # the owner's own typing carries it too.
        if self._sent is not None:
            sent_by = self._sent.find(
                message.connection_id, message.chat_id, message.provider_message_id
            )
            if sent_by is not None:
                return AssistantEcho(message, sent_by)
        if (
            message.connection_id != config.control_connection_id
            or message.chat_id != config.control_chat_id
            or message.sender_handle != config.owner_handle
        ):
            return SourceContent(message)

        # A swipe-reply to one of John AI's own messages is the owner talking about it (D4.17a):
        # it may be a question, never a command. A quote of anything else, a quote of unknown
        # kind and every forwarded message stay refused.
        quotes_own = (
            not message.forwarded
            and message.quoted_message_id is not None
            and self._quotes_own_message(message)
        )
        if message.forwarded or (message.quoted_message_id is not None and not quotes_own):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "forwarded or quoted messages are not commands"
            )
        if message.edited or message.deleted:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "edited or deleted messages are not commands"
            )
        key = f"{message.connection_id}\x1f{message.chat_id}\x1f{message.provider_message_id}"
        if not self._seen.add_if_new(key):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "this message was already handled")

        if quotes_own:
            return self._quoted_reply(message)

        for kind, pattern in _GRAMMAR:
            match = pattern.fullmatch(message.text)
            if match is None:
                continue
            fields = match.groupdict()
            argument = fields.get("argument")
            if argument is not None and any(
                unicodedata.category(ch) in {"Cc", "Cf"} for ch in argument
            ):
                # Vertical tab, form feed, bidi overrides and zero-width characters can split a
                # line or hide text on display; a command argument carries none of them.
                raise PaError(ErrorCategory.INVALID_INPUT, "command text has control characters")
            action_id = fields.get("action_id")
            return OwnerCommand(
                owner_id=config.owner_id,
                kind=kind,
                channel=config.channel,
                provider_message_id=message.provider_message_id,
                received_at=self._clock.now(),
                action_id=None if action_id is None else ActionId(action_id),
                payload_hash=fields.get("payload_hash"),
                nonce=fields.get("nonce"),
                argument=argument,
            )

        for decision_kind, decision_pattern in _DECISION_GRAMMAR:
            decided = decision_pattern.fullmatch(message.text)
            if decided is None:
                continue
            obligation_id = decided["obligation_id"]
            fields = decided.groupdict()
            when = fields.get("when")
            text = fields.get("text")
            number = fields.get("number")
            if any(
                unicodedata.category(ch) in {"Cc", "Cf"}
                for ch in obligation_id + (when or "") + (text or "")
            ):
                raise PaError(ErrorCategory.INVALID_INPUT, "command text has control characters")
            return ObligationDecision(
                owner_id=config.owner_id,
                kind=decision_kind,
                channel=config.channel,
                provider_message_id=message.provider_message_id,
                received_at=self._clock.now(),
                obligation_id=obligation_id,
                when=when,
                sent_at=message.sent_at if when is not None else None,
                text=text,
                step=None if number is None else int(number),
                step_state=_STEP_ACTIONS.get(fields.get("action") or ""),
            )

        if _HELP.fullmatch(message.text):
            return HelpRequest(message)

        for action, conversation_pattern in _CONVERSATION_GRAMMAR:
            if conversation_pattern.fullmatch(message.text):
                return ConversationRequest(action, message)

        for skills_action, skills_pattern in _SKILLS_GRAMMAR:
            matched = skills_pattern.fullmatch(message.text)
            if matched is not None:
                return SkillsRequest(
                    message, skills_action, matched.groupdict().get("argument") or ""
                )

        for workflows_action, workflows_pattern in _WORKFLOWS_GRAMMAR:
            matched = workflows_pattern.fullmatch(message.text)
            if matched is not None:
                return WorkflowsRequest(
                    message, workflows_action, matched.groupdict().get("argument") or ""
                )

        for memory_action, memory_pattern in _MEMORY_GRAMMAR:
            matched = memory_pattern.fullmatch(message.text)
            if matched is not None:
                return MemoryRequest(
                    memory_action, matched.groupdict().get("argument") or "", message
                )

        for tools_action, tools_pattern in _TOOLS_GRAMMAR:
            matched = tools_pattern.fullmatch(message.text)
            if matched is None:
                continue
            argument = matched.groupdict().get("argument") or ""
            if any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in message.text):
                raise PaError(ErrorCategory.INVALID_INPUT, "command text has control characters")
            return ToolsRequest(tools_action, argument, message)

        for sites_action, sites_pattern in _SITES_GRAMMAR:
            if sites_pattern.fullmatch(message.text) is None:
                continue
            argument = message.text[len("/sites") :].strip()
            if any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in argument):
                raise PaError(ErrorCategory.INVALID_INPUT, "command text has control characters")
            return SitesRequest(sites_action, argument, message)

        if message.text.startswith("/") or _is_malformed_command(message.text):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "unknown or malformed command: it must match the command grammar exactly",
            )
        return self._plain_words(message)

    def _plain_words(self, message: InboundMessage) -> HelpRequest | OwnerQuestion:
        """Plain words from the owner are a message to the chat agent (AD-30): "hello", "yes" and
        "approve that" included. The router reads no wording. Nothing a word can say approves
        anything, because the agent has no tool that approves or confirms: an approval is the
        exact `/approve` line or a tap, both structure. Only empty text gets the help text."""
        if not message.text.strip():
            return HelpRequest(message)
        return OwnerQuestion(message)

    def _quotes_own_message(self, message: InboundMessage) -> bool:
        """Does the reply quote a message John AI itself sent (by its stored provider ID)? The
        transport's bare message number and the `chat:message` form `sent_messages` stores are
        both tried. An unrecognised quote ("unknown": a reply of some other kind) is not one."""
        quoted = message.quoted_message_id
        if self._sent is None or quoted is None or quoted == "unknown":
            return False
        candidates = {quoted, quoted_provider_id(message.chat_id, quoted)}
        return any(
            self._sent.find(message.connection_id, message.chat_id, candidate) is not None
            for candidate in candidates
        )

    def _quoted_reply(self, message: InboundMessage) -> HelpRequest | OwnerQuestion:
        """The owner's words in reply to John AI's own notice: a question (the quote is kept with
        it by the loop), never a command, so a slash line in a reply is refused as before."""
        if message.text.startswith("/") or _is_malformed_command(message.text):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "forwarded or quoted messages are not commands"
            )
        return self._plain_words(message)
