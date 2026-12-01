"""The fixed replies of `/new` and `/forget chat` (D4.17c, AD-30 section 2).

They answer an exact slash command, so they are code-written and never depend on what the owner
wrote. They are English: the code fallback catalog of AD-30 covers a failed model turn, and these
commands never reach a model. The text of `/forget chat` and its confirm is `pa.ops.forget_preview`
(counts and what was read back); only the "nothing to do" sentences live here.
"""

from __future__ import annotations

NEW_TEXT = "Started a new conversation. I still remember what you told me before."
# `/new` and `/forget chat` where no conversation is kept (no paired chat yet): say there is
# nothing to do, not that questions cannot be answered.
NO_CHAT_NEW_TEXT = "Nothing to reset yet."
NO_CHAT_FORGET_TEXT = "Nothing to erase yet. John AI has no conversation with you."


# `/stop` (AD-38 H3): the same two words in every interface.
STOPPING_TEXT = "Stopping: John AI ends this answer before its next step."
NOTHING_RUNNING_TEXT = "Nothing is running."


def no_conversation(action: str) -> str:
    """The reply to `/new`, `/forget chat [confirm]` or `/stop` when there is no conversation to
    act on."""
    if action == "stop":
        return NOTHING_RUNNING_TEXT
    return NO_CHAT_NEW_TEXT if action == "new" else NO_CHAT_FORGET_TEXT


__all__ = [
    "NEW_TEXT",
    "NOTHING_RUNNING_TEXT",
    "NO_CHAT_FORGET_TEXT",
    "NO_CHAT_NEW_TEXT",
    "STOPPING_TEXT",
    "no_conversation",
]
