"""The pending pairing requests of the bot: a pure value, shared by the bot and the screens.

The bot answers an account that opens it with a short code and records a pending request; the
owner approves it on the computer that holds the data (`john pairing approve <code>`). The rules
live here and nothing else, so `pa.channel.telegram` (the bot side) and `pa.cli.pairing` (the
screens) can both import them without importing each other:

- only a private chat is recorded (a group gets `GROUP_REPLY` and nothing appears in the list);
- a request expires after 1 hour; at most 3 are kept and the fourth drops the oldest;
- one pending request per account, so asking twice does not fill the list;
- recording is not approving. A third party writing "approved" or knowing a code gains nothing:
  only the local `approve` binds an account.

The code alphabet and the 1 hour, 3 pending limits follow Hermes `gateway/pairing.py`
(NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697, MIT, see
docs/upstream-reuse.md): 32 characters without 0/O/1/I.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

__all__ = [
    "CODE_ALPHABET",
    "CODE_LENGTH",
    "GROUP_REPLY",
    "MAX_PENDING",
    "PENDING_TTL",
    "PendingPairings",
    "PendingRequest",
    "RegisterOutcome",
    "request_reply",
]

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # pragma: allowlist secret  (no 0, O, 1, I)
CODE_LENGTH = 6
PENDING_TTL = timedelta(hours=1)
MAX_PENDING = 3
GROUP_REPLY = "Pairing works only in a private chat with me."


def request_reply(code: str) -> str:
    """What the bot answers to an account that asks. The code is useful only on the computer that
    runs John AI, and expires in an hour."""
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
