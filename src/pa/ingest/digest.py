"""The chat digest step (D3.21; AD-31 clarification of 2 November).

Chats are input, not memory. After a window has been triaged, one tool-free, thinking-off model
call reads its new messages and returns a few typed items: people and how they relate to the
owner, preferences, plans, facts about the owner. Code validates them, maps the message numbers
the model cites to real event IDs, and stores them as chat-digest notes (`pa.memory.digest`)
that list those events, so erasing a chat removes what only that chat supports. Once the digest
has run, the raw text of the window may be dropped (`pa.db.retention`).

* One call per window, counted in a persisted episode (`digest:<window>`) and checked against the
  budget before the call, with the full prompt and schema counted before it is sent. A window
  whose messages hold no text is *skipped*: a completed run with no call.
* The model's answer is untrusted data: it is validated as a typed record, the evidence is
  checked against the window's own message numbers, every text is cleaned to one line, and
  nothing in it is executed or taken as an instruction. Items are third-party derived.
* A run is recorded in `runs` under the digest prompt version, with the window. That row is the
  marker retention reads: the window is *digested* when a completed run exists, or after
  `MAX_DIGEST_ATTEMPTS` failed ones (a window the model cannot read must not hold its text for
  ever). A model that could not be reached records nothing: the call is given back and the
  caller waits.
* No text of a message reaches a log or an error.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from anyio import fail_after
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import ModelAPIError, UnexpectedModelBehavior
from pydantic_ai.models import Model
from pydantic_ai.usage import RunUsage

from pa.agents.agent_template import load_template
from pa.agents.context_budget import TRIAGE_BUDGET
from pa.agents.llm import is_guarded_model
from pa.agents.roles import DIGEST
from pa.core.clock import Clock
from pa.core.ids import RunId, new_id
from pa.core.models import RunOutcome, RunStatus, TrustedContext
from pa.core.results import ErrorCategory, Failure, PaError
from pa.db.retention import FINAL_STAGE, MAX_DIGEST_ATTEMPTS, PARTIAL_STAGE, digest_done_sql
from pa.db.runs import EpisodeRepository, RunRepository
from pa.db.store import Store
from pa.db.windows import WindowRepository
from pa.ingest.chat_gate import ChatAccess, ChatGate
from pa.ingest.triage import TriageMessage, _owner_wrote, build_triage_context
from pa.ingest.triage_fit import estimate_tokens
from pa.ingest.triage_job import never_reached_model
from pa.ingest.triage_prompt import flatten
from pa.memory.digest import (
    MAX_SOURCES_PER_ITEM,
    DigestFields,
    DigestItem,
    DigestKind,
    Relation,
    write_digest_items,
)

__all__ = [
    "DIGEST_TEMPLATE_FILE",
    "DigestExtraction",
    "DigestOutcome",
    "digest_next_window",
    "digest_prompt_version",
    "digest_window",
    "pending_windows",
]

_LOG = logging.getLogger(__name__)

DIGEST_TEMPLATE_FILE = "digest.agent.md"
MAX_ITEMS = 8
MAX_MESSAGES_CITED = 20


class DigestItemOut(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: DigestKind
    text: str = Field(min_length=1, max_length=200)
    relation: Relation | None = None
    when: str | None = Field(default=None, max_length=80)
    with_whom: str | None = Field(default=None, max_length=80)
    about: str | None = Field(default=None, max_length=80)
    messages: list[int] = Field(min_length=1, max_length=MAX_MESSAGES_CITED)


class DigestExtraction(BaseModel):
    """What the model returns for one window. Untrusted until `_checked` has read it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # "Nothing to keep" arrives as `{}` or `{"items": null}` from the 4B model as often as `[]`
    # (DIGEST-EMPTY); all three mean no items. Non-empty items stay strictly validated.
    items: list[DigestItemOut] = Field(default_factory=list, max_length=MAX_ITEMS)

    @field_validator("items", mode="before")
    @classmethod
    def _null_is_empty(cls, value: object) -> object:
        return [] if value is None else value


