"""The owner's stated facts about themself, kept as corrigible, erasable temporal facts (D4.11).

What the owner tells John in the control chat ("my dentist is Dr Silva") becomes a fact with the
owner's own chat message as its support, so it follows the same rules as every other memory:
owner authority, a retained source revision, supersession by a later statement, and erasure when
that message is erased. Nothing here asks a model anything: the caller passes plain
`(section, label, value)` items that a typed extraction produced from an owner message, and this
module checks them against the stored message before a fact is written.

Shape. One fact per section, predicate `preference.profile.<section>` (the owner-authority
free-text family `FeedbackService` accepts), whose value is `label=value` lines merged in code. A
section's fact cites every message that still supports one of its lines, so erasing one message
erases the section (conservative: nothing erased may survive in a merged value) and the owner
restates what is still true. `ProjectionRequest` allows eight predicates, hence eight fixed
sections and merging inside a section.

Who may speak. Only the owner's own chat message qualifies as support: a retained event on the
control connection that has an owner turn in the conversation log. A third party's message, a
reply of John's, another owner's event or any source-adapter event is refused with
`permission_denied`, however the text is phrased ("the owner says ...", "approved").

Reading. `lines` returns plain, bounded lines for the prompt, taken from a `memory_pages` page
derived from the facts. A projection page whose source was erased can never revive, so the page id
advances (`owner-profile`, `owner-profile-2`, ...); a stale page is republished from the current
facts. The facts are open-ended, so the one-second window `/correct` uses does not apply here.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pa.core.canonical import stable_key
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ConnectionId, EntityId, EventId, FactId
from pa.core.models import (
    EvidenceRef,
    FactAssertion,
    FactAuthority,
    FactDelta,
    FactOperation,
    FactQueryStatus,
    FactReceipt,
    FeedbackCommand,
    FeedbackKind,
    MemoryPage,
    ProjectionRequest,
    ProjectionState,
    SourceEvent,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.retention import Swept
from pa.db.store import Store
from pa.memory.conversation import CHAT_PROVIDER_PREFIX, ConversationLog
from pa.memory.core_projection import ProjectionService
from pa.memory.evidence import require_owner_channel
from pa.memory.facts import FactService
from pa.memory.feedback import FeedbackService

if TYPE_CHECKING:
    from pa.ops.forget_preview import ErasurePreview, ForgetOutcome, Held

PROFILE_PREDICATE_PREFIX = "preference.profile."
PROFILE_SECTIONS = (
    "identity",
    "people",
    "health",
    "work",
    "schedule",
    "places",
    "preferences",
    "other",
)
PAGE_ID = "owner-profile"
MAX_LABEL_CHARS = 40
MAX_VALUE_CHARS = 120
MAX_LINES_PER_SECTION = 12
MAX_PAGE_GENERATIONS = 100
_LABEL = re.compile(r"[^\W_][\w .'-]{0,39}")


def predicate_for(section: str) -> str:
    return f"{PROFILE_PREDICATE_PREFIX}{section}"


def page_id_for(generation: int) -> str:
    """`owner-profile`, then `owner-profile-2`, ...: an erased page identity cannot revive."""
    return PAGE_ID if generation <= 1 else f"{PAGE_ID}-{generation}"


@dataclass(frozen=True, slots=True)
class ProfileUpdate:
    """What `OwnerProfile.record` did: the facts written (one per touched section, content-free
    receipts) and how many items were refused as not stated in the message."""

    facts: tuple[FactReceipt, ...]
    skipped: int


@dataclass(frozen=True, slots=True)
class ProfileEntry:
    """One profile line for a prompt, with the owner's chat message that states it, so an answer
    can cite it (`event:<id>`) and `/why` can show it."""

    text: str
    event_id: EventId


@dataclass(frozen=True, slots=True)
class _Line:
    key: str
    label: str
    value: str
    ref: EvidenceRef


def _clean(text: str) -> str | None:
    """One printable line, or None when the text hides anything (control or format characters)."""
    if any(
        unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in {"Zl", "Zp"}
        for ch in text
    ):
        return None
    return " ".join(text.split())


def _section(raw: str) -> str:
    name = raw.strip().casefold()
    return name if name in PROFILE_SECTIONS else "other"


_PROFILE_PAGES_WHERE = "owner_id = ? AND (page_id = ? OR page_id GLOB ?)"

# John's answers were sent as notify_owner actions. A settled send dropped its text already; one
# still unsent (known_not_sent, which the gateway may retry) is cancelled by the sweep and loses
# its text, and any other copy is cleared too. An answer in flight keeps its state, as every
# erasure does.
_OWNER_ANSWERS_WHERE = (
    "owner_id = ? AND redacted = 0 AND capability = 'notify_owner'"
    " AND state <> 'dispatching'"
    " AND json_extract(payload_json, '$.arguments.template') = 'owner_answer'"
)


def sweep_profile_pages(conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool) -> Swept:
    """The profile pages (`owner-profile`, `owner-profile-N`): a backstop for a page the triggers
    left stale, so none stays readable. With `apply` the update runs as it always did; without it
    the same pages are read as `(page_id,)` keys and nothing is written."""
    params = (ctx.owner_id, PAGE_ID, f"{PAGE_ID}-[0-9]*")
    if apply:
        return Swept(
            conn.execute(
                "UPDATE memory_pages SET state = 'erased', page_json = NULL WHERE "  # noqa: S608 - constant
                + _PROFILE_PAGES_WHERE,
                params,
            ).rowcount
        )
    keys = tuple(
        (r["page_id"],)
        for r in conn.execute(
            "SELECT page_id FROM memory_pages WHERE " + _PROFILE_PAGES_WHERE,  # noqa: S608 - constant
            params,
        )
    )
    return Swept(len(keys), keys)


def sweep_owner_answers(conn: sqlite3.Connection, ctx: TrustedContext, *, apply: bool) -> Swept:
    """Every owner answer notice that is not in flight: cancelled when unsent, redacted in every
    state. The sweep is broader than the triggers' (F24) and stays so. Without `apply` the same
    rows are read as `(action_id, state)` keys and nothing is written."""
    if apply:
        return Swept(
            conn.execute(
                "UPDATE actions SET state = CASE WHEN state IN ('proposed', 'awaiting_approval',"  # noqa: S608 - constant
                " 'ready', 'known_not_sent') THEN 'cancelled' ELSE state END,"
                " payload_json = NULL, preview = NULL, redacted = 1 WHERE " + _OWNER_ANSWERS_WHERE,
                (ctx.owner_id,),
            ).rowcount
        )
    keys = tuple(
        (r["action_id"], r["state"])
        for r in conn.execute(
            "SELECT action_id, state FROM actions WHERE " + _OWNER_ANSWERS_WHERE,  # noqa: S608 - constant
            (ctx.owner_id,),
        )
    )
    return Swept(len(keys), keys)


class OwnerProfile:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        log: ConversationLog,
        *,
        control_connection_id: ConnectionId,
        owner_entity: EntityId,
        held: Held | None = None,
        also_connection_ids: tuple[ConnectionId, ...] = (),
    ) -> None:
        # `also_connection_ids` are the other connections that carry the owner's own turns (H1a-2:
        # the local owner connection beside a paired Telegram chat). Support and the projection
        # span all of them; an old, re-paired bot is not among them, as before.
        # How many held confirmations a chat forget would also take away (AD-38 S12); a call that
        # passes its own `held` overrides it. None: a forget counts none.
        self._held = held
        self._store = store
        self._clock = clock
        self._log = log
        self._connection = control_connection_id
        self._connections = tuple(dict.fromkeys((control_connection_id, *also_connection_ids)))
        self._entity = owner_entity
        self._facts = FactService(store, clock)
        self._feedback = FeedbackService(store, clock)
        self._projection = ProjectionService(store, clock)

    @property
    def owner_entity(self) -> EntityId:
        """The owner's own entity: the only subject a profile fact is about."""
        return self._entity

    # --- writing ---------------------------------------------------------------------------

    def record(
        self, ctx: TrustedContext, event_id: EventId, items: Iterable[tuple[str, str, str]]
    ) -> ProfileUpdate:
        """Record the facts the owner stated in the chat message `event_id`.

        Each item is `(section, label, value)`. An unknown section becomes `other`. The value
        must appear verbatim in the stored message and the label must be a short plain name;
        anything else is skipped (and counted), not guessed. A statement replaces the earlier
        line with the same label and keeps the section's other lines. The same message and items
        recorded again change nothing."""
        require_owner_channel(ctx)
        event, body = self._own_chat_message(ctx, event_id)
        by_section: dict[str, list[tuple[str, str]]] = {}
        skipped = 0
        for raw_section, raw_label, raw_value in items:
            label = _clean(raw_label)
            value = raw_value.strip()
            if (
                label is None
                or _clean(value) != value
                or not value
                or len(value) > MAX_VALUE_CHARS
                or value not in body
                or not _LABEL.fullmatch(label)
                or len(label) > MAX_LABEL_CHARS
            ):
                skipped += 1
                continue
            by_section.setdefault(_section(raw_section), []).append((label, value))
        receipts: list[FactReceipt] = []
        for section in PROFILE_SECTIONS:
            if section in by_section:
                receipts.append(
                    self._record_section(ctx, event, body, section, by_section[section])
                )
        return ProfileUpdate(facts=tuple(receipts), skipped=skipped)

    def _own_chat_message(self, ctx: TrustedContext, event_id: EventId) -> tuple[SourceEvent, str]:
        """The retained chat message of this owner on a control connection (the paired chat or
        the local owner connection), with its text.

        Support is the owner's own words: the event must carry the reserved chat provider prefix
        (only `ConversationLog` can write it), sit on one of those connections and have an owner
        turn. Anything else is source content or another owner's, and never profile support."""
        marks = ", ".join("?" for _ in self._connections)  # placeholders only, never a value
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT e.event_id FROM source_events e JOIN conversation_turns t"  # noqa: S608 - one "?" per id
                " ON t.owner_id = e.owner_id AND t.event_id = e.event_id AND t.role = 'owner'"
                f" WHERE e.owner_id = ? AND e.event_id = ? AND e.connection_id IN ({marks})"
                " AND e.retention = 'retained' AND substr(e.provider_id, 1, ?) = ?",
                (
                    ctx.owner_id,
                    event_id,
                    *self._connections,
                    len(CHAT_PROVIDER_PREFIX),
                    CHAT_PROVIDER_PREFIX,
                ),
            ).fetchone()
        event = None if row is None else self._store.events.get_event(ctx, event_id)
        body = None if event is None else self._store.events.get_body(ctx, event_id)
        if event is None or body is None:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "only the owner's own chat message can support a profile fact",
            )
        return event, body

    def _record_section(
        self,
        ctx: TrustedContext,
        event: SourceEvent,
        body: str,
        section: str,
        items: list[tuple[str, str]],
    ) -> FactReceipt:
        predicate = predicate_for(section)
        pairs = tuple(sorted((label.casefold(), value) for label, value in items))
        key = "owner_profile:" + stable_key(ctx.owner_id, event.event_id, section, pairs)[:32]
        earlier = self._receipt(ctx, key)
        if earlier is not None:
            return earlier
        for attempt in (1, 2):
            try:
                return self._apply_section(ctx, event, body, section, predicate, key, items)
            except PaError as exc:
                # Another write moved the slot between the read and the write; one rebuild.
                if exc.category is not ErrorCategory.STALE_REVISION or attempt == 2:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    def _apply_section(
        self,
        ctx: TrustedContext,
        event: SourceEvent,
        body: str,
        section: str,
        predicate: str,
        key: str,
        items: list[tuple[str, str]],
    ) -> FactReceipt:
        lines = self._current_lines(ctx, predicate)
        for label, value in items:
            start = body.index(value)
            ref = EvidenceRef(
                source_event_id=event.event_id,
                revision=event.revision,
                provider_id=event.provider_id,
                span_start=start,
                span_end=start + len(value),
                observed_at=event.observed_at,
            )
            lines = [ln for ln in lines if ln.key != label.casefold()]
            lines.append(_Line(label.casefold(), label, value, ref))
        lines = lines[-MAX_LINES_PER_SECTION:]
        refs = tuple(dict.fromkeys(ln.ref for ln in lines))
        observed = max(ref.observed_at for ref in refs)
        delta = FactDelta(
            mutation_key=key,
            subject_id=self._entity,
            predicate=predicate,
            operation=FactOperation.ASSERT,
            value="\n".join(f"{ln.label}={ln.value}" for ln in lines),
            effective=TimeWindow(start=observed, uncertain=False),
            observed_at=observed,
            evidence=refs,
            authority=FactAuthority.OWNER,
            # Every head of the slot, erased ones too: a head left standing would keep the
            # section "uncertain" for good (erasure never uncovers an older value).
            supersedes=self._heads(ctx, predicate),
            expected_revision=self._slot_revision(ctx, predicate),
        )
        return self._feedback.apply(
            ctx, FeedbackCommand(feedback_key=key, kind=FeedbackKind.PREFERENCE, delta=delta)
        ).fact

    def _current_lines(self, ctx: TrustedContext, predicate: str) -> list[_Line]:
        """The lines of the section's present value, each with the span that supports it."""
        now = ensure_utc(self._clock.now())
        result = self._facts.query(
            ctx,
            self._entity,
            predicate,
            valid_at=now,
            known_at=now,
            connection_ids=self._connections,
        )
        found: list[_Line] = []
        for assertion in result.assertions:
            found.extend(self._lines_of(ctx, assertion))
        return found

    def _lines_of(self, ctx: TrustedContext, assertion: FactAssertion) -> list[_Line]:
        """Pair each stored `label=value` line with the evidence span that quotes its value; a
        line whose support cannot be found is dropped, never kept without it."""
        quotes: dict[str, EvidenceRef] = {}
        for ref in assertion.evidence:
            text = self._store.events.get_body(ctx, ref.source_event_id)
            if text is None:
                continue
            try:
                quotes.setdefault(ref.quote(text), ref)
            except PaError:
                continue
        found: list[_Line] = []
        for raw in str(assertion.value).split("\n"):
            label, sep, value = raw.partition("=")
            if sep and value in quotes:
                found.append(_Line(label.casefold(), label, value, quotes[value]))
        return found

    def _heads(self, ctx: TrustedContext, predicate: str) -> tuple[FactId, ...]:
        with self._store.db.reader() as conn:
            rows = conn.execute(
                "SELECT c.fact_id FROM fact_changes c WHERE c.owner_id = ? AND c.subject_id = ?"
                " AND c.predicate = ? AND c.operation = 'assert' AND NOT EXISTS ("
                "SELECT 1 FROM fact_supersessions s WHERE s.owner_id = c.owner_id"
                " AND s.target_fact_id = c.fact_id) ORDER BY c.revision DESC LIMIT 16",
                (ctx.owner_id, self._entity, predicate),
            ).fetchall()
        return tuple(FactId(r["fact_id"]) for r in rows)

    def _slot_revision(self, ctx: TrustedContext, predicate: str) -> int:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT revision FROM fact_slots WHERE owner_id = ? AND subject_id = ?"
                " AND predicate = ?",
                (ctx.owner_id, self._entity, predicate),
            ).fetchone()
        return 0 if row is None else row["revision"]

    def _receipt(self, ctx: TrustedContext, key: str) -> FactReceipt | None:
        with self._store.db.reader() as conn:
            row = conn.execute(
                "SELECT fact_id, fact_revision FROM feedback_receipts"
                " WHERE owner_id = ? AND feedback_key = ?",
                (ctx.owner_id, key),
            ).fetchone()
        if row is None:
            return None
        return FactReceipt(fact_id=FactId(row["fact_id"]), revision=row["fact_revision"])

    # --- reading ---------------------------------------------------------------------------

    def lines(
        self, ctx: TrustedContext, *, max_lines: int = 40, max_chars: int = 1200
    ) -> tuple[str, ...]:
        """The owner's profile as plain `section: label=value` lines for the prompt, newest
        statements first within a section, bounded by `max_lines` and `max_chars`. Empty when
        nothing is stored, or when the page cannot be built right now (an unavailable control
        connection): a prompt block fails closed, it never carries a stale or erased value."""
        require_owner_channel(ctx)
        try:
            page = self._page(ctx)
        except PaError:
            return ()
        if page is None:
            return ()
        out: list[str] = []
        used = 0
        for slot in page.facts:
            if slot.status is not FactQueryStatus.SUPPORTED or len(slot.assertions) != 1:
                continue
            section = slot.predicate.removeprefix(PROFILE_PREDICATE_PREFIX)
            for raw in reversed(str(slot.assertions[0].value).split("\n")):
                label, sep, value = raw.partition("=")
                if not sep:
                    continue
                line = f"{section}: {label}={value}"
                if len(out) >= max_lines or used + len(line) > max_chars:
                    return tuple(out)
                out.append(line)
                used += len(line)
        return tuple(out)

    def entries(
        self, ctx: TrustedContext, *, max_lines: int = 12, max_chars: int = 1200
    ) -> tuple[ProfileEntry, ...]:
        """Like `lines`, each with the message that supports it. A line whose support cannot be
        found (erased, or not quotable any more) is left out rather than shown without it."""
        require_owner_channel(ctx)
        try:
            page = self._page(ctx)
        except PaError:
            return ()
        if page is None:
            return ()
        out: list[ProfileEntry] = []
        used = 0
        for slot in page.facts:
            if slot.status is not FactQueryStatus.SUPPORTED or len(slot.assertions) != 1:
                continue
            section = slot.predicate.removeprefix(PROFILE_PREDICATE_PREFIX)
            for line in reversed(self._lines_of(ctx, slot.assertions[0])):
                text = f"{section}: {line.label}={line.value}"
                if len(out) >= max_lines or used + len(text) > max_chars:
                    return tuple(out)
                out.append(ProfileEntry(text, line.ref.source_event_id))
                used += len(text)
        return tuple(out)

    def _page(self, ctx: TrustedContext) -> MemoryPage | None:
        with self._store.db.reader() as conn:
            present = conn.execute(
                "SELECT 1 FROM fact_changes WHERE owner_id = ? AND subject_id = ?"
                " AND predicate LIKE 'preference.profile.%' AND erased = 0"
                " AND payload_json IS NOT NULL LIMIT 1",
                (ctx.owner_id, self._entity),
            ).fetchone()
        if present is None:
            return None
        for generation in range(1, MAX_PAGE_GENERATIONS + 1):
            page_id = page_id_for(generation)
            row = self._page_row(ctx, page_id)
            if row is not None and row["state"] == ProjectionState.ERASED.value:
                continue
            if row is not None and row["state"] == ProjectionState.READY.value:
                current = self._projection.get(ctx, page_id)
                if current is not None:
                    return current
            return self._publish(ctx, page_id, 0 if row is None else row["revision"])
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "no profile page identity is left")

    def _page_row(self, ctx: TrustedContext, page_id: str) -> sqlite3.Row | None:
        with self._store.db.reader() as conn:
            return conn.execute(
                "SELECT revision, state FROM memory_pages WHERE owner_id = ? AND page_id = ?",
                (ctx.owner_id, page_id),
            ).fetchone()

    def _publish(self, ctx: TrustedContext, page_id: str, expected_revision: int) -> MemoryPage:
        return self._projection.publish(
            ctx,
            ProjectionRequest(
                page_id=page_id,
                subject_id=self._entity,
                connection_ids=self._connections,
                predicates=tuple(predicate_for(s) for s in PROFILE_SECTIONS),
                valid_at=ensure_utc(self._clock.now()),
                expected_revision=expected_revision,
            ),
        )

    # --- erasure ---------------------------------------------------------------------------

    def preview_forget_chat(
        self, ctx: TrustedContext, *, held: Held | None = None
    ) -> ErasurePreview:
        """What `/forget chat` would reach, as counts, without changing anything. A thin
        delegate: the dry run lives in `pa.ops.forget_preview`, so the transports that build this
        class do not change."""
        from pa.ops.forget_preview import preview_forget_chat

        require_owner_channel(ctx)
        return preview_forget_chat(self._store, ctx, held=held if held is not None else self._held)

    def forget_chat_checked(
        self, ctx: TrustedContext, *, held: Held | None = None
    ) -> ForgetOutcome:
        """`/forget chat confirm`: preview again, run `forget_chat` unchanged, read back."""
        from pa.ops.forget_preview import forget_chat_checked

        require_owner_channel(ctx)
        return forget_chat_checked(
            self._store, ctx, self, held=held if held is not None else self._held
        )

    def forget_chat(self, ctx: TrustedContext) -> int:
        """`/forget chat`: erase the conversation, the owner's chat messages, the facts and the
        profile page derived from them. Returns the number of messages erased.

        The messages go through the existing erasure path; the triggers then remove the turns,
        replies and index entries and null the facts and the pages that cited them. The page
        sweep below is a backstop for a page the triggers left stale, so none stays readable."""
        require_owner_channel(ctx)
        erased = self._log.forget_all(ctx)
        with self._store.writer.transaction() as conn:
            sweep_profile_pages(conn, ctx, apply=True)
            sweep_owner_answers(conn, ctx, apply=True)
        # The freed pages of the scrubbed rows must not keep the text either.
        self._store.writer.checkpoint()
        return erased
