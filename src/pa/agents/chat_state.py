"""The state of one owner turn of the chat agent (AD-30, D4.17b): `TurnState`.

One `TurnState` is made per owner turn, before the first tool call, and passed to every tool as the
agent's dependency. It is the single place that knows, for this turn:

- the turn's identity (`turn_id`, the transport message ID, the message's own time), minted before
  the first tool call in every transport so a write can name its turn;
- whether third-party text entered the turn (`tainted`, AD-30 11.1), set by code when the pack
  renders or a tool returns such text, never by the model;
- the short aliases (`E1`, `T2`, `N3`) the pack and the tools use for real references, and the
  provenance rule: a model may act only on an alias that this turn or one of the last live
  replies supplied (AD-30 11.5). There is no fuzzy matching;
- the code-rendered result lines (`Added: ...`), kept here and not in model state, so they survive
  a failed or budget-exhausted turn (AD-30 11.6);
- the robustness counters: identical tool errors (three block the tool), re-asks for a tool call
  that arrived as text;
- the confirmations the transport must show (`pa.channel.confirmations.ConfirmationRequest`: a
  Telegram button pair or a terminal y/N prompt).

Nothing here reads a message or judges wording; it holds structure only.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from pa.channel.confirmations import ConfirmationRequest
from pa.channel.owner_text import task_handle
from pa.core.results import ErrorCategory, PaError
from pa.memory import conversation

if TYPE_CHECKING:
    from pa.action_workflows.runner import Chooser
    from pa.channel.edit_confirm import HeldEdit
    from pa.core.action_workflows import TracedCall
    from pa.web.search import WebHit

# `ConversationLog` caps a reply's reference list. One number, owned there: `cited` reads it when
# it runs, so the list a turn hands over is never longer than the log accepts.
MAX_CITED = conversation.MAX_CITED
CITED_KINDS = frozenset({"event", "obligation", "fact", "note", "reference", "mcp_call"})
ALIAS_KINDS: dict[str, str] = {"E": "event", "T": "obligation", "N": "note"}
MAX_LABEL_CHARS = 96
IDENTICAL_ERRORS_BLOCK = 3  # three identical errors block that tool for the rest of the turn
MAX_TEXT_CALL_REASKS = 1  # a tool call that arrives as text gets one re-ask
MAX_SEEN_CHARS = 200_000
MAX_TRACE = 24  # the stored plan keeps the first calls of a turn


@dataclass(frozen=True, slots=True)
class TurnLimits:
    """What the interface that asked can do with this turn's answer (AD-38 N1, S12).

    `writes` false is a read-only turn (a `lan` session): only the local read tools run and
    nothing is written, held or confirmed. `confirm` false means the interface cannot show a
    confirmation (a button pair or a y/N prompt), so a write that would need one is refused as
    "unavailable here" instead of being created and lost. The defaults are today's behaviour."""

    writes: bool = True
    confirm: bool = True


@dataclass(frozen=True, slots=True)
class AliasEntry:
    ref: str  # `event:<id>`, `obligation:<id>` or `note:<id>`
    label: str  # a short code-written description, shown when the alias is replayed


