"""The JSON of the read API (`docs/slices/APP-api-v1.md`), built from state the terminal already
reads.

Every function here is a pure read: it opens read-only connections (`Store.db.reader()`) or calls
a service that does, never the writer, and calls no model. Untrusted text (titles, quotes, notes,
previews) goes through `clean_line` and is `null` while the owner's minimal-replies setting is on.
Nothing selects an approval's payload, preview or nonce: the only approval text is the already
cleaned preview the briefing digest and `john inbox` show.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pa import __version__
from pa.agents.fact_keys import FactKey
from pa.agents.prepared_offers import stored_offers
from pa.appserver.build_info import SOURCE_SHA256
from pa.channel.briefing import BriefingKind, build_digest, local_midnight
from pa.channel.commands import clean_line
from pa.channel.owner_text import task_handle
from pa.channel.previews import notice_title
from pa.cli import voice
from pa.cli.views import (
    StatusInputs,
    _due_json,  # pyright: ignore[reportPrivateUsage] - the due shape of `john tasks --json`
    _utc_text,  # pyright: ignore[reportPrivateUsage] - the one instant format of every JSON
    build_inbox_view,
    build_status_view,
    build_tasks_view,
    build_why_view,
    gather_app_telegram_info,
    gather_status_inputs,
    inbox_to_json,
    plain_fix,
    status_to_json,
    trail_to_json,
    why_to_json,
)
from pa.core.clock import OWNER_TIMEZONE, Clock
from pa.core.ids import EntityId, ObligationId
from pa.core.models import (
    EntityReference,
    EvidenceRef,
    FactQueryResult,
    FlightOption,
    Money,
    Obligation,
    PreparedProposal,
    TimeWindow,
    TrustedContext,
)
from pa.core.results import PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory.agenda import AgendaReader
from pa.memory.digest import digest_items, digest_total
from pa.memory.evidence import entity_in, validate_evidence
from pa.memory.facts import FactService
from pa.memory.note_refs import short_id
from pa.memory.notes import Note, NoteKind, NoteSource, OwnerNotes
from pa.memory.source_labels import SourceLabel, label_sources
from pa.obligations.service import ObligationService, is_open
from pa.obligations.trail import build_trail
from pa.ops.config import ModelProvider, Settings
from pa.ops.memory_view import MemoryView
from pa.ops.run_status import RuntimeView
from pa.skills.registry import LearningMode, SkillRegistry

__all__ = [
    "ViewDeps",
    "agents",
    "inbox",
    "me",
    "memory",
    "sources",
    "status",
    "task_detail",
    "task_trail",
]

MAX_RUNS = 100
MAX_TITLE = 200
MAX_QUOTE = 300
MAX_NOTE = 300
MAX_OPTIONS = 5  # flight options on a task page, cheapest first
TASK_STATES = ("proposed", "active", "waiting_user", "waiting_external", "blocked")
SECTIONS = ("waiting", "due_today", "overdue", "calendar", "stale", "sources")
# What an action is called in the app: the capability's name never reaches a screen.
_ACTION_LABELS = {
    "notify_owner": "Tell you",
    "calendar_move_event": "Move a calendar event",
    "calendar_create_event": "Create a calendar event",
    "calendar_delete_event": "Delete a calendar event",
}
_OUTCOMES = frozenset({"confirmed", "known_not_sent", "unknown"})
_RECEIPTS = {
    "confirmed": "read back from the provider",
    "known_not_sent": "known not to have been sent",
    "unknown": "outcome not confirmed",
}
_REMINDER_STATES = {
    "pending": "pending",
    "leased": "pending",
    "succeeded": "done",
    "cancelled": "cancelled",
    "failed": "held",
}
_ZONE = ZoneInfo(OWNER_TIMEZONE)


@dataclass(frozen=True, slots=True)
class ViewDeps:
    """What the views read, injected so a test needs no supervisor. `ctx` is the owner's
    terminal-equivalent context; no request field ever reaches it."""

    store: Store
    ctx: TrustedContext
    clock: Clock
    settings: Settings
    db_path: Path
    runtime: Callable[[], RuntimeView]
    minimal: Callable[[], bool]
    # prompt version of a model role -> the role's name (built where the role cards are known)
    roles: Mapping[str, str]
    # Whether the Claude key loaded when the app was built (one keyring read then, never per
    # poll); None where nobody looked, which the status screen shows as "not checked here".
    hosted_key: bool | None = None


def _text(value: str | None, limit: int, hidden: bool) -> str | None:
    if hidden or value is None:
        return None
    return clean_line(value, limit)


def _status_inputs(d: ViewDeps, now: datetime) -> StatusInputs:
    """The inputs of `john status`, without the two probes that leave the process (the local
    model's `/api/ps` and the keyring): Telegram is read from its files, the Claude key from the
    fact the app was built with."""
    runtime = d.runtime()
    return gather_status_inputs(
        d.settings,
        d.store,
        d.ctx,
        now,
        d.db_path,
        runtime,
        ollama=None,
        telegram=gather_app_telegram_info(d.settings.data_dir, runtime.lines),
        hosted_key=d.hosted_key,
        hosted_key_checked=d.hosted_key is not None,
    )


def status(d: ViewDeps) -> dict[str, object]:
    view = build_status_view(_status_inputs(d, d.clock.now()))
    out = status_to_json(view)
    # What this screen did not check (the Claude key, read once at start-up): a neutral note, not a
    # problem. Extra to the CLI's JSON, which stays as it was.
    notes = [
        {"area": r.area, "code": r.code, "fix": []}
        for _, group in view.blocks
        for r in group
        if r.code == "hosted_key_unchecked"
    ]
    if notes:  # absent otherwise, so the answer stays equal to the CLI's JSON
        out["notes"] = notes
    return out


# --- sources ------------------------------------------------------------------------------------


def _sources(
    d: ViewDeps, now: datetime, inputs: StatusInputs | None = None
) -> list[dict[str, object]]:
    from pa.ops.tools_catalog import Mark, build_overview, gather_inputs

    # `me` already holds the inputs: gathering them twice is the idle-poll cost (finding 17).
    inputs = _status_inputs(d, now) if inputs is None else inputs
    view = build_status_view(inputs)
    rows = {row.area: row for _, group in view.blocks for row in group}
    times = {s.provider: s for s in inputs.sources}
    overview = build_overview(
        gather_inputs(
            d.store,
            d.ctx,
            now,
            mode=d.settings.mode.value,
            clock=d.clock,
            telegram_paired=False,
        )
    )
    out: list[dict[str, object]] = []
    for entry in overview.sources:
        if entry.group != "accounts" or entry.provider is None:
            continue
        row = rows.get(f"source:{entry.provider}")
        failing = (row is not None and row.is_problem) or entry.mark in {Mark.WARN, Mark.FAIL}
        if entry.code == "paused":
            state = "paused"
        elif failing:
            state = "failing"
        elif entry.mark in {Mark.OFF, Mark.NONE}:
            state = "off"
        else:
            state = "ok"
        info = times.get(entry.provider)
        out.append(
            {
                "name": entry.label,
                "state": state,
                "last_sync_at": None
                if info is None or info.last_published_at is None
                else _utc_text(info.last_published_at),
                "next_due_at": None
                if info is None or info.next_due_at is None
                else _utc_text(info.next_due_at),
                "problem": row.detail if failing and row is not None else None,
                "fix": plain_fix(row.fix[0]) if failing and row is not None and row.fix else None,
            }
        )
    return out


def sources(d: ViewDeps) -> dict[str, object]:
    return {"schema": 1, "sources": _sources(d, d.clock.now())}


# --- me -----------------------------------------------------------------------------------------


def _language(d: ViewDeps) -> str | None:
    found = OwnerNotes(d.store, d.clock).get_by_key(d.ctx, NoteKind.PROFILE, FactKey.LANGUAGE.value)
    if found is None:
        return None
    word = found.text.strip().lower()
    return word if word in {"en", "pt"} else None


def me(d: ViewDeps) -> dict[str, object]:
    now = d.clock.now()
    inputs = _status_inputs(d, now)
    failing = sum(1 for s in _sources(d, now, inputs) if s["state"] == "failing")
    return {
        "schema": 1,
        "app_version": __version__,
        "build": SOURCE_SHA256[:12],
        "zone": OWNER_TIMEZONE,
        "language": _language(d),
        "minimal_replies": d.minimal(),
        "provider": "anthropic"
        if d.settings.model_provider is ModelProvider.ANTHROPIC
        else "local",
        "run_state": "running" if inputs.runtime.running else "stopped",
        # What the supervisor last found of the local model; only a running supervisor's record
        # means anything. The hosted provider is not Ollama: its waits are not "start Ollama".
        "model": inputs.runtime.model
        if inputs.runtime.running and d.settings.model_provider is not ModelProvider.ANTHROPIC
        else None,
        "mode": d.settings.mode.value,
        "approvals_waiting": inputs.approvals_waiting,
        "needs_attention": inputs.approvals_waiting + inputs.proposed_tasks + failing,
    }


# --- today --------------------------------------------------------------------------------------


def _item(
    text: str | None,
    *,
    task_id: str | None = None,
    action_id: str | None = None,
    at: datetime | None = None,
    hidden: bool,
) -> dict[str, object]:
    return {
        "text": None if hidden or text is None else clean_line(text, MAX_TITLE),
        "task_id": task_id,
        "action_id": action_id,
        "at": None if at is None else _utc_text(at),
    }


def today(d: ViewDeps) -> dict[str, object]:
    now = d.clock.now()
    hidden = d.minimal()
    daily = build_digest(d.store, d.ctx, now, BriefingKind.DAILY)
    weekly = build_digest(d.store, d.ctx, now, BriefingKind.WEEKLY)
    report = AgendaReader(d.store.db).events(
        d.ctx,
        local_midnight(daily.day, _ZONE),
        local_midnight(daily.day + timedelta(days=1), _ZONE),
    )
    sections: dict[str, list[dict[str, object]]] = {name: [] for name in SECTIONS}
    for p in daily.pending:
        is_proposal = p.kind == "proposal"
        sections["waiting"].append(
            _item(
                p.summary,
                task_id=p.ref if is_proposal else None,
                action_id=None if is_proposal else p.ref,
                hidden=hidden,
            )
        )
    # Tasks waiting on others have their own digest section; Today keeps showing them where it
    # did: late under overdue, due today under due, untouched under stale.
    sections["due_today"] = [
        _item(t.title, task_id=t.obligation_id, hidden=hidden)
        for t in (*daily.due, *(w for w in daily.waiting if not w.late))
    ]
    sections["overdue"] = [
        _item(t.title, task_id=t.obligation_id, hidden=hidden)
        for t in (*daily.overdue, *(w for w in daily.waiting if w.late))
    ]
    sections["calendar"] = [
        _item(notice_title(e.title) or "(untitled)", at=e.start, hidden=hidden)
        for e in report.events[:12]
    ]
    # What each capped section dropped, so a client can say "+N more" instead of cutting silently.
    more = {
        "due_today": daily.due_more,
        "overdue": daily.overdue_more + daily.waiting_more,
        "calendar": max(0, len(report.events) - 12),
        "stale": weekly.stale_more,
    }
    sections["stale"] = [
        _item(t.title, task_id=t.obligation_id, hidden=hidden)
        for t in (*weekly.stale, *(w for w in weekly.waiting if w.stale))
    ]
    sections["sources"] = [
        _item(f"{voice.source_name(p.source)}: {p.detail}", hidden=hidden) for p in daily.problems
    ]
    return {
        "schema": 1,
        "now": _utc_text(now),
        "date": daily.day.isoformat(),
        "sections": [
            {"kind": name, "items": sections[name], "more": more.get(name, 0)} for name in SECTIONS
        ],
    }


# --- tasks --------------------------------------------------------------------------------------


def _prepared(d: ViewDeps) -> set[tuple[str, int]]:
    with d.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT obligation_id, obligation_revision FROM preparations"
            " WHERE owner_id = ? AND state = 'ready'",
            (d.ctx.owner_id,),
        ).fetchall()
    return {(r["obligation_id"], r["obligation_revision"]) for r in rows}


def tasks(d: ViewDeps) -> dict[str, object]:
    now = d.clock.now()
    hidden = d.minimal()
    view = build_tasks_view(d.store, d.ctx, now, minimal=hidden, show_all=True)
    by_id = {
        o.obligation_id: o
        for o in ObligationService(d.store).list_obligations(d.ctx)
        if is_open(o.state)
    }
    prepared = _prepared(d)
    entries: list[dict[str, object]] = []
    counts = dict.fromkeys(TASK_STATES, 0)
    for item in (*view.proposed, *view.open):
        found = by_id.get(ObligationId(item.obligation_id))
        if found is None:  # closed between the two reads
            continue
        if item.state in counts:
            counts[item.state] += 1
        entries.append(
            {
                "id": item.obligation_id,
                "handle": task_handle(item.obligation_id),
                "state": item.state,
                "kind": found.kind.value,
                "title": _text(item.title, MAX_TITLE, hidden),
                "due": _due_json(item.due),
                "due_is": "by" if item.due_prefix else "at",
                "due_uncertain": item.uncertain,
                # Stored flight options alone are a preparation too, as the task page shows them.
                "prepared": (found.obligation_id, found.revision) in prepared
                or bool(stored_offers(d.store, d.ctx, found)),
                "updated_at": _utc_text(found.updated_at),
                "same_source_as": list(item.same_source_as),
            }
        )
    return {"schema": 1, "tasks": entries, "counts": counts}


def distinct_spans(refs: Sequence[EvidenceRef]) -> list[EvidenceRef]:
    """Each cited span once, in order: a span inside another citation of the same message
    revision (or the same span again) adds no words, so the page would show them twice."""

    def inside(a: EvidenceRef, b: EvidenceRef) -> bool:
        return (
            a.source_event_id == b.source_event_id
            and a.revision == b.revision
            and b.span_start <= a.span_start
            and a.span_end <= b.span_end
        )

    def covered(i: int) -> bool:
        # By a wider span, or by the same span cited earlier.
        return any(
            inside(refs[i], other) and (not inside(other, refs[i]) or j < i)
            for j, other in enumerate(refs)
            if j != i
        )

    return [ref for i, ref in enumerate(refs) if not covered(i)]


def _evidence(d: ViewDeps, obligation: Obligation, hidden: bool) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    with d.store.db.reader() as conn:
        for ref in distinct_spans(obligation.evidence):
            try:
                event, _ = validate_evidence(conn, d.ctx, ref, publishing=False)
            except PaError:  # an unreadable citation is left out, never guessed
                continue
            provider = conn.execute(
                "SELECT provider FROM connections WHERE owner_id = ? AND connection_id = ?",
                (d.ctx.owner_id, event.connection_id),
            ).fetchone()
            body = conn.execute(
                "SELECT b.body FROM source_events e JOIN source_bodies b"
                " ON b.owner_id = e.owner_id AND b.content_hash = e.content_hash"
                " WHERE e.owner_id = ? AND e.event_id = ? AND e.body_ref IS NOT 'dropped'",
                (d.ctx.owner_id, event.event_id),
            ).fetchone()
            quote: str | None = None
            if body is not None and not hidden:
                try:
                    quote = clean_line(ref.quote(body["body"]), MAX_QUOTE)
                except PaError:  # a span outside the text is not quoted
                    quote = None
            out.append(
                {
                    "source": voice.source_name(provider["provider"] if provider else "source"),
                    "quote": quote,
                    "read_at": _utc_text(ref.observed_at),
                    "dropped": body is None,
                }
            )
    return out


def _option(o: FlightOption, hidden: bool) -> dict[str, object]:
    # Observed web data: strings are cleaned, free text is hidden under minimal replies, and the
    # page URL is never sent (nothing is booked, so no link may look like a booking path).
    return {
        "provider": _text(o.provider, 100, hidden),
        "from": o.departure_airport,
        "to": o.arrival_airport,
        "departure_at": _utc_text(o.departure_at),
        "arrival_at": _utc_text(o.arrival_at),
        "price": {"minor": o.price.amount_minor, "currency": o.price.currency},
        "stops": o.stops,
        "duration_minutes": o.duration_minutes,
        "baggage": _text(o.baggage, 200, hidden),
        "fare_conditions": _text(o.fare_conditions, 400, hidden),
        "observed_at": _utc_text(o.observed_at),
        "availability_uncertain": o.availability_uncertain,
    }


# The profile key a language preference is saved under (`pa.agents.chat_context.LANGUAGE_KEY`,
# which this package may not import; a test keeps the two equal).
LANGUAGE_KEY = "language"


def _has_due(window: TimeWindow) -> bool:
    return any(v is not None for v in (window.start, window.start_day, window.end, window.end_day))


def _preparation(d: ViewDeps, obligation: Obligation, hidden: bool) -> dict[str, object] | None:
    """The stored preparation text and typed flight options of exactly this revision. Either may
    be missing; the options alone are enough to show a preparation."""
    offers = sorted(
        stored_offers(d.store, d.ctx, obligation) or (),
        key=lambda o: (o.price.amount_minor, o.departure_at),
    )[:MAX_OPTIONS]
    options = [_option(o, hidden) for o in offers]
    proposal = _prepared_proposal(d, obligation)
    if proposal is None:
        if not offers:
            return None
        # Options alone: dated by when they were read.
        at = max(o.observed_at for o in offers)
        return {"at": _utc_text(at), "text": None, "options": options}
    return {
        "at": _utc_text(proposal.created_at),
        "text": _text(proposal.request.content, MAX_NOTE * 4, hidden),
        "options": options,
    }


def _prepared_proposal(d: ViewDeps, obligation: Obligation) -> PreparedProposal | None:
    with d.store.db.reader() as conn:
        row = conn.execute(
            "SELECT payload_json FROM preparations WHERE owner_id = ? AND obligation_id = ?"
            " AND obligation_revision = ? AND state = 'ready' AND payload_json IS NOT NULL"
            " ORDER BY created_at DESC, proposal_id LIMIT 1",
            (d.ctx.owner_id, obligation.obligation_id, obligation.revision),
        ).fetchone()
    if row is None:
        return None
    try:
        return PreparedProposal.model_validate_json(row["payload_json"])
    except ValueError:
        return None


def _reminders(d: ViewDeps, obligation_id: str) -> list[dict[str, object]]:
    with d.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT run_at, state FROM jobs WHERE owner_id = ? AND obligation_id = ?"
            " AND kind = 'obligation_reminder' ORDER BY run_at, job_id",
            (d.ctx.owner_id, obligation_id),
        ).fetchall()
    return [
        {
            "at": _utc_text(from_text(r["run_at"])),
            "state": _REMINDER_STATES.get(r["state"], "held"),
        }
        for r in rows
    ]


def _actions(d: ViewDeps, obligation_id: str) -> list[dict[str, object]]:
    # No payload, preview or nonce hash is selected: an approval's secrets never leave the table.
    # The payload hash is not one: the approval card already shows it as the change's fingerprint,
    # and the phone compares it with the one it approved.
    with d.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT action_id, capability, state, payload_hash, updated_at FROM actions"
            " WHERE owner_id = ? AND obligation_id = ? ORDER BY created_at, action_id",
            (d.ctx.owner_id, obligation_id),
        ).fetchall()
    out: list[dict[str, object]] = []
    for r in rows:
        outcome = r["state"] if r["state"] in _OUTCOMES else None
        out.append(
            {
                "id": r["action_id"],
                "label": _ACTION_LABELS.get(r["capability"], "An action"),
                "state": r["state"],
                "outcome": outcome,
                "at": _utc_text(from_text(r["updated_at"])),
                "receipt": None if outcome is None else _RECEIPTS[outcome],
                "payload_hash": r["payload_hash"],
            }
        )
    return out


def task_trail(d: ViewDeps, obligation_id: str) -> dict[str, object] | None:
    """The task's follow-through trail (H4a, decision D7): exactly
    `trail_to_json(build_trail(...))`, the same builder `/why` uses in the terminal and Telegram.
    None for an unknown ID or another owner's (one answer for both). Under the minimal-replies
    setting the builder reads no source body and sends no quote or step text."""
    trail = build_trail(d.store, d.ctx, obligation_id, d.clock.now(), minimal=d.minimal())
    return None if trail is None else trail_to_json(trail)


def task_detail(d: ViewDeps, obligation_id: str) -> dict[str, object] | None:
    """The task's page, or None for an unknown ID or another owner's (one answer for both)."""
    now = d.clock.now()
    hidden = d.minimal()
    service = ObligationService(d.store)
    obligation = service.get_obligation(d.ctx, obligation_id)
    why = build_why_view(d.store, d.ctx, obligation_id, now, minimal=hidden)
    if obligation is None or why is None:
        return None
    history = [
        {
            "at": _utc_text(event.recorded_at),
            "revision": event.revision,
            "state": event.to_state.value,
            "reason": clean_line(event.reason, 60),
        }
        for event in service.history(d.ctx, obligation_id)
    ]
    return {
        "schema": 1,
        # An undated task sends no due text: the app words "no date" itself.
        "why": why_to_json(why) | ({} if _has_due(obligation.due) else {"due": ""}),
        "kind": obligation.kind.value,
        "handle": task_handle(obligation.obligation_id),
        "evidence": _evidence(d, obligation, hidden),
        "history": history,
        "reminders": _reminders(d, obligation_id),
        "preparation": _preparation(d, obligation, hidden),
        "actions": _actions(d, obligation_id),
    }


# --- inbox, memory, agents ----------------------------------------------------------------------


def inbox(d: ViewDeps) -> dict[str, object]:
    view, _ = build_inbox_view(d.store, d.ctx, d.clock.now(), minimal=d.minimal())
    return inbox_to_json(view)


_LEARNING = {
    LearningMode.DEVELOPMENT: "on",
    LearningMode.PAUSED: "paused",
    LearningMode.FROZEN: "frozen",
}
MAX_FACT_SLOTS = 200


def _origins(labels: Sequence[SourceLabel], hidden: bool) -> list[dict[str, object]]:
    """Where an item came from: each source's code-written label and its date. A gone source keeps
    its fixed phrase and no date. Under minimal replies the label is not sent."""
    return [
        {
            "label": None if hidden else s.phrase,
            "at": None if s.at is None or not s.live else _utc_text(s.at),
        }
        for s in labels
    ]


def _one_provider(labels: Sequence[SourceLabel]) -> str | None:
    """The provider key of a digest line's live sources when they share one (a line merged from
    a chat and a mail has none), so the app can say "from an email" or "from a chat"."""
    found = {s.provider for s in labels if s.live}
    return found.pop() if len(found) == 1 else None


def _last_used(note: Note) -> str | None:
    """`last_used_at` is stamped on save and on update, so only a later stamp is a real use."""
    if note.last_used_at in (note.created_at, note.updated_at):
        return None
    return _utc_text(note.last_used_at)


def _day_or_instant(moment: datetime | None, day: date | None) -> str | None:
    if moment is not None:
        return _utc_text(moment)
    return None if day is None else day.isoformat()


def _fact_value(value: object, names: Mapping[str, str]) -> str | None:
    """The value as language-neutral text: a name, an amount, a window's label or dates."""
    if isinstance(value, str):
        return clean_line(value, MAX_NOTE)
    if isinstance(value, Money):
        return value.display()  # the currency's own decimals, as in chat (JPY has none)
    if isinstance(value, EntityReference):
        return names.get(value.entity_id)
    if isinstance(value, TimeWindow):
        if value.label:
            return clean_line(value.label, 80)
        ends = (
            _day_or_instant(value.start, value.start_day),
            _day_or_instant(value.end, value.end_day),
        )
        return " / ".join(e for e in ends if e) or None
    return None


