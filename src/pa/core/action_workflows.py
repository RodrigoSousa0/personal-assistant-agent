"""Action workflows (AD-35, D7.6a): the shared records of a learned workflow for any owner action.

A workflow is data over the tools the owner's chat agent already has, never code and never free
text a runner follows. It is written by code from a turn that actually ran (`ActionTrace`), checked
by running it again, and switched on by the owner or, for reads only, by the check. Everything that
can reach a model is a closed vocabulary here: the tools a step may name, the arguments each tool
takes, the only ways an argument may be bound, and the typed result fields a later step may read.

Nothing in this module reads a database, a model or the clock. The store, the runner and the hooks
live in `pa.action_workflows` and import these records; later slices fill those modules without
editing this one (the integration owner changes core types, one change at a time).

Two names are worth knowing. `EffectClass` here (`reads` or `changes`) is not `pa.core.models.
EffectClass` (notice or provider write): a workflow's class is derived by code from its steps. And
`ConstValue` holds a literal of the source run; a literal is never an instruction.
"""

from __future__ import annotations

import re
import zoneinfo
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, model_validator

from pa.core.canonical import payload_hash
from pa.core.clock import OWNER_TIMEZONE, UtcDatetime, ZoneKey, check_zone
from pa.core.models import OwnerInterface, Record, Sha256
from pa.core.results import ErrorCategory, PaError

# --- limits --------------------------------------------------------------------------------------

MAX_STEPS = 8
MAX_PICKS = 2
MAX_INPUTS = 6
MAX_NAME_CHARS = 40
MAX_USE_WHEN_CHARS = 160
MAX_CONST_CHARS = 200
MAX_IDENT_CHARS = 32
MAX_TRACE_CALLS = 24
MAX_TRACE_ARGS = 8
MAX_OFFERED_IDS = 50
MAX_PICK_INPUTS = 3
MAX_PICK_ITEMS = 12
# Dates the code will do arithmetic on (lessons: range-check every untrusted date before use).
MIN_YEAR = 1900
MAX_YEAR = 2200
INT_LIMIT = 1_000_000_000

# --- vocabularies --------------------------------------------------------------------------------


class ActionStepKind(StrEnum):
    CALL = "call"
    PICK = "pick"
    CHANGE = "change"
    USE = "use"
    STOP_BEFORE_EFFECT = "stop_before_effect"


class StepTool(StrEnum):
    """The tools a step may name: reads and the five owner writes. Never an MCP tool (its name is
    dynamic and its output is third-party text), never `memory`, `skill` or a source switch."""

    CALENDAR_READ = "calendar_read"
    SEARCH = "search"
    WEB_SEARCH = "web_search"
    CALENDAR_CREATE = "calendar_create"
    CALENDAR_MOVE = "calendar_move"
    CALENDAR_DELETE = "calendar_delete"
    TASK_CREATE = "task_create"
    TASK_UPDATE = "task_update"


READ_TOOLS: frozenset[StepTool] = frozenset(
    {StepTool.CALENDAR_READ, StepTool.SEARCH, StepTool.WEB_SEARCH}
)
CHANGE_TOOLS: frozenset[StepTool] = frozenset(set(StepTool) - READ_TOOLS)
# Only these give back items an ID can be picked from.
PICKABLE_TOOLS: frozenset[StepTool] = frozenset({StepTool.CALENDAR_READ, StepTool.SEARCH})


class SlotType(StrEnum):
    TEXT = "text"
    DATE = "date"
    DATETIME = "datetime"
    INT = "int"
    ALIAS = "alias"


class AliasKind(StrEnum):
    """What an `E#` or `T#` alias names, as `TurnState.resolve` is asked for it."""

    EVENT = "event"
    OBLIGATION = "obligation"


class UseTarget(StrEnum):
    FLIGHT_OFFERS = "flight_offers"
    SITE_READ = "site_read"  # an approved watched site, by its name (AD-42)


class StopKind(StrEnum):
    SEND_MESSAGE = "send_message"
    BOOK = "book"
    PAY = "pay"
    OTHER = "other"


class EffectClass(StrEnum):
    """Derived by code from the steps, stored, never taken from a model."""

    READS = "reads"
    CHANGES = "changes"


class ResultField(StrEnum):
    """The typed values a later step may read from an earlier result. Closed per tool in
    `RESULT_FIELDS`; none is text, so no field can carry a sentence into an argument."""

    EVENT_START = "event_start"
    EVENT_END = "event_end"
    ITEM_COUNT = "item_count"
    OFFER_TOTAL_MINOR = "offer_total_minor"


