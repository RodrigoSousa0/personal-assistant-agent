"""The workflow vocabulary: a closed list of steps, locator ladders and typed run records.

A workflow is data (AD-25). Every string a step can hold is either an identifier, a host, a path
template over typed input fields, a locator value or a short constant, and each is checked against
a narrow pattern, so a workflow cannot carry a free-text instruction, a URL of its own or code.
Cross-field rules (a host outside the approved set, a placeholder that is not an input field, an
undeclared outbound field) live in `validate_workflow`, which the store and the interpreter both
call, so a hand-built object that skipped validation is still refused at run time.

Hosts must end in `.fixture.invalid` (H-4), with one exception (AD-42): a read-only deadline
workflow (it extracts `LehoItem` records, sends no typed value and has no fill, select, use or
effect step) may name the owner's own site, which the owner typed and approves exactly.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self
from urllib.parse import quote

from pydantic import AfterValidator, Field, ValidationError, model_validator

from pa.core.canonical import payload_hash
from pa.core.clock import UtcDatetime
from pa.core.models import (
    FlightOption,
    FlightSearch,
    LehoItem,
    Money,
    NonNegativeInt,
    Record,
    Sha256,
    TimeWindow,
)
from pa.core.results import ErrorCategory, Failure, PaError

MAX_STEPS = 32
MAX_RECORDS = 16
MAX_TEXT = 500  # bytes of page text read for one extracted field
ALLOWED_HOST_SUFFIXES = (".fixture.invalid",)
INPUT_FIELDS = frozenset(FlightSearch.model_fields)
RUNG_COUNT = 5  # role, label, test id, text, css

# The fields a FlightOption row is built from. `observed_at`, `page_url` and
# `availability_uncertain` come from code, never from the page.
FLIGHT_FIELDS = frozenset(
    {
        "offer_id",
        "provider",
        "departure_airport",
        "arrival_airport",
        "departure_at",
        "arrival_at",
        "price_minor",
        "currency",
        "stops",
        "duration_minutes",
        "fare_conditions",
        "baggage",
    }
)
# The fields a LehoItem row is built from (AD-42): `course` is optional, the zone is code's.
LEHO_REQUIRED = frozenset({"item_id", "title", "due"})
LEHO_FIELDS = LEHO_REQUIRED | {"course"}
RecordType = Literal["FlightOption", "LehoItem"]
DEADLINE_ZONE = "Europe/Brussels"


def _clean(value: str) -> str:
    """Reject control, format (zero-width, bidi), private-use and separator characters.

    Only the ASCII space is allowed as whitespace; other spaces and invisible code points are how
    a lookalike or hidden instruction would be smuggled into a value that a human approved.
    """
    if unicodedata.normalize("NFC", value) != value:
        raise ValueError("value is not NFC-normalised")
    for char in value:
        if char == " ":
            continue
        if unicodedata.category(char) in {"Cc", "Cf", "Co", "Cs", "Cn", "Zs", "Zl", "Zp"}:
            raise ValueError(f"disallowed character U+{ord(char):04X}")
    return value


SafeText = Annotated[str, Field(min_length=1, max_length=120), AfterValidator(_clean)]
Constant = Annotated[str, Field(min_length=1, max_length=80), AfterValidator(_clean)]
Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
_LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
_HOST_PATTERN = rf"^{_LABEL}(\.{_LABEL})+$"
Host = Annotated[str, Field(max_length=100, pattern=_HOST_PATTERN)]
INVALID_HOST = "invalid-host"  # stands for any contacted name that is not a plain hostname
SeenHost = Annotated[
    str, Field(max_length=100, pattern=rf"^({_LABEL}(\.{_LABEL})+|{INVALID_HOST})$")
]
MAX_SEEN_HOSTS = 16
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,39})\}")
_TEMPLATE_SHAPE = re.compile(r"^/[A-Za-z0-9._~/-]*(\?[A-Za-z0-9._~=&-]*)?$")


def _template(value: str) -> str:
    skeleton = _PLACEHOLDER.sub("X", value)
    if (
        not _TEMPLATE_SHAPE.fullmatch(skeleton)
        or "//" in skeleton.split("?", 1)[0]
        or any(part in {".", ".."} for part in skeleton.split("?", 1)[0].split("/"))
    ):
        raise ValueError("path template must be a plain path with {field} placeholders")
    return value


PathTemplate = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_template)]


# --- Locators ---------------------------------------------------------------------------------


class LocatorKind(StrEnum):
    """The rungs of a ladder, in the default order a distilled workflow lists them."""

    ROLE = "role"
    LABEL = "label"
    TEST_ID = "test_id"
    TEXT = "text"
    CSS = "css"


ROLES = frozenset(
    {
        "button",
        "link",
        "textbox",
        "combobox",
        "checkbox",
        "radio",
        "table",
        "row",
        "cell",
        "list",
        "listitem",
        "heading",
        "region",
        "dialog",
    }
)
_ATTRIBUTE = re.compile(r"^(datetime|value|title|content|data-[a-z0-9]+(-[a-z0-9]+){0,3})$")


class Locator(Record):
    """One strategy for finding an element. Values are matched exactly, never as patterns."""

    kind: LocatorKind
    value: SafeText
    name: SafeText | None = None

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.kind is LocatorKind.ROLE:
            if self.value not in ROLES or self.name is None:
                raise ValueError("a role locator needs a known role and an accessible name")
        elif self.name is not None:
            raise ValueError("only a role locator has a name")
        if self.kind is LocatorKind.CSS and (
            ">>" in self.value
            or any(char in self.value for char in "{};\\")
            or "javascript:" in self.value
        ):
            raise ValueError("css locator may not chain engines or carry code")
        return self


def _ladder(value: tuple[Locator, ...]) -> tuple[Locator, ...]:
    if len({loc.kind for loc in value}) != len(value):
        raise ValueError("a ladder uses each locator kind at most once")
    return value


LocatorLadder = Annotated[
    tuple[Locator, ...], Field(min_length=1, max_length=RUNG_COUNT), AfterValidator(_ladder)
]


class PostconditionKind(StrEnum):
    VISIBLE = "visible"
    COUNT_AT_LEAST = "count_at_least"


class Postcondition(Record):
    kind: PostconditionKind
    locators: LocatorLadder
    count: Annotated[int, Field(ge=1, le=MAX_RECORDS, strict=True)] | None = None

    @model_validator(mode="after")
    def _count(self) -> Self:
        if (self.kind is PostconditionKind.COUNT_AT_LEAST) != (self.count is not None):
            raise ValueError("count is required for count_at_least and forbidden otherwise")
        return self


class FieldBinding(Record):
    """Where one record field comes from, relative to a record container.

    An empty ladder with `source="attribute"` reads the container itself.
    """

    field: FieldName
    locators: Annotated[tuple[Locator, ...], Field(max_length=RUNG_COUNT), AfterValidator(_ladder)]
    source: Literal["text", "attribute"] = "text"
    attribute: Annotated[str, Field(pattern=_ATTRIBUTE.pattern)] | None = None

    @model_validator(mode="after")
    def _source(self) -> Self:
        if self.source == "attribute":
            if self.attribute is None:
                raise ValueError("an attribute binding names its attribute")
        elif self.attribute is not None or not self.locators:
            raise ValueError("a text binding needs locators and no attribute")
        return self


class EffectKind(StrEnum):
    """What the next step would do. The interpreter never takes it (there is no payment)."""

    BOOKING = "booking"
    FORM_SUBMISSION = "form_submission"


# --- Steps (the closed list) ------------------------------------------------------------------


class GotoStep(Record):
    op: Literal["goto"] = "goto"
    host: Host
    path_template: PathTemplate


class FillStep(Record):
    op: Literal["fill"] = "fill"
    locators: LocatorLadder
    input_field: FieldName
    fingerprint: Sha256 | None = None


class SelectStep(Record):
    op: Literal["select"] = "select"
    locators: LocatorLadder
    input_field: FieldName | None = None
    constant: Constant | None = None
    fingerprint: Sha256 | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.input_field is None) == (self.constant is None):
            raise ValueError("select takes exactly one of input_field and constant")
        return self


class ClickStep(Record):
    op: Literal["click"] = "click"
    locators: LocatorLadder
    fingerprint: Sha256 | None = None


class WaitForStep(Record):
    op: Literal["wait_for"] = "wait_for"
    postcondition: Postcondition
    fingerprint: Sha256 | None = None


class ExtractListStep(Record):
    op: Literal["extract_list"] = "extract_list"
    container_locators: LocatorLadder
    fields: Annotated[tuple[FieldBinding, ...], Field(min_length=1, max_length=16)]
    record_type: RecordType = "FlightOption"
    fingerprint: Sha256 | None = None


class AssertStep(Record):
    op: Literal["assert"] = "assert"
    postcondition: Postcondition
    fingerprint: Sha256 | None = None


class UseStep(Record):
    op: Literal["use"] = "use"
    sub_workflow_id: Identifier
    # The approval of the parent covers exactly this fragment version and payload: a newer
    # fragment version is a different procedure and needs the parent approved again.
    sub_workflow_version: Annotated[int, Field(ge=1, le=10_000, strict=True)]
    sub_payload_hash: Sha256


class StopBeforeEffectStep(Record):
    op: Literal["stop_before_effect"] = "stop_before_effect"
    kind: EffectKind


Step = Annotated[
    GotoStep
    | FillStep
    | SelectStep
    | ClickStep
    | WaitForStep
    | ExtractListStep
    | AssertStep
    | UseStep
    | StopBeforeEffectStep,
    Field(discriminator="op"),
]
STEP_TYPES = (
    GotoStep,
    FillStep,
    SelectStep,
    ClickStep,
    WaitForStep,
    ExtractListStep,
    AssertStep,
    UseStep,
    StopBeforeEffectStep,
)
FRAGMENT_OPS = frozenset({"fill", "select", "click", "wait_for", "assert"})


# --- The workflow record ----------------------------------------------------------------------


class WorkflowState(StrEnum):
    CANDIDATE = "candidate"
    APPROVED = "approved"
    RETIRED = "retired"


class WorkflowRole(StrEnum):
    WORKFLOW = "workflow"
    FRAGMENT = "fragment"  # a shared sub-workflow such as a cookie decline; acts on the open page


class Workflow(Record):
    """The approved payload. State and timestamps live beside it, outside the payload hash."""

    workflow_id: Identifier
    version: Annotated[int, Field(ge=1, le=10_000, strict=True)]
    parent_version: Annotated[int, Field(ge=1, le=10_000, strict=True)] | None = None
    role: WorkflowRole = WorkflowRole.WORKFLOW
    task_family: Identifier
    site_key: Identifier
    approved_hosts: Annotated[tuple[Host, ...], Field(min_length=1, max_length=4)]
    approved_path_templates: Annotated[tuple[PathTemplate, ...], Field(min_length=1, max_length=8)]
    input_schema: Literal["FlightSearch"] = "FlightSearch"
    output_record: RecordType | None = "FlightOption"
    outbound_fields: Annotated[tuple[FieldName, ...], Field(max_length=8)] = ()
    steps: Annotated[tuple[Step, ...], Field(min_length=1, max_length=MAX_STEPS)]

    @model_validator(mode="after")
    def _versions(self) -> Self:
        if self.parent_version is not None and self.parent_version >= self.version:
            raise ValueError("the parent version must be older")
        if len(set(self.approved_hosts)) != len(self.approved_hosts):
            raise ValueError("duplicate approved host")
        return self

    @property
    def payload_hash(self) -> str:
        return payload_hash(self)


def parse_workflow(data: object) -> Workflow:
    """Parse and fully validate stored or authored data; every failure is a typed PaError."""
    try:
        workflow = (
            Workflow.model_validate_json(data)
            if isinstance(data, str | bytes)
            else Workflow.model_validate(data)
        )
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "workflow definition is invalid") from exc
    return validate_workflow(workflow)


def placeholders(template: str) -> tuple[str, ...]:
    return tuple(_PLACEHOLDER.findall(template))


def step_input_fields(step: object) -> tuple[str, ...]:
    """Typed input fields that leave the machine through this step."""
    if isinstance(step, GotoStep):
        return placeholders(step.path_template)
    if isinstance(step, FillStep | SelectStep) and step.input_field is not None:
        return (step.input_field,)
    return ()


def validate_workflow(workflow: Workflow) -> Workflow:
    """Cross-field approval rules. Raises permission_denied outside approval, else invalid_input.

    Runs on save, on load and again in the interpreter, so a hand-built object is no way round.
    """
    if not isinstance(workflow, Workflow):
        raise PaError(ErrorCategory.INVALID_INPUT, "not a workflow")
    if len(workflow.steps) > MAX_STEPS:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "workflow has too many steps")
    read_only = is_read_only_deadlines(workflow)
    for host in workflow.approved_hosts:
        if host.endswith(ALLOWED_HOST_SUFFIXES):
            continue
        if not read_only or _numeric_or_local_host(host):
            raise PaError(ErrorCategory.PERMISSION_DENIED, "approved host is outside fixture mode")
    outbound = set(workflow.outbound_fields)
    if not outbound <= INPUT_FIELDS:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "an outbound field is not an input field")
    is_fragment = workflow.role is WorkflowRole.FRAGMENT
    extracts = 0
    for index, step in enumerate(workflow.steps):
        if is_fragment and step.op not in FRAGMENT_OPS:
            raise PaError(ErrorCategory.INVALID_INPUT, f"a fragment may not use {step.op}")
        if isinstance(step, GotoStep):
            if step.host not in workflow.approved_hosts:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "goto host is not approved")
            if step.path_template not in workflow.approved_path_templates:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "goto path is not approved")
        for name in step_input_fields(step):
            if name not in INPUT_FIELDS:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "placeholder is not an input field")
            if name not in outbound:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "input field is not declared")
        if isinstance(step, StopBeforeEffectStep) and index != len(workflow.steps) - 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "stop_before_effect must be the last step")
        if isinstance(step, ExtractListStep):
            extracts += 1
            names = [binding.field for binding in step.fields]
            bound = set(names)
            if step.record_type == "LehoItem":
                fits = LEHO_REQUIRED <= bound <= LEHO_FIELDS
            else:
                fits = bound == FLIGHT_FIELDS
            if len(bound) != len(names) or not fits:
                raise PaError(ErrorCategory.INVALID_INPUT, "extract_list must bind each field once")
            if step.record_type != workflow.output_record:
                raise PaError(ErrorCategory.INVALID_INPUT, "extract_list is not the output record")
    for template in workflow.approved_path_templates:
        if not set(placeholders(template)) <= outbound:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "path template field is not declared")
    if is_fragment:
        if workflow.output_record is not None:
            raise PaError(ErrorCategory.INVALID_INPUT, "a fragment has no output record")
    else:
        if workflow.output_record is None or extracts != 1:
            raise PaError(ErrorCategory.INVALID_INPUT, "a workflow extracts exactly one list")
        if not isinstance(workflow.steps[0], GotoStep):
            raise PaError(ErrorCategory.INVALID_INPUT, "a workflow starts with goto")
    return workflow


def is_read_only_deadlines(workflow: Workflow) -> bool:
    """A workflow that only reads deadlines: it extracts `LehoItem`, sends no typed value and
    has no step that types, picks, composes or leads to an effect (AD-42)."""
    return (
        workflow.role is WorkflowRole.WORKFLOW
        and workflow.output_record == "LehoItem"
        and not workflow.outbound_fields
        and all(
            isinstance(s, GotoStep | ClickStep | WaitForStep | AssertStep | ExtractListStep)
            for s in workflow.steps
        )
    )


# --- URLs and typed values --------------------------------------------------------------------


def render_input(value: object) -> str:
    """Text form of a typed input value. Only str, int and date are ever sent to a site."""
    if isinstance(value, bool) or value is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "input value is missing or not sendable")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int | str):
        return str(value)
    raise PaError(ErrorCategory.INVALID_INPUT, "input value is not sendable")


def input_values(search: FlightSearch, fields: set[str] | frozenset[str]) -> dict[str, str]:
    """Typed inputs for the declared outbound fields. The model is revalidated, never trusted."""
    try:
        checked = FlightSearch.model_validate(search.model_dump())
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid typed flight search") from exc
    typed = checked.model_dump()
    if not set(fields) <= typed.keys():
        raise PaError(ErrorCategory.INVALID_INPUT, "an outbound field is not a typed input")
    return {name: render_input(typed[name]) for name in sorted(fields)}


def build_url(host: str, template: str, values: Mapping[str, str]) -> str:
    """The only way a URL is made: approved host, approved template, URL-encoded typed values."""

    def substitute(match: re.Match[str]) -> str:
        text = values.get(match.group(1))
        if text is None or text in {"", ".", ".."}:
            raise PaError(ErrorCategory.INVALID_INPUT, "template value is missing or unsafe")
        return quote(text, safe="")

    return f"https://{host}{_PLACEHOLDER.sub(substitute, template)}"


def path_allowed(templates: tuple[str, ...], path: str) -> bool:
    """Whether a browser location's path is covered by an approved template (query ignored)."""
    for template in templates:
        pattern = "".join(
            "[^/]+" if index % 2 else re.escape(part)
            for index, part in enumerate(_PLACEHOLDER.split(template.split("?", 1)[0]))
        )
        if re.fullmatch(pattern, path):
            return True
    return False