class DigestOutcome(StrEnum):
    DIGESTED = "digested"  # a call was made and its items were stored (possibly none)
    SKIPPED = "skipped"  # nothing new to read: no call
    FAILED = "failed"  # recorded as failed; tried again until MAX_DIGEST_ATTEMPTS unless final
    UNAVAILABLE = "unavailable"  # the model could not be reached: nothing recorded, wait
    NONE = "none"  # no window is waiting


def digest_prompt_version() -> str:
    """The prompt version retention and the runs agree on: the template's content hash."""
    return load_template(DIGEST_TEMPLATE_FILE).prompt_version


def pending_windows(
    store: Store,
    ctx: TrustedContext,
    providers: Collection[str],
    *,
    limit: int = 1,
    chat_gate: ChatGate | None = None,
) -> tuple[str, ...]:
    """Closed windows of the given providers whose triage job succeeded and that have no
    finished digest, oldest first. A window the digest cannot read stays out after its attempts,
    and so does one read only in part (its run says so) and one whose chat the owner excluded or
    whose exclusions cannot be read (`chat_gate`)."""
    if not providers:
        return ()
    marks = ", ".join("?" for _ in providers)
    done = digest_done_sql("w", digest_prompt_version())
    found: list[str] = []
    with store.db.reader() as conn:
        rows = conn.execute(
            "SELECT w.window_id, w.resource_id, k.provider FROM conversation_windows w"  # noqa: S608 - code-owned fragments
            " JOIN connections k"
            " ON k.owner_id = w.owner_id AND k.connection_id = w.connection_id"
            f" WHERE w.owner_id = ? AND w.state = 'closed' AND k.provider IN ({marks})"
            " AND EXISTS (SELECT 1 FROM jobs t WHERE t.owner_id = w.owner_id"
            " AND t.kind = 'triage_window' AND t.state = 'succeeded' AND t.source_event_id ="
            " (SELECT x.event_id FROM window_events x WHERE x.window_id = w.window_id"
            " ORDER BY x.position DESC LIMIT 1))"
            f" AND NOT {done}"
            " AND NOT EXISTS (SELECT 1 FROM runs p WHERE p.owner_id = w.owner_id"
            " AND p.window_id = w.window_id AND p.status = 'completed'"
            " AND p.failure_stage LIKE ?)"
            " ORDER BY w.closed_at, w.window_id",
            (ctx.owner_id, *providers, PARTIAL_STAGE + "%"),
        )
        for row in rows:
            if chat_gate is not None and (
                chat_gate(row["provider"], row["resource_id"]) is not ChatAccess.OPEN
            ):
                continue
            found.append(row["window_id"])
            if len(found) == limit:
                break
    return tuple(found)


def _numbered(messages: Sequence[TriageMessage]) -> list[str]:
    return [f"[{number}] {message.line}" for number, message in enumerate(messages, start=1)]


def _prompt(messages: Sequence[TriageMessage]) -> str:
    return "NEW messages:\n" + "\n".join(f"  {line}" for line in _numbered(messages))


def _estimate(instructions: str, prompt: str) -> int:
    schema = json.dumps(DigestExtraction.model_json_schema())
    return estimate_tokens(instructions + prompt + schema)