class ActionWorkflowState(StrEnum):
    DRAFT = "draft"
    REJECTED = "rejected"
    CHECKED = "checked"
    ACTIVE = "active"
    OFF = "off"
    STALE = "stale"
    ARCHIVED = "archived"
    SUPERSEDED = "superseded"
    REMOVED = "removed"


_S = ActionWorkflowState
LEGAL_TRANSITIONS: Mapping[ActionWorkflowState, frozenset[ActionWorkflowState]] = MappingProxyType(
    {
        _S.DRAFT: frozenset({_S.CHECKED, _S.REJECTED}),
        _S.CHECKED: frozenset({_S.ACTIVE, _S.REMOVED}),
        _S.ACTIVE: frozenset({_S.OFF, _S.STALE, _S.SUPERSEDED, _S.REMOVED}),
        _S.OFF: frozenset({_S.ACTIVE, _S.ARCHIVED, _S.REMOVED}),
        _S.STALE: frozenset({_S.ACTIVE, _S.ARCHIVED, _S.REMOVED}),
        _S.ARCHIVED: frozenset({_S.CHECKED}),
        _S.REJECTED: frozenset(),
        _S.SUPERSEDED: frozenset(),
        _S.REMOVED: frozenset(),
    }
)


class ActivationVia(StrEnum):
    """How a workflow became active. Only a typed or tapped owner act, or the check pass for a
    `reads` workflow, can name one; a `changes` workflow takes `OWNER_CODE` and nothing else (the
    spent one-use code of AD-38 S2, which only `channel/held_changes.py` names)."""

    AUTO_READS = "auto_reads"
    OWNER_COMMAND = "owner_command"
    OWNER_CODE = "owner_code"


class TraceStatus(StrEnum):
    PENDING = "pending"
    DRAFTED = "drafted"
    SKIPPED = "skipped"
    REJECTED = "rejected"


class SkipReason(StrEnum):
    UNLEARNABLE_TOOL = "unlearnable_tool"
    TAINTED_TURN = "tainted_turn"
    NO_CLEAN_PREFIX = "no_clean_prefix"
    NOT_ANSWERED = "not_answered"
    TOOL_ERROR = "tool_error"
    UNCONFIRMED_CHANGE = "unconfirmed_change"
    UNKNOWN_RECEIPT = "unknown_receipt"
    OWNER_CORRECTED = "owner_corrected"
    DUPLICATE_SHAPE = "duplicate_shape"
    REMOVED_RECENTLY = "removed_recently"
    DAILY_CAP = "daily_cap"
    UNCLASSIFIED_ARG = "unclassified_arg"
    MODEL_FAILED = "model_failed"
    RAN_WORKFLOW = "ran_workflow"  # the turn ran a learned workflow, so it is not a new action


class BindingClass(StrEnum):
    """How an argument of a traced call relates to what the owner wrote and to earlier results."""

    INPUT_TEXT = "input_text"
    INPUT_DATE = "input_date"
    INPUT_DATETIME = "input_datetime"
    INPUT_INT = "input_int"
    CONST = "const"
    RESULT_ID = "result_id"
    RESULT_FIELD = "result_field"
    UNCLASSIFIED = "unclassified"


class ResultKind(StrEnum):
    ITEMS = "items"
    TEXT = "text"
    RECEIPT = "receipt"
    HELD = "held"
    ERROR = "error"


class ReceiptOutcome(StrEnum):
    CONFIRMED = "confirmed"
    KNOWN_NOT_SENT = "known_not_sent"
    UNKNOWN = "unknown"


class SignalKind(StrEnum):
    STEP_FAILED = "step_failed"
    PICK_AMBIGUOUS = "pick_ambiguous"
    OWNER_CORRECTED = "owner_corrected"
    OWNER_UNDID = "owner_undid"
    UNKNOWN_RECEIPT = "unknown_receipt"
    DONE_WITHOUT = "done_without"
    COST_UP = "cost_up"


class HistoryOp(StrEnum):
    CREATE = "create"
    VERSION = "version"
    CHECK = "check"
    REJECT = "reject"
    ACTIVATE = "activate"
    DEACTIVATE = "deactivate"
    STALE = "stale"
    SUPERSEDE = "supersede"
    ARCHIVE = "archive"
    RESTORE = "restore"
    REMOVE = "remove"
    PIN = "pin"
    UNPIN = "unpin"
    RUN = "run"
    ERASE = "erase"


class HistoryActor(StrEnum):
    SYSTEM = "system"
    CHECK = "check"
    CURATOR = "curator"
    OWNER = "owner"
    OWNER_COMMAND = "owner_command"
    OWNER_CODE = "owner_code"


