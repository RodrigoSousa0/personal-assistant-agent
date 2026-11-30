"""The trusted-site commands: one service for the Telegram control chat, the `john` session and
the `pa` command line (D5.7; command parity, owner rule of 28 October).

Every channel calls the same methods, so validation, replies and limits are identical:

* `add(caller, url, ...)` and `remove(caller, host)` validate and return a *proposal* with a
  one-use code. They change nothing.
* `confirm(caller, code)` applies exactly what the proposal said, once, from the same chat.
* `stats` lists sites (host and counts only).
* `refresh(caller, host)` asks for a site to be read again soon. It changes no registration: it
  only marks the site due, and the refresh task of `john run` does the reading.
* `handle(caller, "add https://... /docs")` is the chat grammar over the calls above (`/sites`,
  `/sites add`, `/sites remove`, `/sites confirm`, `/sites refresh`), returning a text reply.

The command line uses the same calls: it shows the proposal, asks yes or no (or `--yes`), and
then confirms with the code it just received. Nothing registers a site in one step.

Identity. `SitesCaller` carries a `TrustedContext` built by the transport (the paired numeric
Telegram ID in the private control chat, or the local OS session for the command line) and an
opaque `chat_ref`. Neither comes from message text. This service does not decide whether a
message is a command at all: forwarded, quoted, edited and replayed messages, groups, other
accounts and anything inside an email, page or event title must never reach it, and the owner
router is where that is enforced (`tests/integration/test_sites_chat.py` has the tests). What it
does enforce is that a confirmation code works only from the chat that received it, and that
`--allow-http` exists only for the command line.

One instance serves a whole process: the Telegram loop, the plain-language `add_site` action and
the John AI session share it, because the pending codes live in it. Those callers run on
different threads (the poller, the supervisor's worker threads), so every method that touches the
confirmation book holds one lock; nothing inside it waits on the network or a model.

Replies hold hosts and counts only, never page text. Refusals use fixed messages that do not
echo the owner's input.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from pa.core.canonical import payload_hash
from pa.core.clock import Clock, to_owner_local
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.memory.conversation import interface_of
from pa.web.confirm import CODE_TTL, Binding, ConfirmationBook, Decided, HeldItem, new_code
from pa.web.crawl import CrawlLimits
from pa.web.reference import ReferenceLimits
from pa.web.registry import MAX_REFRESH_HOURS, SiteRegistry, SiteStats
from pa.web.urls import SiteTarget, parse_host_argument, parse_site_url

# The notice template of a reply that carries a confirmation code. Migration 028 redacts such an
# action's text on every outcome but "still waiting to be sent".
SITES_PROPOSAL_TEMPLATE = "sites_proposal"
MAX_ARGUMENT_TOKENS = 12
MAX_ARGUMENT_CHARS = 4096
# A site read less than this long ago is not queued again: `/sites refresh` is a request, and
# repeating it must not turn into a crawl loop against someone else's server.
MIN_MANUAL_REFRESH_GAP = timedelta(minutes=15)
USAGE = (
    "Trusted sites\n"
    "/sites - list them\n"
    "/sites add <url> [path-prefix ...] - propose a site (needs a confirm code)\n"
    "/sites remove <host> - propose removing a site and erasing its pages\n"
    "/sites confirm <code> - confirm the proposal that code belongs to\n"
    "/sites refresh [host] - read a site again soon"
)


@dataclass(frozen=True, slots=True)
class SitesCaller:
    """Who is asking and from where, as established by the transport."""

    ctx: TrustedContext
    chat_ref: str
    allow_http: bool = False
    # The chat turn a model-made proposal came from ("turn_<n>"); empty for a command. It lets the
    # confirmation desk drop the proposal when that turn is erased (AD-38 S12).
    turn_id: str = ""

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
    QUEUED = "queued"
    REFUSED = "refused"


@dataclass(frozen=True, slots=True)
class SiteProposal:
    action: SiteAction
    host: str
    code: str
    expires_at: datetime
    text: str
    item_id: str = ""  # the desk item's opaque ID; never derived from the code (AD-38 H1c)


@dataclass(frozen=True, slots=True)
class SiteOutcome:
    action: SiteAction
    host: str
    pages: int
    chunks: int
    text: str


@dataclass(frozen=True, slots=True)
class SitesReply:
    """`code` is the confirmation code of a proposal. `category` is the typed reason of a
    refusal, so a channel that reports categories (the command line) says what the chat does."""

    kind: ReplyKind
    text: str
    code: str | None = None
    category: ErrorCategory | None = None
    item_id: str = ""  # of a proposal: the desk item an API session answers with, not the code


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
        self._lock = threading.RLock()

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
        with self._lock:
            return self._add(caller, url, paths=paths, every_hours=every_hours)

    def _add(
        self,
        caller: SitesCaller,
        url: str,
        *,
        paths: Sequence[str],
        every_hours: int | None,
    ) -> SiteProposal:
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
            caller.binding,
            pending,
            digest=pending.digest(),
            subject=f"add:{host}",
            asked_in=interface_of(caller.chat_ref),
            turn_id=caller.turn_id,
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
        return SiteProposal(
            SiteAction.ADD, host, issued.code, issued.expires_at, text, issued.item_id
        )

    def remove(self, caller: SitesCaller, host_text: str) -> SiteProposal:
        """Propose removing a site and erasing everything fetched from it. Removes nothing."""
        with self._lock:
            return self._remove(caller, host_text)

    def _remove(self, caller: SitesCaller, host_text: str) -> SiteProposal:
        host = parse_host_argument(host_text)
        stats = next((s for s in self._registry.stats(caller.ctx) if s.site.host == host), None)
        if stats is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "No registered site matches that host.")
        pending = _Pending(SiteAction.REMOVE, host, None, stats.site.refresh_hours)
        issued = self._book.issue(
            caller.binding,
            pending,
            digest=pending.digest(),
            subject=f"remove:{host}",
            asked_in=interface_of(caller.chat_ref),
            turn_id=caller.turn_id,
        )
        text = (
            f"Remove {host} and erase {stats.pages} pages ({stats.chunks} chunks) fetched from "
            "it?\n"
            f"Confirm within {int(CODE_TTL.total_seconds() // 60)} minutes: "
            f"/sites confirm {issued.code}"
        )
        return SiteProposal(
            SiteAction.REMOVE, host, issued.code, issued.expires_at, text, issued.item_id
        )

    def confirm(self, caller: SitesCaller, code: str) -> SiteOutcome:
        """Apply the proposal this code was issued for, from the chat that received it."""
        with self._lock:
            redeemed = self._book.redeem(caller.binding, code)
            return self._apply(caller, redeemed.payload, redeemed.digest)

    # --- the item layer: a proposal decided from any interface (H1b) ---

    def held_items(
        self, owner_id: str, now: datetime | None = None
    ) -> tuple[HeldItem[_Pending], ...]:
        """The owner's pending proposals, with no code or hash of a code."""
        with self._lock:
            return self._book.held(owner_id, now)

    def take_item(
        self,
        caller: SitesCaller,
        item_id: str,
        digest: str,
        *,
        decider: str,
        approve: bool = True,
    ) -> SiteOutcome | None:
        """Decide one proposal by its item ID, bound to the owner and the exact change. The item
        is removed under the service lock before anything is applied, so a fault in between leaves
        nothing changed and the item gone. A No returns None; a Yes applies the proposal as
        `confirm` does and returns its outcome. Raises the book's typed `PaError` (unknown,
        expired, stale) and `_apply`'s."""
        with self._lock:
            taken = self._book.take(
                caller.ctx.owner_id,
                item_id,
                digest,
                decider=decider,
                answer="yes" if approve else "no",
            )
            if not approve:
                return None
            return self._apply(caller, taken.payload, taken.digest)

    def decided_item(self, owner_id: str, item_id: str) -> Decided | None:
        with self._lock:
            return self._book.decided(owner_id, item_id)

    def discard_item(self, owner_id: str, item_id: str, digest: str) -> bool:
        with self._lock:
            return self._book.discard(owner_id, item_id, digest)

    def purge_items(self, owner_id: str, drop: Callable[[HeldItem[_Pending]], bool]) -> int:
        # The verdict may read the store, so it runs outside the service lock.
        return self._book.purge(owner_id, drop)

    def _apply(self, caller: SitesCaller, pending: _Pending, issued_digest: str) -> SiteOutcome:
        if pending.digest() != issued_digest:  # the held proposal is not what was issued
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

    # --- refresh ---

    def refresh(self, caller: SitesCaller, host_text: str | None = None) -> str:
        """Mark one site (or every site) due, so the refresh task of `john run` reads it again
        within a few minutes. The registration is untouched. Returns the owner's reply."""
        host = None if host_text is None else parse_host_argument(host_text)
        if host is None and self._registry.count(caller.ctx) == 0:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "No trusted sites are registered, so there is nothing to refresh.",
            )
        if host is not None and self._registry.get(caller.ctx, host) is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "No registered site matches that host.")
        asked = self._registry.request_refresh(
            caller.ctx, host, now=self._clock.now(), min_gap=MIN_MANUAL_REFRESH_GAP
        )
        if asked.queued:
            noun = "site" if asked.queued == 1 else "sites"
            return (
                f"John AI will read {asked.queued} trusted {noun} again within a few minutes "
                "while it is running."
            )
        if asked.waiting:
            return "That is already waiting for its next read."
        minutes = int(MIN_MANUAL_REFRESH_GAP.total_seconds() // 60)
        return f"Read in the last {minutes} minutes already. Ask again a little later."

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
            return SitesReply(ReplyKind.REFUSED, error.failure.message, category=error.category)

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
            return SitesReply(
                ReplyKind.PROPOSED, proposal.text, proposal.code, item_id=proposal.item_id
            )
        if verb in ("remove", "rm") and len(rest) == 1:
            proposal = self.remove(caller, rest[0])
            return SitesReply(
                ReplyKind.PROPOSED, proposal.text, proposal.code, item_id=proposal.item_id
            )
        if verb == "confirm" and len(rest) >= 1:
            outcome = self.confirm(caller, "".join(rest))
            kind = ReplyKind.REGISTERED if outcome.action is SiteAction.ADD else ReplyKind.REMOVED
            return SitesReply(kind, outcome.text)
        if verb == "refresh" and len(rest) <= 1:
            return SitesReply(ReplyKind.QUEUED, self.refresh(caller, rest[0] if rest else None))
        return SitesReply(ReplyKind.HELP, USAGE)
