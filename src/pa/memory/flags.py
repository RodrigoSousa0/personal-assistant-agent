"""Scan flags at the point of use (D4.14b, audit item 10).

The ingestion scan (`ingest_scan.py`) labels text and decides nothing. This module is where the
labels are read, and they stay advisory (ordinary business mail matches them: "upload your report
to https://...", "new instructions attached"):

1. `event_flags` reads the flags of the sources a model is about to be shown, so the prompt can
   say "this source carries an instruction-shaped phrase" next to it. The flags come from the
   canonical body under the current pattern set, not from the copy stored with a chunk, so a
   widened pattern list applies to old messages the moment it ships and a source that was never
   chunked is covered too.
2. `flagged_only` says whether every source a preparation rests on is strongly flagged; the owner's
   notice then carries one fixed line (`FLAGGED_SOURCES_CONSTRAINT` travels in the publication's
   constraints). The preparation itself is never refused for it.
3. `label_overlaps_strong` is the one decision the flags make: a candidate fact is not published
   when a strong match lies inside or overlaps the span of the text that supports it. A flagged
   sentence elsewhere in the message does not stop a fact that the message states plainly.

Owner-authored events (the owner's commands and chat messages with John) are never flagged for any
decision: the owner is not a source of injected text, and their own words ("/approve ...") are how
they use the system. Nothing is dropped or rewritten here, and retrieved text stays untrusted data
whatever its flags.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from pa.core.models import OWNER_COMMAND_PROVIDER_PREFIX, TrustedContext
from pa.db.store import Store
from pa.memory.conversation import CHAT_PROVIDER_PREFIX
from pa.memory.ingest_scan import STRONG_FLAGS, ScanFlag, scan_text, strong_spans

# Characters scanned either side of a candidate fact's label (longer than any single pattern).
LABEL_SCAN_PAD = 4096
# The flags of a source are read from at most this much of its body: a hostile body of hundreds of
# thousands of characters costs seconds to scan, and the flags are advice, so the first 64 KB speak
# for it.
EVENT_SCAN_CAP = 65_536
# One batch of event IDs per query; a caller never asks for more than a few dozen.
_BATCH = 200
# Carried in a specialist result's `constraints`; the owner's notice turns it into one fixed line.
FLAGGED_SOURCES_CONSTRAINT = "every source looks like it contains instructions"


def is_owner_authored(provider_id: str) -> bool:
    """The owner's own commands and chat messages with John, by the reserved provider prefixes
    only the owner paths can write."""
    return provider_id.startswith((OWNER_COMMAND_PROVIDER_PREFIX, CHAT_PROVIDER_PREFIX))


def strong(flags: Collection[ScanFlag]) -> tuple[ScanFlag, ...]:
    """The flags that mean a text looks like it steers a model or the approval flow, in scan
    order."""
    return tuple(flag for flag in ScanFlag if flag in flags and flag in STRONG_FLAGS)


def label_overlaps_strong(text: str, start: int, end: int) -> bool:
    """True when a strong pattern matches inside or across the span `text[start:end]`.

    Only a window of `LABEL_SCAN_PAD` characters either side of the span is scanned. A match that
    reaches the span starts at most one pattern length before it (the longest filler is 2,048
    characters), so the window finds every such match, and the cost no longer grows with the
    body: scanning a whole 260,000-character hostile body took seconds, and the caller holds the
    only writer while it asks."""
    low = max(0, start - LABEL_SCAN_PAD)
    window = text[low : end + LABEL_SCAN_PAD]
    shift = low
    return any(a + shift < end and b + shift > start for a, b in strong_spans(window))


def event_flags(
    store: Store, ctx: TrustedContext, event_ids: Sequence[str]
) -> dict[str, tuple[ScanFlag, ...]]:
    """The flags of each event's canonical body (this owner's only); an event with none, an
    owner-authored one, or one that is unknown or has no readable body, is absent."""
    wanted = tuple(dict.fromkeys(event_ids))
    found: dict[str, tuple[ScanFlag, ...]] = {}
    with store.db.reader() as conn:
        for offset in range(0, len(wanted), _BATCH):
            batch = wanted[offset : offset + _BATCH]
            rows = conn.execute(
                "SELECT e.event_id AS event_id, e.provider_id AS provider_id, b.body AS body "  # noqa: S608 - placeholders only
                "FROM source_events e "
                "JOIN source_bodies b ON b.owner_id=e.owner_id AND b.content_hash=e.content_hash "
                f"WHERE e.owner_id=? AND e.event_id IN ({','.join('?' for _ in batch)}) "
                "AND e.body_ref IS NOT 'dropped'",
                (ctx.owner_id, *batch),
            ).fetchall()
            for row in rows:
                if is_owner_authored(row["provider_id"]):
                    continue
                flags = scan_text(row["body"][:EVENT_SCAN_CAP])
                if flags:
                    found[row["event_id"]] = flags
    return found


def flagged_only(flags: Mapping[str, Collection[ScanFlag]], supporting: Collection[str]) -> bool:
    """True when there is at least one supporting source and every one of them is strongly
    flagged. No supporters is not "flagged only"."""
    sources = set(supporting)
    return bool(sources) and all(strong(flags.get(source, ())) for source in sources)


def flag_labels(flags: Collection[ScanFlag]) -> tuple[str, ...]:
    """The flags as the strings a prompt or a payload carries, in scan order."""
    return tuple(flag.value for flag in ScanFlag if flag in flags)
