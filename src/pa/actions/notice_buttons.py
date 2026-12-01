"""Buttons on an owner notice: the optional, code-built `buttons` argument of `notify_owner`.

A notice may carry up to three inline buttons (Telegram) or option lines (CLI). Each is a kind
from a closed list and an opaque `token_id` that code issues. The token is the button's
`callback_data`, so it stays within Telegram's 64 bytes (a 40-character limit leaves room for a
kind prefix), and it never carries a hash, a payload or a task ID: what a tap means is looked up
from the stored notice, not read from the button.

`ArgumentValue` has no list type, so the argument is canonical JSON text (sorted keys, compact).
It is part of the payload, therefore of the payload hash. A payload with no buttons is byte for
byte what it was before this module existed, so no stored hash changes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from pa.core.models import ActionPayload, CapabilityId
from pa.core.results import ErrorCategory, PaError

MAX_BUTTONS = (
    6  # the `/tools` hub has one button per page (D11.7a); every other notice has 3 or fewer
)
MAX_TOKEN_CHARS = 40
# Letters, digits, underscore and dash. No ":" and no "." means no "sha256:..." form can pass.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,40}")
BUTTONS_ARGUMENT = "buttons"
# The template of the notice that carries a confirm and a cancel button. Its text is a preview of
# a pending change (an event title), so it is redacted when the confirmation ends
# (`ActionService.redact_confirmation_notice`).
CONFIRMATION_TEMPLATE = "confirmation_request"


class ButtonKind(StrEnum):
    DONE = "done"
    LATER = "later"
    WHY = "why"
    CONFIRM = "confirm"
    CANCEL = "cancel"
    # The owner's decision on an invited task (D4.17a): the buttons of an invitation notice,
    # wired to the same accept and dismiss service as `/accept` and `/dismiss`.
    ACCEPT = "accept"
    DISMISS = "dismiss"
    # The `/tools` hub (D11.7a): a tap shows that page, as if the owner had typed its command.
    PAGE_SOURCES = "page_sources"
    PAGE_SKILLS = "page_skills"
    PAGE_SITES = "page_sites"
    PAGE_WEB = "page_web"
    PAGE_MCP = "page_mcp"
    PAGE_SETTINGS = "page_settings"
    # A source disconnect (D11.7b): the token is the one-use code of the pending request.
    SOURCE_YES = "source_yes"
    SOURCE_NO = "source_no"
    # The Undo of a skill John AI learned by itself (AD-33): the token is the one-use code.
    SKILL_UNDO = "skill_undo"
    # Switching on a tested workflow John AI drafted (AD-33 part 2): both buttons carry the
    # one-use code of the offer, with a different prefix each.
    WF_ON = "wf_on"
    WF_NO = "wf_no"
    # A task or note change asked for in a turn that read other people's text (D4.20): both
    # buttons carry the one-use code of the held edit, with a different prefix each.
    EDIT_YES = "edit_yes"
    EDIT_NO = "edit_no"


@dataclass(frozen=True, slots=True)
class NoticeButton:
    kind: ButtonKind
    token_id: str

    def __post_init__(self) -> None:
        if _TOKEN.fullmatch(self.token_id) is None:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "a button token is 1-40 letters, digits, underscores or dashes",
            )


_TOKEN_DOMAIN = b"pa-notice-button-token-v1"


def new_button_token(owner_id: str, intent_key: str, kind: ButtonKind) -> str:
    """The token of the `kind` button of the notice for `intent_key`, the same every time.

    A hash of the owner, the intent and the kind (each length-prefixed so no choice of values can
    shift a boundary), 32 characters of URL-safe base64. Deterministic on purpose: proposing the
    same notice again builds the same payload, so it has the same payload hash and links to the
    stored action instead of making a second one. It reveals nothing a tap could use: what a tap
    does is looked up from the stored notice, and only the owner's own chat can press a button.
    It comes from a different input than any payload hash, so it is no prefix of one. A `confirm`
    button never uses it: its token is the random one that `issue_confirmation` returns."""
    if kind is ButtonKind.CONFIRM:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "a confirm button carries the issued confirmation token"
        )
    digest = hashlib.sha256()
    for part in (_TOKEN_DOMAIN, owner_id.encode(), intent_key.encode(), kind.value.encode()):
        digest.update(len(part).to_bytes(8, "big") + part)
    return base64.urlsafe_b64encode(digest.digest()[:24]).decode("ascii")


def encode_buttons(buttons: Sequence[NoticeButton]) -> str:
    """The canonical text of a button list; `invalid_input` for an empty, long or repeated one."""
    if not 1 <= len(buttons) <= MAX_BUTTONS:
        raise PaError(ErrorCategory.INVALID_INPUT, f"a notice has 1-{MAX_BUTTONS} buttons")
    if len({b.token_id for b in buttons}) != len(buttons):
        raise PaError(ErrorCategory.INVALID_INPUT, "each button has its own token")
    return json.dumps(
        [{"kind": b.kind.value, "token_id": b.token_id} for b in buttons],
        sort_keys=True,
        separators=(",", ":"),
    )


def parse_buttons(text: str) -> tuple[NoticeButton, ...]:
    """Read the `buttons` argument back. Only the exact spelling `encode_buttons` writes is
    accepted, so what is hashed, stored and shown is one string."""
    try:
        raw = json.loads(text)
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_BUTTONS:
            raise ValueError
        found: list[NoticeButton] = []
        for item in raw:
            if not isinstance(item, dict) or set(item) != {"kind", "token_id"}:
                raise ValueError
            found.append(NoticeButton(ButtonKind(item["kind"]), str(item["token_id"])))
        buttons = tuple(found)
        if encode_buttons(buttons) != text:
            raise ValueError
    except PaError:
        raise
    except (ValueError, TypeError):
        raise PaError(
            ErrorCategory.INVALID_INPUT, "the notice buttons are not well formed"
        ) from None
    return buttons


def buttons_of(payload: ActionPayload) -> tuple[NoticeButton, ...]:
    """The buttons of a notice, or none. Raises `invalid_input` for a malformed argument."""
    value = payload.arguments.get(BUTTONS_ARGUMENT)
    if value is None:
        return ()
    if not isinstance(value, str):
        raise PaError(ErrorCategory.INVALID_INPUT, "the notice buttons are not well formed")
    return parse_buttons(value)


def with_buttons(payload: ActionPayload, buttons: Sequence[NoticeButton]) -> ActionPayload:
    """A copy of an owner notice that carries `buttons`. Code calls this; a model never does."""
    if payload.capability is not CapabilityId.NOTIFY_OWNER:
        raise PaError(ErrorCategory.INVALID_INPUT, "only an owner notice carries buttons")
    return payload.model_copy(
        update={"arguments": {**payload.arguments, BUTTONS_ARGUMENT: encode_buttons(buttons)}}
    )
