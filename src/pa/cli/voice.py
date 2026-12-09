"""The words of the John AI command line: glossary, command table, error copy and reply rewriting.

Copy that is not a screen lives here so one term means one thing everywhere (design spec section
3). Plain, second person, active voice, sentence case; "task", not "obligation"; internal names
(job kinds, error categories, revisions) appear only with `--verbose`. Replies of
`OwnerCommandHandler` are reworded here, keyed on the command John AI sent and the text or typed
refusal that came back; the Telegram texts themselves stay as they are.

Decision for the orchestrator: the spec says "suggestion" for an invited task, and the orchestrator
did not approve that rename (decision 10). The user-facing word stays "proposed", as in Telegram.
It is defined once, in `PROPOSED`, so a later wording pass changes both channels together.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from pa.channel.conversation_text import no_conversation
from pa.channel.owner_text import WHY_MARK
from pa.cli.render import Marker

# Moved to `pa.memory.source_labels` so `pa.memory` never imports `pa.cli`; re-exported here.
from pa.memory.source_labels import SOURCE_NAMES as SOURCE_NAMES
from pa.memory.source_labels import source_name as source_name
from pa.ops.setup_steps import fix_copy

PROPOSED = "proposed"
PROPOSED_HEADING = "Proposed by John AI"
# What the chat's handler says first for an unknown or another owner's task (`pa.channel.commands`).
NOT_FOUND_PREFIX = "⚠️ No task with that ID."

# Words forbidden in default-mode output (principle P2). `--verbose` may use them.
FORBIDDEN_WORDS = (
    "obligation",
    "payload",
    "nonce",
    "generation",
    "revision",
    "quarantine",
    "lease",
    "stale_revision",
)

# --- states -----------------------------------------------------------------------------------

TASK_STATE_WORDS = {
    "proposed": PROPOSED,
    "active": "open",
    "waiting_user": "needs you",
    "waiting_external": "waiting",
    "blocked": "blocked",
    "closed": "done",
    "cancelled": "dropped",
}
# The states drawn with the warning style.
TASK_STATE_WARN = frozenset({"waiting_user", "blocked"})

ACTION_PHRASES = {
    "proposed": "proposed",
    "awaiting_approval": "waiting for approval",
    "ready": "approved, ready to send",
    "dispatching": "sending",
    "confirmed": "sent and confirmed",
    "known_not_sent": "not sent",
    "unknown": "outcome unknown, not retried",
    "denied": "refused",
    "expired": "expired without an answer",
    "cancelled": "cancelled",
}


def number_duplicates(names: list[str]) -> list[str]:
    """Two `Demo chat` become `Demo chat 1` and `Demo chat 2`, so sources can be told apart."""
    totals = {name: names.count(name) for name in names}
    seen: dict[str, int] = {}
    out: list[str] = []
    for name in names:
        if totals[name] == 1:
            out.append(name)
            continue
        seen[name] = seen.get(name, 0) + 1
        out.append(f"{name} {seen[name]}")
    return out


# The supervisor's component names in the owner's words (`john status` and the chat's `/status`).
COMPONENT_LABELS = {
    "triage": "Reading new messages",
    "ask": "Answering questions",
    "ask_delivery": "Sending answers",
    "outbox": "Sending reminders",
    "prepare": "Preparing next steps",
    "backup": "Backups",
    "prune": "Clean-up",
    "sync": "Finding sources",
}

# Names the owner can type for `/pause` and `/resume` besides a connection ID.
SOURCE_ALIASES = {
    "gmail": "gmail",
    "mail": "gmail",
    "calendar": "google_calendar",
    "google_calendar": "google_calendar",
    "whatsapp": "whatsapp",
}


# --- the session's commands --------------------------------------------------------------------

ArgKind = str  # "task", "approval", "source", "text" or ""


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    arg: str  # what the argument is called in /help, "" for none
    summary: str
    group: str
    arg_kind: ArgKind = ""
    mutating: bool = False
    optional_arg: bool = False
    detail: str = ""
    short: str = ""  # a shorter summary for a compact screen


GROUPS = (
    "What is happening",
    "Decide",
    "Teach and control",
    "Tools and sources",
    "This session",
)

COMMANDS: tuple[CommandSpec, ...] = (
    CommandSpec(
        "status",
        "",
        "How John AI is doing: run state, model, sources",
        GROUPS[0],
        short="Run state, model, sources",
        detail="Shows whether John AI is running, the model, each source, Telegram and your tasks.",
    ),
    CommandSpec(
        "tasks",
        "",
        "Your open tasks and the ones John AI proposes",
        GROUPS[0],
        short="Open and proposed tasks",
        detail=(
            "Open tasks, soonest due first, then the tasks John AI proposes for you to decide. "
            "/tasks all lists every task."
        ),
    ),
    CommandSpec(
        "why",
        "<task>",
        "Why a task exists: evidence and next step",
        GROUPS[0],
        "task",
        short="Why a task exists",
        detail="Shows the evidence behind a task, its next step and what it waits on.",
    ),
    CommandSpec(
        "inbox",
        "",
        "Approvals waiting for you",
        GROUPS[0],
        detail="Lists the actions John AI wants to take that need your yes.",
    ),
    CommandSpec(
        "accept",
        "<task>",
        "Keep a proposed task",
        GROUPS[1],
        "task",
        mutating=True,
        detail="Turns a task John AI proposed into one of your tasks.",
    ),
    CommandSpec(
        "dismiss",
        "<task>",
        "Drop a proposed task",
        GROUPS[1],
        "task",
        mutating=True,
        detail="Drops a proposed task. John AI will not track it.",
    ),
    CommandSpec(
        "done",
        "<task>",
        "Mark one of your tasks as finished",
        GROUPS[1],
        "task",
        mutating=True,
        detail="Finishes one of your open tasks. It leaves the list.",
    ),
    CommandSpec(
        "snooze",
        "<task> <when>",
        "Move the reminder of one of your tasks",
        GROUPS[1],
        "task",
        mutating=True,
        short="Move a task's reminder",
        detail=(
            "Moves the reminder of one of your open tasks to the time you give, for example "
            "/snooze <task> tomorrow 9am, /snooze <task> in 2 hours or /snooze <task> friday. "
            "A day without a time is 08:00. John AI asks when a time can mean two things, such "
            "as 14h (14:00, or in 14 hours?) or 02:30 on the day the clocks go back, and never "
            "guesses."
        ),
    ),
    CommandSpec(
        "due",
        "<task> <when>",
        "Change when one of your tasks is due",
        GROUPS[1],
        "task",
        mutating=True,
        short="Change a task's due date",
        detail=(
            "Sets the due date of one of your tasks from the words you give, read from the time "
            "you typed them, for example /due <task> friday 10:00, /due <task> by 2026-12-20 or "
            "/due <task> 25 Oct 02:30 CET. John AI asks when a time can mean two things and "
            "never guesses. The reminders follow the new date."
        ),
    ),
    CommandSpec(
        "rename",
        "<task> <text>",
        "Give one of your tasks another title",
        GROUPS[1],
        "task",
        mutating=True,
        short="Change a task's title",
        detail="Changes the title of one of your tasks to the words you type, one line.",
    ),
    CommandSpec(
        "remind",
        "<task> <when>",
        "One more reminder for a task, at a time you pick",
        GROUPS[1],
        "task",
        mutating=True,
        short="Add a reminder",
        detail=(
            "Adds one reminder at the time you give, for example /remind <task> tomorrow 15:00. "
            "It changes nothing else about the task, and a task keeps at most five waiting."
        ),
    ),
    CommandSpec(
        "wait",
        "<task>",
        "A task waits for someone else",
        GROUPS[1],
        "task",
        mutating=True,
        short="Wait for someone else",
        detail=(
            "Parks one of your tasks as waiting for someone else. John AI asks again at the time "
            "you give (/wait <task> until monday 9:00), else three days later at 08:00. "
            "/resume <task> takes it back."
        ),
    ),
    CommandSpec(
        "step",
        "<task> <step>",
        "Tick off, skip or add a step of a task",
        GROUPS[1],
        "task",
        mutating=True,
        short="Tick off or add a step",
        detail=(
            "/step <task> 2 done ticks step 2 off, /step <task> 3 skip skips it and "
            "/step <task> add <text> adds a step of your own. /plan <task> shows the numbers."
        ),
    ),
    CommandSpec(
        "plan",
        "<task>",
        "The steps of a task and how far along it is",
        GROUPS[0],
        "task",
        short="A task's steps",
        detail="Lists the steps of one task with their numbers and states, and the progress.",
    ),
    CommandSpec(
        "approve",
        "<approval>",
        "Approve an action, after you have seen it",
        GROUPS[1],
        "approval",
        mutating=True,
        short="Approve an action",
        detail=(
            "Shows the action and asks before approving. The code is one-use and valid for 10 "
            "minutes. If it is lost, /reissue gives a new one."
        ),
    ),
    CommandSpec(
        "deny",
        "<approval>",
        "Refuse an action",
        GROUPS[1],
        "approval",
        mutating=True,
        detail="Refuses an action. John AI will not propose it again unchanged.",
    ),
    CommandSpec(
        "reissue",
        "<approval>",
        "New approval code when the old one is lost",
        GROUPS[1],
        "approval",
        mutating=True,
        short="New approval code",
        detail="Makes a new one-use code for an action that still waits for your approval.",
    ),
    CommandSpec(
        "correct",
        "<text>",
        "Tell John AI something it got wrong",
        GROUPS[2],
        "text",
        mutating=True,
        detail="Records what you type as a correction. The text is kept as your own words.",
    ),
    CommandSpec(
        "tools",
        "",
        "Everything John AI uses, on one screen",
        GROUPS[3],
        short="Everything John AI uses",
        detail=(
            "Shows everything John AI uses on one screen: the sources it reads, the web, your "
            "Telegram chat, its skills and its MCP servers, starting with what needs your "
            "attention."
        ),
    ),
    CommandSpec(
        "sources",
        "[source]",
        "What John AI reads, and what it cannot see",
        GROUPS[3],
        mutating=True,
        optional_arg=True,
        short="What John AI reads",
        detail=(
            "Lists what John AI can read and what it cannot see yet. /sources gmail shows one "
            "source. /sources test gmail counts what John AI can see now and stores nothing. "
            "/sources disconnect gmail stops reading it and asks first."
        ),
    ),
    CommandSpec(
        "mcp",
        "[server]",
        "Tools from other programs (MCP servers)",
        GROUPS[3],
        optional_arg=True,
        short="MCP servers",
        detail=(
            "Lists MCP servers: programs that give John AI extra tools that only read. "
            "/mcp weather shows one. /mcp disable weather forecast turns a tool off. Adding a "
            "server or turning a tool on happens only on your computer: john mcp add."
        ),
    ),
    CommandSpec(
        "pause",
        "<source>",
        "Stop reading a source, for example gmail",
        GROUPS[3],
        "source",
        mutating=True,
        short="Stop reading a source",
        detail="John AI stops reading the source and drops its queued work.",
    ),
    CommandSpec(
        "resume",
        "<source>",
        "Start reading it again, or take a waiting task back",
        GROUPS[3],
        "source",
        mutating=True,
        detail=(
            "John AI starts reading a paused source again. With a task (a # and its ID, as "
            "/tasks shows it) it brings a task that waits for someone else back to your list."
        ),
    ),
    CommandSpec(
        "skills",
        "[skill]",
        "The skills John AI has; turn one on or off",
        GROUPS[3],
        mutating=True,
        optional_arg=True,
        short="The skills John AI has",
        detail=(
            "Lists the skills that ship with John AI, the ones John AI wrote for you and the ones "
            "you installed. /skills <skill> shows one; /skills enable <skill> and /skills "
            "disable <skill> turn it on or off. To change or remove one, ask John AI in the chat."
        ),
    ),
    CommandSpec(
        "workflows",
        "[name]",
        "What John AI learned to do; on, off, pin, delete",
        GROUPS[3],
        mutating=True,
        optional_arg=True,
        short="What John AI learned to do",
        detail=(
            "Lists the routines John AI learned from what you asked, each with whether it reads or "
            "changes things, its state and how often it was used. /workflows <name> shows its "
            "steps; /workflows off <name> and /workflows on <name> switch it; /workflows pin "
            "<name> stops John AI retiring it; /workflows delete <name> removes it. One that "
            "changes things never switches on without your confirmation."
        ),
    ),
    CommandSpec(
        "memory",
        "[forget <id>]",
        "What John AI remembers; forget, pin or unpin one",
        GROUPS[3],
        mutating=True,
        optional_arg=True,
        short="What John AI remembers about you",
        detail=(
            "Lists everything John AI remembers about you, each with a short ID. /memory forget "
            "<id> shows what removing one reaches and asks first; when it came from your own "
            "messages, /memory forget <id> messages shows what erasing them too reaches. "
            "/memory pin <id> keeps it for good and /memory unpin <id> lets it go again. "
            "`john memory export --out <file.md>` writes a copy on this computer."
        ),
    ),
    CommandSpec(
        "sites",
        "",
        "Web sites John AI may read: list, add, remove",
        GROUPS[3],
        mutating=True,
        optional_arg=True,
        short="Web sites John AI may read",
        detail=(
            "The web sites John AI reads for you, and nothing else on the web. /sites lists "
            "them. /sites add <url> [path ...] shows what John AI would read and asks before "
            "adding the site; /sites remove <site> asks before it erases what John AI read from "
            "it; /sites refresh [site] reads a site again soon. John AI answers from a site "
            "only by quoting it, and a page cannot tell John AI to do anything."
        ),
    ),
    CommandSpec(
        "new",
        "",
        "Start a new conversation",
        GROUPS[2],
        mutating=True,
        detail="Starts a fresh conversation. John AI still remembers what you told it.",
    ),
    CommandSpec(
        "stop",
        "",
        "End the answer John AI is working on",
        GROUPS[2],
        mutating=True,
        detail=(
            "John AI makes no further step in the answer it is working on; a change it is already "
            "making finishes first. It works while `john run` is up. Ctrl-C only stops waiting. "
            "To stop John AI itself, press Ctrl-C in the john run window."
        ),
    ),
    CommandSpec(
        "forget",
        "chat",
        "Erase our conversation",
        GROUPS[2],
        mutating=True,
        detail=(
            "Erases what John AI stored from your chat: your messages, its replies, what you told "
            "it about yourself and the profile built from that. It first shows how much of each "
            "that reaches and what it cannot reach, asks, and afterwards reads back what is left."
        ),
    ),
    CommandSpec(
        "help",
        "[command]",
        "This list, or details for one command",
        GROUPS[4],
        optional_arg=True,
    ),
    CommandSpec(
        "skin",
        "[name]",
        "Choose the colours: ember, harbor, ansi or mono",
        GROUPS[4],
        optional_arg=True,
        short="Choose the colours",
        detail="Shows the skins, or saves one and redraws the prompt with it. /skin ember.",
    ),
    CommandSpec(
        "theme",
        "[mode]",
        "Say whether your terminal background is dark or light",
        GROUPS[4],
        optional_arg=True,
        short="Dark or light background",
        detail="Shows the background setting, or saves dark, light or auto. /theme light.",
    ),
    CommandSpec("clear", "", "Clear the screen", GROUPS[4]),
    CommandSpec("quit", "", "Leave (Ctrl-D works too)", GROUPS[4]),
)
COMMAND_NAMES = tuple(spec.name for spec in COMMANDS)
_SPEC = {spec.name: spec for spec in COMMANDS}


def spec_for(name: str) -> CommandSpec | None:
    return _SPEC.get(name)


def did_you_mean(word: str, names: Sequence[str] = COMMAND_NAMES) -> str | None:
    """The closest command to a mistyped one (`taks` -> `tasks`), or None."""
    close = difflib.get_close_matches(word.lower(), names, n=1, cutoff=0.6)
    return close[0] if close else None


# --- typed refusals -----------------------------------------------------------------------------

# Default copy per error category (spec 3.3): what happened, then what to do. A caller may give
# a more specific sentence; these are the fallbacks and never carry a raw exception text.
ERROR_COPY: dict[str, tuple[str, str]] = {
    "invalid_input": ("That is not valid.", "Check what you typed, then try again."),
    "ambiguous": ("More than one thing matches.", "Type more characters, or list them first."),
    "stale_revision": (
        "That changed while you were deciding, so nothing was changed.",
        "Look again to see it as it is now.",
    ),
    "permission_denied": ("John AI cannot do that.", "This is by design."),
    "approval_expired": ("That approval ran out of time (10 minutes).", "Ask for a new code."),
    "source_unavailable": (
        "John AI cannot reach that service right now.",
        "Check the connection or start the app. John AI retries on its own.",
    ),
    "rate_limited": ("The service is limiting requests.", "Nothing to do: John AI retries."),
    "budget_exhausted": (
        "John AI used its work budget for this item.",
        "It tries again at the next change.",
    ),
    "known_not_sent": (
        "Not sent. Nothing left this computer.",
        "Fix the cause, then approve again.",
    ),
    "unknown_after_dispatch": (
        "Sent, but there is no confirmation. John AI will not send it again.",
        "Check the result yourself.",
    ),
    "verifier_failed": ("John AI could not confirm the result.", "Check it by hand."),
}

# With the Claude API a message that was not sent still had its prompt sent to the provider, so
# "Nothing left this computer" is not true there (AD-34 section 6.2). Only the categories whose
# words depend on the provider are listed.
HOSTED_ERROR_COPY: dict[str, tuple[str, str]] = {
    "known_not_sent": (
        "Not sent. The message did not go out, but the text John AI read to prepare it was "
        "sent to api.anthropic.com.",
        "Fix the cause, then approve again.",
    ),
}
_hosted_provider = False


def use_hosted_provider(on: bool) -> None:
    """Set once per `john` run from the settings: which provider's words `error_copy` returns."""
    global _hosted_provider
    _hosted_provider = on


