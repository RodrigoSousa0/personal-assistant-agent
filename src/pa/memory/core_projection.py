"""Bounded deterministic Markdown views; canonical facts remain the only authority.

Pages live in SQLite so retention and epoch triggers can clear their private payload in
one transaction. A stale page is unreadable until explicit refresh; an erased page ID
never revives. Local links are references only and do not recursively hydrate pages.
"""

from __future__ import annotations

import importlib
import sqlite3
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from pa.core.canonical import canonical_json, content_hash
from pa.core.clock import OWNER_TIMEZONE, Clock, ensure_utc, to_owner_local
from pa.core.ids import EventId
from pa.core.models import (
    FactContext,
    FactReceipt,
    FeedbackCommand,
    FeedbackReceipt,
    MemoryPage,
    PageId,
    ProjectionRequest,
    ProjectionState,
    SourceEvent,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import entity_in, require_owner_channel, validate_evidence
from pa.memory.facts import FactService

_DESCRIPTION = "Deterministic view of retained canonical facts; typed owner corrections only."
_PAGE_ID = TypeAdapter(PageId)
_MAX_ASSERTIONS = 4
_MAX_SOURCES = 128
_MAX_PINS = 32
_MAX_MARKDOWN = 32768
_MAX_PAGE_BYTES = 131072
_MAX_REQUEST_BYTES = 8192


def _safe_id(page_id: str) -> str:
    try:
        return _PAGE_ID.validate_python(page_id)
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid local page identity") from exc


def _text(value: str) -> str:
    # Entities cannot start Markdown syntax, raw HTML, a bare external URL or a line break.
    # Do not use a fenced block: source text can contain its closing fence too.
    return "".join(char if char.isalnum() or char == " " else f"&#{ord(char)};" for char in value)


def _time(value: datetime) -> str:
    local = to_owner_local(value).isoformat(timespec="microseconds")
    return _text(f"{local} {OWNER_TIMEZONE}; UTC {to_text(value)}")


def _epoch(conn: sqlite3.Connection, ctx: TrustedContext) -> int:
    row = conn.execute(
        "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
    ).fetchone()
    if row is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "projection owner is unavailable")
    return row[0]


def _scope(conn: sqlite3.Connection, ctx: TrustedContext, request: ProjectionRequest) -> None:
    if entity_in(conn, ctx, request.subject_id) is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "projection subject is unavailable")
    for connection_id in request.connection_ids:
        if (
            conn.execute(
                "SELECT 1 FROM connections WHERE owner_id=? AND connection_id=?",
                (ctx.owner_id, connection_id),
            ).fetchone()
            is None
        ):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "selected connection is unavailable")
    for target in request.links:
        # A local ID cannot select another owner's identically named page. Stale targets
        # may be linked, but their bodies still require the normal current-page read gate.
        if (
            conn.execute(
                "SELECT 1 FROM memory_pages WHERE owner_id=? AND page_id=? AND state<>'erased'",
                (ctx.owner_id, target),
            ).fetchone()
            is None
        ):
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "linked owned page is unavailable")


def _sources(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    request: ProjectionRequest,
    facts: tuple[FactContext, ...],
    cutoff: datetime,
) -> dict[EventId, SourceEvent]:
    events: dict[EventId, SourceEvent] = {}
    for slot in facts:
        for assertion in slot.assertions:
            if assertion.owner_id != ctx.owner_id or assertion.recorded_at > cutoff:
                raise PaError(ErrorCategory.STALE_REVISION, "projection assertion is unavailable")
            row = conn.execute(
                "SELECT revision,erased,payload_json IS NOT NULL AS has_payload,"
                "recorded_at,observed_at,subject_id,predicate"
                " FROM fact_changes WHERE owner_id=? AND fact_id=?",
                (ctx.owner_id, assertion.fact_id),
            ).fetchone()
            if (
                row is None
                or row["erased"]
                or not row["has_payload"]
                or row["revision"] != assertion.revision
                or row["recorded_at"] > to_text(cutoff)
                or row["observed_at"] > to_text(cutoff)
                or row["subject_id"] != request.subject_id
                or row["predicate"] != slot.predicate
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "projection fact pin changed")
            for ref in assertion.evidence:
                if ref.observed_at > cutoff:
                    raise PaError(ErrorCategory.STALE_REVISION, "projection support is future")
                event, _ = validate_evidence(conn, ctx, ref, connection_ids=request.connection_ids)
                events[ref.source_event_id] = event
                if len(events) > _MAX_SOURCES:
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED, "projection support limit exceeded"
                    )
    return events


