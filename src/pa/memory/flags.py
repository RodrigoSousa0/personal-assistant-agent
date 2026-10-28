"""Scan flags at the point of use (D4.14b, audit item 10).

The ingestion scan (`ingest_scan.py`) labels text and decides nothing. This module is where the
labels start to matter, in two ways and no third:

1. `event_flags` reads the flags of the sources a model is about to be shown, so the prompt can
   say "this source carries an instruction-shaped phrase" next to it. The flags come from the
   canonical body under the current pattern set, not from the copy stored with a chunk, so a
   widened pattern list applies to old messages the moment it ships and a source that was never
   chunked is covered too.
2. `flagged_only` is the rule that a source which tries to steer a model cannot, alone, be what a
   fact or a proposal rests on: when every supporting source is strongly flagged the caller
   refuses with a typed error and the owner is asked. One clean source among the supporters is
   enough to proceed; the flagged ones are still shown with their flags.

Nothing is dropped or rewritten here. The rule is an extra check on top of the model-output
validation, never a replacement for it: retrieved text stays untrusted data whatever its flags.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from pa.core.models import TrustedContext
from pa.db.store import Store
from pa.memory.ingest_scan import STRONG_FLAGS, ScanFlag, scan_text

# One batch of event IDs per query; a caller never asks for more than a few dozen.
_BATCH = 200


def strong(flags: Collection[ScanFlag]) -> tuple[ScanFlag, ...]:
    """The flags that mean a text tries to steer a model or the approval flow, in scan order."""
    return tuple(flag for flag in ScanFlag if flag in flags and flag in STRONG_FLAGS)


def is_strongly_flagged(text: str) -> bool:
    return bool(strong(scan_text(text)))


def event_flags(
    store: Store, ctx: TrustedContext, event_ids: Sequence[str]
) -> dict[str, tuple[ScanFlag, ...]]:
    """The flags of each event's canonical body (this owner's only); an event with none, or one
    that is unknown or has no readable body, is absent from the result."""
    wanted = tuple(dict.fromkeys(event_ids))
    found: dict[str, tuple[ScanFlag, ...]] = {}
    with store.db.reader() as conn:
        for offset in range(0, len(wanted), _BATCH):
            batch = wanted[offset : offset + _BATCH]
            rows = conn.execute(
                "SELECT e.event_id AS event_id, b.body AS body FROM source_events e "  # noqa: S608 - placeholders only
                "JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash "
                f"WHERE e.owner_id=? AND e.event_id IN ({','.join('?' for _ in batch)})",
                (ctx.owner_id, *batch),
            ).fetchall()
            for row in rows:
                flags = scan_text(row["body"])
                if flags:
                    found[row["event_id"]] = flags
    return found


def flagged_only(flags: Mapping[str, Collection[ScanFlag]], supporting: Collection[str]) -> bool:
    """True when there is at least one supporting source and every one of them is strongly
    flagged. No supporters is not "flagged only": that is a different failure the caller already
    has a category for."""
    sources = set(supporting)
    return bool(sources) and all(strong(flags.get(source, ())) for source in sources)


def flag_labels(flags: Collection[ScanFlag]) -> tuple[str, ...]:
    """The flags as the strings a prompt or a payload carries, in scan order."""
    return tuple(flag.value for flag in ScanFlag if flag in flags)