def error_copy(category: str) -> tuple[str, str]:
    """The default copy of a typed refusal for the provider in use; an unknown category gets the
    `permission_denied` copy."""
    if _hosted_provider and category in HOSTED_ERROR_COPY:
        return HOSTED_ERROR_COPY[category]
    return ERROR_COPY.get(category, ERROR_COPY["permission_denied"])


@dataclass(frozen=True, slots=True)
class Reply:
    """A reworded command reply: the marker, the sentence and the fix as copy."""

    marker: Marker
    text: str
    fix: str | None = None  # copy: a command is marked with backticks (see `render.copy`)
    category: str | None = None


_ID = r"#?[A-Za-z0-9_.-]+"  # an ID or a task handle (D11.10)
# How `pa.ops.forget_preview.render_outcome` opens a report of a forget that failed or could not be
# read back; a test pins both against that renderer.
REPORT_PREFIXES = ("Not finished (", "Could not check afterwards")
_REPORT_COMMANDS = frozenset({"forget", "forget_confirm", "memory", "memory_forget"})
# The commands that read the owner's words about a time, and every command that edits a task or its
# steps (AD-37): their refusals are the chat's fixed sentences, so they are shown as written.
TIMED_TASK_COMMANDS = frozenset({"snooze", "due", "remind", "wait"})
TASK_EDIT_COMMANDS = frozenset({"due", "rename", "remind", "wait", "resume", "step"})