class ModelRole(StrEnum):
    """The model roles of this decision, as `action_workflow_model_calls.role` stores them."""

    CHOOSER = "action_chooser"
    NAMER = "action_namer"
    LABELLER = "action_labeller"


# --- argument tables -----------------------------------------------------------------------------


class ArgSpec(Record):
    """One argument a step may bind: its type, whether it is required, the closed set of values a
    constant may take (for a choice argument) and, for an `alias`, what it names."""

    type: SlotType
    required: bool = False
    choices: tuple[str, ...] | None = None
    alias_kind: AliasKind | None = None

    @model_validator(mode="after")
    def _alias_has_a_kind(self) -> ArgSpec:
        if (self.type is SlotType.ALIAS) != (self.alias_kind is not None):
            raise ValueError("an alias argument names its kind, and nothing else does")
        return self


def _arg(
    kind: SlotType,
    *,
    required: bool = False,
    choices: tuple[str, ...] | None = None,
    alias: AliasKind | None = None,
) -> ArgSpec:
    return ArgSpec(type=kind, required=required, choices=choices, alias_kind=alias)


_T = SlotType
SEARCH_SCOPES = ("messages", "memory", "sites", "tasks", "chats")
TASK_ACTIONS = (
    "done",
    "snooze",
    "accept",
    "dismiss",
    "reschedule",
    "wait",
    "resume",
    "step_done",
)

# The argument names are the tool functions' own parameter names (`pa.agents.chat_tools`).
TOOL_ARGS: Mapping[StepTool, Mapping[str, ArgSpec]] = MappingProxyType(
    {
        StepTool.CALENDAR_READ: MappingProxyType(
            {"day": _arg(_T.DATE, required=True), "days": _arg(_T.INT)}
        ),
        StepTool.SEARCH: MappingProxyType(
            {"q": _arg(_T.TEXT, required=True), "scope": _arg(_T.TEXT, choices=SEARCH_SCOPES)}
        ),
        StepTool.WEB_SEARCH: MappingProxyType({"query": _arg(_T.TEXT, required=True)}),
        StepTool.CALENDAR_CREATE: MappingProxyType(
            {
                "title": _arg(_T.TEXT, required=True),
                "start": _arg(_T.DATETIME, required=True),
                "end": _arg(_T.DATETIME),
                "minutes": _arg(_T.INT),
            }
        ),
        StepTool.CALENDAR_MOVE: MappingProxyType(
            {
                "event": _arg(_T.ALIAS, required=True, alias=AliasKind.EVENT),
                "start": _arg(_T.DATETIME, required=True),
                "end": _arg(_T.DATETIME),
            }
        ),
        StepTool.CALENDAR_DELETE: MappingProxyType(
            {"event": _arg(_T.ALIAS, required=True, alias=AliasKind.EVENT)}
        ),
        StepTool.TASK_CREATE: MappingProxyType(
            {"title": _arg(_T.TEXT, required=True), "due": _arg(_T.DATE)}
        ),
        StepTool.TASK_UPDATE: MappingProxyType(
            {
                "task": _arg(_T.ALIAS, required=True, alias=AliasKind.OBLIGATION),
                "action": _arg(_T.TEXT, required=True, choices=TASK_ACTIONS),
                "until": _arg(_T.TEXT),
            }
        ),
    }
)
USE_ARGS: Mapping[UseTarget, Mapping[str, ArgSpec]] = MappingProxyType(
    {
        UseTarget.FLIGHT_OFFERS: MappingProxyType(
            {"task": _arg(_T.ALIAS, required=True, alias=AliasKind.OBLIGATION)}
        ),
        UseTarget.SITE_READ: MappingProxyType({"name": _arg(_T.TEXT, required=True)}),
    }
)
# The arguments that take an `E#` or `T#` alias: they bind only to `PickedRef`, so an ID the model
# invented or read in third-party text can never reach a change (ID provenance).
ID_ARGS: Mapping[StepTool, frozenset[str]] = MappingProxyType(
    {
        tool: frozenset(n for n, s in specs.items() if s.type is SlotType.ALIAS)
        for tool, specs in TOOL_ARGS.items()
    }
)

