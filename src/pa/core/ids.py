"""Identifier types. Contract v1, pending Andrei's review.

IDs are opaque prefixed strings. The prefix only helps a human reading logs; code never
parses it. Responsibility IDs come from `create_or_link_obligation` alone (plan section 7),
not from a message hash.
"""

from __future__ import annotations

import uuid
from typing import NewType

OwnerId = NewType("OwnerId", str)
ConnectionId = NewType("ConnectionId", str)
EventId = NewType("EventId", str)
JobId = NewType("JobId", str)
ObligationId = NewType("ObligationId", str)
EpisodeId = NewType("EpisodeId", str)
RunId = NewType("RunId", str)
ActionId = NewType("ActionId", str)
EntityId = NewType("EntityId", str)
FactId = NewType("FactId", str)
BatchId = NewType("BatchId", str)
StepId = NewType("StepId", str)


def new_id(prefix: str) -> str:
    """A fresh random ID such as `evt_3f2a...`; wrap it in the matching NewType."""
    if not prefix.isalnum() or not prefix.islower():
        raise ValueError(f"ID prefix must be lowercase letters or digits: {prefix!r}")
    return f"{prefix}_{uuid.uuid4().hex}"