def reword_reply(
    command: str,
    text: str,
    *,
    category: str | None = None,
    source_label: str | None = None,
    subject: str | None = None,
) -> Reply:
    """Rewrite what `OwnerCommandHandler` replied, or its typed refusal (`category`), for the
    session.

    `command` is the slash command John AI sent (`accept`, `pause`, ...). `source_label` is the
    friendly name of the connection a pause or resume named, resolved by the caller.
    """
    if category is not None:
        return _reword_refusal(command, category, text, source_label, subject)
    patterns: tuple[tuple[str, Marker, str, str | None], ...] = (
        (
            rf"^👍 Accepted — it is now an open task\n(?P<id>{_ID})$",
            Marker.DONE,
            "Accepted {id}. It is now one of your tasks.",
            None,
        ),
        (
            rf"^🗑️ Dismissed — it will not be tracked\n(?P<id>{_ID})$",
            Marker.DONE,
            "Dismissed {id}. John AI will not track it.",
            None,
        ),
        (
            rf"^✅ Done\n(?P<id>{_ID})$",
            Marker.DONE,
            "Marked {id} as done.",
            None,
        ),
        (
            rf"^✅ Approved — it is ready to send\n(?P<id>{_ID})$",
            Marker.DONE,
            "Approved {id}. It is ready to send.",
            None,
        ),
        (
            rf"^✖️ Denied — it will not be proposed again unchanged\n(?P<id>{_ID})$",
            Marker.DONE,
            "Refused {id}. John AI will not propose it again unchanged.",
            None,
        ),
    )
    for pattern, marker, template, fix in patterns:
        match = re.match(pattern, text)
        if match:
            return Reply(marker, template.format(id=match["id"]), fix)
    match = re.match(
        rf"^⚠️ Only proposed, not your task yet\. Nothing changed\.\n/accept (?P<id>{_ID})$",
        text,
    )
    if match:
        return Reply(
            Marker.SKIPPED,
            f"{match['id']} is only proposed. Nothing changed.",
            f"`/accept {match['id']}` first.",
        )
    match = re.match(
        rf"^⚠️ It is [a-z ]+, (?:not an active task|so it has no reminder to move)\. "
        rf"Nothing changed\.\n(?P<id>{_ID})$",
        text,
    )
    if match:
        return Reply(Marker.SKIPPED, f"{match['id']} is not an open task. Nothing changed.")
    match = re.match(
        rf"^⚠️ Not waiting for a decision — it is (?P<state>[a-z ]+)\. "
        rf"Nothing changed\.\n(?P<id>{_ID})$",
        text,
    )
    if match:
        what = {
            "done": "already finished",
            "dropped": "already dropped",
        }.get(match["state"], "already one of your tasks")
        return Reply(Marker.SKIPPED, f"{match['id']} is {what}. Nothing changed.")
    if text.startswith(NOT_FOUND_PREFIX):
        return Reply(Marker.FAILED, "No task with that ID.", "`/tasks` lists yours.")
    match = re.match(rf"^⏰ Snoozed until (?P<when>.+)\n(?P<id>{_ID})$", text)
    if match:
        return Reply(
            Marker.DONE, f"Snoozed {match['id']}. John AI will remind you again on {match['when']}."
        )
    if command == "plan" and text.startswith(WHY_MARK):
        # The plan's lines as the chat wrote them; the marker is drawn by the Reply.
        return Reply(Marker.DONE, text.removeprefix(WHY_MARK).lstrip())
    if command in TIMED_TASK_COMMANDS and "othing was changed" in text:
        # A time that could not be used, in the chat's own words: nothing moved.
        return Reply(Marker.ATTENTION, text)
    if command in TASK_EDIT_COMMANDS and "Nothing changed" in text:
        # The chat's fixed line for an edit that did not fit the task; the ID is its last line.
        head, _, ident = text.rpartition("\n")
        return Reply(Marker.SKIPPED, f"{strip_chat_mark(head)} {ident}".strip())
    if text == "Command recognised; not available yet.":
        return Reply(Marker.ATTENTION, f"/{command} is not available in this session yet.")
    name = source_label or "the source"
    match = re.match(rf"^⏸️ Paused .+\n{_ID}$", text, re.DOTALL)
    if match:
        return Reply(
            Marker.DONE,
            f"Paused {name}. John AI stops reading it and drops its queued work.",
            f"`/resume {command_argument_hint(source_label)}` starts it again.",
        )
    if re.match(rf"^▶️ Resumed .+\n{_ID}$", text):
        return Reply(Marker.DONE, f"Resumed {name}. John AI reads it again.")
    match = re.match(
        rf"^⚠️ .+ is already (?P<verb>paused|running)\. Nothing changed\.\n{_ID}$", text
    )
    if match:
        word = match["verb"]
        return Reply(Marker.SKIPPED, f"{name} is already {word}. Nothing changed.")
    if text in {no_conversation("new"), no_conversation("forget_ask")}:
        return Reply(Marker.SKIPPED, text)
    if command == "sites":
        # A proposal ends with the line that tells the chat what to send; the session asks yes or
        # no instead.
        head, ask, _ = text.partition("\nConfirm within")
        return Reply(Marker.ATTENTION if ask else Marker.DONE, head)
    if command in {"forget", "memory_forget"}:
        # The preview: every line but the last, which is the chat's exact line to send (the
        # session asks instead). Structural, so no count is ever dropped with it.
        head, _, _ = text.rpartition("\n")
        return Reply(Marker.ATTENTION, head or text)
    if command == "skills" and text.startswith("\u2713 "):
        return Reply(Marker.DONE, text.removeprefix("\u2713 "))  # the marker is drawn by the Reply
    if text.startswith(("✅ Correction recorded", "✅ Correction already recorded")):
        done = "already " if "already" in text else ""
        return Reply(Marker.DONE, f"Correction {done}recorded.")
    if command in TASK_EDIT_COMMANDS:
        # The chat's own leading mark (an emoji); the Reply draws the session's marker.
        return Reply(Marker.DONE, strip_chat_mark(text))
    return Reply(Marker.DONE, text)