def _facts(d: ViewDeps, hidden: bool) -> list[dict[str, object]]:
    """The facts John holds now: each slot read through `FactService.query` at this instant, so
    retracted, erased, superseded and out-of-window facts never show as current."""
    now = d.clock.now()
    with d.store.db.reader() as conn:
        slots = conn.execute(
            "SELECT f.subject_id, f.predicate, e.display_name,"
            " (SELECT COUNT(DISTINCT s.target_fact_id) FROM fact_supersessions s"
            "  JOIN fact_changes c ON c.owner_id = s.owner_id AND c.fact_id = s.fact_id"
            "  WHERE s.owner_id = f.owner_id AND c.subject_id = f.subject_id"
            "  AND c.predicate = f.predicate) AS superseded"
            " FROM fact_slots f JOIN entities e ON e.owner_id = f.owner_id"
            " AND e.entity_id = f.subject_id WHERE f.owner_id = ?"
            # shortcut: the newest 200 slots only, upgrade with paging when an owner holds more.
            " ORDER BY f.updated_at DESC, f.predicate LIMIT ?",
            (d.ctx.owner_id, MAX_FACT_SLOTS),
        ).fetchall()
    service = FactService(d.store, d.clock)
    found: list[tuple[sqlite3.Row, FactQueryResult]] = []
    for slot in slots:
        try:
            result = service.query(
                d.ctx, EntityId(slot["subject_id"]), slot["predicate"], valid_at=now, known_at=now
            )
        except PaError:
            continue  # a slot over its read budget is left out, never half shown
        if result.assertions:
            found.append((slot, result))
    targets = {
        a.value.entity_id
        for _, r in found
        for a in r.assertions
        if isinstance(a.value, EntityReference)
    }
    names: dict[str, str] = {}
    if targets:
        with d.store.db.reader() as conn:
            for target in targets:
                entity = entity_in(conn, d.ctx, target)
                if entity is not None:
                    names[target] = entity.display_name
    refs = {
        f"event:{e.source_event_id}" for _, r in found for a in r.assertions for e in a.evidence
    }
    labels = label_sources(d.store, d.ctx, refs)
    out: list[dict[str, object]] = []
    for slot, result in found:
        for a in result.assertions:
            window = a.effective
            out.append(
                {
                    "id": short_id(a.fact_id),
                    "subject": _text(slot["display_name"], 100, hidden),
                    "predicate": a.predicate,
                    "value": None if hidden else _fact_value(a.value, names),
                    "valid_from": _day_or_instant(window.start, window.start_day),
                    "valid_to": _day_or_instant(window.end, window.end_day),
                    "valid_label": _text(window.label, 80, hidden),
                    "status": result.status.value,
                    "authority": a.authority.value,
                    "observed_at": _utc_text(a.observed_at),
                    "sources": _origins(
                        [labels[f"event:{e.source_event_id}"] for e in a.evidence], hidden
                    ),
                    "superseded_count": int(slot["superseded"]),
                }
            )
    return out