def _render(
    ctx: TrustedContext,
    request: ProjectionRequest,
    revision: int,
    epoch: int,
    cutoff: datetime,
    facts: tuple[FactContext, ...],
    events: dict[EventId, SourceEvent],
) -> str:
    lines = [
        f"# {request.page_id}",
        "",
        _DESCRIPTION,
        "",
        f"- Owner: {_text(str(ctx.owner_id))}",
        f"- Subject: {_text(str(request.subject_id))}",
        f"- Page revision: {revision}",
        f"- Owner epoch: {epoch}",
        f"- Knowledge cutoff: {_time(cutoff)}",
        f"- Valid at: {_time(request.valid_at)}",
        "",
        "## Facts",
        "",
    ]
    for slot in facts:
        lines.extend(
            (
                f"### {_text(slot.predicate)}",
                "",
                f"Status: {slot.status.value}; truncated: {str(slot.truncated).lower()}",
                "",
            )
        )
        for assertion in slot.assertions:
            value = canonical_json(assertion.value).decode("utf-8")
            effective = canonical_json(assertion.effective).decode("utf-8")
            lines.extend(
                (
                    f"- Value: {_text(value)}",
                    f"  - Fact: {_text(str(assertion.fact_id))}; revision: {assertion.revision}",
                    f"  - Authority: {assertion.authority.value}",
                    f"  - Effective: {_text(effective)}",
                    f"  - Observed: {_time(assertion.observed_at)}",
                    f"  - Recorded: {_time(assertion.recorded_at)}",
                )
            )
            for ref in assertion.evidence:
                lines.append(
                    f"  - Support: {_text(str(ref.source_event_id))};"
                    f" provider revision: {_text(ref.revision)};"
                    f" span: {ref.span_start} to {ref.span_end}"
                )
        lines.append("")
    lines.extend(("## Sources", ""))
    for event_id in sorted(events):
        event = events[event_id]
        lines.append(
            f"- {_text(str(event_id))}; connection: {_text(str(event.connection_id))};"
            f" generation: {event.connection_generation};"
            f" provider revision: {_text(event.revision)};"
            f" observed: {_time(event.observed_at)};"
            f" source anchor: {_text(canonical_json(event.anchor).decode('utf-8'))}"
        )
    lines.extend(("", "## Local links", ""))
    lines.extend(f"- [{target}]({target}.md)" for target in sorted(request.links))
    markdown = "\n".join(lines) + "\n"
    if len(markdown) > _MAX_MARKDOWN:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "projection Markdown limit exceeded")
    return markdown