# `guarded` receives the arguments under the keys each tool function chose for its own hash (some
# are one letter). A hook that classifies a traced call reads them through this table.
GUARDED_ARG_NAMES: Mapping[StepTool, Mapping[str, str]] = MappingProxyType(
    {
        StepTool.CALENDAR_READ: MappingProxyType({"day": "day", "days": "days"}),
        StepTool.SEARCH: MappingProxyType({"q": "q", "s": "scope"}),
        StepTool.WEB_SEARCH: MappingProxyType({"q": "query"}),
        StepTool.CALENDAR_CREATE: MappingProxyType(
            {"t": "title", "s": "start", "e": "end", "d": "minutes"}
        ),
        StepTool.CALENDAR_MOVE: MappingProxyType({"ev": "event", "s": "start", "e": "end"}),
        StepTool.CALENDAR_DELETE: MappingProxyType({"ev": "event"}),
        StepTool.TASK_CREATE: MappingProxyType({"t": "title", "d": "due"}),
        StepTool.TASK_UPDATE: MappingProxyType({"t": "task", "a": "action", "u": "until"}),
    }
)

RESULT_FIELDS: Mapping[StepTool | UseTarget, frozenset[ResultField]] = MappingProxyType(
    {
        StepTool.CALENDAR_READ: frozenset(
            {ResultField.EVENT_START, ResultField.EVENT_END, ResultField.ITEM_COUNT}
        ),
        StepTool.SEARCH: frozenset({ResultField.ITEM_COUNT}),
        StepTool.WEB_SEARCH: frozenset({ResultField.ITEM_COUNT}),
        UseTarget.FLIGHT_OFFERS: frozenset({ResultField.ITEM_COUNT, ResultField.OFFER_TOTAL_MINOR}),
    }
)
FIELD_TYPES: Mapping[ResultField, SlotType] = MappingProxyType(
    {
        ResultField.EVENT_START: SlotType.DATETIME,
        ResultField.EVENT_END: SlotType.DATETIME,
        ResultField.ITEM_COUNT: SlotType.INT,
        ResultField.OFFER_TOTAL_MINOR: SlotType.INT,
    }
)
# Fields of one chosen item (a `pick` result), as against the whole result of a call.
ITEM_FIELDS: frozenset[ResultField] = frozenset({ResultField.EVENT_START, ResultField.EVENT_END})

# --- small checks --------------------------------------------------------------------------------

_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
_IDENT = re.compile(r"[a-z][a-z0-9_]*")
_WORKFLOW_ID = re.compile(r"aw_[a-z0-9]{1,61}")
_TRACE_ID = re.compile(r"atr_[a-z0-9]{1,60}")


def _printable_line(value: str) -> bool:
    return value == value.strip() and value.isprintable() and "<|" not in value


def _check_ident(value: str) -> str:
    if len(value) > MAX_IDENT_CHARS or _IDENT.fullmatch(value) is None:
        raise ValueError("a name is lowercase letters, digits and underscores, at most 32")
    return value


Ident = Annotated[str, Field(min_length=1, max_length=MAX_IDENT_CHARS)]


def _in_band(year: int) -> bool:
    return MIN_YEAR <= year <= MAX_YEAR


# --- typed values --------------------------------------------------------------------------------


class DateTimeValue(Record):
    """A point in time the way a workflow keeps it: the instant in UTC and the zone it was written
    in. The instant alone is unambiguous where a local wall time is not (25 Oct 2026 02:30 happens
    twice in Brussels, at 00:30 and at 01:30 UTC); the zone says how to show it again."""

    utc: UtcDatetime
    zone: ZoneKey = OWNER_TIMEZONE

    @model_validator(mode="after")
    def _in_band(self) -> DateTimeValue:
        if not _in_band(self.utc.year):
            raise ValueError("a time outside 1900 to 2200 is not accepted")
        return self

    def to_text(self) -> str:
        """`2026-10-25T00:30:00Z@Europe/Brussels`: what `ConstValue` stores for a datetime."""
        return f"{self.utc.astimezone(UTC):%Y-%m-%dT%H:%M:%S}Z@{self.zone}"

    @classmethod
    def from_text(cls, text: str) -> DateTimeValue:
        return coerce_datetime(text)

    def local(self) -> datetime:
        """The instant on the wall clock of its own zone (aware, with that day's offset)."""
        return self.utc.astimezone(zoneinfo.ZoneInfo(self.zone))


InputValue = str | int | date | DateTimeValue


def coerce_datetime(text: str, *, zone: str = OWNER_TIMEZONE) -> DateTimeValue:
    """An ISO time with an offset or `Z`, optionally followed by `@Zone`, as aware UTC plus the
    source zone. A time without an offset is refused: it would have to be guessed, and in the
    autumn DST hour a guess is wrong half the time."""
    body, sep, tail = text.partition("@")
    if sep:
        zone = tail
    try:
        check_zone(zone)
        parsed = datetime.fromisoformat(body)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "not a time with an offset") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "a time needs its offset (for example +01:00)")
    if not _in_band(parsed.year):
        raise PaError(ErrorCategory.INVALID_INPUT, "a time outside 1900 to 2200 is not accepted")
    try:
        return DateTimeValue(utc=parsed.astimezone(UTC), zone=zone)
    except (OverflowError, ValueError) as exc:  # a year-1 offset can overflow on the way to UTC
        raise PaError(ErrorCategory.INVALID_INPUT, "not a time with an offset") from exc