def memory(d: ViewDeps) -> dict[str, object]:
    """Everything John keeps, as stored: notes with their sources, the current temporal facts,
    the chat-digest lines and the skills. Kinds, relations and predicates are sent as their
    stored values; the app words them."""
    hidden = d.minimal()
    notes = [
        {
            "id": short_id(e.note.note_id),
            "kind": e.note.kind.value,
            "text": _text(e.note.text, MAX_NOTE, hidden),
            # Kept by the owner (never evicted) or managed by John: one stored bit, which pin
            # and unpin flip.
            "source": "owner" if e.note.source is NoteSource.OWNER_STATED else "derived",
            "last_used_at": _last_used(e.note),
            "created_at": _utc_text(e.note.created_at),
            "updated_at": _utc_text(e.note.updated_at),
            # A language preference is stored as a bare code ("en"): the app names it.
            "language": e.note.key == LANGUAGE_KEY,
            "sources": _origins(e.sources, hidden),
        }
        for e in MemoryView(d.store, d.clock).entries(d.ctx)
    ]
    items = digest_items(d.store, d.ctx, limit=500)
    digest_labels = label_sources(
        d.store, d.ctx, {f"event:{event}" for i in items for event in i.derived_from}
    )
    # Two lines are linked when they cite a common source event: structure only, never names.
    # Ids are those of this response (items is the whole 500-line read), so none dangles.
    by_event: dict[str, list[str]] = {}
    for i in items:
        for event in i.derived_from:
            by_event.setdefault(str(event), []).append(short_id(i.note_id))
    digest = [
        {
            "id": short_id(i.note_id),
            "kind": i.kind.value,
            "text": _text(i.text, MAX_NOTE, hidden),
            "relation": None if i.relation is None else i.relation.value,
            "when": _text(i.when, 60, hidden),
            "with_whom": _text(i.with_whom, 60, hidden),
            "about": _text(i.about, 60, hidden),
            "linked": sorted(
                {
                    other
                    for event in i.derived_from
                    for other in by_event[str(event)]
                    if other != short_id(i.note_id)
                }
            )[:20],
            "from_owner": i.from_owner,
            "recorded_at": _utc_text(i.recorded_at),
            "sources": _origins([digest_labels[f"event:{e}"] for e in i.derived_from], hidden),
            "provider": _one_provider([digest_labels[f"event:{e}"] for e in i.derived_from]),
        }
        for i in items
    ]
    registry = SkillRegistry(d.store, d.clock)
    skills = [
        {
            "name": _text(s.name, 80, hidden),
            "state": "off" if s.disabled_at is not None else "on",
            "learned_at": _utc_text(s.created_at),
        }
        for s in registry.chat_skills(d.ctx)
    ]
    policy = registry.learning_policy(d.ctx)
    return {
        "schema": 2,
        "notes": notes,
        "facts": _facts(d, hidden),
        "digest": digest,
        "digest_total": digest_total(d.store, d.ctx),
        "skills": skills,
        "learning": "off" if policy is None else _LEARNING[policy.mode],
    }


