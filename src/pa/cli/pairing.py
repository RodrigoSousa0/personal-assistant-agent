"""`john pairing list` and `john pairing approve <code>`: approval at the keyboard.

The bot answers a stranger or the owner who opens it with a short code and records a pending
request; the owner approves it here, on the computer that holds the data (OpenClaw's
`pairing approve` shape). The rules live in `PendingPairings`, a pure value that part 2 stores
beside the Telegram state and the bot consults:

- only a private chat is recorded (a group gets `GROUP_REPLY` and nothing appears here);
- a request expires after 1 hour; at most 3 are kept and the fourth drops the oldest;
- one pending request per account, so asking twice does not fill the list;
- approving is a separate, local act. A third party writing "approved" or knowing a code gains
  nothing: only `approve` on this computer binds an account, and it asks with No as the default.

The code alphabet and the 1 hour, 3 pending limits follow Hermes `gateway/pairing.py`
(NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697, MIT, see
docs/upstream-reuse.md): 32 characters without 0/O/1/I. Hermes stores approved users in an
allowlist file; here the binding stays where `pa onboard` puts it, in the keyring.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from rich.text import Text

from pa.cli import screens
from pa.cli.render import Column, Marker, Ui, fmt_ago, fmt_in, mask_id, t
from pa.cli.theme import Role
from pa.cli.voice import ERROR_COPY
from pa.core.results import PaError

__all__ = [
    "GROUP_REPLY",
    "PairingBackend",
    "PendingPairings",
    "PendingRequest",
    "RegisterOutcome",
    "pairing_approve",
    "pairing_list",
    "request_reply",
]

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  (no 0, O, 1, I)
CODE_LENGTH = 6
PENDING_TTL = timedelta(hours=1)
MAX_PENDING = 3
GROUP_REPLY = "Pairing works only in a private chat with me."


def request_reply(code: str) -> str:
    """What the bot answers to an account that asks. The code is useful only on the computer that
    runs John, and expires in an hour."""
    return (
        f"Your pairing code is {code}. The owner approves it on the computer that runs John AI. "
        "It expires in 1 hour."
    )


@dataclass(frozen=True, slots=True)
class PendingRequest:
    code: str
    user_id: int
    asked_at: datetime

    @property
    def expires_at(self) -> datetime:
        return self.asked_at + PENDING_TTL

    def __repr__(self) -> str:  # a code and an account are not logged
        return "PendingRequest(...)"


class RegisterOutcome(StrEnum):
    RECORDED = "recorded"
    ALREADY_PENDING = "already_pending"  # the same account asked again: the same code
    NOT_PRIVATE = "not_private"
    FROM_BOT = "from_bot"
    INVALID = "invalid"


class PendingPairings:
    """The pending requests. Pure: the caller loads and stores `to_json`."""

    def __init__(
        self,
        items: Sequence[PendingRequest] = (),
        *,
        make_code: Callable[[], str] | None = None,
    ) -> None:
        self._items = list(items)
        self._make_code = make_code or _new_code

    def _prune(self, now: datetime) -> None:
        self._items = [item for item in self._items if item.expires_at > now]

    def register(
        self, *, chat_type: str, user_id: object, is_bot: bool, now: datetime
    ) -> tuple[RegisterOutcome, PendingRequest | None]:
        """The bot saw `/start` (or anything) from this account. Private chats only."""
        self._prune(now)
        if chat_type != "private":
            return RegisterOutcome.NOT_PRIVATE, None
        if is_bot:
            return RegisterOutcome.FROM_BOT, None
        if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
            return RegisterOutcome.INVALID, None
        existing = next((item for item in self._items if item.user_id == user_id), None)
        if existing is not None:
            return RegisterOutcome.ALREADY_PENDING, existing
        taken = {item.code for item in self._items}
        code = self._make_code()
        while code in taken:
            code = self._make_code()
        request = PendingRequest(code, user_id, now)
        self._items.append(request)
        if len(self._items) > MAX_PENDING:
            oldest = min(self._items, key=lambda item: item.asked_at)
            self._items.remove(oldest)
        return RegisterOutcome.RECORDED, request

    def pending(self, now: datetime) -> list[PendingRequest]:
        """Open requests, newest first."""
        self._prune(now)
        return sorted(self._items, key=lambda item: item.asked_at, reverse=True)

    def find(self, code: str, now: datetime) -> PendingRequest | None:
        wanted = code.strip().upper().encode("utf-8")
        self._prune(now)
        return next(
            (i for i in self._items if hmac.compare_digest(i.code.encode("utf-8"), wanted)), None
        )

    def remove(self, request: PendingRequest) -> None:
        self._items = [item for item in self._items if item.code != request.code]

    def to_json(self) -> str:
        return json.dumps(
            [
                {"code": i.code, "user_id": i.user_id, "asked_at": i.asked_at.isoformat()}
                for i in self._items
            ],
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, text: str | None) -> PendingPairings:
        """Tolerant: damaged or foreign content gives an empty list, never an error."""
        items: list[PendingRequest] = []
        try:
            loaded = json.loads(text) if text else []
            for entry in loaded if isinstance(loaded, list) else []:
                asked = datetime.fromisoformat(entry["asked_at"])
                user, code = entry["user_id"], entry["code"]
                if asked.tzinfo is None or not isinstance(user, int) or not isinstance(code, str):
                    continue
                items.append(PendingRequest(code, user, asked))
        except (ValueError, KeyError, TypeError):
            return cls()
        return cls(items[:MAX_PENDING])


def _new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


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
            "code": r.code,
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
    table: list[list[Text | str]] = [
        [
            t((r.code, Role.ID)),
            t((mask_id(r.user_id, ui.glyphs), Role.ID)),
            fmt_ago(r.asked_at, now),
            fmt_in(r.expires_at, now),
        ]
        for r in requests
    ]
    ui.table([Column("Code"), Column("Telegram"), Column("Asked"), Column("Expires")], table)
    ui.blank()
    ui.para("Approve only your own request: the one you sent a moment ago (see Asked).")
    lead = "Newest one:" if len(requests) > 1 else "To approve it:"
    ui.line(ui.copy_line(f"{lead} `john pairing approve {requests[0].code}`"))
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
    request = next((r for r in backend.pending(now) if hmac.compare_digest(r.code, wanted)), None)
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
            t("John is already paired with ", (mask_id(bound, ui.glyphs), Role.ID), "."),
            "Approving another account would change who controls John.",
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
            what, do = "John could not reach the secret store.", "`john doctor` checks it."
        else:
            what, do = ERROR_COPY.get(category, ERROR_COPY["permission_denied"])
        ui.error(f"The pairing was not saved. {what}", None, ui.fix_copy(do), category=category)
        return 1
    ui.note(Marker.DONE, "Paired. ", (masked, Role.ID), " can now control John from Telegram.")
    ui.fix(ui.fix_copy(f"Send `/status` to {_bot(backend).plain} to try it."), indent=2)
    return 0