def coerce_date(text: str) -> date:
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "not an ISO date (YYYY-MM-DD)") from exc
    if not _in_band(parsed.year):
        raise PaError(ErrorCategory.INVALID_INPUT, "a date outside 1900 to 2200 is not accepted")
    return parsed


def coerce_input(kind: SlotType, raw: object, *, zone: str = OWNER_TIMEZONE) -> InputValue:
    """The typed value of an input the model filled in, or `invalid_input`. Code checks structure:
    type, range, one printable line. An `alias` is never an input (IDs come from `pick` only)."""
    if kind is SlotType.ALIAS:
        raise PaError(ErrorCategory.INVALID_INPUT, "an ID is never an input")
    if kind is SlotType.INT:
        if isinstance(raw, bool):
            raise PaError(ErrorCategory.INVALID_INPUT, "a number is expected")
        number = raw if isinstance(raw, int) else None
        if number is None and isinstance(raw, str):
            # `isdigit` accepts "²" and `int` refuses it; decimal digits only, one optional sign,
            # and a length cap before `int` (a 5,000-digit string is slow to parse).
            text = raw.strip()
            digits = text[1:] if text[:1] in "+-" else text
            if digits.isdecimal() and digits.isascii() and len(digits) <= 12:
                number = int(text)
        if number is None or abs(number) > INT_LIMIT:
            raise PaError(ErrorCategory.INVALID_INPUT, "a whole number is expected")
        return number
    if not isinstance(raw, str):
        raise PaError(ErrorCategory.INVALID_INPUT, "text is expected")
    text = raw.strip()
    if kind is SlotType.DATE:
        return coerce_date(text)
    if kind is SlotType.DATETIME:
        return coerce_datetime(text, zone=zone)
    if not 1 <= len(text) <= MAX_CONST_CHARS or not text.isprintable() or "<|" in text:
        raise PaError(ErrorCategory.INVALID_INPUT, "text is one printable line of 1 to 200")
    return text


# --- bindings ------------------------------------------------------------------------------------


class InputRef(Record):
    kind: Literal["input"] = "input"
    name: Ident


class ConstValue(Record):
    kind: Literal["const"] = "const"
    value: str | StrictInt | None = None

    @model_validator(mode="after")
    def _short(self) -> ConstValue:
        if isinstance(self.value, str) and len(self.value) > MAX_CONST_CHARS:
            raise ValueError("a constant is at most 200 characters")
        return self


class StepField(Record):
    kind: Literal["step_field"] = "step_field"
    step: StrictInt = Field(ge=0)
    field: ResultField


class PickedRef(Record):
    kind: Literal["picked"] = "picked"
    step: StrictInt = Field(ge=0)


# No free-text binding exists: a fifth variant is a change of this module, not of a model.
Binding = Annotated[InputRef | ConstValue | StepField | PickedRef, Field(discriminator="kind")]


class InputSlot(Record):
    """A value the model supplies when it runs the workflow. No description field: the words the
    model sees come from the tool's own schema, so no stored text can steer it."""

    name: Ident
    type: SlotType
    required: bool = True

    @model_validator(mode="after")
    def _checked(self) -> InputSlot:
        _check_ident(self.name)
        if self.type is SlotType.ALIAS:
            raise ValueError("an ID is never an input; it is bound through a pick")
        return self


class PickSpec(Record):
    from_step: StrictInt = Field(ge=0)
    inputs: tuple[Ident, ...] = Field(default=(), max_length=MAX_PICK_INPUTS)
    max_items: StrictInt = Field(default=MAX_PICK_ITEMS, ge=1, le=MAX_PICK_ITEMS)


class ActionStep(Record):
    index: StrictInt = Field(ge=0, lt=MAX_STEPS)
    kind: ActionStepKind
    tool: StepTool | None = None
    args: Mapping[str, Binding] = Field(default_factory=dict)
    pick: PickSpec | None = None
    use: UseTarget | None = None
    stop: StopKind | None = None


def derive_effect_class(steps: Sequence[ActionStep]) -> EffectClass:
    changes = any(s.kind is ActionStepKind.CHANGE for s in steps)
    return EffectClass.CHANGES if changes else EffectClass.READS