def _checked(extraction: DigestExtraction, messages: Sequence[TriageMessage]) -> list[DigestItem]:
    """The items that stand, each with the events it cites and whether one of them is the
    owner's own message. Provenance is per item: an item rests on its own messages and nothing
    else, so erasing one message removes only the items that cite it.

    Dropped: an item that cites no message of this window (the model cannot name evidence that
    is not there), one that cites more than `MAX_SOURCES_PER_ITEM` (a claim resting on a
    thread, not on a message, cannot be traced and erased precisely), and a fact or preference
    about the owner with no message of the owner among its sources (a contact's words about the
    owner are not the owner's). `from_owner` is computed here from the message's sender, never
    read from the model. Wording is not judged."""
    items: list[DigestItem] = []
    for item in extraction.items:
        numbers = sorted({n for n in item.messages if 1 <= n <= len(messages)})
        if not numbers or len(numbers) > MAX_SOURCES_PER_ITEM:
            continue
        text = flatten(item.text).strip()
        if not text:
            continue
        # Every cited line must be the owner's own words (review B, L1): one contact line among
        # the evidence makes the item third-party, and a forwarded line is not the owner's wording.
        # Same rule as triage: a sent email quotes the contact, so only typed chat kinds count.
        from_owner = all(_owner_wrote(messages[n - 1]) for n in numbers)
        if item.kind in {DigestKind.OWNER_FACT, DigestKind.PREFERENCE} and not from_owner:
            continue
        items.append(
            DigestItem(
                DigestFields(
                    kind=item.kind,
                    text=text,
                    relation=item.relation,
                    when=None if item.when is None else flatten(item.when).strip() or None,
                    with_whom=None
                    if item.with_whom is None
                    else flatten(item.with_whom).strip() or None,
                    # A role is a fact about a person; on any other kind it is stray text.
                    about=None
                    if item.about is None or item.kind is not DigestKind.PERSON
                    else flatten(item.about).strip() or None,
                ),
                tuple(messages[n - 1].event.event_id for n in numbers),
                from_owner,
            )
        )
    return items


@dataclass(frozen=True, slots=True)
class _Recorder:
    store: Store
    ctx: TrustedContext
    clock: Clock

    def record(
        self,
        window_id: str,
        model: Model,
        status: RunStatus,
        *,
        budget_calls: int,
        stage: str | None,
        failure: Failure | None = None,
        estimate: int | None = None,
        usage: RunUsage | None = None,
        started_at=None,
    ) -> None:
        episodes = EpisodeRepository(self.store.db)
        now = self.clock.now()
        budget = episodes.get_or_create_keyed(self.ctx, f"digest:{window_id}", now)
        RunRepository(self.store.db).record(
            self.ctx,
            RunOutcome(
                run_id=RunId(new_id("run")),
                episode_id=budget.episode_id,
                owner_id=self.ctx.owner_id,
                status=status,
                model_id=model.model_name,
                prompt_version=digest_prompt_version(),
                model_calls=budget_calls,
                started_at=started_at or now,
                ended_at=now,
                failure=failure,
                failure_stage=stage,
                estimated_input_tokens=estimate,
                input_tokens=None if usage is None else usage.input_tokens,
                output_tokens=None if usage is None else usage.output_tokens,
            ),
            budget,
            window_id,
            None,
            worker_id="digest",
        )


async def digest_next_window(
    ctx: TrustedContext,
    store: Store,
    model: Model,
    clock: Clock,
    owner_handles: Collection[str],
    providers: Collection[str],
    *,
    chat_gate: ChatGate | None = None,
) -> DigestOutcome:
    """Digest the oldest window waiting, if any: one model call at most."""
    waiting = pending_windows(store, ctx, providers, chat_gate=chat_gate)
    if not waiting:
        return DigestOutcome.NONE
    return await digest_window(ctx, store, model, clock, owner_handles, waiting[0])


