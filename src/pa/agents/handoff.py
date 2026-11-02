"""The production specialist handoff and the trusted planner that turns a repair into a move.

`NextStepService.prepare` takes a fully pinned `SpecialistHandoff`. The fixtures and the
evaluation runner build theirs by hand; `pa run` needs the same thing from the store alone
(D6.7). `HandoffBuilder` derives it for one obligation of the trusted owner:

- the owner comes from the trusted context, never from the obligation row or a model;
- the context is the obligation's own source window: its trigger events, its connection, and
  nothing of any other owner or connection;
- the tool scope is `current_context` plus the read-only `calendar_busy` (D3.15, bound to the
  owner by the runtime). Personal mode admits no browser site, so there is no browser
  observation and no flight constraint source;
- the request key names the obligation, its revision and the attempt, so one revision is one
  request per attempt and a linked correction is a different one;
- the history search is asked for the obligation's own words, not only its model-written English
  title: keywords from the verbatim quotes the obligation cites (the source's language), the names
  of the people the facts are about, then the title; and the events the obligation cites on this
  connection are passed as exact IDs (D4.13).

`calendar_move_planner` is the one production effect planner: it reads only the code-computed
`ScheduleRepairResult` of a publication (never the model's prose) and proposes a calendar move
that still needs the owner's exact approval.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import ValidationError

from pa.actions.policy import POLICY_REVISION, spec_for
from pa.agents.context_builder import MAX_FACT_SLOTS
from pa.core.canonical import content_hash as hash_content
from pa.core.canonical import stable_key
from pa.core.clock import Clock
from pa.core.ids import ConnectionId, EntityId, EventId, JobId
from pa.core.models import (
    ActionPayload,
    CapabilityId,
    ConnectionState,
    ContextCondition,
    ContextRequest,
    FactQuery,
    FrozenProfile,
    JobKind,
    Obligation,
    ObligationKind,
    OperationalObligation,
    RepairState,
    SpecialistDomain,
    SpecialistHandoff,
    SpecialistPublication,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import validate_evidence
from pa.memory.notes import OwnerNotes
from pa.memory.stopwords import STOP_WORDS, fold
from pa.memory.travel_preferences import PREFERENCE_PREDICATES, TravelPreferences

__all__ = [
    "EffectPlanner",
    "HandoffBuilder",
    "PlannedEffect",
    "ProfileSource",
    "calendar_move_planner",
    "fact_queries",
    "history_query",
    "owner_notes_source",
    "preference_queries",
    "request_key",
    "request_key_prefix",
]

# The tool scope of a personal-mode handoff: the pinned context and the owner's busy time.
PERSONAL_TOOLS = ("current_context", "calendar_busy")
_MAX_TRIGGER_EVENTS = 20  # `TriggerIds`, and the specialist's own source-job check
_QUERY_CHARS = 256  # `ContextRequest.history_query`
_QUERY_KEYWORDS = 8  # what the lexical lanes search; more is cut there
_QUOTE_KEYWORDS = 4  # of those, from the cited quotes (first: they are in the source's language)
_ENTITY_KEYWORDS = 2
_MAX_CITED_QUOTES = 4
_MAX_CITED_EVENTS = 16  # `ExactIds`
_WORD = re.compile(r"[^\W_]+")


def request_key(obligation: Obligation, attempt: int = 1) -> str:
    """One request per obligation revision and attempt: the key the specialist's replay rules are
    built on. An attempt is only consumed when the context moved under a run (`stale_revision`),
    so an unchanged context is never asked twice. The attempt suffix is never truncated."""
    return f"prep-{obligation.obligation_id}-r{obligation.revision}"[:90] + f"-a{attempt}"


def request_key_prefix(obligation: Obligation) -> str:
    """What every attempt key of this obligation revision starts with."""
    return request_key(obligation, 0)[:-1]


def fact_queries(
    store: Store, ctx: TrustedContext, connection_id: ConnectionId
) -> tuple[FactQuery, ...]:
    """The fact slots the store holds for this connection, found from the facts' own source
    support, bounded and in a fixed order. Nothing is guessed about the owner's identity or a
    predicate name."""
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT DISTINCT f.subject_id, f.predicate FROM fact_changes f"
            " JOIN fact_supports p ON p.owner_id = f.owner_id AND p.fact_id = f.fact_id"
            " JOIN source_events e ON e.owner_id = p.owner_id AND e.event_id = p.source_event_id"
            " WHERE f.owner_id = ? AND f.erased = 0 AND e.connection_id = ?"
            " ORDER BY f.subject_id, f.predicate LIMIT ?",
            (ctx.owner_id, connection_id, MAX_FACT_SLOTS),
        ).fetchall()
    return tuple(FactQuery(subject_id=EntityId(r[0]), predicate=r[1]) for r in rows)


def preference_queries(
    store: Store, ctx: TrustedContext, found: tuple[FactQuery, ...]
) -> tuple[FactQuery, ...]:
    """The owner's travel preference slots first, then the slots the connection's facts support,
    within the slot cap. The preferences are the owner's own words from the control chat, so no
    connection's support finds them; they are asked for by name (D6.8)."""
    subject = TravelPreferences.subject_of(store, ctx)
    if subject is None:
        return found
    wanted = tuple(FactQuery(subject_id=subject, predicate=p) for p in PREFERENCE_PREDICATES)
    rest = tuple(q for q in found if q not in wanted)
    return (*wanted, *rest)[:MAX_FACT_SLOTS]


