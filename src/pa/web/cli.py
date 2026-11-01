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
import sys
from collections.abc import Callable
from pathlib import Path

from pa.core.clock import Clock, SystemClock
from pa.core.ids import OwnerId
from pa.core.models import TrustedChannel, issue_trusted_context
from pa.core.results import PaError
from pa.db.store import open_store
from pa.memory.conversation import CLI_CHAT_ID
from pa.ops.config import Settings
from pa.ops.paths import database_path
from pa.web.commands import SitesCaller
from pa.web.wiring import build_sites_service

__all__ = ["add_sources_subcommands", "run_sources_command"]

NO_DATABASE = (
    "No database or owner yet. Set PA_RUN_OWNER (or pass --owner) and run `john onboard` first."
)
NO_TERMINAL = (
    "There is no terminal to answer yes or no on, so nothing was changed. Add --yes to confirm "
    "from a script."
)


def add_sources_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    # No help text: the owner-facing command is `john sites` (every program command is `john`).
    sources = commands.add_parser("sources", help=argparse.SUPPRESS)
    sub = sources.add_subparsers(dest="sources_command", required=True)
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


def run_sources_command(
    args: argparse.Namespace,
    settings: Settings,
    emit: Callable[[str], None] = print,
    *,
    read: Callable[[str], str] = input,
    interactive: bool | None = None,
    clock: Clock | None = None,
) -> int:
    owner_text = getattr(args, "owner", None) or settings.run_owner
    db: Path = getattr(args, "db", None) or database_path(settings)
    if not owner_text or not db.is_file():
        emit(NO_DATABASE)
        return 1
    tty = sys.stdin.isatty() if interactive is None else interactive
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