class ProjectionService:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def publish(self, ctx: TrustedContext, request: ProjectionRequest) -> MemoryPage:
        require_owner_channel(ctx)
        try:
            # model_copy deliberately skips validation, including nested values.
            request = ProjectionRequest.model_validate(request.model_dump(mode="python"))
        except (ValidationError, AttributeError) as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid projection request") from exc
        request_json = canonical_json(request)
        if len(request_json) > _MAX_REQUEST_BYTES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "projection request limit exceeded")
        cutoff = ensure_utc(self._clock.now())
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            epoch = _epoch(conn, ctx)
            _scope(conn, ctx, request)
        facts_service = FactService(self._store, self._clock)
        contexts: list[FactContext] = []
        for predicate in request.predicates:
            result = facts_service.query(
                ctx,
                request.subject_id,
                predicate,
                valid_at=request.valid_at,
                known_at=cutoff,
                connection_ids=request.connection_ids,
            )
            contexts.append(
                FactContext(
                    subject_id=request.subject_id,
                    predicate=predicate,
                    status=result.status,
                    assertions=result.assertions[:_MAX_ASSERTIONS],
                    truncated=result.truncated or len(result.assertions) > _MAX_ASSERTIONS,
                )
            )
        facts = tuple(contexts)
        pins = tuple(
            FactReceipt(fact_id=a.fact_id, revision=a.revision)
            for slot in facts
            for a in slot.assertions
        )
        if len(pins) > _MAX_PINS:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "projection fact pin limit exceeded")
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            events = _sources(conn, ctx, request, facts, cutoff)
        markdown = _render(
            ctx, request, request.expected_revision + 1, epoch, cutoff, facts, events
        )
        page = MemoryPage(
            owner_id=ctx.owner_id,
            request=request,
            revision=request.expected_revision + 1,
            owner_epoch=epoch,
            cutoff=cutoff,
            description=_DESCRIPTION,
            facts=facts,
            source_event_ids=tuple(sorted(events)),
            fact_pins=pins,
            markdown=markdown,
            content_hash=content_hash(markdown),
        )
        page_json = canonical_json(page)
        if len(page_json) > _MAX_PAGE_BYTES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "projection payload limit exceeded")
        with self._store.writer.transaction() as conn:
            if _epoch(conn, ctx) != epoch:
                raise PaError(ErrorCategory.STALE_REVISION, "projection epoch changed")
            existing = conn.execute(
                "SELECT revision,state,updated_at FROM memory_pages WHERE owner_id=? AND page_id=?",
                (ctx.owner_id, request.page_id),
            ).fetchone()
            if existing is not None and existing["state"] == ProjectionState.ERASED.value:
                raise PaError(
                    ErrorCategory.SOURCE_UNAVAILABLE, "erased page identity cannot revive"
                )
            revision = 0 if existing is None else existing["revision"]
            if revision != request.expected_revision or (
                existing is not None and existing["updated_at"] > to_text(cutoff)
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "projection revision changed")
            _scope(conn, ctx, request)
            _sources(conn, ctx, request, facts, cutoff)
            conn.execute(
                "INSERT INTO memory_pages (owner_id,page_id,revision,owner_epoch,request_json,"
                "page_json,content_hash,state,updated_at) VALUES (?,?,?,?,?,?,?,'ready',?)"
                " ON CONFLICT(owner_id,page_id) DO UPDATE SET revision=excluded.revision,"
                "owner_epoch=excluded.owner_epoch,request_json=excluded.request_json,"
                "page_json=excluded.page_json,content_hash=excluded.content_hash,state='ready',"
                "updated_at=excluded.updated_at",
                (
                    ctx.owner_id,
                    request.page_id,
                    page.revision,
                    epoch,
                    request_json.decode("utf-8"),
                    page_json.decode("utf-8"),
                    page.content_hash,
                    to_text(cutoff),
                ),
            )
            conn.execute(
                "DELETE FROM memory_page_sources WHERE owner_id=? AND page_id=?",
                (ctx.owner_id, request.page_id),
            )
            conn.executemany(
                "INSERT INTO memory_page_sources(owner_id,page_id,source_event_id) VALUES (?,?,?)",
                ((ctx.owner_id, request.page_id, event_id) for event_id in page.source_event_ids),
            )
        return page

    def get(self, ctx: TrustedContext, page_id: str) -> MemoryPage | None:
        """Admit a read-only local handoff in the same order as retention changes.

        A WAL reader alone could outlive an acknowledged erase. The short writer fence
        serializes final validation with erasure without mutating the page or claiming
        to retract a copy already admitted to the caller.
        """
        page_id = _safe_id(page_id)
        with self._store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM memory_pages WHERE owner_id=? AND page_id=? AND state='ready'"
                " AND length(CAST(page_json AS BLOB))<=?",
                (ctx.owner_id, page_id, _MAX_PAGE_BYTES),
            ).fetchone()
            if row is None or row["owner_epoch"] != _epoch(conn, ctx):
                return None
            try:
                page = MemoryPage.model_validate_json(row["page_json"])
                if (
                    page.owner_id != ctx.owner_id
                    or page.page_id != page_id
                    or page.revision != row["revision"]
                    or page.owner_epoch != row["owner_epoch"]
                    or page.content_hash != row["content_hash"]
                    or page.cutoff > ensure_utc(self._clock.now())
                ):
                    return None
                _scope(conn, ctx, page.request)
                events = _sources(conn, ctx, page.request, page.facts, page.cutoff)
                pins = tuple(
                    FactReceipt(fact_id=a.fact_id, revision=a.revision)
                    for slot in page.facts
                    for a in slot.assertions
                )
                if tuple(sorted(events)) != page.source_event_ids or pins != page.fact_pins:
                    return None
            except (ValidationError, PaError):
                return None
            return page

    def refresh(self, ctx: TrustedContext, page_id: str) -> MemoryPage | None:
        require_owner_channel(ctx)
        page_id = _safe_id(page_id)
        with self._store.db.reader() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT request_json,revision,state FROM memory_pages"
                " WHERE owner_id=? AND page_id=?",
                (ctx.owner_id, page_id),
            ).fetchone()
            if row is None or row["state"] == ProjectionState.ERASED.value:
                return None
            try:
                request = ProjectionRequest.model_validate_json(row["request_json"])
            except ValidationError as exc:
                raise PaError(ErrorCategory.INVALID_INPUT, "invalid stored page request") from exc
            # A surviving mixed page can outlive a linked page's last source. Drop only
            # canonical owned tombstones; unknown/foreign targets still fail normal scope
            # validation. Publication rechecks the remaining links and owner epoch.
            links = []
            for target in request.links:
                linked = conn.execute(
                    "SELECT state FROM memory_pages WHERE owner_id=? AND page_id=?",
                    (ctx.owner_id, target),
                ).fetchone()
                if linked is None or linked["state"] != ProjectionState.ERASED.value:
                    links.append(target)
            request = request.model_copy(
                update={"expected_revision": row["revision"], "links": tuple(links)}
            )
        return self.publish(ctx, request)

    def submit_edit(
        self, ctx: TrustedContext, page_id: str, expected_hash: str, command: FeedbackCommand
    ) -> FeedbackReceipt:
        require_owner_channel(ctx)
        page_id = _safe_id(page_id)
        try:
            command = FeedbackCommand.model_validate(command.model_dump(mode="python"))
            if command.page_id is not None and (
                command.page_id != page_id or command.expected_page_hash != expected_hash
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "edit page pins disagree")
            data = command.model_dump(mode="python")
            data.update(page_id=page_id, expected_page_hash=expected_hash)
            pinned = FeedbackCommand.model_validate(data)
        except (ValidationError, AttributeError) as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid typed page edit") from exc
        # Receipt replay must precede the feedback service's page CAS: an identical already
        # accepted edit remains replayable after that edit invalidates its original page.
        feedback = importlib.import_module("pa.memory.feedback")
        return feedback.FeedbackService(self._store, self._clock).apply(ctx, pinned)