def strip_chat_mark(text: str) -> str:
    """`✅ Renamed` -> `Renamed`: drop the symbols (and their emoji joiners and variation
    selectors) that open a chat reply. Letters, digits and punctuation are never dropped."""
    index = 0
    while index < len(text) and (
        unicodedata.category(text[index]) == "So" or text[index] in "\ufe0f\u200d "
    ):
        index += 1
    return text[index:]


def command_argument_hint(source_label: str | None) -> str:
    if not source_label:
        return "<source>"
    for alias, provider in SOURCE_ALIASES.items():
        if SOURCE_NAMES.get(provider) == source_label:
            return alias
    return source_label.lower()


def _known_sentences() -> frozenset[str]:
    from pa.appserver.auth import error_messages
    from pa.cli.harness_client import CLIENT_SENTENCES

    return CLIENT_SENTENCES | error_messages()


def _reword_refusal(
    command: str,
    category: str | None,
    message: str,
    source_label: str | None,
    subject: str | None = None,
) -> Reply:
    bare = message.removeprefix(f"{category}: ") if category else message  # `PaError`'s own prefix
    if command == "ask" and bare in _known_sentences():
        # H2a: the terminal's own sentence or one the app server can say, from closed tables.
        return Reply(Marker.FAILED, bare, None, category)
    if command == "sites":
        # The service words its own refusals (a fixed sentence that never echoes the input); the
        # router's generic ones are replaced.
        if message and not message.startswith(("unknown or malformed", "command text has")):
            return Reply(Marker.FAILED, message, None, category)
        return Reply(
            Marker.FAILED, "John AI does not understand that.", "`/help sites` shows how.", category
        )
    if command in _REPORT_COMMANDS and message.startswith(REPORT_PREFIXES):
        # A forget that did not finish: its text holds the counts and what is left (H5a F3), so it
        # is shown as written, not as the category's fixed sentence.
        return Reply(Marker.FAILED, message, None, category)
    if command in {"memory", "memory_forget"} and message.startswith("Not done: "):
        # The memory view words its own refusals (fixed sentences that never hold a note).
        return Reply(Marker.FAILED, message.removeprefix("Not done: "), None, category)
    if command == "skills" and message.startswith("\u2717 "):
        # The skills view words its own refusals (a fixed sentence plus a skill name the router
        # already limited to one plain token).
        return Reply(Marker.FAILED, message.removeprefix("\u2717 "), None, category)
    if category == "stale_revision":
        if "connection" in message:
            return Reply(
                Marker.FAILED,
                "That source changed while you were deciding, so nothing was changed.",
                "`/status` shows it as it is now.",
                category,
            )
        return Reply(
            Marker.FAILED,
            "That task changed while you were deciding, so nothing was changed.",
            "`/tasks` shows it as it is now.",
            category,
        )
    if category == "permission_denied" and message.startswith("connection is "):
        name = source_label or "That source"
        return Reply(
            Marker.FAILED,
            f"{name} was disconnected, so it cannot be paused or resumed.",
            fix_copy("google"),
            category,
        )
    if category == "source_unavailable" and command == "correct":
        return Reply(
            Marker.FAILED,
            "A correction is recorded through your Telegram channel, which is not set up yet.",
            fix_copy("telegram"),
            category,
        )
    if category == "approval_expired":
        return Reply(
            Marker.FAILED,
            "That approval ran out of time (10 minutes).",
            f"`/reissue {subject}` gives a new code."
            if subject
            else "`/inbox` lists your approvals.",
            category,
        )
    if category == "invalid_input" and command in {"pause", "resume"}:
        return Reply(
            Marker.FAILED,
            "John AI does not know that source.",
            "`/status` lists your sources.",
            category,
        )
    if category in ERROR_COPY:
        what, do = error_copy(category)
        return Reply(Marker.FAILED, what, do, category)
    return Reply(Marker.FAILED, "John AI could not do that.", "`/help` lists the commands.")


