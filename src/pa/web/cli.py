"""The command-line side of the trusted web sites (D5.7): what `john sites add --every N
--allow-http` runs, and a silent `pa sources` alias that the
owner never sees (no help line). The same `SitesService` as the Telegram `/sites` commands and the
`john sites` verb, so the validation, the limits and the replies are identical; only the way of
confirming differs.

A site is never added in one step. `add-site` validates the address, shows what John AI would read
(the host, the path prefixes, the crawl limits), asks yes or no (or takes `--yes` for a script) and
then confirms with the code it just received. `--allow-http` exists only here: chat cannot allow
plain http (`SitesCaller` refuses it for any other channel). The owner is the one in
`PA_RUN_OWNER` (or `--owner`) on this computer's data directory; nothing is read from the text.

Output holds hosts and counts only, never page text.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path

from pa.connectors.neonize_bridge import whatsapp_dir
from pa.connectors.whatsapp import WHATSAPP_PROVIDER, ChatNames
from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import TrustedChannel, TrustedContext, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store, open_store
from pa.memory.conversation import CLI_CHAT_ID
from pa.ops.backup import instance_lock
from pa.ops.config import Settings
from pa.ops.forget_preview import (
    ChatRef,
    ForgetOutcome,
    NotReached,
    ScopeKind,
    check_report_strings,
    erase_chat_checked,
    preview_erase_chat,
    render_outcome,
    render_preview,
)
from pa.ops.paths import database_path
from pa.ops.sources import ChatRow, chat_rows, render_chat_rows, resolve_chat, set_chat_excluded
from pa.web.commands import SitesCaller
from pa.web.wiring import build_sites_service

__all__ = ["add_sources_subcommands", "run_sources_command"]

CHATS_EXPLAINED = (
    "John AI reads all your WhatsApp chats, processes them, and drops the raw text after "
    "PA_CHAT_BODY_DAYS days (7 by default); what it learned stays."
)
NO_DATABASE = (
    "No database or owner yet. Set PA_RUN_OWNER (or pass --owner) and run `john onboard` first."
)
NO_TERMINAL = (
    "There is no terminal to answer yes or no on, so nothing was changed. Add --yes to confirm "
    "from a script."
)


def add_sources_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    # `john sources` is the owner's view of the WhatsApp chats John AI reads (D3.21, AD-31): the
    # list, and "never read this chat" / "read it again". The web-site verbs below are the older
    # developer spellings of `john sites`.
    sources = commands.add_parser(
        "sources",
        help="the WhatsApp chats John AI reads; exclude one or include it again",
        description="Every WhatsApp chat is read, processed and its raw text dropped after "
        "PA_CHAT_BODY_DAYS days. `exclude` stops reading a chat; `include` reads it again.",
    )
    sub = sources.add_subparsers(dest="sources_command")
    for verb, text in (
        (
            "exclude",
            "never read this chat; add --forget to also erase what was read (stop john run first)",
        ),
        ("include", "read this chat again"),
    ):
        chosen = sub.add_parser(verb, help=text)
        chosen.add_argument("chat", help="the chat reference shown by `john sources`")
        chosen.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR)")
        chosen.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
        if verb == "exclude":
            chosen.add_argument(
                "--forget",
                action="store_true",
                help="also erase what was already read from this chat (stop `john run` first); "
                "shows what would be erased and asks first",
            )
            chosen.add_argument(
                "--yes", action="store_true", help="with --forget: do not ask first"
            )
    # The Tools area (D11.7a/b): the same lines as `/sources ...` in the session and the chat.
    for verb, text in (
        ("show", "what John AI reads and what it cannot see yet; name a source for one"),
        ("test", "read now and count what John AI can see; nothing is stored"),
        ("connect", "connect a source (the matching john onboard step)"),
        ("disconnect", "stop reading a source and using what it read (asks first)"),
    ):
        tool = sub.add_parser(verb, help=text)
        tool.add_argument(
            "source",
            nargs="?" if verb == "show" else None,
            help="gmail, calendar or whatsapp",
        )
        tool.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR)")
        tool.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
        if verb == "disconnect":
            tool.add_argument("--yes", action="store_true", help="do not ask first")
            tool.add_argument(
                "--remove-google-signin",
                action="store_true",
                help="also remove the Google sign-in once Gmail and Calendar are both disconnected "
                "(--yes never does)",
            )
    # The Gmail filter (D3.x): the owner's exclude list, the same lines as `/sources ...`.
    for verb, text in (
        ("senders", "the senders and domains John AI never reads"),
        ("exclude-sender", "never read mail from an address or @domain; stored mail is removed"),
        ("include-sender", "read mail from an address or @domain again"),
    ):
        mail = sub.add_parser(verb, help=text)
        if verb != "senders":
            mail.add_argument("sender", help="name@example.org or @example.org")
        mail.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR)")
        mail.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
    recheck = sub.add_parser(
        "recheck-mail",
        help="read the headers of pending Gmail mail once more and remove the bulk ones",
        description="One metadata read per pending, untriaged stored message (no body is "
        "fetched, paced). Bulk mail is removed through the retraction path. Safe to repeat.",
    )
    recheck.add_argument("--db", type=Path, help="SQLite file (default: from PA_DATA_DIR)")
    recheck.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")
    add = sub.add_parser("add-site", help="register a trusted web site (asks first)")
    add.add_argument("url", help="the site's address, for example https://docs.example.org/guide")
    add.add_argument(
        "--paths", nargs="+", metavar="PREFIX", help="more path prefixes John AI may read under"
    )
    add.add_argument("--every", type=int, metavar="HOURS", help="how often to read it again")
    add.add_argument(
        "--allow-http",
        action="store_true",
        help="allow a plain http address (never possible from chat)",
    )
    remove = sub.add_parser("remove-site", help="unregister a site and erase what was read from it")
    remove.add_argument("host", help="the site, for example docs.example.org")
    listing = sub.add_parser("list-sites", help="the registered sites, with page and chunk counts")
    for parser in (add, remove):
        parser.add_argument("--yes", action="store_true", help="do not ask first")
    for parser in (add, remove, listing):
        parser.add_argument(
            "--db", type=Path, help="SQLite file (default: from PA_DATA_DIR and PA_MODE)"
        )
        parser.add_argument("--owner", help="owner ID (default: PA_RUN_OWNER)")


def _confirmed(
    question: str,
    *,
    assume_yes: bool,
    read: Callable[[str], str],
    interactive: bool,
    emit: Callable[[str], None],
) -> bool | None:
    """True for yes, False for no, None when there is nobody to ask."""
    if assume_yes:
        return True
    if not interactive:
        emit(NO_TERMINAL)
        return None
    for _ in range(4):
        answer = read(f"{question} [y/N]: ").strip().lower()
        if not answer or answer in {"n", "no"}:
            return False
        if answer in {"y", "yes"}:
            return True
        emit("Please answer y or n.")
    return False


CONFIRM_EXCLUDE_FORGET = "Answer y to stop reading this chat and erase all of this."
AGAIN_EXCLUDE_FORGET = "Run the same command again to finish."
# What this command removes besides the database, so the report need not call it "not reached".
ALSO_REMOVED = frozenset({NotReached.CHAT_NAMES, NotReached.BRIDGE_LOG})


def _run_chats_command(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    *,
    read: Callable[[str], str] = input,
    interactive: bool = False,
) -> int:
    """`john sources`, `john sources exclude <chat>` and `john sources include <chat>`. Without
    `--forget` it reads and writes only the bridge log and the exclusion list beside it, so it
    needs no database and works while `john run` is up (the run re-reads the list on every page).
    `exclude --forget` previews, asks and erases under the instance lock."""
    try:
        if args.sources_command == "exclude" and getattr(args, "forget", False):
            return _exclude_and_forget(args, settings, emit, read=read, interactive=interactive)
        if args.sources_command in ("exclude", "include"):
            row = set_chat_excluded(settings.data_dir, args.chat, args.sources_command == "exclude")
            emit(
                f"{row.short}: "
                + ("never read from now on" if row.excluded else "read again from now on")
                + (
                    ""
                    if not row.excluded
                    else "; what was already read stays (stop john run, add --forget to erase it)"
                )
            )
            return 0
        rows = chat_rows(settings.data_dir)
    except PaError as exc:
        emit(exc.failure.message)
        return 1
    emit(CHATS_EXPLAINED)
    if not rows:
        emit("The bridge log has seen no chat yet.")
    for line in render_chat_rows(rows):
        emit(line)
    return 0


def _exclude_and_forget(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None],
    *,
    read: Callable[[str], str],
    interactive: bool,
) -> int:
    """Resolve, lock, preview, ask; on yes exclude and erase under the same lock (D5, F9).
    Nothing changes before the owner has seen the preview, and a reference that names no single
    chat is refused before the lock is taken."""
    chat: ChatRow = resolve_chat(settings.data_dir, args.chat)
    owner_text = getattr(args, "owner", None) or settings.run_owner
    db: Path = getattr(args, "db", None) or database_path(settings)
    if not owner_text or not db.is_file():
        raise PaError(ErrorCategory.INVALID_INPUT, NO_DATABASE)
    ctx = issue_trusted_context(OwnerId(owner_text), TrustedChannel.CLI, settings.mode)
    # The lock is held from the preview to the last deletion: `john run` must not start between
    # the check and the erasure, and the exclusion is written only together with the erasure.
    with ExitStack() as stack:
        try:
            stack.enter_context(instance_lock(db))
        except PaError:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "john run is running; stop it first"
            ) from None
        store = stack.enter_context(open_store(db))
        refs = chat_refs(store, ctx, chat)
        for ref in refs:
            preview = preview_erase_chat(store, ctx, ref, confirm=CONFIRM_EXCLUDE_FORGET)
            emit(render_preview(preview, CONFIRM_EXCLUDE_FORGET, also_removed=ALSO_REMOVED))
        if not refs:
            emit("No WhatsApp connection holds anything read from this chat.")
        answer = _confirmed(
            "Stop reading this chat and erase what was read from it?",
            assume_yes=bool(getattr(args, "yes", False)),
            read=read,
            interactive=interactive,
            emit=emit,
        )
        if answer is None:
            return 1
        if not answer:
            emit("Nothing was changed.")
            return 0
        finished = exclude_and_erase(store, ctx, settings.data_dir, chat, refs, emit)
    return 0 if finished else 1


def chat_refs(store: Store, ctx: TrustedContext, chat: ChatRow) -> list[ChatRef]:
    """The chat in every WhatsApp connection of the owner. An over-long report line refuses here,
    before the exclusion or any row changes."""
    refs = [
        ChatRef(c.connection_id, chat.ref)
        for c in store.connections.list_connections(ctx)
        if c.provider == WHATSAPP_PROVIDER
    ]
    check_report_strings(
        ScopeKind.CHAT_OF_SOURCE, CONFIRM_EXCLUDE_FORGET, AGAIN_EXCLUDE_FORGET, ALSO_REMOVED
    )
    return refs


def exclude_and_erase(
    store: Store,
    ctx: TrustedContext,
    data_dir: Path,
    chat: ChatRow,
    refs: list[ChatRef],
    emit: Callable[[str], None],
) -> bool:
    """After the owner's yes: exclude the chat, then erase what was read from it in every
    connection, then its saved name. The caller holds the store's only writer (the instance lock
    in the terminal, `john run` itself in the app). True when everything finished; the report of
    what did happen is always emitted."""
    outcomes: list[ForgetOutcome] = []
    problems: list[str] = []
    removed: set[NotReached] = set()
    shown_name = chat.short
    # Every failure after the yes is collected and reported with the way to finish; the
    # report of what did happen is always printed.
    try:
        shown_name = set_chat_excluded(data_dir, chat.ref, True).short
        removed.add(NotReached.BRIDGE_LOG)
    except (PaError, OSError, sqlite3.Error) as exc:
        problems.append(_problem_text(exc, "The exclusion could not be written completely."))
    if not problems:
        for ref in refs:
            try:
                outcomes.append(
                    erase_chat_checked(
                        store,
                        ctx,
                        ref,
                        confirm=CONFIRM_EXCLUDE_FORGET,
                        again=AGAIN_EXCLUDE_FORGET,
                    )
                )
            except (PaError, OSError, sqlite3.Error) as exc:
                problems.append(_problem_text(exc, "An erasure could not finish."))
    # The chat's name goes with what was read from the chat, but only after every erasure
    # succeeded, and its own failure can never hide the report.
    if not problems and all(o.complete for o in outcomes):
        try:
            ChatNames(whatsapp_dir(data_dir)).forget(chat.ref, SystemClock().now())
            removed.add(NotReached.CHAT_NAMES)
        except (PaError, OSError, sqlite3.Error):
            problems.append("The chat's saved name could not be removed.")
    if NotReached.BRIDGE_LOG in removed:
        emit(f"{shown_name}: never read from now on")
    for outcome in outcomes:
        emit(render_outcome(outcome, also_removed=frozenset(removed)))
    for problem in problems:
        emit(problem)
    finished = not problems and all(o.complete for o in outcomes)
    if not finished:
        emit(AGAIN_EXCLUDE_FORGET)  # once, after every report
    return finished


def _problem_text(exc: BaseException, fallback: str) -> str:
    """Code-rendered text; an OS or database error carries paths, so it is not echoed."""
    return exc.failure.message if isinstance(exc, PaError) else fallback


def run_sources_command(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None] = print,
    *,
    read: Callable[[str], str] = input,
    interactive: bool | None = None,
    clock: Clock | None = None,
) -> int:
    tty = sys.stdin.isatty() if interactive is None else interactive
    if args.sources_command in (None, "exclude", "include"):
        return _run_chats_command(args, settings, emit, read=read, interactive=tty)
    owner_text = getattr(args, "owner", None) or settings.run_owner
    db: Path = getattr(args, "db", None) or database_path(settings)
    if not owner_text or not db.is_file():
        emit(NO_DATABASE)
        return 1
    ctx = issue_trusted_context(OwnerId(owner_text), TrustedChannel.CLI, settings.mode)
    with open_store(db) as store:
        service = build_sites_service(store, clock or SystemClock(), settings)
        try:
            caller = SitesCaller(
                ctx, CLI_CHAT_ID, allow_http=bool(getattr(args, "allow_http", False))
            )
            if args.sources_command == "list-sites":
                emit(service.listing(caller))
                return 0
            if args.sources_command == "add-site":
                proposal = service.add(
                    caller, args.url, paths=tuple(args.paths or ()), every_hours=args.every
                )
                question = "Add this site?"
            else:
                proposal = service.remove(caller, args.host)
                question = "Remove it and erase its pages?"
            # The code and its instruction are for a chat; here the answer to the question is the
            # confirmation.
            emit(proposal.text.partition("\nConfirm within")[0])
            answer = _confirmed(
                question, assume_yes=bool(args.yes), read=read, interactive=tty, emit=emit
            )
            if answer is None:
                return 1
            if not answer:
                emit("Nothing was changed.")
                return 0
            emit(service.confirm(caller, proposal.code).text)
            return 0
        except PaError as exc:
            emit(exc.failure.message)
            return 1