def _specs_of(step: ActionStep) -> Mapping[str, ArgSpec]:
    if step.kind is ActionStepKind.USE and step.use is not None:
        return USE_ARGS[step.use]
    if step.tool is None:
        return {}
    return TOOL_ARGS[step.tool]


def _step_shape_ok(step: ActionStep) -> None:
    """The fields a step kind carries, and no others."""
    kind = step.kind
    wants = {
        ActionStepKind.CALL: (step.tool is not None and step.tool in READ_TOOLS, "a read tool"),
        ActionStepKind.CHANGE: (
            step.tool is not None and step.tool in CHANGE_TOOLS,
            "one of the five owner write tools",
        ),
        ActionStepKind.PICK: (step.pick is not None and step.tool is None, "a pick spec only"),
        ActionStepKind.USE: (step.use is not None and step.tool is None, "a use target only"),
        ActionStepKind.STOP_BEFORE_EFFECT: (
            step.stop is not None and step.tool is None,
            "a stop kind only",
        ),
    }
    ok, what = wants[kind]
    extras = {
        "pick": step.pick is not None and kind is not ActionStepKind.PICK,
        "use": step.use is not None and kind is not ActionStepKind.USE,
        "stop": step.stop is not None and kind is not ActionStepKind.STOP_BEFORE_EFFECT,
    }
    if not ok or any(extras.values()):
        raise ValueError(f"step {step.index} ({kind.value}) takes {what}")
    if kind in (ActionStepKind.PICK, ActionStepKind.STOP_BEFORE_EFFECT) and step.args:
        raise ValueError(f"step {step.index} ({kind.value}) takes no arguments")


class ActionWorkflow(Record):
    """The immutable payload a workflow version is stored and hashed as."""

    workflow_id: str
    version: StrictInt = Field(ge=1)
    name: str
    use_when: str
    inputs: tuple[InputSlot, ...] = Field(default=(), max_length=MAX_INPUTS)
    steps: tuple[ActionStep, ...] = Field(min_length=1, max_length=MAX_STEPS)
    effect_class: EffectClass
    shape_hash: Sha256
    source_trace_id: str
    parent_version: StrictInt | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _checked(self) -> ActionWorkflow:
        if _WORKFLOW_ID.fullmatch(self.workflow_id) is None:
            raise ValueError("a workflow ID is aw_ and lowercase letters or digits")
        if _TRACE_ID.fullmatch(self.source_trace_id) is None:
            raise ValueError("a trace ID is atr_ and lowercase letters or digits")
        if not 1 <= len(self.name) <= MAX_NAME_CHARS or _SLUG.fullmatch(self.name) is None:
            raise ValueError("a name is a lowercase slug of 1 to 40 characters")
        if not 1 <= len(self.use_when) <= MAX_USE_WHEN_CHARS or not _printable_line(self.use_when):
            raise ValueError("use_when is one printable line of 1 to 160 characters")
        if self.parent_version is not None and self.parent_version >= self.version:
            raise ValueError("the parent is an earlier version")
        if self.parent_version is None and self.version != 1:
            raise ValueError("only version 1 has no parent")
        names = [slot.name for slot in self.inputs]
        if len(set(names)) != len(names):
            raise ValueError("input names are unique")
        if [s.index for s in self.steps] != list(range(len(self.steps))):
            raise ValueError("steps are numbered 0, 1, 2 in order")
        if sum(s.kind is ActionStepKind.PICK for s in self.steps) > MAX_PICKS:
            raise ValueError("at most 2 pick steps")
        stops = [s.index for s in self.steps if s.kind is ActionStepKind.STOP_BEFORE_EFFECT]
        if stops and stops != [len(self.steps) - 1]:
            raise ValueError("a stop step is the last step, and there is one")
        if self.effect_class is not derive_effect_class(self.steps):
            raise ValueError("effect_class is derived from the steps")
        used: set[str] = set()
        for step in self.steps:
            _step_shape_ok(step)
            _check_step(step, self.steps, {s.name: s for s in self.inputs}, used)
        unused = set(names) - used
        if unused:
            raise ValueError(f"inputs never used: {sorted(unused)}")
        return self


def _check_step(
    step: ActionStep,
    steps: Sequence[ActionStep],
    inputs: Mapping[str, InputSlot],
    used: set[str],
) -> None:
    if step.kind is ActionStepKind.PICK and step.pick is not None:
        source = steps[step.pick.from_step] if step.pick.from_step < step.index else None
        if source is None or source.kind is not ActionStepKind.CALL:
            raise ValueError(f"step {step.index}: a pick reads an earlier call step")
        if source.tool not in PICKABLE_TOOLS:
            raise ValueError(f"step {step.index}: {source.tool} offers nothing to pick from")
        for name in step.pick.inputs:
            if name not in inputs:
                raise ValueError(f"step {step.index}: pick input {name!r} is not declared")
            used.add(name)
        return
    specs = _specs_of(step)
    for name, binding in step.args.items():
        spec = specs.get(name)
        if spec is None:
            raise ValueError(f"step {step.index}: {name!r} is not an argument of the tool")
        _check_binding(step, name, spec, binding, steps, inputs, used)
    missing = [n for n, s in specs.items() if s.required and n not in step.args]
    if missing:
        raise ValueError(f"step {step.index}: required arguments missing: {missing}")