_DIGITS = re.compile(r"^[0-9]{1,9}$")


def _digits(raw: Mapping[str, str | None], name: str) -> int:
    value = (raw.get(name) or "").strip()
    if not _DIGITS.fullmatch(value):
        raise ValueError(f"{name} is not an unsigned integer")
    return int(value)


def _instant(raw: Mapping[str, str | None], name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat((raw.get(name) or "").strip())
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"{name} has no zone")
        # Year 1 or 9999 with an offset overflows on conversion: that is a bad row, not a crash.
        return parsed.astimezone(UTC)
    except OverflowError:
        raise ValueError(f"{name} is outside the supported range") from None
    except ValueError as exc:
        if str(exc).startswith(name):
            raise
        raise ValueError(f"{name} is not an ISO instant") from None


def sanitize_hosts(hosts: Iterable[str]) -> tuple[str, ...]:
    """Contacted names as the run record may hold them: plain hostnames kept, anything else
    (localhost, an IPv6 literal, an empty name) collapsed to one token. Names only, capped."""
    kept = {
        host if len(host) <= 100 and re.fullmatch(_HOST_PATTERN, host) else INVALID_HOST
        for host in hosts
    }
    return tuple(sorted(kept))[:MAX_SEEN_HOSTS]


def build_flight_option(
    raw: Mapping[str, str | None], *, observed_at: datetime, page_url: str
) -> FlightOption:
    """Validate one extracted row. A price with a decimal point, a missing currency or a naive
    time raises ValueError (pydantic's ValidationError is one); nothing is coerced or defaulted."""
    text = {name: (raw.get(name) or "").strip() for name in FLIGHT_FIELDS}
    return FlightOption(
        offer_id=text["offer_id"],
        provider=text["provider"],
        page_url=page_url,
        observed_at=observed_at,
        departure_airport=text["departure_airport"],
        arrival_airport=text["arrival_airport"],
        departure_at=_instant(raw, "departure_at"),
        arrival_at=_instant(raw, "arrival_at"),
        price=Money(amount_minor=_digits(raw, "price_minor"), currency=text["currency"]),
        stops=_digits(raw, "stops"),
        duration_minutes=_digits(raw, "duration_minutes"),
        fare_conditions=text["fare_conditions"],
        baggage=text["baggage"],
        availability_uncertain=True,
    )


