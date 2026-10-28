"""`john pairing list` and `john pairing approve <code>`: approval at the keyboard.

The bot answers an account that opens it with a short code and records a pending request; the
owner approves it here, on the computer that holds the data (OpenClaw's `pairing approve` shape).
The rules of the pending list live in `pa.channel.pairing_requests` (re-exported below) so the
bot side in `pa.channel.telegram` shares them. Recording is not approving: a third party writing
"approved" or knowing a code gains nothing, because only `approve` on this computer binds an
account, and it asks with No as the default.

The code alphabet and the 1 hour, 3 pending limits follow Hermes `gateway/pairing.py`
(NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697, MIT, see
docs/upstream-reuse.md). Hermes stores approved users in an allowlist file; here the binding stays
where `john onboard` puts it, in the keyring.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from rich.text import Text

from pa.channel.pairing_requests import (
    CODE_ALPHABET,
    CODE_LENGTH,
    GROUP_REPLY,
    MAX_PENDING,
    PENDING_TTL,
    PendingPairings,
    PendingRequest,
    RegisterOutcome,
    request_reply,
)
from pa.cli import screens
from pa.cli.render import Column, Marker, Ui, fmt_ago, fmt_in, mask_id, t
from pa.cli.theme import Role
from pa.cli.voice import ERROR_COPY
from pa.core.results import PaError

__all__ = [
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "GROUP_REPLY",
    "MAX_PENDING",
    "PENDING_TTL",
    "PairingBackend",
    "PendingPairings",
    "PendingRequest",
    "RegisterOutcome",
    "pairing_approve",
    "pairing_list",
    "request_reply",
]


class PairingBackend(Protocol):
    """What the commands need from storage; part 2 implements it over the keyring and files."""

    @property
    def bot_username(self) -> str | None: ...

    def pending(self, now: datetime) -> list[PendingRequest]: ...

    def bound_user(self) -> int | None: ...

    def approve(self, request: PendingRequest, *, replace: bool, now: datetime) -> None:
        """Bind the account as the owner and drop the request. May raise `PaError`."""
        ...


def _bot(backend: PairingBackend) -> Text:
    name = backend.bot_username
    return t((f"@{name}", Role.ID)) if name else t("your bot")


def pairing_list(
    ui: Ui, backend: PairingBackend, now: datetime, *, as_json: bool = False
) -> tuple[int, list[dict[str, str]]]:
    """Draw the open requests (or return their JSON form). Always exit code 0."""
    requests = backend.pending(now)
    rows: list[dict[str, str]] = [
        {
            "telegram": mask_id(r.user_id, ui.glyphs),
            "asked_at": r.asked_at.isoformat(),
            "expires_at": r.expires_at.isoformat(),
        }
        for r in requests
    ]
    if as_json:
        return 0, rows
    bot = _bot(backend)
    ui.title("Pairing requests", f"private chats with {bot.plain}")
    ui.blank()
    if not requests:
        ui.note(Marker.SKIPPED, "No pairing requests.")
        ui.fix(
            ui.fix_copy(
                f"In a private chat with {bot.plain}, send `/start` from your own account, "
                "then run this again."
            ),
            indent=2,
        )
        return 0, rows
    # The codes are not shown: the owner types the one the bot sent to their own phone, so a
    # stranger's request can never be approved by copying what this screen suggests.
    table: list[list[Text | str]] = [
        [
            t((mask_id(r.user_id, ui.glyphs), Role.ID)),
            fmt_ago(r.asked_at, now),
            fmt_in(r.expires_at, now),
        ]
        for r in requests
    ]
    ui.table([Column("Telegram"), Column("Asked"), Column("Expires")], table)
    ui.blank()
    ui.para("Approve only your own request: the one you sent a moment ago (see Asked).")
    ui.para("Type the code the bot sent to your own Telegram.")
    ui.line(ui.copy_line("To approve it: `john pairing approve` and then the code"))
    ui.para("Requests you do not recognise expire on their own after 1 hour.", muted=True)
    return 0, rows


def pairing_approve(
    ui: Ui,
    backend: PairingBackend,
    code: str,
    now: datetime,
    *,
    replace: bool,
    yes: bool,
    read: Callable[[str], str],
    tty: bool,
) -> int:
    """Bind the account behind `code`. Exit 0 when bound, 1 when refused. Asks with No as the
    default and names the real account and bot; `--yes` skips only the question."""
    wanted = code.strip().upper()
    wanted_bytes = wanted.encode("utf-8")  # compare_digest raises on a non-ASCII str
    request = next(
        (
            r
            for r in backend.pending(now)
            if hmac.compare_digest(r.code.encode("utf-8"), wanted_bytes)
        ),
        None,
    )
    shown = (code.strip().upper() or "?")[:12]
    if request is None:
        ui.error(
            t(
                "No pairing request with code ",
                (shown, Role.ID),
                ". It may have expired (they last 1 hour).",
            ),
            None,
            ui.fix_copy("`john pairing list` shows the open requests."),
        )
        return 1
    masked = mask_id(request.user_id, ui.glyphs)
    bound = backend.bound_user()
    if bound == request.user_id:
        ui.note(Marker.DONE, "Already paired with ", (masked, Role.ID), ".")
        return 0
    if bound is not None and not replace:
        ui.error(
            t("John AI is already paired with ", (mask_id(bound, ui.glyphs), Role.ID), "."),
            "Approving another account would change who controls John AI.",
            ui.fix_copy(f"To replace it: `john pairing approve {request.code} --replace`"),
        )
        return 1
    if not yes:
        if not tty:
            screens.draw_not_a_terminal(ui)
            return 1
        ui.line(t("Bind ", (masked, Role.ID), " as the owner of ", _bot(backend), "?"))
        ui.para(
            f"Only say yes if you sent this request yourself, {fmt_ago(request.asked_at, now)}."
        )
        answer = ui.read_line(read, t("Approve it? ", ("[y/N]", Role.MUTED), ": "), tty=tty)
        if answer.strip().lower() not in {"y", "yes"}:
            ui.note(Marker.SKIPPED, "Nothing was paired.")
            return 1
    try:
        backend.approve(request, replace=replace, now=now)
    except PaError as exc:
        category = exc.category.value
        if category == "source_unavailable":
            what, do = "John AI could not reach the secret store.", "`john doctor` checks it."
        else:
            what, do = ERROR_COPY.get(category, ERROR_COPY["permission_denied"])
        ui.error(f"The pairing was not saved. {what}", None, ui.fix_copy(do), category=category)
        return 1
    ui.note(Marker.DONE, "Paired. ", (masked, Role.ID), " can now control John AI from Telegram.")
    # A message to the bot, so it stays a slash command whatever program printed this.
    ui.fix(
        ui.fix_text("Send ", ("/status", Role.CMD), f" to {_bot(backend).plain} to try it."),
        indent=2,
    )
    return 0
