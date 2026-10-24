"""One actual request, then a fenced, one-use LOCAL draft handoff.

The writer is the linearization boundary shared with source erasure. D6 still owns
external delivery and its drain/ack protocol; a local take cannot retract prior delivery.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic import ValidationError

from pa.agents.context_builder import ContextBuilder
from pa.core.canonical import canonical_json, payload_hash
from pa.core.clock import Clock
from pa.core.ids import new_id
from pa.core.models import (
    BuiltContext,
    CompiledPrompt,
    ContextDraft,
    ContextRequest,
    ContextTicket,
    ContextTrace,
    FactQueryStatus,
    PreparedContext,
    PromptMaterial,
    RequestAccounting,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.facts import FactService


class OutputGate:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def prepare(
        self,
        ctx: TrustedContext,
        built: BuiltContext,
        materials: tuple[PromptMaterial, ...] = (),
    ) -> PreparedContext:
        from pa.agents.prompt_compiler import compile_prompt

        prompt = compile_prompt(ctx, built, materials)
        self._validate_support(ctx, prompt)
        ticket = ContextTicket(
            request_id=new_id("context"),
            owner_id=ctx.owner_id,
            owner_epoch=prompt.selection.owner_epoch,
            nonce=new_id("nonce"),
            prompt_hash=payload_hash(prompt),
        )
        # No source text, procedure, repair or prompt is persisted in the manifest.
        manifest = {"source_ids": prompt.source_ids}
        with self._store.writer.transaction() as conn:
            self._epoch(conn, ctx, ticket)
            conn.execute(
                "INSERT INTO context_buffers (request_id,owner_id,owner_epoch,nonce,prompt_hash,"
                "state,trace_json,manifest_json,created_at) VALUES (?,?,?,?,?,'prepared',?,?,?)",
                (
                    ticket.request_id,
                    ctx.owner_id,
                    ticket.owner_epoch,
                    ticket.nonce,
                    ticket.prompt_hash,
                    canonical_json(prompt.trace).decode(),
                    canonical_json(manifest).decode(),
                    to_text(self._clock.now()),
                ),
            )
        return PreparedContext(ticket=ticket, prompt=prompt)

    @contextmanager
    def observe(self, ctx: TrustedContext, prepared: PreparedContext) -> Iterator[None]:
        from pa.agents.request_guard import observe_requests

        try:
            prepared = PreparedContext.model_validate(prepared.model_dump())
        except ValidationError as exc:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "invalid prepared context") from exc
        ticket, prompt = prepared.ticket, prepared.prompt
        if payload_hash(prompt) != ticket.prompt_hash:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "prepared prompt pin does not match")
        with self._store.db.reader() as conn:
            self._row(conn, ctx, ticket, "prepared")

        def admit(accounting: RequestAccounting, body: dict[str, Any]) -> None:
            expected_messages = [
                {"role": "system", "content": prompt.system_prompt},
                {"role": "user", "content": prompt.user_prompt},
            ]
            if (
                body.get("messages") != expected_messages
                or not self._schema_matches(body.get("response_format"), prompt)
                or body.get("tools") not in (None, [])
            ):
                raise PaError(
                    ErrorCategory.PERMISSION_DENIED, "request differs from prepared prompt"
                )
            trace = prompt.trace.model_copy(
                update={
                    "admitted_event_ids": prompt.planned_event_ids,
                    "admitted_fact_ids": prompt.planned_fact_ids,
                    "admitted_material_ids": prompt.planned_material_ids,
                    "accounting": accounting,
                    "estimated_input_tokens": accounting.estimated_input_tokens,
                }
            )
            trace = ContextTrace.model_validate(trace.model_dump())
            with self._store.writer.transaction() as conn:
                self._row(conn, ctx, ticket, "prepared")
                conn.execute(
                    "UPDATE context_buffers SET state='admitted',trace_json=? WHERE request_id=?",
                    (canonical_json(trace).decode(), ticket.request_id),
                )

        try:
            with observe_requests(admit):
                yield
        except Exception as exc:
            # Some SDK versions wrap hook failures. Preserve our typed denial for callers.
            cause: BaseException | None = exc
            while cause is not None:
                if isinstance(cause, PaError):
                    if cause is exc:
                        raise
                    raise cause from exc
                cause = cause.__cause__
            raise
        with self._store.db.reader() as conn:
            self._row(conn, ctx, ticket, "admitted")

    @staticmethod
    def _schema_matches(response_format: object, prompt: CompiledPrompt) -> bool:
        if not isinstance(response_format, dict) or response_format.get("type") != "json_schema":
            return False
        wrapper = response_format.get("json_schema")
        if (
            not isinstance(wrapper, dict)
            or wrapper.get("name") != "ContextDraft"
            or set(response_format) != {"type", "json_schema"}
            or set(wrapper) - {"name", "schema", "strict", "description"}
        ):
            return False
        expected = json.loads(prompt.output_schema_json)
        description = expected.get("description")
        if wrapper.get("schema") == expected:
            return wrapper.get("description") in (None, description)
        # Agent relocates the root docstring to the native wrapper. No constraints or
        # nested descriptions may change, and even this annotation remains pinned.
        expected.pop("description", None)
        return wrapper.get("schema") == expected and wrapper.get("description") == description

    def publish(self, ctx: TrustedContext, ticket: ContextTicket, draft: ContextDraft) -> None:
        try:
            draft = ContextDraft.model_validate(draft.model_dump())
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid context draft") from exc
        encoded = canonical_json(draft)
        if len(encoded) > 16384:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "local draft exceeds buffer limit")
        with self._store.writer.transaction() as conn:
            row = self._row(conn, ctx, ticket, "admitted")
            support = json.loads(row["manifest_json"])["source_ids"]
            if not set(draft.cited_event_ids) <= set(support):
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "draft cites evidence outside its request"
                )
            conn.execute(
                "UPDATE context_buffers SET state='ready',output_json=? WHERE request_id=?",
                (encoded.decode(), ticket.request_id),
            )

    def take(self, ctx: TrustedContext, ticket: ContextTicket) -> ContextDraft | None:
        with self._store.writer.transaction() as conn:
            row = self._row(conn, ctx, ticket)
            if row["state"] == "consumed":
                return None
            if row["state"] != "ready":
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "local draft is not ready")
            draft = ContextDraft.model_validate_json(row["output_json"])
            conn.execute(
                "UPDATE context_buffers SET state='consumed',output_json=NULL WHERE request_id=?",
                (ticket.request_id,),
            )
        return draft

    def trace(self, ctx: TrustedContext, ticket: ContextTicket) -> ContextTrace:
        with self._store.db.reader() as conn:
            row = self._row(conn, ctx, ticket)
            return ContextTrace.model_validate_json(row["trace_json"])

    @staticmethod
    def _epoch(conn: sqlite3.Connection, ctx: TrustedContext, ticket: ContextTicket) -> None:
        if ctx.owner_id != ticket.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "context belongs to another owner")
        epoch = conn.execute(
            "SELECT epoch FROM context_versions WHERE owner_id=?", (ctx.owner_id,)
        ).fetchone()
        if epoch is None or epoch[0] != ticket.owner_epoch:
            raise PaError(ErrorCategory.STALE_REVISION, "context changed before local publication")

    @classmethod
    def _row(
        cls,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        ticket: ContextTicket,
        state: str | None = None,
    ) -> sqlite3.Row:
        if ctx.owner_id != ticket.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "context belongs to another owner")
        row = conn.execute(
            "SELECT * FROM context_buffers WHERE owner_id=? AND request_id=?",
            (ctx.owner_id, ticket.request_id),
        ).fetchone()
        if (
            row is None
            or row["nonce"] != ticket.nonce
            or row["prompt_hash"] != ticket.prompt_hash
            or row["owner_epoch"] != ticket.owner_epoch
        ):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "context ticket does not match")
        cls._epoch(conn, ctx, ticket)
        if row["state"] == "invalidated":
            raise PaError(ErrorCategory.STALE_REVISION, "context ticket was invalidated")
        if state is not None and row["state"] != state:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "context ticket already used or not admitted"
            )
        return row

    def _validate_support(self, ctx: TrustedContext, prompt: CompiledPrompt) -> None:
        selection = prompt.selection
        if selection.cutoff > self._clock.now():
            raise PaError(ErrorCategory.INVALID_INPUT, "context cutoff is in the future")
        request = ContextRequest(
            condition=selection.condition,
            connection_ids=selection.connection_ids,
            trigger_event_ids=tuple(e.evidence.source_event_id for e in selection.trigger),
            cutoff=selection.cutoff,
            valid_at=selection.valid_at,
        )
        # Reuse the canonical source checks; compilation never authorizes caller-built excerpts.
        builder = ContextBuilder(self._store, self._clock)
        builder._check_excerpts(ctx, request, selection.trigger, complete=True)
        builder._check_excerpts(ctx, request, selection.history)
        builder._check_candidates(
            ctx,
            request,
            tuple(
                dict.fromkeys(
                    (
                        *prompt.source_ids,
                        *prompt.trace.candidate_event_ids,
                        *prompt.trace.selected_event_ids,
                    )
                )
            ),
        )
        service = FactService(self._store, self._clock)
        for slot in selection.facts:
            actual = service.query(
                ctx,
                slot.subject_id,
                slot.predicate,
                valid_at=selection.valid_at,
                known_at=selection.cutoff,
                connection_ids=selection.connection_ids,
            )
            if any(a not in actual.assertions for a in slot.assertions) or (
                slot.status is FactQueryStatus.SUPPORTED
                and (actual.status is not FactQueryStatus.SUPPORTED or actual.truncated)
            ):
                raise PaError(ErrorCategory.STALE_REVISION, "fact projection does not match")
        with self._store.db.reader() as conn:
            for fact_id in prompt.trace.selected_fact_ids:
                row = conn.execute(
                    "SELECT recorded_at,observed_at,erased FROM fact_changes"
                    " WHERE owner_id=? AND fact_id=?",
                    (ctx.owner_id, fact_id),
                ).fetchone()
                if (
                    row is None
                    or row["erased"]
                    or row["recorded_at"] > to_text(selection.cutoff)
                    or row["observed_at"] > to_text(selection.cutoff)
                ):
                    raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "fact origin is unavailable")
            for item in selection.operational:
                row = conn.execute(
                    "SELECT state,revision,evidence_json FROM obligations"
                    " WHERE owner_id=? AND obligation_id=?",
                    (ctx.owner_id, item.obligation_id),
                ).fetchone()
                if (
                    row is None
                    or row["state"] != item.state.value
                    or row["revision"] != item.revision
                ):
                    raise PaError(ErrorCategory.STALE_REVISION, "operational ledger changed")
                support = {ref["source_event_id"] for ref in json.loads(row["evidence_json"])}
                if not set(item.source_event_ids) <= support:
                    raise PaError(ErrorCategory.INVALID_INPUT, "ledger support does not match")