def build_leho_item(raw: Mapping[str, str | None]) -> LehoItem:
    """Validate one extracted deadline row. The due must be an ISO instant with an offset (a
    `datetime` attribute); text such as "Due Friday" is never guessed into a date. The window
    keeps the owner's display zone; the instant is UTC."""
    due = _instant(raw, "due")
    if not 1970 <= due.year <= 2200:
        raise ValueError("due is outside the supported range")
    return LehoItem(
        item_id=_visible_text(raw, "item_id", 100),
        title=_visible_text(raw, "title"),
        due=TimeWindow(start=due, end=due, zone=DEADLINE_ZONE, uncertain=False),
        course=_visible_text(raw, "course") or None,
    )


_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan")


def _numeric_or_local_host(host: str) -> bool:
    """An IP-like host (a last label starting with a digit, so also `0x7f`) or a name that
    resolves on the owner's own network is never an approved site (SEC-250 F4)."""
    return host.rsplit(".", 1)[-1][:1].isdigit() or host.endswith(_LOCAL_SUFFIXES)


def has_hidden_characters(text: str) -> bool:
    """Control, format (bidi overrides, tags, zero-width), surrogate, private-use or unassigned
    characters: they can hide text from the owner that the model still reads (audit S2, SEC-250
    F3). Ordinary whitespace is removed by `split()` before this check."""
    return any(unicodedata.category(char).startswith("C") for char in text)