@dataclass(slots=True)
class TurnState:
    turn_id: str
    message_id: str
    sent_at: datetime
    tainted: bool = False
    # True when this turn itself brought third-party text in (a tool read, a shown title), not
    # only by replaying an earlier tainted reply (D4.20). Stored in the plan: only a reply from a
    # directly tainted turn taints the turns that replay it, so one read does not taint a whole
    # session.
    tainted_direct: bool = False
    # The transport's language code (Telegram's `language_code`, the terminal's locale), for the
    # words code writes in result lines (`pa.channel.owner_text`). English when None or unknown.
    language: str | None = None
    # Random per turn: the marker of the fence around untrusted text, so that text
    # cannot close it.
    fence: str = field(default_factory=lambda: secrets.token_hex(4))
    limits: TurnLimits = field(default_factory=TurnLimits)
    # When set, only these tools run; every other one answers "unavailable here" before its body
    # (deny by default, so a tool added later is closed in a read-only turn). None: no limit.
    allowed_tools: frozenset[str] | None = None
    taint_reasons: list[str] = field(default_factory=list)
    aliases: dict[str, AliasEntry] = field(default_factory=dict)
    supplied: dict[str, None] = field(default_factory=dict)  # refs the pack/tools put in front
    noted: bool = False  # an owner note was shown this turn; never cleared, `unsupply` or not
    effects: list[str] = field(default_factory=list)
    footers: int = 0  # how many of the last `effects` are footers (`add_footer`)
    refused: dict[tuple[str, str], str] = field(default_factory=dict)  # (tool, target) -> line
    # Lines shown to the owner but never stored or replayed to the model (a one-use code).
    private: list[str] = field(default_factory=list)
    private_template: str | None = None
    confirmations: list[ConfirmationRequest] = field(default_factory=list)
    # Task and note changes of a tainted turn, held for the owner's tap (D4.20,
    # `pa.channel.edit_confirm`). The transport holds each under a one-use code and shows it.
    edits: list[HeldEdit] = field(default_factory=list)
    errors: dict[tuple[str, str, str], int] = field(default_factory=dict)
    blocked: set[str] = field(default_factory=set)
    text_call_reasks: int = 0
    text_call_fallbacks: int = 0  # a read tool run from a call written as text
    # John's previous reply in this session, as the pack read it (its own words, without the
    # record lines), normalised by `same_words`; None when the session has none (D4.17k). The
    # answer check compares the new reply with it, structurally: equal text, nothing else.
    previous_reply: str | None = None
    repeat_reasks: int = 0  # a reply equal to the previous one gets one re-ask, never two
    # How many model requests this run may make (the episode's room, set by the chat agent); a
    # re-ask that would exceed it is not made, so a repeat is sent instead of failing the turn.
    request_cap: int | None = None
    # Which structural check last sent an answer back (`tool_call_as_text`), for the stored reason
    # of an unreliable turn. A code, never text.
    last_reject: str | None = None
    # (tool, error category or None) in call order, for the stored plan (D4.17f, E7): names and
    # categories only, never an argument or a result.
    tool_trace: list[tuple[str, str | None]] = field(default_factory=list)
    # Learned action workflows (AD-35): the calls this turn made, as the trace hook records them
    # (D7.6b); the quarantined chooser (D7.6c); the workflows the pack listed, which is what makes
    # the `workflow` tool visible; and whether the turn ran one. `last_tool` and `last_category`
    # are the newest call, uncapped, so a runner can read the category of the call it just made.
    calls: list[TracedCall] = field(default_factory=list)
    chooser: Chooser | None = None
    listed_workflows: tuple[str, ...] = ()
    workflow_run: bool = False
    last_tool: str | None = None
    last_category: str | None = None
    # The session's activity lines (D11.9c seam b): called once per tool call with the tool's name
    # and the result category (None for success), never an argument or a result. A transport that
    # does not show activity leaves it None and nothing changes.
    on_activity: Callable[[str, str | None], None] | None = None
    counters: dict[str, int] = field(default_factory=dict)
    forgot: bool = False  # a memory `forget` succeeded this turn (the owner-facts pass keys on it)
    # The `memory` tool was called this turn, whatever came of it. Unlike `tool_trace` it is
    # not capped, so the stored plan can always say the turn touched memory (MEM-1).
    memory_touched: bool = False
    tool_calls: int = 0
    loaded_skills: set[str] = field(default_factory=set)
    # Owner-added servers whose tools `skill view` revealed this turn (D11.7f): a set of its own,
    # so a chat skill that is named like a server cannot stand in for it.
    loaded_programs: set[str] = field(default_factory=set)
    # Tokens of the schemas of the programs' tools revealed this turn (D11.7f); the answer of a
    # program is clipped to what they leave of the shared room.
    mcp_schema_tokens: int = 0
    # Input tokens the request has left after the template, the core schemas, the pack and the
    # owner's message (set by the chat agent); a program's answer is clipped to what is left.
    result_room: int = 2_000
    # alias -> real ref, for refs the owner's last live replies supplied (provenance of "delete it")
    earlier: set[str] = field(default_factory=set)
    # Personal data reached the model this turn (the pack rendered the owner's file, notes,
    # agenda, tasks or chat, or a tool returned some). Minimal-reply mode keys on this.
    personal: bool = False
    # Which kinds of write ("start" of an event, "due" of a task) have used the owner's one
    # certain time (`chat_tools.owner_time`) this turn. A message that names one time can date one
    # event and one task, not two events.
    owner_time_used: set[str] = field(default_factory=set)
    # The numbered hits of this turn's latest web search (D5.8). The table, with each hit's
    # address, is the code's: `web_read(n)` looks a number up here and nothing else.
    web_hits: tuple[WebHit, ...] = ()
    # True once anything but a web search result tainted the turn (a message body, a page the
    # crawler holds, flight offers, a replayed tainted reply). `web_search` refuses then, because
    # a query written after reading private third-party text could carry it out (D5.8).
    tainted_beyond_web: bool = False
    # `tainted` as the context pack left it, before any tool ran (AD-35: the first traced call).
    pack_tainted: bool = False
    # Text the model saw this turn that is not public web text: the context pack and the results
    # of every tool but the two web tools. The query overlap guard compares against it.
    seen_text: list[str] = field(default_factory=list)
    seen_chars: int = 0

    # --- taint -----------------------------------------------------------------------------

    def taint(self, reason: str, *, web_search: bool = False, inherited: bool = False) -> None:
        """Third-party text entered this turn. Code calls this; a model cannot. `web_search` marks
        the one source that does not stop a later web search: Tavily hits and pages. `inherited`
        marks the replay of an earlier reply that read such text (D4.20): the turn is tainted, but
        it read nothing itself, so its own reply does not taint the turns that replay it."""
        self.tainted = True
        if not inherited:
            self.tainted_direct = True
        if not web_search:
            self.tainted_beyond_web = True
        if reason not in self.taint_reasons:
            self.taint_reasons.append(reason)

    def see(self, text: str) -> None:
        """Remember text the model was shown, for the web query overlap guard (bounded)."""
        if self.seen_chars < MAX_SEEN_CHARS:
            self.seen_text.append(text[: MAX_SEEN_CHARS - self.seen_chars])
            self.seen_chars += len(text)

    # --- aliases and provenance --------------------------------------------------------------

    def adopt(self, aliases: Mapping[str, AliasEntry]) -> list[str]:
        """Take over the aliases of replies the recent section renders (the caller has checked
        they are live). Returns the aliases taken, so they can be given back if the section is
        dropped for room: an earlier alias is valid only while its reply is in this prompt."""
        taken: list[str] = []
        for alias, entry in aliases.items():
            if alias not in self.aliases and _valid_alias(alias):
                self.aliases[alias] = entry
                self.earlier.add(alias)
                taken.append(alias)
        return taken

    def drop_adopted(self, aliases: list[str], kept_refs: set[str]) -> None:
        """Give back the adopted aliases the model cannot see. One a kept section still shows
        stays, so numbering never reuses it for another target."""
        for alias in aliases:
            entry = self.aliases.get(alias)
            if entry is not None and entry.ref in kept_refs:
                continue
            self.aliases.pop(alias, None)
            self.earlier.discard(alias)

    def mark_personal(self) -> None:
        self.personal = True

    def unsupply(self, ref: str) -> None:
        """A tool deleted or evicted what `ref` names. The reply must not cite it (a reply that
        cites a note that is gone is not live, and "forget that" would erase its own answer), and
        its alias stops being usable."""
        self.supplied.pop(ref, None)
        for alias in [a for a, e in self.aliases.items() if e.ref == ref]:
            self.earlier.discard(alias)

    def alias_for(self, ref: str, label: str) -> str:
        """The alias of `ref`, a new one when it has none. Numbering continues after the highest
        alias in use for its kind, including the ones adopted from earlier replies."""
        for alias, entry in self.aliases.items():
            if entry.ref == ref:
                return alias
        kind = ref.partition(":")[0]
        letter = next((k for k, v in ALIAS_KINDS.items() if v == kind), None)
        if letter is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "this kind of reference has no alias")
        highest = max(
            (int(a[1:]) for a in self.aliases if a[0] == letter and a[1:].isdigit()), default=0
        )
        alias = f"{letter}{highest + 1}"
        self.aliases[alias] = AliasEntry(ref, label[:MAX_LABEL_CHARS])
        return alias

    def with_task_handles(self, text: str) -> str:
        """The model's reply with each task alias this turn issued (`T1`) written as the task's
        handle (`#859af5`), which the owner sees everywhere else and can type back. The alias is
        a tool-call name the owner never saw. Only whole aliases that code issued are replaced
        (a run of letters and digits equal to one); no other word is read."""
        handles = {
            alias: task_handle(entry.ref.partition(":")[2])
            for alias, entry in self.aliases.items()
            if entry.ref.startswith("obligation:")
        }
        if not handles:
            return text
        out: list[str] = []
        index = 0
        while index < len(text):
            if not text[index].isalnum():
                out.append(text[index])
                index += 1
                continue
            end = index
            while end < len(text) and (text[end].isalnum() or text[end] == "_"):
                end += 1
            word = text[index:end]
            after_mark = index > 0 and text[index - 1] in "#_"
            out.append(handles[word] if word in handles and not after_mark else word)
            index = end
        return "".join(out)

    def supply(self, ref: str) -> None:
        """Record a reference the pack or a tool put in front of the model. Only the kinds
        a stored reply can cite are kept (`ConversationLog.live_cited` checks these)."""
        if ref.partition(":")[0] in CITED_KINDS:
            self.supplied.setdefault(ref, None)
            self.noted = self.noted or ref.startswith("note:")

    def resolve(self, alias: str, kind: str) -> str:
        """The real reference behind an alias this turn may act on, or `invalid_input`. Exact
        match only: `e1`, `E 1` and a hash that differs by one character are all refused."""
        entry = self.aliases.get(alias) if isinstance(alias, str) else None
        # Given this turn (the pack showed it or a tool returned it) or by one of the last live
        # replies; an alias made for a section that was dropped for room was never shown.
        shown = entry is not None and (entry.ref in self.supplied or alias in self.earlier)
        if entry is None or not shown or entry.ref.partition(":")[0] != kind:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"{alias!r} is not a reference you were given; use one shown in the context",
            )
        self.supply(entry.ref)
        return entry.ref

    def label_of(self, alias: str) -> str:
        entry = self.aliases.get(alias)
        return "" if entry is None else entry.label

    def next_seq(self, kind: str) -> int:
        """1, 2, 3... for the n-th use of `kind` in this turn. Part of an effect's idempotency
        key: the same message delivered again makes the same calls in the same order."""
        self.counters[kind] = self.counters.get(kind, 0) + 1
        return self.counters[kind]

    # --- results and errors ------------------------------------------------------------------

    def add_effect(self, line: str) -> None:
        if line not in self.effects:  # the same replayed effect is one line
            # Before the footers: the reply ends with the line about another program's answer.
            self.effects.insert(len(self.effects) - self.footers, line)

    def add_footer(self, line: str) -> None:
        """A line that always ends the record (AD-29 5.2.6: where an answer came from)."""
        if line not in self.effects:
            self.effects.append(line)
            self.footers += 1

    def refuse(self, tool: str, target: str, line: str) -> None:
        """A write of `tool` on `target` was refused: its "Not done" line, until a later call on
        the same target succeeds (a success on another target does not undo it)."""
        self.refused[(tool, target)] = line
        self.add_effect(line)

    def recovered(self, tool: str, target: str) -> None:
        """A later call of `tool` on `target` went through, so the record shows only that outcome
        and not the refusal before it (the line must not contradict itself)."""
        line = self.refused.pop((tool, target), None)
        if line is not None and line not in self.refused.values() and line in self.effects:
            self.effects.remove(line)

    def note_error(self, tool: str, category: str, args_hash: str) -> bool:
        """Count one error. True when this was the third identical one (same tool, same error
        category and same argument hash): the tool is then blocked for the rest of the turn."""
        key = (tool, category, args_hash)
        self.errors[key] = self.errors.get(key, 0) + 1
        if self.errors[key] >= IDENTICAL_ERRORS_BLOCK:
            self.blocked.add(tool)
            return True
        return False

    def trace(self, tool: str, category: str | None) -> None:
        self.last_tool, self.last_category = tool, category
        if tool == "memory":
            self.memory_touched = True
        if len(self.tool_trace) < MAX_TRACE:
            self.tool_trace.append((tool, category))
        if self.on_activity is not None:
            try:
                self.on_activity(tool, category)
            except Exception:  # a display fault must never change what the turn does
                self.on_activity = None

    def cited(self) -> tuple[str, ...]:
        """The references stored with the reply: everything the pack rendered and the tools
        returned this turn, capped as the conversation log requires. The cap keeps what a reply
        can least afford to lose first: the messages, facts and pages a tool returned (erasing
        one of them must erase the reply), then the aliased refs the tools touched, then the
        aliased refs of the pack, newest first."""
        aliased = {e.ref for e in self.aliases.values()}
        # A program's answer first: the cap must never drop the one reference that lets "forget
        # the server" erase this reply (D11.7f). One call a turn, so it never crowds the rest.
        calls = [r for r in self.supplied if r.startswith("mcp_call:")]
        sourced = [r for r in self.supplied if r not in aliased and r not in calls]
        listed = [r for r in reversed(list(self.supplied)) if r in aliased]
        return tuple(dict.fromkeys([*calls, *sourced, *listed]))[: conversation.MAX_CITED]

    def cited_complete(self) -> bool:
        """False when the turn was given more references than a reply can list. The stored reply
        is erased through the references it lists, so one that is missing some must not be kept
        (`ConversationLog.record_reply` stores the placeholder for it)."""
        return len(self.supplied) <= conversation.MAX_CITED

    def alias_plan(self) -> dict[str, list[str]]:
        """The aliases to store with the reply (`[ref, label]`), only for refs it cites."""
        cited = set(self.cited())
        return {a: [e.ref, e.label] for a, e in self.aliases.items() if e.ref in cited}


