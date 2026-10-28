"""The trusted-site commands: one service for the Telegram control chat, the `john` session and
the `pa` command line (D5.7; command parity, owner rule of 28 October).

Every channel calls the same methods, so validation, replies and limits are identical:

* `add(caller, url, ...)` and `remove(caller, host)` validate and return a *proposal* with a
  one-use code. They change nothing.
* `confirm(caller, code)` applies exactly what the proposal said, once, from the same chat.
* `stats` lists sites (host and counts only).
* `handle(caller, "add https://... /docs")` is the chat grammar over the four calls above
  (`/sites`, `/sites add`, `/sites remove`, `/sites confirm`), returning a text reply.

The command line uses the same calls: it shows the proposal, asks yes or no (or `--yes`), and
then confirms with the code it just received. Nothing registers a site in one step.

Identity. `SitesCaller` carries a `TrustedContext` built by the transport (the paired numeric
Telegram ID in the private control chat, or the local OS session for the command line) and an
opaque `chat_ref`. Neither comes from message text. This service does not decide whether a
message is a command at all: forwarded, quoted, edited and replayed messages, groups, other
accounts and anything inside an email, page or event title must never reach it, and the owner
router is where that is enforced (D5.7 part 2 adds its tests). What it does enforce is that a
confirmation code works only from the chat that received it, and that `--allow-http` exists
only for the command line.

Replies hold hosts and counts only, never page text. Refusals use fixed messages that do not
echo the owner's input.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.core.canonical import payload_hash
from pa.core.clock import Clock, to_owner_local
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.web.confirm import CODE_TTL, Binding, ConfirmationBook, new_code
from pa.web.crawl import CrawlLimits
from pa.web.reference import ReferenceLimits
from pa.web.registry import MAX_REFRESH_HOURS, SiteRegistry, SiteStats
from pa.web.urls import SiteTarget, parse_host_argument, parse_site_url

MAX_ARGUMENT_TOKENS = 12
MAX_ARGUMENT_CHARS = 4096
USAGE = (
    "Trusted sites\n"
    "/sites - list them\n"
    "/sites add <url> [path-prefix ...] - propose a site (needs a confirm code)\n"
    "/sites remove <host> - propose removing a site and erasing its pages\n"
    "/sites confirm <code> - confirm the proposal that code belongs to"
)


@dataclass(frozen=True, slots=True)
class SitesCaller:
    """Who is asking and from where, as established by the transport."""

    ctx: TrustedContext
    chat_ref: str
    allow_http: bool = False

    def __post_init__(self) -> None:
        if not self.chat_ref:
            raise PaError(ErrorCategory.INVALID_INPUT, "a chat reference is required")
        channel = self.ctx.channel
        trusted = channel in (TrustedChannel.OWNER_CHAT, TrustedChannel.CLI) or (
            channel is TrustedChannel.FIXTURE and self.ctx.mode is RuntimeMode.FIXTURE
        )
        if not trusted:
            # A worker, or a fixture context outside fixture mode, is not the owner at a keyboard.
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "Trusted sites can be changed only by the owner, in chat or on the command line.",
            )
        if self.allow_http and channel is not TrustedChannel.CLI:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "Plain http can be allowed only from the command line.",
            )

    @property
    def binding(self) -> Binding:
        return Binding(self.ctx.owner_id, self.ctx.channel.value, self.chat_ref)


class SiteAction(StrEnum):
    ADD = "add"
    REMOVE = "remove"


class ReplyKind(StrEnum):
    HELP = "help"
    LISTED = "listed"
    PROPOSED = "proposed"
    REGISTERED = "registered"
    REMOVED = "removed"
    REFUSED = "refused"


@dataclass(frozen=True, slots=True)
class SiteProposal:
    action: SiteAction
    host: str
    code: str
    expires_at: datetime
    text: str


@dataclass(frozen=True, slots=True)
class SiteOutcome:
    action: SiteAction
    host: str
    pages: int
    chunks: int
    text: str


@dataclass(frozen=True, slots=True)
class SitesReply:
    kind: ReplyKind
    text: str
    code: str | None = None


@dataclass(frozen=True, slots=True)
class _Pending:
    action: SiteAction
    host: str
    target: SiteTarget | None
    refresh_hours: int

    def digest(self) -> str:
        target = self.target
        return payload_hash(
            {
                "action": self.action.value,
                "host": self.host,
                "scheme": target.scheme if target else None,
                "start_path": target.start_path if target else None,
                "prefixes": list(target.prefixes) if target else None,
                "refresh_hours": self.refresh_hours,
            }
        )


def _when(value: datetime | None) -> str:
    return "never" if value is None else to_owner_local(value).strftime("%Y-%m-%d %H:%M")


def _name(target: SiteTarget) -> str:
    host = target.host
    if host.is_idn:
        return f"{host.ascii} (written {host.display}; check this is the site you mean)"
    return host.ascii


class SitesService:
    def __init__(
        self,
        registry: SiteRegistry,
        clock: Clock,
        *,
        limits: ReferenceLimits | None = None,
        crawl: CrawlLimits | None = None,
        code_source: Callable[[], str] = new_code,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._limits = limits or ReferenceLimits()
        self._crawl = crawl or CrawlLimits()
        self._book: ConfirmationBook[_Pending] = ConfirmationBook(clock, code_source=code_source)

    # --- proposals ---

    def add(
        self,
        caller: SitesCaller,
        url: str,
        *,
        paths: Sequence[str] = (),
        every_hours: int | None = None,
    ) -> SiteProposal:
        """Validate a site and hold it under a one-use code. Registers nothing."""
        target = parse_site_url(url, allow_http=caller.allow_http, paths=tuple(paths))
        hours = self._limits.default_refresh_hours if every_hours is None else every_hours
        if not 1 <= hours <= MAX_REFRESH_HOURS:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"The refresh interval must be between 1 and {MAX_REFRESH_HOURS} hours.",
            )
        host = target.host.ascii
        if self._registry.get(caller.ctx, host) is not None:
            raise PaError(
                ErrorCategory.AMBIGUOUS,
                "That site is already registered. Remove it first to change its paths.",
            )
        self._check_cap(caller)
        pending = _Pending(SiteAction.ADD, host, target, hours)
        issued = self._book.issue(
            caller.binding, pending, digest=pending.digest(), subject=f"add:{host}"
        )
        scheme_note = (
            "\nPlain http: allowed from the command line only." if target.scheme == "http" else ""
        )
        text = (
            "Register this trusted site?\n"
            f"Site: {_name(target)}\n"
            f"Start: {target.start_url}\n"
            f"Reads only under: {', '.join(target.prefixes)}\n"
            f"Limits: depth {self._crawl.depth}, up to {self._crawl.pages} pages, "
            f"{self._crawl.max_bytes // 1_000_000} MB and {self._crawl.page_timeout_s:g} s "
            "per page, "
            f"one request per second, robots.txt respected, read-only.\n"
            f"Refreshed every {hours} h."
            f"{scheme_note}\n"
            f"Confirm within {int(CODE_TTL.total_seconds() // 60)} minutes: "
            f"/sites confirm {issued.code}"
        )
        return SiteProposal(SiteAction.ADD, host, issued.code, issued.expires_at, text)

    def remove(self, caller: SitesCaller, host_text: str) -> SiteProposal:
        """Propose removing a site and erasing everything fetched from it. Removes nothing."""
        host = parse_host_argument(host_text)
        stats = next((s for s in self._registry.stats(caller.ctx) if s.site.host == host), None)
        if stats is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "No registered site matches that host.")
        pending = _Pending(SiteAction.REMOVE, host, None, stats.site.refresh_hours)
        issued = self._book.issue(
            caller.binding, pending, digest=pending.digest(), subject=f"remove:{host}"
        )
        text = (
            f"Remove {host} and erase {stats.pages} pages ({stats.chunks} chunks) fetched from "
            "it?\n"
            f"Confirm within {int(CODE_TTL.total_seconds() // 60)} minutes: "
            f"/sites confirm {issued.code}"
        )
        return SiteProposal(SiteAction.REMOVE, host, issued.code, issued.expires_at, text)

    def confirm(self, caller: SitesCaller, code: str) -> SiteOutcome:
        """Apply the proposal this code was issued for, from the chat that received it."""
        redeemed = self._book.redeem(caller.binding, code)
        pending = redeemed.payload
        if pending.digest() != redeemed.digest:  # the held proposal is not what was issued
            raise PaError(ErrorCategory.STALE_REVISION, "That proposal changed. Ask again.")
        if pending.action is SiteAction.ADD and pending.target is not None:
            self._check_cap(caller)
            self._registry.add(
                caller.ctx,
                pending.target,
                refresh_hours=pending.refresh_hours,
                now=self._clock.now(),
                max_sites=self._limits.max_sites,
            )
            return SiteOutcome(
                SiteAction.ADD,
                pending.host,
                0,
                0,
                f"Registered {pending.host}. John AI reads it on the next refresh and answers "
                "from it, citing the site.",
            )
        report = self._registry.remove(caller.ctx, pending.host)
        return SiteOutcome(
            SiteAction.REMOVE,
            pending.host,
            report.pages,
            report.chunks,
            f"Removed {pending.host} and erased {report.pages} pages ({report.chunks} chunks).",
        )

    def _check_cap(self, caller: SitesCaller) -> None:
        if self._registry.count(caller.ctx) >= self._limits.max_sites:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED,
                f"At most {self._limits.max_sites} trusted sites can be registered. "
                "Remove one first.",
            )

    # --- listing ---

    def stats(self, caller: SitesCaller) -> tuple[SiteStats, ...]:
        return self._registry.stats(caller.ctx)

    def listing(self, caller: SitesCaller) -> str:
        sites = self.stats(caller)
        if not sites:
            return (
                "No trusted sites are registered, so John AI uses no web pages. "
                "Add one with /sites add <url>."
            )
        lines = [f"Trusted sites ({len(sites)}):"]
        for item in sites:
            site = item.site
            lines.append(
                f"- {site.host}: {item.pages} pages, {item.chunks} chunks, refreshed "
                f"{_when(site.last_refresh_at)}"
                + (f" ({site.last_refresh_status.value})" if site.last_refresh_status else "")
                + f", every {site.refresh_hours} h"
            )
        return "\n".join(lines)

    # --- the chat grammar ---

    def handle(self, caller: SitesCaller, argument: str) -> SitesReply:
        """`argument` is what follows `/sites`. Never raises for a refusal: it replies."""
        try:
            return self._handle(caller, argument)
        except PaError as error:
            return SitesReply(ReplyKind.REFUSED, error.failure.message)

    def _handle(self, caller: SitesCaller, argument: str) -> SitesReply:
        if len(argument) > MAX_ARGUMENT_CHARS:
            raise PaError(ErrorCategory.INVALID_INPUT, "That command is too long.")
        tokens = argument.split()
        if len(tokens) > MAX_ARGUMENT_TOKENS:
            raise PaError(ErrorCategory.INVALID_INPUT, "That command has too many parts.")
        if any(token.startswith("--") for token in tokens):
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "Options such as --allow-http are not accepted here; they exist on the "
                "command line only.",
            )
        verb = tokens[0].lower() if tokens else "list"
        rest = tokens[1:]
        if verb in ("list", "ls"):
            return SitesReply(ReplyKind.LISTED, self.listing(caller))
        if verb == "add" and rest:
            proposal = self.add(caller, rest[0], paths=rest[1:])
            return SitesReply(ReplyKind.PROPOSED, proposal.text, proposal.code)
        if verb in ("remove", "rm") and len(rest) == 1:
            proposal = self.remove(caller, rest[0])
            return SitesReply(ReplyKind.PROPOSED, proposal.text, proposal.code)
        if verb == "confirm" and len(rest) >= 1:
            outcome = self.confirm(caller, "".join(rest))
            kind = ReplyKind.REGISTERED if outcome.action is SiteAction.ADD else ReplyKind.REMOVED
            return SitesReply(kind, outcome.text)
        return SitesReply(ReplyKind.HELP, USAGE)