# --- onboarding ---------------------------------------------------------------------------------

STEP_TITLES = {
    "settings": "Settings",
    "doctor": "Checks",
    "instance": "Your data",
    "telegram": "Telegram",
    "model": "Model",
    "google": "Google",
    "sources": "Sources",
    "whatsapp": "WhatsApp",
    "web": "Web",
    "claude": "Claude",
    "skills": "Skills",
    "travel": "Flights",
    "autostart": "Start with Windows",
    "next": "Summary",
}
STEP_LABELS = {
    "telegram: token": "Bot token",
    "telegram: webhook": "Webhook",
    "telegram: pairing": "Pairing",
    "telegram: connection": "Connection",
    "telegram: setup message": "Test message",
    "whatsapp: linked": "Linked",
    "whatsapp: chats": "Chats",
    "whatsapp: left out": "Left out",
    "whatsapp: test": "Test",
    "web: site": "Web site",
    "web: search": "Web search",
    "claude: key": "Key",
    "skills: built in": "Built in",
    "skills: by john": "By John AI",
    "skills: by you": "By you",
    "skills: calendar": "Calendar",
    "autostart: task": "Autostart",
}
SPINNER_TEXT = {
    "doctor": "Checking this computer",
    "instance": "Creating your database",
    "model": "Asking Ollama",
    "google": "Waiting for Google in your browser",
    "telegram: token": "Checking the bot token with Telegram",
    "telegram: webhook": "Checking for a webhook",
    "telegram: pairing": "Waiting for you in Telegram",
    "telegram: connection": "Registering Telegram",
    "telegram: setup message": "Sending a test message",
}