def id_kind_of(source: ActionStep) -> AliasKind | None:
    """What the IDs of the items a call step offers name, or None when none can be picked."""
    if source.tool is StepTool.CALENDAR_READ:
        return AliasKind.EVENT
    if source.tool is StepTool.SEARCH:
        scope = source.args.get("scope")
        tasks = isinstance(scope, ConstValue) and scope.value == "tasks"
        return AliasKind.OBLIGATION if tasks else AliasKind.EVENT
    return None


def _check_binding(
    step: ActionStep,
    name: str,
    spec: ArgSpec,
    binding: Binding,
    steps: Sequence[ActionStep],
    inputs: Mapping[str, InputSlot],
    used: set[str],
) -> None:
    where = f"step {step.index} argument {name!r}"
    is_id = spec.type is SlotType.ALIAS
    if is_id and not isinstance(binding, PickedRef):
        raise ValueError(f"{where}: an ID binds only to a picked item")
    if isinstance(binding, PickedRef):
        pick = steps[binding.step] if binding.step < step.index else None
        if not is_id or pick is None or pick.kind is not ActionStepKind.PICK or pick.pick is None:
            raise ValueError(f"{where}: a picked reference names an earlier pick for an ID")
        source = steps[pick.pick.from_step]
        if id_kind_of(source) is not spec.alias_kind:
            raise ValueError(f"{where}: the picked item is not a {spec.alias_kind}")
    elif isinstance(binding, InputRef):
        slot = inputs.get(binding.name)
        if slot is None:
            raise ValueError(f"{where}: input {binding.name!r} is not declared")
        if slot.type is not spec.type:
            raise ValueError(f"{where}: input type {slot.type} does not fit {spec.type}")
        used.add(binding.name)
    elif isinstance(binding, ConstValue):
        _check_const(where, spec, binding, required=spec.required)
    else:  # StepField
        source = steps[binding.step] if binding.step < step.index else None
        if source is None:
            raise ValueError(f"{where}: a field is read from an earlier step")
        key: StepTool | UseTarget | None
        allowed: frozenset[ResultField]
        if source.kind is ActionStepKind.PICK and source.pick is not None:
            key = steps[source.pick.from_step].tool
            allowed = ITEM_FIELDS & RESULT_FIELDS.get(key, frozenset()) if key else frozenset()
        elif source.kind is ActionStepKind.USE:
            key = source.use
            allowed = RESULT_FIELDS.get(key, frozenset()) if key else frozenset()
        elif source.kind is ActionStepKind.CALL:
            key = source.tool
            allowed = RESULT_FIELDS.get(key, frozenset()) if key else frozenset()
        else:
            raise ValueError(f"{where}: that step has no result to read")
        if binding.field not in allowed:
            raise ValueError(f"{where}: {binding.field} is not a result of step {binding.step}")
        if FIELD_TYPES[binding.field] is not spec.type:
            raise ValueError(f"{where}: {binding.field} does not fit {spec.type}")


def _check_const(where: str, spec: ArgSpec, const: ConstValue, *, required: bool) -> None:
    value = const.value
    if value is None:
        if required:
            raise ValueError(f"{where}: a required argument has a value")
        return
    if spec.type is SlotType.INT:
        if isinstance(value, bool) or not isinstance(value, int) or abs(value) > INT_LIMIT:
            raise ValueError(f"{where}: a whole number is expected")
        return
    if not isinstance(value, str):
        raise ValueError(f"{where}: text is expected")
    try:
        if spec.type is SlotType.DATE:
            coerce_date(value)
        elif spec.type is SlotType.DATETIME:
            coerce_datetime(value)
        elif not value or not value.isprintable() or "<|" in value:
            raise ValueError("one printable line")
    except (PaError, ValueError) as exc:
        raise ValueError(f"{where}: the constant does not fit {spec.type}") from exc
    if spec.choices is not None and value not in spec.choices:
        raise ValueError(f"{where}: the constant is not one of {list(spec.choices)}")


