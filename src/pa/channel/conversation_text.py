"""The fixed replies of `/new` and `/forget chat` (D4.17c, AD-30 section 2).

They answer an exact slash command, so they are code-written and never depend on what the owner
wrote. They are English: the code fallback catalog of AD-30 covers a failed model turn, and these
three commands never reach a model.
"""

from __future__ import annotations

NEW_TEXT = "Started a new conversation. I still remember what you told me before."
FORGET_ASK_TEXT = (
    "This erases everything I stored from our chat: your messages, my replies, what you told "
    "me about yourself and the profile built from it. Send /forget chat confirm to do it."
)
FORGOT_TEXT = "Done. Our conversation, what you told me about yourself and the profile are erased."
# `/new` and `/forget chat` where no conversation is kept (no paired chat yet): say there is
# nothing to do, not that questions cannot be answered.
NO_CHAT_NEW_TEXT = "Nothing to reset yet."
NO_CHAT_FORGET_TEXT = "Nothing to erase yet. John AI has no conversation with you."


def no_conversation(action: str) -> str:
    """The reply to `/new` or `/forget chat [confirm]` when there is no conversation to act on."""
    return NO_CHAT_NEW_TEXT if action == "new" else NO_CHAT_FORGET_TEXT


__all__ = [
    "FORGET_ASK_TEXT",
    "FORGOT_TEXT",
    "NEW_TEXT",
    "NO_CHAT_FORGET_TEXT",
    "NO_CHAT_NEW_TEXT",
    "no_conversation",
]