# The model step does not ask Ollama when the Claude API is the provider.
SPINNER_TEXT_HOSTED = {**SPINNER_TEXT, "model": "Checking the Claude API setup"}


# --- the activity log ---------------------------------------------------------------------------
# A closed table: no free text from any source, message or model ever enters `john logs`. Rows
# from the database are keyed by a state, rows from the log file by (area, code).

ACTION_LOG: dict[str, tuple[Marker, str]] = {
    "awaiting_approval": (Marker.ATTENTION, "waiting for approval"),
    "ready": (Marker.DONE, "approved, ready to send"),
    "confirmed": (Marker.DONE, "sent and confirmed"),
    "known_not_sent": (Marker.ATTENTION, "not sent"),
    "unknown": (Marker.ATTENTION, "outcome unknown, not retried"),
    "denied": (Marker.SKIPPED, "refused"),
    "expired": (Marker.SKIPPED, "expired without an answer"),
}
TASK_LOG: dict[str, tuple[Marker, str]] = {
    "proposed": (Marker.ATTENTION, PROPOSED + " task created"),
    "closed": (Marker.DONE, "task done"),
    "cancelled": (Marker.SKIPPED, "task dropped"),
}
JOB_LOG: dict[str, tuple[Marker, str]] = {
    "succeeded": (Marker.DONE, "checked a message for tasks"),
    "failed": (Marker.FAILED, "could not check a message"),
}
# (area, code) -> (marker, phrase). `{src}` is a source name from `SOURCE_NAMES`, `{n}` a count.
ACTIVITY_PHRASES: dict[tuple[str, str], tuple[Marker, str]] = {
    ("run", "started"): (Marker.DONE, "started"),
    ("run", "stopped"): (Marker.SKIPPED, "stopped"),
    ("run", "channel_stopped"): (Marker.FAILED, "Telegram stopped: check the bot token"),
    ("run", "channel_failing"): (Marker.ATTENTION, "Telegram is failing, retrying"),
    ("run", "model_unavailable"): (Marker.ATTENTION, "the model is not answering, retrying"),
    ("run", "channel_rebound"): (Marker.ATTENTION, "Telegram reopened for a different paired chat"),
    ("run", "rate_limited"): (Marker.ATTENTION, "{src} is rate limited, retrying"),
    ("run", "rate_limit_why"): (
        Marker.ATTENTION,
        "{src} rate limit detail, {n} pauses in the page",
    ),
    ("run", "source_unavailable"): (Marker.ATTENTION, "{src} cannot be reached, retrying"),
    ("sync", "synced"): (Marker.DONE, "{src}: {n} new items"),
    ("sync", "no_changes"): (Marker.DONE, "{src}: no changes"),
    ("sync", "failed"): (Marker.FAILED, "{src}: read failed"),
    ("job", "finished"): (Marker.DONE, "checked a message for tasks"),
    ("job", "failed"): (Marker.FAILED, "could not check a message"),
    ("task", "proposed"): (Marker.ATTENTION, PROPOSED + " task created"),
    ("task", "created"): (Marker.DONE, "task created"),
    ("action", "awaiting_approval"): (Marker.ATTENTION, "waiting for approval"),
    ("action", "approved"): (Marker.DONE, "approved, ready to send"),
    ("action", "sent"): (Marker.DONE, "sent and confirmed"),
    ("action", "unknown"): (Marker.ATTENTION, "outcome unknown, not retried"),
    # MCP servers the owner added (D11.7e). `{src}` is the server's name, `{tool}` the tool; no
    # argument and no output is ever logged.
    ("mcp", "added"): (Marker.DONE, "{src}: added by you"),
    ("mcp", "answered"): (Marker.DONE, "{src}: {tool} answered"),
    ("mcp", "no_answer"): (Marker.FAILED, "{src}: {tool} did not answer"),
    ("mcp", "refused"): (Marker.ATTENTION, "{src}: a call was refused"),
}