def _visible_text(raw: Mapping[str, str | None], name: str, limit: int | None = None) -> str:
    text = " ".join((raw.get(name) or "").split())
    if limit is not None and len(text) > limit:
        raise ValueError(f"{name} is too long")
    if has_hidden_characters(text):
        raise ValueError(f"{name} has invisible or unassigned characters")
    return text


# --- Run records ------------------------------------------------------------------------------


class WorkflowStop(StrEnum):
    COMPLETED = "completed"
    STOPPED_BEFORE_EFFECT = "stopped_before_effect"
    FAILED = "failed"


class SiteStop(StrEnum):
    """Why a read of a site stopped with `source_unavailable` (AD-42): the site asked for a
    sign-in, a CAPTCHA or a second factor, or no locator rung matched its page any more."""

    SIGNED_OUT = "signed_out"
    LAYOUT_CHANGED = "layout_changed"


class FingerprintState(StrEnum):
    MATCH = "match"
    DRIFT = "drift"
    UNRECORDED = "unrecorded"  # the step stores no fingerprint yet
    UNAVAILABLE = "unavailable"  # the accessibility snapshot could not be taken
    NOT_APPLICABLE = "not_applicable"


class StepOutcome(Record):
    """What one step did. Holds no page text: only rung, hash and timing."""

    index: NonNegativeInt
    op: Literal[
        "goto",
        "fill",
        "select",
        "click",
        "wait_for",
        "extract_list",
        "assert",
        "use",
        "stop_before_effect",
    ]
    via: Identifier | None = None  # the fragment this step ran as part of
    via_version: Annotated[int, Field(ge=1, strict=True)] | None = None
    rung: Annotated[int, Field(ge=0, lt=RUNG_COUNT, strict=True)] | None = None
    rungs_tried: Annotated[int, Field(ge=0, le=RUNG_COUNT, strict=True)] = 0
    fingerprint: FingerprintState = FingerprintState.NOT_APPLICABLE
    observed_fingerprint: Sha256 | None = None
    ok: bool = True
    category: ErrorCategory | None = None
    elapsed_ms: NonNegativeInt = 0


