"""The four synthetic chats of the local digest test, built through real windowing (D4.17g).

The 7 Nov laptop run got eight windows of one message each: the lines were one minute apart and
the window's quiet limit is one minute, so each line closed the window before it. The second line
of every chat was also not marked as the owner's. Both mistakes sat in the fixture, and the
offline test beside it (`test_digest_chat_fixture.py`) now fails if either comes back."""

from __future__ import annotations

from datetime import timedelta

from tests.integration.memory_support import T0, MemWorld

__all__ = ["CHATS", "OWNER_HANDLE", "build_digest_chats"]

OWNER_HANDLE = "handle_owner"

# Each chat is a contact's line, then the owner's reply.
CHATS = {
    "pt": [
        "Vens cá a casa no Natal? A Ana, a tua irmã, também vem.",
        "Sim, depois dos exames. Vejo voos amanhã.",
    ],
    "en": [
        "Dinner with Mark from work on Friday at 7pm at the Italian place?",
        "Great, I'll book it. I'm allergic to nuts, remember.",
    ],
    "nl": [
        "Zullen we zaterdag naar oma gaan? Ze woont in Gent.",
        "Ja, ik neem de trein van 10 uur.",
    ],
    "fr": [
        "Tu viens au mariage de Camille en juin ? Elle est ma cousine.",
        "Oui, je préfère les vols directs.",
    ],
}
# Well inside the window's 60 s quiet limit; chats are hours apart, so they never mix.
LINE_GAP = timedelta(seconds=20)


def build_digest_chats(world: MemWorld) -> None:
    """Store every chat as its own resource, the owner's reply marked by the owner handle."""
    for number, lines in enumerate(CHATS.values()):
        for offset, text in enumerate(lines):
            event = world.message(
                text, at=T0 + timedelta(hours=number) + offset * LINE_GAP, key=f"c{number}m{offset}"
            )
            with world.store.writer.transaction() as conn:
                conn.execute(
                    "UPDATE source_events SET resource_id = ?, author_handle = ?"
                    " WHERE event_id = ?",
                    (
                        f"chat_local_{number}",
                        OWNER_HANDLE if offset == len(lines) - 1 else None,
                        event,
                    ),
                )