class StoredActionWorkflow(Record):
    workflow: ActionWorkflow
    state: ActionWorkflowState
    payload_hash: Sha256
    pinned: StrictBool = False
    created_at: UtcDatetime
    activated_at: UtcDatetime | None = None
    last_used_at: UtcDatetime | None = None
    removed_at: UtcDatetime | None = None
    use_count: StrictInt = Field(default=0, ge=0)
    activated_via: ActivationVia | None = None

    @property
    def workflow_id(self) -> str:
        return self.workflow.workflow_id

    @property
    def version(self) -> int:
        return self.workflow.version


# --- traces --------------------------------------------------------------------------------------


class TracedArg(Record):
    name: Ident
    binding_class: BindingClass
    # Kept only while the source message is kept: the whole trace is erased with it.
    value: str | None = Field(default=None, max_length=MAX_CONST_CHARS)


class TracedCall(Record):
    index: StrictInt = Field(ge=0, lt=MAX_TRACE_CALLS)
    tool: str = Field(min_length=1, max_length=64)
    args: tuple[TracedArg, ...] = Field(default=(), max_length=MAX_TRACE_ARGS)
    result_kind: ResultKind
    offered_ids: tuple[str, ...] = Field(default=(), max_length=MAX_OFFERED_IDS)
    chosen_id: str | None = Field(default=None, max_length=16)
    # `ok`, `error:<ErrorCategory>`, or the receipt outcome of a change.
    outcome: str = "ok"
    tainted_before: StrictBool = False
    tainted_after: StrictBool = False

    @model_validator(mode="after")
    def _checked(self) -> TracedCall:
        if self.outcome.startswith("error:"):
            ErrorCategory(self.outcome.removeprefix("error:"))
        elif self.outcome != "ok":
            ReceiptOutcome(self.outcome)
        if self.chosen_id is not None and self.chosen_id not in self.offered_ids:
            raise ValueError("a chosen ID is one of the offered IDs")
        if any(not 1 <= len(i) <= 16 or not i.isalnum() for i in self.offered_ids):
            raise ValueError("an offered ID is an alias such as E3")
        if self.tainted_before and any(a.value is not None for a in self.args):
            # Text a third party could have written is not kept: erasure of the owner's message
            # never reaches it through this trace.
            raise ValueError("a call made after third-party text keeps no argument value")
        return self


class ActionTrace(Record):
    trace_id: str
    turn_id: str = Field(min_length=1, max_length=128)
    message_event: str = Field(min_length=1, max_length=128)
    interface: OwnerInterface
    resource_id: str = Field(min_length=1, max_length=256)
    at: UtcDatetime
    answered: StrictBool
    calls: tuple[TracedCall, ...] = Field(default=(), max_length=MAX_TRACE_CALLS)
    shape_hash: Sha256 | None = None
    status: TraceStatus = TraceStatus.PENDING
    skip_reason: SkipReason | None = None

    @model_validator(mode="after")
    def _checked(self) -> ActionTrace:
        if _TRACE_ID.fullmatch(self.trace_id) is None:
            raise ValueError("a trace ID is atr_ and lowercase letters or digits")
        if [c.index for c in self.calls] != list(range(len(self.calls))):
            raise ValueError("calls are numbered 0, 1, 2 in order")
        if self.status is TraceStatus.SKIPPED and self.skip_reason is None:
            raise ValueError("a skipped trace says why")
        if self.status in (TraceStatus.PENDING, TraceStatus.DRAFTED) and self.skip_reason:
            raise ValueError("only a skipped or rejected trace has a skip reason")
        if self.status is TraceStatus.DRAFTED and self.shape_hash is None:
            raise ValueError("a drafted trace has its shape")
        return self


# --- shapes and hashes ---------------------------------------------------------------------------


class ActionShape(Record):
    """What makes two actions the same: the tools in order and how each argument is bound. No
    value, no constant, no ID: `Friday` and `Monday` are one shape."""

    tools: tuple[str, ...]
    arg_classes: tuple[tuple[str, str], ...]


def shape_hash(shape: ActionShape) -> str:
    return payload_hash(shape)


def shape_of_calls(calls: Sequence[TracedCall]) -> ActionShape:
    """The shape of traced calls. An argument is named `<call index>.<name>` so that order and
    position count. The caller passes the clean prefix only (D7.6b)."""
    return ActionShape(
        tools=tuple(c.tool for c in calls),
        arg_classes=tuple(
            (f"{c.index}.{a.name}", a.binding_class.value) for c in calls for a in c.args
        ),
    )


def payload_hash_of(workflow: ActionWorkflow) -> str:
    """The canonical hash of one workflow version: what an approval and a compare-and-set bind."""
    return payload_hash(workflow)
