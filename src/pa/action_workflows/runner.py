"""The runner's types (AD-35 sections 3.1, 3.5; D7.6a), and a stub the body of D7.6c replaces.

A run executes the steps of one stored workflow in order. Code owns every step: a read step calls
the tool the chat agent already has, a `pick` asks the quarantined chooser to choose one of the IDs
the previous step offered, a `change` step takes exactly the path of the same direct call in this
turn and interface (so it may be held, and then the run stops there), a `use` step calls the
existing flight-offers path and a stop step ends the run with a handoff line. The runner never
dispatches an effect itself and never retries an `unknown` receipt.

`ToolInvoker` and `Chooser` are the two seams. The invoker returns a `ToolOutcome` for every result
including a typed failure (`category`), so a failed step is data and never an exception the runner
could mistake for a bug. The chooser sees only offered IDs with the code-rendered line of each.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import Field, StrictInt

from pa.core.action_workflows import (
    ActionStepKind,
    ActionTrace,
    DateTimeValue,
    InputValue,
    ReceiptOutcome,
    ResultField,
    StepTool,
    StoredActionWorkflow,
    UseTarget,
)
from pa.core.clock import UtcDatetime
from pa.core.models import Record, TrustedContext
from pa.core.results import ErrorCategory, PaError

FieldValue = int | DateTimeValue


class RunMode(StrEnum):
    LIVE = "live"
    DRY_RUN = "dry_run"  # the check pass: reads run, changes are rendered and never dispatched


class RunStatus(StrEnum):
    """How a run ended. A finished run is not a finished obligation (AGENTS.md): this is the run's
    own outcome, kept apart from the receipts of its steps."""

    COMPLETED = "completed"
    STOPPED_BEFORE_EFFECT = "stopped_before_effect"
    HELD = "held"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    UNKNOWN_RECEIPT = "unknown_receipt"
    MISMATCH = "mismatch"  # a dry run that differs from the recorded run


class StepOutcome(StrEnum):
    OK = "ok"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"
    NONE_CHOSEN = "none_chosen"
    HELD = "held"
    STOPPED = "stopped"
    UNKNOWN = "unknown"
    MISMATCH = "mismatch"


class ChoiceKind(StrEnum):
    PICKED = "picked"
    NONE = "none"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class OfferedItem:
    """One item a step returned: its alias and a short line code wrote for it. `fields` holds the
    typed values a later step may bind (`event_start`), never text."""

    id: str
    line: str
    fields: Mapping[ResultField, FieldValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Receipt:
    outcome: ReceiptOutcome
    action_id: str | None = None


@dataclass(frozen=True, slots=True)
class HeldRef:
    """A change the owner has to decide: the desk's item ID and its kind, and the step that made
    it. The run returns it and goes no further."""

    item_id: str
    kind: str
    step: int


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    items: tuple[OfferedItem, ...] = ()
    fields: Mapping[ResultField, FieldValue] = field(default_factory=dict)
    receipt: Receipt | None = None
    held: tuple[HeldRef, ...] = ()
    tainted: bool = False  # third-party text entered the turn through this call
    category: ErrorCategory | None = None  # set when the call failed in a typed way
    lines: tuple[str, ...] = ()  # code-written record lines for the reply


@dataclass(frozen=True, slots=True)
class Choice:
    kind: ChoiceKind
    id: str | None = None

    def __post_init__(self) -> None:
        if (self.kind is ChoiceKind.PICKED) != (self.id is not None):
            raise ValueError("a picked choice names one offered ID, and no other choice does")

    @classmethod
    def picked(cls, offered_id: str) -> Choice:
        return cls(ChoiceKind.PICKED, offered_id)

    @classmethod
    def none(cls) -> Choice:
        return cls(ChoiceKind.NONE)

    @classmethod
    def ambiguous(cls) -> Choice:
        return cls(ChoiceKind.AMBIGUOUS)


@dataclass(frozen=True, slots=True)
class ChoiceContext:
    step: int
    inputs: Mapping[str, InputValue]  # the (at most three) inputs the pick names


class ToolInvoker(Protocol):
    """Runs one tool the way the chat agent's direct call would, in this turn."""

    async def invoke(
        self, tool: StepTool | UseTarget, args: Mapping[str, InputValue]
    ) -> ToolOutcome: ...


class Chooser(Protocol):
    """The quarantined chooser (role `action_chooser`): thinking off, no tools, one repair. It
    returns one of the offered IDs, `none` or `ambiguous`; code rejects any other answer."""

    async def choose(self, items: Sequence[OfferedItem], context: ChoiceContext) -> Choice: ...


@dataclass(frozen=True, slots=True)
class RunRequest:
    ctx: TrustedContext
    workflow: StoredActionWorkflow
    inputs: Mapping[str, InputValue]
    mode: RunMode
    invoker: ToolInvoker
    chooser: Chooser
    recorded: ActionTrace | None = None  # the source run a dry run is compared with


@dataclass(frozen=True, slots=True)
class StepResult:
    index: int
    kind: ActionStepKind
    outcome: StepOutcome
    category: ErrorCategory | None = None
    chosen_id: str | None = None
    item_count: int | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    status: RunStatus
    category: ErrorCategory | None = None
    steps: tuple[StepResult, ...] = ()
    held: tuple[HeldRef, ...] = ()
    lines: tuple[str, ...] = ()  # code-written, language-neutral
    model_calls: int = 0


class RunRecord(Record):
    """One row of `action_workflow_runs`: what ran, never what it said."""

    run_id: str = Field(min_length=1, max_length=128)
    workflow_id: str
    version: StrictInt = Field(ge=1)
    turn_id: str = Field(min_length=1, max_length=128)
    at: UtcDatetime
    status: RunStatus
    category: ErrorCategory | None = None
    model_calls: StrictInt = Field(default=0, ge=0)
    mode: RunMode = RunMode.LIVE


class ActionRunner(Protocol):
    async def run(self, request: RunRequest) -> RunResult: ...


class UnbuiltRunner:
    """Until D7.6c: a run is refused with a typed category, never an empty success."""

    async def run(self, request: RunRequest) -> RunResult:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the workflow runner is not built yet")