class WorkflowRunResult(Record):
    """Typed result of a replay. A failed run carries no records: nothing partial is success."""

    run_id: Annotated[str, Field(min_length=1, max_length=100)]
    workflow_id: Identifier
    version: Annotated[int, Field(ge=1, strict=True)]
    stop: WorkflowStop
    effect_kind: EffectKind | None = None
    failure: Failure | None = None
    stop_reason: SiteStop | None = None
    records: Annotated[tuple[FlightOption, ...], Field(max_length=MAX_RECORDS)] = ()
    items: Annotated[tuple[LehoItem, ...], Field(max_length=MAX_RECORDS)] = ()
    records_dropped: NonNegativeInt = 0
    dropped_fields: tuple[FieldName, ...] = ()
    steps: tuple[StepOutcome, ...] = ()
    rung_hits: Annotated[tuple[NonNegativeInt, ...], Field(min_length=RUNG_COUNT)] = (
        0,
    ) * RUNG_COUNT
    drift_steps: tuple[NonNegativeInt, ...] = ()
    navigations: NonNegativeInt = 0
    hosts_contacted: Annotated[tuple[SeenHost, ...], Field(max_length=MAX_SEEN_HOSTS)] = ()
    model_calls: Literal[0] = 0
    started_at: UtcDatetime
    finished_at: UtcDatetime
    elapsed_ms: NonNegativeInt = 0

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        failed = self.stop is WorkflowStop.FAILED
        if failed != (self.failure is not None):
            raise ValueError("a failed run carries a failure, and only a failed run does")
        if failed and (self.records or self.items):
            raise ValueError("a failed run reports no records")
        if self.stop_reason is not None and (
            self.failure is None or self.failure.category is not ErrorCategory.SOURCE_UNAVAILABLE
        ):
            raise ValueError("a stop reason belongs to a source_unavailable failure")
        if (self.stop is WorkflowStop.STOPPED_BEFORE_EFFECT) != (self.effect_kind is not None):
            raise ValueError("effect_kind belongs to stopped_before_effect only")
        if len(self.rung_hits) != RUNG_COUNT:
            raise ValueError("rung_hits has one slot per rung")
        return self


