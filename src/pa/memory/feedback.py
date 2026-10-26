"""Authenticated owner feedback shares the fact writer and retains only minimal receipts."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from typing import TYPE_CHECKING

from pydantic import ValidationError

from pa.core.canonical import payload_hash
from pa.core.clock import Clock
from pa.core.ids import FactId
from pa.core.models import (
    FactReceipt,
    FeedbackCommand,
    FeedbackKind,
    FeedbackReceipt,
    LearningEvent,
    LearningEventKind,
    MemoryPage,
    ProjectionRequest,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import to_text
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.memory.facts import FactService

if TYPE_CHECKING:
    from pa.skills.learning import LearningService

# The family whose procedures an owner's style, timing and preference corrections tune.
LEARNING_FAMILY = "task-slot-preparation"
_LEARNING_KINDS = frozenset({FeedbackKind.STYLE, FeedbackKind.TIMING, FeedbackKind.PREFERENCE})


def correction_event_id(feedback_key: str) -> str:
    """Deterministic lesson id, so a replay or a reconcile pass can never double-count it."""
    return "correction:" + feedback_key


_NAMESPACES = {
    FeedbackKind.PREFERENCE: "preference.",
    FeedbackKind.STYLE: "style.",
    FeedbackKind.TIMING: "timing.",
}
_PERMISSION_WORDS = frozenset(
    {
        "permission",
        "permissions",
        "policy",
        "policies",
        "capability",
        "capabilities",
        "approval",
        "approvals",
        "consent",
    }
)


class FeedbackService:
    def __init__(self, store: Store, clock: Clock, learning: LearningService | None = None) -> None:
        self._store = store
        self._clock = clock
        self._facts = FactService(store, clock)
        self._learning = learning

    def apply(self, ctx: TrustedContext, command: FeedbackCommand) -> FeedbackReceipt:
        require_owner_channel(ctx)
        try:
            # Frozen records can still be copied without validation, including nested deltas.
            command = FeedbackCommand.model_validate(command.model_dump())
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid feedback command") from exc
        self._validate_kind(command)
        digest = payload_hash(command)
        with self._store.writer.transaction() as conn:
            previous = conn.execute(
                "SELECT payload_hash,fact_id,fact_revision FROM feedback_receipts"
                " WHERE owner_id=? AND feedback_key=?",
                (ctx.owner_id, command.feedback_key),
            ).fetchone()
            if previous is not None:
                if previous["payload_hash"] != digest:
                    raise PaError(ErrorCategory.INVALID_INPUT, "feedback key has different content")
                # Correction invalidates its page, and erasure removes private fact payloads.
                # A retry therefore returns this content-free receipt before page/source CAS.
                receipt = FeedbackReceipt(
                    feedback_key=command.feedback_key,
                    fact=FactReceipt(
                        fact_id=FactId(previous["fact_id"]), revision=previous["fact_revision"]
                    ),
                )
            else:
                if command.page_id is not None:
                    self._validate_page(conn, ctx, command)
                fact = self._facts.apply_in(conn, ctx, command.delta)
                conn.execute(
                    "INSERT INTO feedback_receipts (owner_id,feedback_key,kind,payload_hash,"
                    "fact_id,fact_revision,recorded_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        ctx.owner_id,
                        command.feedback_key,
                        command.kind.value,
                        digest,
                        fact.fact_id,
                        fact.revision,
                        to_text(self._clock.now()),
                    ),
                )
                receipt = FeedbackReceipt(feedback_key=command.feedback_key, fact=fact)
        self._record_learning(ctx, command)
        return receipt

    def _record_learning(self, ctx: TrustedContext, command: FeedbackCommand) -> None:
        """Queue an owner-correction lesson once the feedback has committed.

        This runs outside the feedback transaction, on first application and on a replay alike,
        so a crash between the commit and this call is repaired by the caller's retry; the
        lesson is idempotent by id. A failure here must not undo or hide committed feedback,
        so a typed refusal (for example evidence erased in between) leaves no lesson.
        """
        if self._learning is None or command.kind not in _LEARNING_KINDS:
            return
        event = LearningEvent(
            learning_event_id=correction_event_id(command.feedback_key),
            owner_id=ctx.owner_id,
            family=LEARNING_FAMILY,
            kind=LearningEventKind.OWNER_CORRECTION,
            trace_event_ids=tuple(
                dict.fromkeys(ref.source_event_id for ref in command.delta.evidence)
            ),
            feedback_key=command.feedback_key,
            recorded_at=self._clock.now(),
        )
        try:
            self._learning.record(ctx, event)
        except PaError:
            return

    @staticmethod
    def _validate_kind(command: FeedbackCommand) -> None:
        predicate = command.delta.predicate
        normalized = unicodedata.normalize("NFKC", predicate).casefold()
        words = set(re.findall(r"[a-z0-9]+", normalized))
        if command.kind is FeedbackKind.PERMISSION or words & _PERMISSION_WORDS:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "memory feedback cannot change permissions"
            )
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", predicate):
            raise PaError(ErrorCategory.INVALID_INPUT, "feedback predicate is not a canonical name")
        namespace = _NAMESPACES.get(command.kind)
        if namespace is not None:
            if not predicate.startswith(namespace):
                raise PaError(ErrorCategory.INVALID_INPUT, "feedback kind does not match predicate")
        elif any(predicate.startswith(prefix) for prefix in _NAMESPACES.values()):
            raise PaError(
                ErrorCategory.INVALID_INPUT, "fact feedback cannot change another category"
            )

    @staticmethod
    def _validate_page(
        conn: sqlite3.Connection, ctx: TrustedContext, command: FeedbackCommand
    ) -> None:
        row = conn.execute(
            "SELECT p.*,v.epoch AS current_epoch FROM memory_pages p JOIN context_versions v"
            " ON v.owner_id=p.owner_id WHERE p.owner_id=? AND p.page_id=?",
            (ctx.owner_id, command.page_id),
        ).fetchone()
        if (
            row is None
            or row["state"] != "ready"
            or row["page_json"] is None
            or row["owner_epoch"] != row["current_epoch"]
            or row["content_hash"] != command.expected_page_hash
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "memory page changed or is unavailable")
        try:
            page = MemoryPage.model_validate_json(row["page_json"])
            request = ProjectionRequest.model_validate_json(row["request_json"])
        except ValidationError as exc:
            raise PaError(ErrorCategory.STALE_REVISION, "memory page is unavailable") from exc
        if (
            page.owner_id != ctx.owner_id
            or page.request != request
            or page.page_id != command.page_id
            or page.revision != row["revision"]
            or page.owner_epoch != row["current_epoch"]
            or page.content_hash != row["content_hash"]
        ):
            raise PaError(ErrorCategory.STALE_REVISION, "memory page pins changed")
        if (
            request.subject_id != command.delta.subject_id
            or command.delta.predicate not in request.predicates
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "feedback is outside the memory page scope")
