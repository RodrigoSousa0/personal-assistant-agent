"""The owner's profile and notes as the pinned text of a travel preparation (D6.8).

Kept apart from `pa.agents.handoff` on purpose: the evaluation reaches the hand-off builder, and
the owner's notes are a chat-agent module the evaluation must not reach (AD-30). The application
wires this source into `PrepareDeps`; the evaluation runs without it.
"""

from __future__ import annotations

from pa.agents.handoff import ProfileSource
from pa.core.canonical import content_hash as hash_content
from pa.core.models import FrozenProfile, TrustedChannel, TrustedContext, issue_trusted_context
from pa.memory.notes import OwnerNotes

__all__ = ["owner_notes_source"]

OWNER_NOTES_BUDGET_TOKENS = 160  # of the specialist's 3 KB read; the first thing trimmed
OWNER_NOTES_MAX_CHARS = 400


def owner_notes_source(notes: OwnerNotes) -> ProfileSource:
    """The owner's profile and notes, rendered as whole entries within a small budget, as a pinned
    `FrozenProfile`. None while there is nothing to show or the text would not fit.

    The worker that prepares a task is not an owner channel, but the notes are the owner's own
    text and this is a read for the owner's own assistant, so the read is made under the CLI
    channel of the same owner and mode, as the owner-alias confirmation is."""

    def source(ctx: TrustedContext) -> FrozenProfile | None:
        reader = issue_trusted_context(ctx.owner_id, TrustedChannel.CLI, ctx.mode)
        rendered = notes.render_notes(reader, OWNER_NOTES_BUDGET_TOKENS)
        text = rendered.text
        if (
            not (rendered.shown_profile or rendered.shown_notes)
            or len(text) > OWNER_NOTES_MAX_CHARS
        ):
            return None
        return FrozenProfile(
            owner_id=ctx.owner_id, revision="notes", content=text, content_hash=hash_content(text)
        )

    return source