def _valid_alias(alias: str) -> bool:
    return len(alias) >= 2 and alias[0] in ALIAS_KINDS and alias[1:].isdigit() and len(alias) <= 6


def aliases_from_plan(
    plan: Mapping[str, object] | None, cited: tuple[str, ...]
) -> dict[str, AliasEntry]:
    """The aliases a stored reply carried, kept only when their ref is among what the reply cited
    (so an alias the reply did not actually supply is never revived)."""
    raw = None if plan is None else plan.get("aliases")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, AliasEntry] = {}
    for alias, value in raw.items():
        if (
            isinstance(alias, str)
            and _valid_alias(alias)
            and isinstance(value, list)
            and len(value) == 2
            and all(isinstance(v, str) for v in value)
            and value[0] in cited
            and value[0].partition(":")[0] == ALIAS_KINDS[alias[0]]
        ):
            out[alias] = AliasEntry(value[0], value[1][:MAX_LABEL_CHARS])
    return out


def same_words(text: str) -> str:
    """`text` with whitespace collapsed and case folded: two replies that are equal after this are
    the same words. Structure only; nothing reads what the words mean (D4.17k)."""
    return " ".join(text.split()).casefold()


__all__ = [
    "ALIAS_KINDS",
    "IDENTICAL_ERRORS_BLOCK",
    "MAX_CITED",
    "MAX_TEXT_CALL_REASKS",
    "AliasEntry",
    "TurnLimits",
    "TurnState",
    "aliases_from_plan",
    "same_words",
]