def history_query(*, quotes: Sequence[str], names: Sequence[str], title: str) -> str:
    """The history search text: up to eight distinct content keywords (four from the verbatim
    quotes, two from the entity names, the rest from the title), then the whole title so the
    dense lane still reads a phrase. Stop words, numbers and one- or two-letter words are not
    keywords.
    Every part is data from the store or the model, used only to rank evidence: it is cut to
    256 characters at a word boundary and never grants anything."""
    if not quotes and not names:
        return title.strip()[:_QUERY_CHARS]  # nothing to add: the title as it always was
    keywords: list[str] = []
    seen: set[str] = set()

    def take(texts: Sequence[str], limit: int) -> None:
        taken = 0
        for text in texts:
            for word in _WORD.findall(text):
                key = fold(word)
                if (
                    taken >= limit
                    or len(keywords) >= _QUERY_KEYWORDS
                    or len(word) < 3
                    or len(word) > 64
                    or word.isdigit()  # a date or a number ranks nothing; the resolver owns it
                    or key in STOP_WORDS
                    or key in seen
                ):
                    continue
                seen.add(key)
                keywords.append(word)
                taken += 1

    take(quotes, _QUOTE_KEYWORDS)
    take(names, _ENTITY_KEYWORDS)
    take((title,), _QUERY_KEYWORDS)
    text = " ".join((*keywords, title.strip()))
    if len(text) > _QUERY_CHARS:
        text = text[:_QUERY_CHARS]
        if text[-1].isalnum() and " " in text:
            text = text.rsplit(" ", 1)[0]  # no half word at the cut
    return text.strip()


def _domain(kind: ObligationKind) -> SpecialistDomain:
    if kind is ObligationKind.TRAVEL:
        return SpecialistDomain.RESEARCH
    if kind is ObligationKind.MEETING:
        return SpecialistDomain.SCHEDULE
    return SpecialistDomain.DEADLINE


ProfileSource = Callable[[TrustedContext], FrozenProfile | None]
OWNER_NOTES_BUDGET_TOKENS = 160  # of the specialist's 3 KB read; the first thing trimmed
OWNER_NOTES_MAX_CHARS = 400


