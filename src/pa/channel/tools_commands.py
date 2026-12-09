"""The Tools commands, one service for every channel (D11.7a/b).

`/tools`, `/sources [source]`, `/sources test|disconnect|connect|confirm ...` and `/mcp [server]`
arrive from the owner router as a `ToolsRequest`; the Telegram loop, the `john` session and the
`john <verb>` commands all hand it to `ToolsService.handle`, so the three cannot say different
things. The service reads the entries of `pa.ops.tools_catalog`, writes the words from
`pa.channel.tools_text` in the transport's language, and changes nothing itself: a disconnect goes
through `pa.ops.source_admin` (the existing revoke), a test through `pa.ops.source_probe`.

Who is asking is never in the request: the caller passes the `Binding` (owner, channel, chat) it
got from the transport. A confirmation code is bound to that binding, so a code issued in one chat
does nothing in another, and the owner of a code is the owner of the chat, never a name in text.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pa.channel import tools_text as words
from pa.channel.owner_router import ToolsAction
from pa.connectors.gmail_filter import SenderExclusions, gmail_dir, summary
from pa.core.clock import Clock
from pa.core.models import TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.mcp_client.launch import pins_match
from pa.mcp_client.registry import McpRegistry
from pa.ops import source_probe
from pa.ops.mail_filter import retract_sender
from pa.ops.source_admin import DisconnectRequest, SourceActions, used_by
from pa.ops.sources import SourceRegistry
from pa.ops.tools_catalog import (
    ACCOUNTS,
    McpServerEntry,
    SourceEntry,
    ToolsOverview,
    build_overview,
    gather_inputs,
    source_key,
)
from pa.web.confirm import Binding, HeldItem


class ReplyShape(StrEnum):
    TEXT = "text"
    HUB = "hub"  # the overview, with one button per page
    CONFIRM = "confirm"  # a disconnect request waiting for a tap, a y/N or a typed code
    REFUSED = "refused"


@dataclass(frozen=True, slots=True)
class ToolsReply:
    text: str
    shape: ReplyShape = ReplyShape.TEXT
    code: str | None = None  # the one-use code of a CONFIRM, for a caller that asks y/N itself
    label: str | None = None
    legend: str | None = None  # what each hub button opens; only a channel with buttons shows it
    item_id: str = ""  # of a CONFIRM: the desk item an API session answers with, not the code


TELEGRAM_CHANNEL = "telegram"  # the channel half of a confirmation binding
# The Yes and No buttons of a disconnect carry `sy<code>` and `sn<code>`: the one-use code of the
# pending request, after a two-letter prefix that the tap handler skips.
SOURCE_YES_PREFIX = "sy"
SOURCE_NO_PREFIX = "sn"
SOURCE_TOKEN_LENGTH = 2

# The pages a hub button shows, in the order of the buttons (the keys are `ButtonKind` values).
HUB_PAGES = ("sources", "skills", "sites", "web", "mcp", "settings")


class ToolsService:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        mode: str,
        actions: SourceActions,
        registry: Callable[[], SourceRegistry | None] = lambda: None,
        telegram: Callable[[], tuple[bool, str | None]] = lambda: (True, None),
        web_search: Callable[[], str | None] = lambda: None,
        data_dir: Path | None = None,
    ) -> None:
        self._store = store
        self._data_dir = data_dir
        self._clock = clock
        self._mode = mode
        self.actions = actions
        self._registry = registry
        self._telegram = telegram
        self._web_search = web_search

    def web_search_state(self) -> str | None:
        """The web search state the overview shows (`WebSearchState` value), or None where this
        service was not told (a loop built without settings)."""
        return self._web_search()

    def unready_tools(self) -> dict[str, str]:
        """The tools John AI has but cannot run now, each with the reason the skills list shows:
        web search without its key (D5.8), or turned off by `PA_WEB_SEARCH=off`. Every channel
        asks the same service, so the chat and the terminal agree."""
        state = self._web_search()
        if state in (None, "on"):
            return {}
        return {"web_search": "turned off in .env" if state == "off" else "not set up"}

    # --- the entries --------------------------------------------------------------------------

    def overview(self, ctx: TrustedContext) -> ToolsOverview:
        paired, bot = self._telegram()
        return build_overview(
            gather_inputs(
                self._store,
                ctx,
                self._clock.now(),
                mode=self._mode,
                clock=self._clock,
                telegram_paired=paired,
                bot_username=bot,
                web_search=self._web_search,
                data_dir=self._data_dir,
            )
        )

    # --- the commands -------------------------------------------------------------------------

    def handle(
        self,
        ctx: TrustedContext,
        action: ToolsAction,
        argument: str,
        *,
        binding: Binding,
        language: str | None = None,
    ) -> ToolsReply:
        overview = self.overview(ctx)
        match action:
            case ToolsAction.HUB:
                return ToolsReply(
                    words.overview_text(overview, language),
                    ReplyShape.HUB,
                    legend=words.hub_legend(language),
                )
            case ToolsAction.SOURCES:
                return ToolsReply(words.sources_text(overview, language))
            case ToolsAction.SOURCE:
                entry = self._entry(overview, argument)
                if entry is None:
                    return self._unknown(language)
                text = words.source_text(entry, language)
                if entry.key == "gmail":
                    text += self._filtered_line(language)
                return ToolsReply(text)
            case ToolsAction.SENDERS:
                return self._senders(language)
            case ToolsAction.EXCLUDE_SENDER:
                return self._exclude_sender(ctx, argument, language)
            case ToolsAction.INCLUDE_SENDER:
                return self._include_sender(ctx, argument, language)
            case ToolsAction.MCP:
                return ToolsReply(words.mcp_text(overview, language))
            case ToolsAction.MCP_SERVER:
                return self._mcp_server(ctx, overview, argument, language)
            case ToolsAction.MCP_DISABLE:
                return self._mcp_disable(ctx, overview, argument, language)
            case ToolsAction.MCP_OFF:
                return self._mcp_off(ctx, overview, argument, language)
            case ToolsAction.MCP_LOCAL:
                return self._mcp_local(argument, language)
            case ToolsAction.TEST:
                return self._test(ctx, overview, argument, language)
            case ToolsAction.CONNECT:
                entry = self._entry(overview, argument)
                if entry is None or entry.fix is None:
                    return self._unknown(language)
                return ToolsReply(words.connect_reply(entry, language))
            case ToolsAction.DISCONNECT:
                return self._disconnect(ctx, overview, argument, binding, language)
            case ToolsAction.CONFIRM:
                return self.confirm(ctx, argument, binding=binding, language=language)

    # --- the mail filter (D3.x) ---------------------------------------------------------------

    def _filtered_line(self, language: str | None) -> str:
        """What the Gmail filter left out today and how many senders the owner excluded: counts
        and reason names only, so nothing the filter does is silent."""
        if self._data_dir is None:
            return ""
        counts, senders = summary(gmail_dir(self._data_dir), self._clock)
        if not counts:
            return "\n" + words.word("mail_filtered_none", language, senders=senders)
        reasons = ", ".join(f"{reason} {n}" for reason, n in sorted(counts.items()))
        return "\n" + words.word(
            "mail_filtered", language, n=sum(counts.values()), reasons=reasons, senders=senders
        )

    def _exclusions(self, ctx: TrustedContext) -> SenderExclusions | None:
        """The owner's list, only for the owner's own channels: a typed command in the control
        chat or on this computer. A worker, a fixture run or anything else gets nothing."""
        if ctx.channel not in (TrustedChannel.CLI, TrustedChannel.OWNER_CHAT):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "only the owner can change this list")
        return None if self._data_dir is None else SenderExclusions(gmail_dir(self._data_dir))

    def _senders(self, language: str | None) -> ToolsReply:
        if self._data_dir is None:
            return ToolsReply(words.word("senders_unavailable", language), ReplyShape.REFUSED)
        try:
            listed = SenderExclusions(gmail_dir(self._data_dir)).senders()
        except PaError:
            return ToolsReply(words.word("senders_unreadable", language), ReplyShape.REFUSED)
        if not listed:
            return ToolsReply(words.word("senders_none", language))
        title = words.word("senders_title", language, n=len(listed))
        return ToolsReply("\n".join([title, *listed]))

    def _exclude_sender(self, ctx: TrustedContext, typed: str, language: str | None) -> ToolsReply:
        """`/sources exclude-sender <address or @domain>`: stop reading that sender and retract
        what is stored from it (the existing retraction path; bodies are erased). The text is
        the owner's typing, never a model argument, and there is no model tool for it."""
        store = self._exclusions(ctx)
        if store is None:
            return ToolsReply(words.word("senders_unavailable", language), ReplyShape.REFUSED)
        try:
            entry, new = store.add(typed)
        except PaError as exc:
            if exc.category is ErrorCategory.SOURCE_UNAVAILABLE:
                return ToolsReply(words.word("senders_unreadable", language), ReplyShape.REFUSED)
            return ToolsReply(words.word("sender_invalid", language), ReplyShape.REFUSED)
        # Even when the entry was already listed: a retraction that was cut short is finished.
        done = retract_sender(self._store, ctx, entry, self._clock.now())
        key = "sender_excluded" if new or done.removed else "sender_already"
        text = words.word(key, language, entry=entry, n=done.removed)
        if done.untouched_connections:
            text += " " + words.word("sender_untouched", language, n=done.untouched_connections)
        return ToolsReply(text)

    def _include_sender(self, ctx: TrustedContext, typed: str, language: str | None) -> ToolsReply:
        store = self._exclusions(ctx)
        if store is None:
            return ToolsReply(words.word("senders_unavailable", language), ReplyShape.REFUSED)
        try:
            entry, was_listed = store.remove(typed)
        except PaError as exc:
            if exc.category is ErrorCategory.SOURCE_UNAVAILABLE:
                return ToolsReply(words.word("senders_unreadable", language), ReplyShape.REFUSED)
            return ToolsReply(words.word("sender_invalid", language), ReplyShape.REFUSED)
        key = "sender_included" if was_listed else "sender_not_listed"
        return ToolsReply(words.word(key, language, entry=entry))

    @staticmethod
    def _entry(overview: ToolsOverview, typed: str) -> SourceEntry | None:
        key = source_key(typed)
        return None if key is None else overview.source(key)

    @staticmethod
    def _unknown(language: str | None) -> ToolsReply:
        return ToolsReply(words.word("unknown_source", language), ReplyShape.REFUSED)

    def _find_server(self, overview: ToolsOverview, typed: str) -> McpServerEntry | None:
        slug = typed.strip().lower()
        for server in overview.mcp:
            if slug in {server.key.lower(), server.name.lower().replace(" ", "-"), "pa-context-v1"}:
                return server
        return None

    def _mcp_server(
        self, ctx: TrustedContext, overview: ToolsOverview, typed: str, language: str | None
    ) -> ToolsReply:
        server = self._find_server(overview, typed)
        if server is None:
            return ToolsReply(words.word("unknown_server", language), ReplyShape.REFUSED)
        if not server.builtin and server.state == "ready":
            # Listing never reads a file; looking at one server does, once, so a program that was
            # swapped is reported now and marked, not at the next start.
            record = McpRegistry(self._store).get(ctx, server.key)
            if record is not None and not pins_match(
                record.program, record.program_sha256, record.script_path, record.script_sha256
            ):
                McpRegistry(self._store).mark_changed(ctx, server.key)
                server = self._find_server(self.overview(ctx), typed) or server
        return ToolsReply(words.mcp_server_text(server, language))

    def _mcp_disable(
        self, ctx: TrustedContext, overview: ToolsOverview, argument: str, language: str | None
    ) -> ToolsReply:
        """`/mcp disable <server> <tool>`: turn one tool off. Turning one off is always allowed
        from the chat (it only removes a capability); turning one on never is."""
        typed_server, _, typed_tool = argument.partition(" ")
        server = self._find_server(overview, typed_server)
        if server is None:
            return ToolsReply(words.word("unknown_server", language), ReplyShape.REFUSED)
        if server.builtin:
            return ToolsReply(
                words.word("mcp_builtin_fixed", language, name=server.name), ReplyShape.REFUSED
            )
        if typed_tool not in server.tools:
            return ToolsReply(
                words.word("mcp_unknown_tool", language, server=server.key), ReplyShape.REFUSED
            )
        was_on = McpRegistry(self._store).disable_tool(ctx, server.key, typed_tool)
        key = "mcp_tool_off_done" if was_on else "mcp_tool_not_on"
        return ToolsReply(words.word(key, language, tool=typed_tool, server=server.key))

    def _mcp_off(
        self, ctx: TrustedContext, overview: ToolsOverview, argument: str, language: str | None
    ) -> ToolsReply:
        server = self._find_server(overview, argument)
        if server is None:
            return ToolsReply(words.word("unknown_server", language), ReplyShape.REFUSED)
        if server.builtin:
            return ToolsReply(
                words.word("mcp_builtin_fixed", language, name=server.name), ReplyShape.REFUSED
            )
        changed = McpRegistry(self._store).set_enabled(ctx, server.key, False, self._clock.now())
        key = "mcp_off_done" if changed else "mcp_off_already"
        return ToolsReply(words.word(key, language, server=server.key))

    @staticmethod
    def _mcp_local(verb: str, language: str | None) -> ToolsReply:
        """Adding a server, turning a tool on, reviewing, trying and forgetting need the owner at
        their computer (AD-29): the chat says so and names the command. A `disable` or `off`
        typed without its names gets its usage line."""
        if verb == "disable":
            return ToolsReply(words.word("mcp_disable_usage", language), ReplyShape.REFUSED)
        if verb == "off":
            return ToolsReply(words.word("mcp_off_usage", language), ReplyShape.REFUSED)
        command = words.MCP_LOCAL_COMMANDS.get(verb, "john mcp")
        return ToolsReply(words.word("mcp_local", language, command=command), ReplyShape.REFUSED)

    def _test(
        self, ctx: TrustedContext, overview: ToolsOverview, typed: str, language: str | None
    ) -> ToolsReply:
        entry = self._entry(overview, typed)
        if entry is None or entry.provider is None:
            return self._unknown(language)
        label = words.label_of(entry, language)
        connections = self._store.connections.list_connections(ctx, provider=entry.provider)
        connection = connections[-1] if connections else None
        why = source_probe.refusal(connection)
        if why is not None or connection is None:
            key = "why_" + (why or "not connected").replace(" ", "_")
            return ToolsReply(
                words.word("test_refused", language, label=label, why=words.word(key, language)),
                ReplyShape.REFUSED,
            )
        registry = self._registry()
        if registry is None:
            return ToolsReply(words.word("test_failed", language, label=label), ReplyShape.REFUSED)
        try:
            result = source_probe.probe(registry, connection, self._clock.now())
        except PaError:
            return ToolsReply(words.word("test_failed", language, label=label), ReplyShape.REFUSED)
        key = "test_more" if result.more else "test_ok"
        return ToolsReply(words.word(key, language, label=label, n=result.items))

    # --- disconnecting ------------------------------------------------------------------------

    def _disconnect(
        self,
        ctx: TrustedContext,
        overview: ToolsOverview,
        typed: str,
        binding: Binding,
        language: str | None,
    ) -> ToolsReply:
        entry = self._entry(overview, typed)
        if entry is None or entry.key not in {key for key, *_ in ACCOUNTS}:
            return self._unknown(language)
        if entry.connection_id is None or entry.state in {"revoked", "forgotten"}:
            return ToolsReply(words.source_text(entry, language), ReplyShape.REFUSED)
        issued, label = self.actions.request(ctx, entry.key, binding)
        text = words.disconnect_prompt(label, language, used_by(entry.key))
        return ToolsReply(
            text, ReplyShape.CONFIRM, code=issued.code, label=label, item_id=issued.item_id
        )

    def confirm(
        self,
        ctx: TrustedContext,
        code: str,
        *,
        binding: Binding,
        language: str | None = None,
        stale: str = "not_waiting",
        tapped: bool = False,
    ) -> ToolsReply:
        """Redeem a code from this chat and disconnect. A wrong, expired, other-chat or replayed
        code changes nothing and says so in fixed words. A stale button (`tapped`) does not count as
        a wrong code; a typed one does."""
        try:
            request = self.actions.redeem(binding, code, count_wrong=not tapped)
        except PaError as exc:
            if exc.category is ErrorCategory.RATE_LIMITED:
                return ToolsReply(words.word("locked", language), ReplyShape.REFUSED)
            return ToolsReply(words.word(stale, language), ReplyShape.REFUSED)
        return self._apply(ctx, request, language)

    def decline(
        self, binding: Binding, code: str, language: str | None = None, *, tapped: bool = True
    ) -> ToolsReply:
        """The No button: spend the code so the Yes button of the same request is dead too."""
        try:
            self.actions.redeem(binding, code, count_wrong=not tapped, answer="no")
        except PaError:
            return ToolsReply(words.word("stale_request", language), ReplyShape.REFUSED)
        return ToolsReply(words.word("nothing_changed", language))

    # --- the item layer: a request decided from any interface (H1b) ---

    def held(
        self, owner_id: str, now: datetime | None = None
    ) -> tuple[HeldItem[DisconnectRequest], ...]:
        """The owner's pending disconnect requests. The book lives in the process-level service
        under `john run`, so a Telegram reopen does not lose it."""
        return self.actions.held(owner_id, now)

    def take(
        self,
        ctx: TrustedContext,
        item_id: str,
        digest: str,
        *,
        decider: str,
        approve: bool = True,
        language: str | None = None,
    ) -> ToolsReply:
        """Decide one pending request by its item ID. The request is removed first; a No stops
        there, a Yes then disconnects through the same `_apply` a Telegram tap uses. Raises the
        book's typed `PaError` for an unknown, expired or stale item."""
        request = self.actions.take(
            ctx.owner_id, item_id, digest, decider=decider, answer="yes" if approve else "no"
        )
        if not approve:
            return ToolsReply(words.word("nothing_changed", language))
        return self._apply(ctx, request, language)

    def _apply(
        self, ctx: TrustedContext, request: DisconnectRequest, language: str | None
    ) -> ToolsReply:
        try:
            done = self.actions.disconnect(ctx, request)
        except PaError:
            return ToolsReply(words.word("stale_request", language), ReplyShape.REFUSED)
        fix = next((a for a in ACCOUNTS if a[0] == done.key), None)
        entry_fix = "john onboard google" if fix and fix[1] != "whatsapp" else "john whatsapp pair"
        text = words.word("disconnect_done", language, label=done.label, command=entry_fix)
        if done.google_signin_removable:
            text += "\n" + words.word("disconnect_google", language, key=done.key)
        return ToolsReply(text)

    # --- hub pages (a tap on a button shows the page as if the owner had typed it) ------------

    def page(self, ctx: TrustedContext, name: str, language: str | None = None) -> str:
        overview = self.overview(ctx)
        match name:
            case "sources":
                return words.sources_text(overview, language)
            case "mcp":
                return words.mcp_text(overview, language)
            case "web":
                entry = overview.source("web_search")
                return "" if entry is None else words.source_text(entry, language)
            case "sites":
                entry = overview.source("sites")
                return "" if entry is None else words.source_text(entry, language)
            case "skills":
                return words.skills_text(overview, language)
            case "settings":
                return words.word("settings_text", language)
        raise PaError(ErrorCategory.INVALID_INPUT, "not a Tools page")