def _provider_of(d: ViewDeps, model_id: str) -> str | None:
    if model_id == d.settings.claude_model:
        return "anthropic"
    if model_id == d.settings.agent_model:
        return "local"
    return None


def agents(d: ViewDeps) -> dict[str, object]:
    now = d.clock.now()
    day = now.astimezone(_ZONE).date()
    start = datetime.combine(day, time.min, tzinfo=_ZONE).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=_ZONE).astimezone(UTC)
    runs: list[dict[str, object]] = []
    with d.store.db.reader() as conn:
        rows = conn.execute(
            "SELECT r.run_id, r.status, r.model_id, r.prompt_version, r.started_at,"
            " r.failure_category, e.calls_used, e.max_calls, e.active_ms_used,"
            " e.max_active_ms, j.obligation_id"
            " FROM runs r JOIN episodes e ON e.owner_id = r.owner_id"
            " AND e.episode_id = r.episode_id"
            " LEFT JOIN jobs j ON j.owner_id = r.owner_id AND j.job_id = r.job_id"
            " WHERE r.owner_id = ? ORDER BY r.started_at DESC, r.rowid DESC LIMIT ?",
            (d.ctx.owner_id, MAX_RUNS),
        ).fetchall()
        today_rows = conn.execute(
            "SELECT prompt_version FROM runs WHERE owner_id = ? AND started_at >= ?"
            " AND started_at < ?",
            (d.ctx.owner_id, to_text(start), to_text(end)),
        ).fetchall()
    for r in rows:
        runs.append(
            {
                "id": r["run_id"],
                "role": d.roles.get(r["prompt_version"]),
                "task_id": r["obligation_id"],
                "started_at": _utc_text(from_text(r["started_at"])),
                "calls_used": r["calls_used"],
                "calls_cap": r["max_calls"],
                "seconds": round(r["active_ms_used"] / 1000, 1),
                "seconds_cap": r["max_active_ms"] // 1000,
                "outcome": r["failure_category"] or r["status"],
                "provider": _provider_of(d, r["model_id"]),
            }
        )
    per_role = Counter(
        role for r in today_rows if (role := d.roles.get(r["prompt_version"])) is not None
    )
    return {
        "schema": 1,
        "runs": runs,
        "roles": [{"role": role, "runs_today": n} for role, n in sorted(per_role.items())],
    }