def owner_notes_source(notes: OwnerNotes) -> ProfileSource:
    """The owner's profile and notes, rendered as whole entries within a small budget, as a pinned
    `FrozenProfile` (D6.8). None while there is nothing to show or the text would not fit.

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


class HandoffBuilder:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        *,
        condition: ContextCondition = ContextCondition.B1,
        profile_source: ProfileSource | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._condition = condition
        self._profile_source = profile_source

    def build(
        self,
        ctx: TrustedContext,
        obligation: Obligation,
        attempt: int = 1,
        *,
        research: bool = False,
    ) -> SpecialistHandoff | None:
        """The handoff for this obligation, or None when the store lacks what the specialist
        needs (no source window, no triage job, a paused source). None means "not now": nothing
        is guessed and no model is asked. Another owner's obligation is refused outright.

        `research` says the caller will prepare this obligation in the research domain though its
        kind is not travel (an owner's flight request): its preference slots and notes are then
        asked for like a travel obligation's."""
        if obligation.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "the obligation is another owner's")
        store, owner = self._store, ctx.owner_id
        with store.db.reader() as conn:
            link = conn.execute(
                "SELECT l.window_id, w.connection_id FROM obligation_links l"
                " JOIN conversation_windows w ON w.owner_id = l.owner_id"
                " AND w.window_id = l.window_id"
                " WHERE l.owner_id = ? AND l.obligation_id = ?"
                " ORDER BY l.recorded_at DESC, l.rowid DESC LIMIT 1",
                (owner, obligation.obligation_id),
            ).fetchone()
            if link is None:
                return None
            window_id = link["window_id"]
            trigger = tuple(
                EventId(r[0])
                for r in conn.execute(
                    "SELECT event_id FROM window_events WHERE owner_id = ? AND window_id = ?"
                    " ORDER BY position LIMIT ?",
                    (owner, window_id, _MAX_TRIGGER_EVENTS + 1),
                ).fetchall()
            )
            job = conn.execute(
                "SELECT job_id FROM jobs WHERE owner_id = ? AND kind = ? AND dedupe_key = ?",
                (
                    owner,
                    JobKind.TRIAGE_WINDOW.value,
                    stable_key(JobKind.TRIAGE_WINDOW, owner, window_id),
                ),
            ).fetchone()
            epoch = conn.execute(
                "SELECT epoch FROM context_versions WHERE owner_id = ?", (owner,)
            ).fetchone()
        if job is None or epoch is None or not trigger or len(trigger) > _MAX_TRIGGER_EVENTS:
            return None
        connection_id = ConnectionId(link["connection_id"])
        connection = store.connections.get_connection(ctx, connection_id)
        if connection is None or connection.state is not ConnectionState.ACTIVE:
            return None  # a paused or revoked source is not read for a preparation
        now = self._clock.now()
        researching = research or _domain(obligation.kind) is SpecialistDomain.RESEARCH
        profile = (
            self._profile_source(ctx)
            if self._profile_source is not None and self._condition.allows_history and researching
            else None
        )
        facts = fact_queries(store, ctx, connection_id) if self._condition.allows_temporal else ()
        if self._condition.allows_temporal and researching:
            facts = preference_queries(store, ctx, facts)
        query, cited = (
            self._history(ctx, obligation, connection_id, trigger, facts)
            if self._condition.allows_history
            else ("", ())
        )
        try:
            return SpecialistHandoff(
                request_key=request_key(obligation, attempt),
                owner_id=owner,
                job_id=JobId(job["job_id"]),
                obligation_id=obligation.obligation_id,
                obligation_revision=obligation.revision,
                owner_epoch=epoch[0],
                domain=_domain(obligation.kind),
                allowed_tool_ids=PERSONAL_TOOLS,
                context=ContextRequest(
                    condition=self._condition,
                    connection_ids=(connection_id,),
                    trigger_event_ids=trigger,
                    cutoff=now,
                    valid_at=now,
                    history_query=query,
                    history_exact_ids=cited,
                    fact_queries=facts,
                    expected_profile_hash=None if profile is None else profile.content_hash,
                    operational=(
                        OperationalObligation(
                            obligation_id=obligation.obligation_id,
                            state=obligation.state,
                            revision=obligation.revision,
                            source_event_ids=tuple(
                                e.source_event_id for e in obligation.evidence[:20]
                            ),
                        ),
                    ),
                ),
            )
        except ValidationError:
            return None

    def _history(
        self,
        ctx: TrustedContext,
        obligation: Obligation,
        connection_id: ConnectionId,
        trigger: tuple[EventId, ...],
        facts: tuple[FactQuery, ...],
    ) -> tuple[str, tuple[EventId, ...]]:
        """The history query and the exact IDs for one obligation. A cited quote is re-read from
        the stored body and validated against its event (revision, span, hash); a quote whose
        event was erased, retracted or changed is left out, never guessed."""
        store = self._store
        quotes: list[str] = []
        with store.db.reader() as conn:
            for ref in obligation.evidence[:_MAX_CITED_QUOTES]:
                try:
                    event, _ = validate_evidence(conn, ctx, ref, publishing=False)
                    row = conn.execute(
                        "SELECT b.body FROM source_bodies b WHERE b.owner_id=?"
                        " AND b.content_hash=?",
                        (ctx.owner_id, event.content_hash),
                    ).fetchone()
                except PaError:
                    continue
                if row is not None:
                    quotes.append(ref.quote(row["body"]))
            subjects = tuple(dict.fromkeys(q.subject_id for q in facts))
            names = (
                [
                    r["display_name"]
                    for r in conn.execute(
                        "SELECT display_name FROM entities WHERE owner_id=?"  # noqa: S608 - placeholders only
                        f" AND entity_id IN ({','.join('?' for _ in subjects)})"
                        " ORDER BY entity_id",
                        (ctx.owner_id, *subjects),
                    )
                ]
                if subjects
                else []
            )
            wanted = tuple(
                dict.fromkeys(
                    ref.source_event_id
                    for ref in obligation.evidence
                    if ref.source_event_id not in trigger
                )
            )[:_MAX_CITED_EVENTS]
            cited = (
                tuple(
                    EventId(r["event_id"])
                    for r in conn.execute(
                        "SELECT event_id FROM source_events WHERE owner_id=? AND connection_id=?"  # noqa: S608 - placeholders only
                        " AND retention='retained'"
                        f" AND event_id IN ({','.join('?' for _ in wanted)})",
                        (ctx.owner_id, connection_id, *wanted),
                    )
                )
                if wanted
                else ()
            )
        # Keep the evidence order (the SQL does not promise one).
        cited = tuple(e for e in wanted if e in set(cited))
        return history_query(quotes=quotes, names=names, title=obligation.title), cited


