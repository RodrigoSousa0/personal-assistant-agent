"""The identities of the events a flight preparation stages (D5.6f, D6.8).

A preparation stores the typed search and the read it made as two source events of the task's own
connection. Their IDs come from the owner, the obligation and its revision alone, so a replay finds
them again, and so erasure can find them from the obligation without a link table: erasing a
message erases the obligations' derivatives, and these events are such a derivative (the search
holds the destination a message named, the read what a site showed for it).
"""

from __future__ import annotations

from pa.core.canonical import stable_key
from pa.core.ids import EventId, OwnerId

__all__ = ["research_event_ids"]


def research_event_ids(
    owner_id: OwnerId | str, obligation_id: str, revision: int
) -> tuple[str, EventId, EventId]:
    """`(key, search event ID, read event ID)` of one obligation revision."""
    digest = stable_key("research", owner_id, obligation_id, revision)
    key = digest.removeprefix("sha256:")[:32]
    return key, EventId(f"evt_research_search_{key}"), EventId(f"evt_research_read_{key}")