async def digest_window(
    ctx: TrustedContext,
    store: Store,
    model: Model,
    clock: Clock,
    owner_handles: Collection[str],
    window_id: str,
) -> DigestOutcome:
    """The digest of one window: inputs are the window (and the model, the store and the clock it
    runs with), the output is the typed items stored as digest notes plus the run record. The
    order of the steps around it (triage, digest, index, drop) is the caller's, so a workflow
    file can run this one function later."""
    if not is_guarded_model(model):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED, "the digest requires the guarded local model"
        )
    recorder = _Recorder(store, ctx, clock)
    started_at = clock.now()
    window = WindowRepository(store.db).get_window(ctx, window_id)
    if window is None:
        return DigestOutcome.NONE
    stage = "context"
    try:
        context = build_triage_context(ctx, store, window, owner_handles)
        messages = [m for m in context.new if m.body.strip()]
        if not messages:
            recorder.record(
                window_id,
                model,
                RunStatus.COMPLETED,
                budget_calls=0,
                stage="skipped:no_new_content",
                started_at=started_at,
            )
            return DigestOutcome.SKIPPED
        instructions = load_template(DIGEST_TEMPLATE_FILE).body
        # Count the whole prompt and the schema before the call; drop the oldest messages until
        # it fits, and give up on a window where even the newest one does not. A window read in
        # part is recorded as such: the messages that never reached the model keep their text.
        read_in_part = False
        while messages and _estimate(instructions, _prompt(messages)) > TRIAGE_BUDGET.input_limit:
            messages = messages[1:]
            read_in_part = True
        if not messages:
            raise PaError(
                ErrorCategory.BUDGET_EXHAUSTED, "a digest message exceeds the input budget"
            )
        prompt = _prompt(messages)
        estimate = _estimate(instructions, prompt)
        episodes = EpisodeRepository(store.db)
        budget = episodes.get_or_create_keyed(ctx, f"digest:{window_id}", clock.now())
        stage = "budget"
        budget.check_call()
        reserved = budget.charged(active_ms=0)
        episodes.save(ctx, reserved, clock.now())  # counted before the call is sent
        budget = reserved
        timeout = min(60.0, budget.remaining_ms / 1000)
        agent = Agent(
            model, output_type=NativeOutput(DigestExtraction), instructions=instructions, retries=0
        )
        stage = "model"
        usage = RunUsage()
        started = clock.monotonic()
        given_back = False
        try:
            with fail_after(timeout):
                result = await agent.run(
                    prompt,
                    model_settings=DIGEST.settings(timeout_s=timeout),
                    usage_limits=DIGEST.usage_limits(),
                    usage=usage,
                )
        except ModelAPIError as exc:
            if not never_reached_model(exc):
                raise
            # The prompt never left this machine: give the call back and let the caller wait.
            with store.writer.transaction() as conn:
                EpisodeRepository.release_call_in(
                    conn, ctx, budget.episode_id, reserved.calls_used, clock.now()
                )
            given_back = True
            return DigestOutcome.UNAVAILABLE
        finally:
            if not given_back:
                active_ms = max(0, math.ceil((clock.monotonic() - started) * 1000))
                episodes.save(
                    ctx,
                    reserved.model_copy(
                        update={"active_ms_used": reserved.active_ms_used + active_ms}
                    ),
                    clock.now(),
                )
        stage = "store"
        items = _checked(result.output, messages)
        if items:
            write_digest_items(store, clock, ctx, items, window_id=window_id)
        recorder.record(
            window_id,
            model,
            RunStatus.COMPLETED,
            budget_calls=1,
            stage=PARTIAL_STAGE + "over_budget" if read_in_part else None,
            estimate=estimate,
            usage=usage,
            started_at=started_at,
        )
        return DigestOutcome.DIGESTED
    except (PaError, UnexpectedModelBehavior, ValidationError, ModelAPIError, TimeoutError) as exc:
        if isinstance(exc, PaError):
            category = exc.category
        elif isinstance(exc, ModelAPIError | TimeoutError):
            category = ErrorCategory.SOURCE_UNAVAILABLE  # transient: tried again
        else:
            category = ErrorCategory.VERIFIER_FAILED
        # Only the kind of fault is logged and recorded: a message may quote the chat.
        _LOG.warning("chat digest failed at %s (%s)", stage, type(exc).__name__)
        if category is ErrorCategory.VERIFIER_FAILED:
            stage = FINAL_STAGE + stage  # rejected answer: never re-prompt the same input
        status = (
            RunStatus.BUDGET_EXHAUSTED
            if category is ErrorCategory.BUDGET_EXHAUSTED
            else RunStatus.FAILED
        )
        recorder.record(
            window_id,
            model,
            status,
            budget_calls=0,
            stage=stage,
            failure=Failure(
                category=category, message="the chat digest could not read this window"
            ),
            started_at=started_at,
        )
        return DigestOutcome.FAILED


__all__ += ["MAX_DIGEST_ATTEMPTS"]