# --- effect planning --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlannedEffect:
    """One proposed effect. The supervisor proposes it through `ActionService`, which checks the
    owner, the pinned obligation, the capability and the target connection. Nothing here sends."""

    payload: ActionPayload
    intent_key: str
    target_connection_id: ConnectionId


class EffectPlanner(Protocol):
    """Trusted code that turns a stored preparation into typed proposals. It never sees a
    capability chosen by the model: it reads the publication's code-computed fields only."""

    def __call__(
        self, ctx: TrustedContext, obligation: Obligation, publication: SpecialistPublication, /
    ) -> Sequence[PlannedEffect]: ...


def calendar_move_planner(calendar_connection: ConnectionId) -> EffectPlanner:
    """Propose the move that the schedule repair computed, against the ETag it was planned on.

    Nothing is proposed unless the code-computed repair (never the model's prose) names a legal
    slot for exactly this obligation revision; a `preserved` placement needs no move."""

    def plan(
        ctx: TrustedContext, obligation: Obligation, publication: SpecialistPublication
    ) -> Sequence[PlannedEffect]:
        repair = publication.result.repair
        if (
            repair is None
            or repair.state is not RepairState.PROPOSED
            or repair.slot is None
            or repair.owner_id != ctx.owner_id
            or repair.obligation_id != obligation.obligation_id
            or repair.obligation_revision != obligation.revision
        ):
            return ()
        spec = spec_for(CapabilityId.CALENDAR_MOVE_EVENT)
        payload = ActionPayload(
            owner_id=ctx.owner_id,
            capability=CapabilityId.CALENDAR_MOVE_EVENT,
            capability_version=spec.capability_version,
            payload_schema_version=spec.payload_schema_version,
            target=repair.calendar_id,
            arguments={
                "calendar_id": repair.calendar_id,
                "event_id": repair.provider_event_id,
                "etag": repair.expected_provider_revision,
                "start": to_text(repair.slot.start),
                "end": to_text(repair.slot.end),
            },
            obligation_id=obligation.obligation_id,
            obligation_revision=obligation.revision,
            policy_revision=POLICY_REVISION,
        )
        return (
            PlannedEffect(
                payload,
                f"move:{repair.provider_event_id}:{repair.expected_provider_revision}"
                f":{obligation.obligation_id}:{obligation.revision}",
                calendar_connection,
            ),
        )

    return plan