# --- Ladder records (D5.6b) -------------------------------------------------------------------


class Rung(StrEnum):
    """The cheapest-first ladder of AD-25, in the order a request tries them."""

    REPLAY = "replay"
    REPARAMETERISE = "reparameterise"
    REGISTERED_SOURCE = "registered_source"
    OWNER_DEMONSTRATION = "owner_demonstration"
    DISCOVERY = "discovery"


LADDER_ORDER = tuple(Rung)


class LadderOutcomeKind(StrEnum):
    SERVED = "served"  # records came from an approved workflow
    CANDIDATE_CREATED = "candidate_created"  # an inactive candidate waits for owner approval
    WAITING_FOR_OWNER = "waiting_for_owner"
    FAILED = "failed"


class LadderRecord(Record):
    """The cost line of one request. It holds a hash and the length of the owner's phrase,
    never the phrase, and never page text."""

    request_id: Annotated[str, Field(min_length=1, max_length=100)]
    task_family: Identifier
    site_key: Identifier
    phrase_hash: Sha256
    phrase_length: NonNegativeInt
    search_hash: Sha256
    rungs_tried: Annotated[tuple[Rung, ...], Field(min_length=1, max_length=len(LADDER_ORDER))]
    final_rung: Rung
    outcome: LadderOutcomeKind
    failure: Failure | None = None
    workflow_id: Identifier | None = None
    workflow_version: Annotated[int, Field(ge=1, strict=True)] | None = None
    candidate_workflow_id: Identifier | None = None
    candidate_version: Annotated[int, Field(ge=1, strict=True)] | None = None
    candidate_hash: Sha256 | None = None
    # Rung 2: the approved workflow this candidate was re-parameterised from.
    derived_from_id: Identifier | None = None
    derived_from_version: Annotated[int, Field(ge=1, strict=True)] | None = None
    model_calls: NonNegativeInt = 0
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    elapsed_ms: NonNegativeInt = 0
    records_returned: NonNegativeInt = 0
    started_at: UtcDatetime
    finished_at: UtcDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.final_rung is not self.rungs_tried[-1]:
            raise ValueError("the final rung is the last rung tried")
        if (self.outcome is LadderOutcomeKind.FAILED) != (self.failure is not None):
            raise ValueError("a failed request carries a failure, and only a failed request does")
        if self.final_rung is not Rung.DISCOVERY and self.model_calls:
            raise ValueError("only discovery spends model calls")
        if (self.candidate_workflow_id is None) != (self.candidate_version is None):
            raise ValueError("a candidate is named by workflow and version together")
        if (self.candidate_workflow_id is None) != (self.candidate_hash is None):
            raise ValueError("a candidate carries its payload hash")
        if self.outcome is LadderOutcomeKind.CANDIDATE_CREATED and not self.candidate_hash:
            raise ValueError("a created candidate is named")
        if (self.derived_from_id is None) != (self.derived_from_version is None):
            raise ValueError("a source is named by workflow and version together")
        if self.derived_from_id is not None and self.final_rung is not Rung.REPARAMETERISE:
            raise ValueError("only rung 2 derives a candidate from another workflow")
        return self
