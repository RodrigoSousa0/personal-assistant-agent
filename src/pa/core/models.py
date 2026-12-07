"""Shared records and state vocabularies. Contract v1, pending Andrei's review.

Fields follow plan sections 6-7; this version holds what the first vertical slice needs
(fixture event -> job -> obligation -> owner notice). Later slices extend it through the
integration owner instead of defining private variants.
"""

from __future__ import annotations

import unicodedata
import zoneinfo
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from pa.core.canonical import content_hash as hash_content
from pa.core.canonical import payload_hash as hash_payload
from pa.core.canonical import stable_key
from pa.core.clock import UtcDatetime, ZoneKey
from pa.core.ids import (
    ActionId,
    BatchId,
    ConnectionId,
    EntityId,
    EpisodeId,
    EventId,
    FactId,
    JobId,
    ObligationId,
    OwnerId,
    RunId,
    StepId,
)
from pa.core.results import ErrorCategory, Failure, PaError


def _check_hash(value: str) -> str:
    hex_part = value.removeprefix("sha256:")
    if hex_part == value or len(hex_part) != 64 or hex_part.strip("0123456789abcdef"):
        raise ValueError("expected 'sha256:' and 64 lowercase hex digits")
    return value


Sha256 = Annotated[str, AfterValidator(_check_hash)]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]
Text = Annotated[str, Field(min_length=1)]


class Record(BaseModel):
    """Base for shared records: immutable, and unknown fields are an error."""

    model_config = ConfigDict(frozen=True, extra="forbid")


# --- State vocabularies (plan section 7: defined once, here) ---------------------------------


class ConnectionState(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    REVOKED = "revoked"
    FORGOTTEN = "forgotten"


class BatchState(StrEnum):
    STAGING = "staging"
    COMPLETE = "complete"
    PUBLISHED = "published"
    ABANDONED = "abandoned"


class JobState(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ObligationState(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    WAITING_USER = "waiting_user"
    WAITING_EXTERNAL = "waiting_external"
    BLOCKED = "blocked"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class ActionState(StrEnum):
    PROPOSED = "proposed"
    AWAITING_APPROVAL = "awaiting_approval"
    READY = "ready"
    DISPATCHING = "dispatching"
    CONFIRMED = "confirmed"
    KNOWN_NOT_SENT = "known_not_sent"
    UNKNOWN = "unknown"
    DENIED = "denied"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class RunStatus(StrEnum):
    COMPLETED = "completed"
    WAITING_USER = "waiting_user"
    WAITING_EXTERNAL = "waiting_external"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    BUDGET_EXHAUSTED = "budget_exhausted"
    UNKNOWN = "unknown"


class RuntimeMode(StrEnum):
    FIXTURE = "fixture"
    PERSONAL = "personal"


class TrustedChannel(StrEnum):
    """Where a trusted request came from. Source content is never one of these."""

    CLI = "cli"
    FIXTURE = "fixture"
    OWNER_CHAT = "owner_chat"
    WORKER = "worker"


class OwnerInterface(StrEnum):
    """Which of the owner's three interfaces onto the one harness a turn came from (AD-38 R1).

    Derived by code from the turn's stored resource (`pa.memory.conversation.interface_of`), never
    read from a request field or from message text. It routes a reply back to where its question
    was asked; it is not a trust level: the app and the terminal both act as `TrustedChannel.CLI`
    (AD-36 section 3) and Telegram as `TrustedChannel.OWNER_CHAT`."""

    TELEGRAM = "telegram"
    TERMINAL = "terminal"
    APP = "app"


# Provider IDs of events that store an owner command's own text (for example a /correct
# argument) on the control connection. They stay valid evidence for the fact they support,
# but free-text retrieval never returns them as if they were source messages.
OWNER_COMMAND_PROVIDER_PREFIX = "owner_command:"
# The provider IDs of the events that store a task the owner asked for in their own words (D4.12,
# `create_owner_authored`). `is_owner_authored` below reads it; migration 040 backfilled
# `obligations.origin` with the same rule, written there as `GLOB 'owner_command:task:*'`.
OWNER_TASK_PREFIX = f"{OWNER_COMMAND_PROVIDER_PREFIX}task:"
# The one connection every app and terminal turn is stored on (H1a-2). Code creates it, one per
# owner, and nothing derived from a model, a message or a request field can name it. It is the
# interface identity, not a source: no listing, sync, recovery or erasure path treats it as one.
LOCAL_OWNER_PROVIDER = "local_owner"
LOCAL_OWNER_CONNECTION_ID = ConnectionId("conn_local_owner")
LOCAL_OWNER_PRINCIPAL = "owner"


class EventKind(StrEnum):
    MESSAGE = "message"
    EDIT = "edit"
    DELETE = "delete"
    EMAIL = "email"
    CALENDAR_CHANGE = "calendar_change"


class RevisionAuthority(StrEnum):
    """How the adapter knows which revision is current (plan 24.8). Opaque tokens are never
    ordered lexically or by arrival; UNORDERED revisions need a fresh current read."""

    PROVIDER_ORDERED = "provider_ordered"
    TIMESTAMP_ORDERED = "timestamp_ordered"
    UNORDERED = "unordered"


class RetentionState(StrEnum):
    RETAINED = "retained"
    ERASED = "erased"


class TemporalPrecision(StrEnum):
    INSTANT = "instant"
    DATE = "date"
    UNKNOWN = "unknown"


class AnchorProvenance(StrEnum):
    PROVIDER_TIMESTAMP = "provider_timestamp"
    TRANSPORT_RECEIVED = "transport_received"
    OWNER_CONFIRMED = "owner_confirmed"
    CONVENTION = "convention"
    UNKNOWN = "unknown"


class JobKind(StrEnum):
    TRIAGE_SOURCE_EVENT = "triage_source_event"
    TRIAGE_WINDOW = "triage_window"
    OBLIGATION_REMINDER = "obligation_reminder"


class ObligationKind(StrEnum):
    TRAVEL = "travel"
    BILL = "bill"
    DEADLINE = "deadline"
    MEETING = "meeting"
    OTHER = "other"


class ClosurePredicate(StrEnum):
    """The receipt that closes an obligation's current phase. Research, a sent message or a
    click never closes a booking or a bill (plan section 8)."""

    BOOKING_CONFIRMATION = "booking_confirmation"
    PAYMENT_MATCH = "payment_match"
    CALENDAR_READBACK = "calendar_readback"
    SUBMISSION_RECEIPT = "submission_receipt"
    OWNER_VERIFIED = "owner_verified"


# The receipt that closes each kind's main phase (plan section 8). Code chooses it; a model never
# says what would count as done.
CLOSURE_FOR_KIND: Mapping[ObligationKind, ClosurePredicate] = MappingProxyType(
    {
        ObligationKind.TRAVEL: ClosurePredicate.BOOKING_CONFIRMATION,
        ObligationKind.BILL: ClosurePredicate.PAYMENT_MATCH,
        ObligationKind.MEETING: ClosurePredicate.CALENDAR_READBACK,
        ObligationKind.DEADLINE: ClosurePredicate.SUBMISSION_RECEIPT,
        ObligationKind.OTHER: ClosurePredicate.OWNER_VERIFIED,
    }
)


class MoneyDirection(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


# --- Trusted identity ------------------------------------------------------------------------

_ISSUER_SEAL = object()


@dataclass(frozen=True, slots=True)
class TrustedContext:
    """Whom the assistant acts for, built only by trusted runtime or transport code.

    Deliberately not a Pydantic model: no validator can build one from model output or source
    JSON. Create it with `issue_trusted_context`, which only the runtime, the CLI, the owner
    router and the worker call; review any other caller.
    """

    owner_id: OwnerId
    channel: TrustedChannel
    mode: RuntimeMode
    episode_id: EpisodeId | None = None
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _ISSUER_SEAL:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "TrustedContext must come from issue_trusted_context",
            )


def issue_trusted_context(
    owner_id: OwnerId,
    channel: TrustedChannel,
    mode: RuntimeMode,
    episode_id: EpisodeId | None = None,
) -> TrustedContext:
    if not owner_id:
        raise PaError(ErrorCategory.INVALID_INPUT, "owner_id is empty")
    return TrustedContext(owner_id, channel, mode, episode_id, _seal=_ISSUER_SEAL)


# Field names a model may never fill in: who the owner is and anything that grants consent.
RESERVED_MODEL_FIELDS = frozenset(
    {"owner_id", "owner", "approval", "approved", "nonce", "payload_hash", "policy_revision"}
)


class ModelOutput(BaseModel):
    """Base for typed output parsed from a model response. The output is untrusted data.

    Unknown keys are rejected, and a subclass that declares a reserved field (directly or by
    alias) fails at class creation, so no model-facing schema can ask for an owner or consent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        names: set[str] = set()
        for name, info in cls.model_fields.items():
            names.add(name)
            for alias in (info.alias, info.validation_alias):
                if isinstance(alias, str):
                    names.add(alias)
        reserved = sorted(names & RESERVED_MODEL_FIELDS)
        if reserved:
            raise TypeError(f"{cls.__name__} declares reserved model-output fields {reserved}")


# --- Value objects ---------------------------------------------------------------------------

# ISO 4217 minor-unit scale for currencies the assistant handles. An unlisted currency is
# rejected rather than guessed: a wrong scale changes the amount by a factor of 10 or 100.
CURRENCY_SCALE: Mapping[str, int] = MappingProxyType(
    {"EUR": 2, "USD": 2, "GBP": 2, "CHF": 2, "PLN": 2, "RON": 2, "BRL": 2, "JPY": 0}
)


class Money(Record):
    """Integer minor units plus ISO currency. A float amount is rejected, never rounded.

    `direction` is None for a price or quote, and debit/credit for an observed transaction.
    """

    amount_minor: NonNegativeInt
    currency: str
    direction: MoneyDirection | None = None

    @field_validator("currency")
    @classmethod
    def _known_currency(cls, value: str) -> str:
        if value not in CURRENCY_SCALE:
            raise ValueError(f"unsupported currency {value!r}")
        return value

    @classmethod
    def from_decimal_text(
        cls, text: str, currency: str, direction: MoneyDirection | None = None
    ) -> Self:
        """Parse plain decimal text such as '149.90'. Adapters convert locale formats first."""
        if currency not in CURRENCY_SCALE:
            raise ValueError(f"unsupported currency {currency!r}")
        try:
            amount = Decimal(text.strip())
        except InvalidOperation as exc:
            raise ValueError(f"not a decimal amount: {text!r}") from exc
        if not amount.is_finite():
            raise ValueError(f"not a finite amount: {text!r}")
        minor = amount.scaleb(CURRENCY_SCALE[currency])
        if minor != minor.to_integral_value():
            raise ValueError(f"{text!r} has more decimal places than {currency} allows")
        return cls(amount_minor=int(minor), currency=currency, direction=direction)

    def display(self) -> str:
        """`123.45 EUR`, `12000 JPY`: decimals follow the currency's minor-unit scale."""
        scale = CURRENCY_SCALE[self.currency]
        whole, frac = divmod(self.amount_minor, 10**scale)
        digits = f"{whole}.{frac:0{scale}d}" if scale else str(whole)
        return f"{digits} {self.currency}"


class TemporalAnchor(Record):
    """What "now" meant to the author of a source revision.

    Relative text ("amanhã", "next Friday") resolves against this anchor in its own zone,
    never against processing time (plan 24.8). An unknown zone leaves the date uncertain.
    """

    precision: TemporalPrecision
    provenance: AnchorProvenance
    at: UtcDatetime | None = None
    day: date | None = None
    zone: ZoneKey | None = None

    @model_validator(mode="after")
    def _match_precision(self) -> Self:
        expected = {
            TemporalPrecision.INSTANT: (True, False),
            TemporalPrecision.DATE: (False, True),
            TemporalPrecision.UNKNOWN: (False, False),
        }[self.precision]
        if ((self.at is not None), (self.day is not None)) != expected:
            raise ValueError(f"{self.precision.value} anchor needs exactly the matching field")
        return self

    def local_date(self) -> date | None:
        """The author's calendar date, or None when it cannot be known."""
        if self.day is not None:
            return self.day
        if self.at is None or self.zone is None:
            return None
        return self.at.astimezone(zoneinfo.ZoneInfo(self.zone)).date()


class TimeWindow(Record):
    """When something applies. Keeps the source's words and uncertainty instead of inventing
    dates: "Natal" stays label="Natal", uncertain=True, with no start or end (plan section 8)."""

    start: UtcDatetime | None = None
    end: UtcDatetime | None = None
    start_day: date | None = None
    end_day: date | None = None
    zone: ZoneKey | None = None
    label: str | None = None
    uncertain: bool

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.start and self.end and self.start > self.end:
            raise ValueError("window start is after its end")
        if self.start_day and self.end_day and self.start_day > self.end_day:
            raise ValueError("window start day is after its end day")
        if (self.start or self.end) and (self.start_day or self.end_day):
            raise ValueError("use instants or days, not both")
        empty = not any((self.start, self.end, self.start_day, self.end_day))
        if empty and not self.uncertain:
            raise ValueError("a window without dates must be marked uncertain")
        return self


class EvidenceRef(Record):
    """A span of one source revision. Code checks it against the stored text; a model cannot
    invent a citation (plan section 6)."""

    source_event_id: EventId
    revision: Text
    provider_id: Text
    span_start: NonNegativeInt
    span_end: NonNegativeInt
    observed_at: UtcDatetime
    url: str | None = None

    @model_validator(mode="after")
    def _non_empty_span(self) -> Self:
        if self.span_end <= self.span_start:
            raise ValueError("evidence span must be non-empty")
        return self

    def quote(self, body: str) -> str:
        if self.span_end > len(body):
            raise PaError(ErrorCategory.INVALID_INPUT, "evidence span is outside the source text")
        return body[self.span_start : self.span_end]


# --- Records ---------------------------------------------------------------------------------


class EntityKind(StrEnum):
    """Confirmed semantic roles; legacy identities are never inferred from their names."""

    GENERIC = "generic"
    PERSON = "person"
    PROJECT = "project"
    CONTEXT = "context"


class Entity(Record):
    """Owner-confirmed identity; a display name is never an identity key."""

    entity_id: EntityId
    owner_id: OwnerId
    display_name: Annotated[str, Field(min_length=1, max_length=100)]
    created_at: UtcDatetime
    kind: EntityKind = EntityKind.GENERIC


class EntityReference(Record):
    """A typed relation to another identity in the same owner's namespace."""

    entity_id: EntityId


class FactOperation(StrEnum):
    ASSERT = "assert"
    RETRACT = "retract"


class FactAuthority(StrEnum):
    CANDIDATE = "candidate"
    SOURCE = "source"
    OWNER = "owner"


class FactQueryStatus(StrEnum):
    MISSING = "missing"
    SUPPORTED = "supported"
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"


FactValue = Text | Money | TimeWindow | EntityReference


class FactDelta(Record):
    """Trusted-service command, never a model tool or a permission update.

    Observation time belongs to the evidence. The service supplies recorded time from its
    clock. Supersession/retraction is effective over this command's half-open interval only.
    """

    mutation_key: Annotated[str, Field(min_length=1, max_length=200)]
    subject_id: EntityId
    predicate: Annotated[str, Field(min_length=1, max_length=100)]
    operation: FactOperation
    value: FactValue | None = None
    effective: TimeWindow
    observed_at: UtcDatetime
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=16)]
    authority: FactAuthority = FactAuthority.CANDIDATE
    supersedes: Annotated[tuple[FactId, ...], Field(max_length=16)] = ()
    expected_revision: NonNegativeInt

    @model_validator(mode="after")
    def _valid_mutation(self) -> Self:
        if (self.operation is FactOperation.ASSERT) != (self.value is not None):
            raise ValueError("assert needs a value; retract cannot carry a value")
        if self.operation is FactOperation.RETRACT and not self.supersedes:
            raise ValueError("retract needs explicit target facts")
        if len(set(self.supersedes)) != len(self.supersedes):
            raise ValueError("supersession targets must be unique")
        if self.authority is FactAuthority.CANDIDATE and self.supersedes:
            raise ValueError("a candidate cannot supersede or retract supported facts")
        window = self.effective
        if window.start is not None and window.end is not None and window.start >= window.end:
            raise ValueError("effective interval must be nonempty")
        if (
            window.start_day is not None
            and window.end_day is not None
            and window.start_day >= window.end_day
        ):
            raise ValueError("effective date interval must be nonempty")
        if not window.uncertain and window.start is None and window.start_day is None:
            raise ValueError("definite effective interval needs a start")
        if any(ref.observed_at > self.observed_at for ref in self.evidence):
            raise ValueError("fact cannot be observed before its support")
        return self


class FactAssertion(Record):
    fact_id: FactId
    owner_id: OwnerId
    subject_id: EntityId
    predicate: Text
    value: FactValue
    effective: TimeWindow
    authority: FactAuthority
    evidence: tuple[EvidenceRef, ...]
    observed_at: UtcDatetime
    recorded_at: UtcDatetime
    revision: Annotated[StrictInt, Field(ge=1)]


class FactReceipt(Record):
    """Content-free mutation receipt remains safe after supporting content is erased."""

    fact_id: FactId
    revision: Annotated[StrictInt, Field(ge=1)]


class FactQueryResult(Record):
    status: FactQueryStatus
    assertions: tuple[FactAssertion, ...] = ()
    revision: NonNegativeInt
    truncated: bool = False


class ContextCondition(StrEnum):
    """Trusted experiment configuration; never selected by source/model content."""

    C0 = "C0"
    B0 = "B0"
    B1 = "B1"
    B2 = "B2"
    B3 = "B3"

    @property
    def allows_history(self) -> bool:
        return self is not ContextCondition.C0

    @property
    def allows_temporal(self) -> bool:
        return self in (ContextCondition.B1, ContextCondition.B3)


class IndexStatus(StrEnum):
    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    STALE = "stale"


def _unique_values[T](values: tuple[T, ...]) -> tuple[T, ...]:
    if len(set(values)) != len(values):
        raise ValueError("duplicate identifiers are not allowed")
    return values


SelectedConnections = Annotated[
    tuple[ConnectionId, ...], Field(min_length=1, max_length=8), AfterValidator(_unique_values)
]
TriggerIds = Annotated[
    tuple[EventId, ...], Field(min_length=1, max_length=20), AfterValidator(_unique_values)
]
ExactIds = Annotated[tuple[EventId, ...], Field(max_length=16), AfterValidator(_unique_values)]


class RetrievalQuery(Record):
    connection_ids: SelectedConnections
    cutoff: UtcDatetime
    since: UtcDatetime | None = None
    query: Annotated[str, Field(max_length=256)] = ""
    exact_event_ids: ExactIds = ()
    limit: Annotated[StrictInt, Field(ge=1, le=8)] = 8
    excerpt_chars: Annotated[StrictInt, Field(ge=1, le=512)] = 512
    max_excerpt_bytes: Annotated[StrictInt, Field(ge=1, le=4096)] = 4096

    @model_validator(mode="after")
    def _valid_query(self) -> Self:
        if not self.query.strip() and not self.exact_event_ids:
            raise ValueError("retrieval needs query text or exact identifiers")
        if self.since is not None and self.since > self.cutoff:
            raise ValueError("retrieval interval is reversed")
        return self


class EvidenceExcerpt(Record):
    """Original characters from a checked revision, with its source-relative time anchor."""

    evidence: EvidenceRef
    text: Annotated[str, Field(min_length=1, max_length=512)]
    connection_id: ConnectionId
    connection_generation: NonNegativeInt
    content_hash: Sha256
    anchor: TemporalAnchor
    event_kind: EventKind

    @model_validator(mode="after")
    def _matching_span(self) -> Self:
        if len(self.text) != self.evidence.span_end - self.evidence.span_start:
            raise ValueError("excerpt length must match its original source span")
        return self


class EvidenceSearchResult(Record):
    owner_id: OwnerId
    owner_epoch: NonNegativeInt
    excerpts: Annotated[tuple[EvidenceExcerpt, ...], Field(max_length=20)] = ()
    candidate_ids: Annotated[
        tuple[EventId, ...], Field(max_length=64), AfterValidator(_unique_values)
    ] = ()
    index_status: IndexStatus = IndexStatus.COMPLETE
    eligible_count: NonNegativeInt = 0
    indexed_count: NonNegativeInt = 0
    unavailable_connection_ids: Annotated[tuple[ConnectionId, ...], Field(max_length=8)] = ()
    truncated: bool = False

    @model_validator(mode="after")
    def _bounded_supported_excerpts(self) -> Self:
        ids = tuple(item.evidence.source_event_id for item in self.excerpts)
        _unique_values(ids)
        if not set(ids) <= set(self.candidate_ids):
            raise ValueError("selected evidence must come from the candidate set")
        if sum(len(item.text.encode("utf-8")) for item in self.excerpts) > 4096:
            raise ValueError("total excerpt bytes exceed the fixed limit")
        return self


class FrozenProfile(Record):
    """Trusted, pinned profile input; semantic publishing is owned by D4.5."""

    owner_id: OwnerId
    revision: Annotated[str, Field(min_length=1, max_length=100)]
    content: Annotated[str, Field(min_length=1, max_length=1024)]
    content_hash: Sha256

    @model_validator(mode="after")
    def _content_integrity(self) -> Self:
        if hash_content(self.content) != self.content_hash:
            raise ValueError("profile hash does not match its content")
        return self


class FactQuery(Record):
    subject_id: EntityId
    predicate: Annotated[str, Field(min_length=1, max_length=100)]


class FactContext(Record):
    subject_id: EntityId
    predicate: Annotated[str, Field(min_length=1, max_length=100)]
    status: FactQueryStatus
    assertions: Annotated[tuple[FactAssertion, ...], Field(max_length=4)] = ()
    from_relation: bool = False
    truncated: bool = False

    @model_validator(mode="after")
    def _supported_slot(self) -> Self:
        if self.status is FactQueryStatus.SUPPORTED and not self.assertions:
            raise ValueError("supported context needs an assertion")
        if any(
            a.subject_id != self.subject_id or a.predicate != self.predicate
            for a in self.assertions
        ):
            raise ValueError("context assertions must belong to their fact slot")
        return self


class OperationalObligation(Record):
    """Safety/ledger metadata only: no historical title, answer, due fact or summary."""

    obligation_id: ObligationId
    state: ObligationState
    revision: Annotated[StrictInt, Field(ge=1)]
    source_event_ids: Annotated[tuple[EventId, ...], Field(max_length=20)] = ()
    safety_dependency_ids: Annotated[tuple[ActionId, ...], Field(max_length=8)] = ()


class ContextRequest(Record):
    condition: ContextCondition
    connection_ids: SelectedConnections
    trigger_event_ids: TriggerIds
    cutoff: UtcDatetime
    valid_at: UtcDatetime
    question: Annotated[str, Field(max_length=512)] = ""
    history_query: Annotated[str, Field(max_length=256)] = ""
    history_exact_ids: ExactIds = ()
    history_since: UtcDatetime | None = None
    history_limit: Annotated[StrictInt, Field(ge=1, le=8)] = 8
    fact_queries: Annotated[tuple[FactQuery, ...], Field(max_length=8)] = ()
    related_predicates: Annotated[tuple[Text, ...], Field(max_length=4)] = ()
    operational: Annotated[tuple[OperationalObligation, ...], Field(max_length=4)] = ()
    expected_profile_hash: Sha256 | None = None

    @model_validator(mode="after")
    def _context_cutoff(self) -> Self:
        if self.history_since is not None and self.history_since > self.cutoff:
            raise ValueError("history interval is reversed")
        if len({(q.subject_id, q.predicate) for q in self.fact_queries}) != len(self.fact_queries):
            raise ValueError("fact queries must be unique")
        _unique_values(self.related_predicates)
        return self


class ContextSelection(Record):
    """D4.4a selection, before complete prompt/schema/skill admission in D4.4b."""

    owner_id: OwnerId
    owner_epoch: NonNegativeInt
    condition: ContextCondition
    connection_ids: SelectedConnections
    cutoff: UtcDatetime
    valid_at: UtcDatetime
    question: Annotated[str, Field(max_length=512)] = ""
    trigger: Annotated[tuple[EvidenceExcerpt, ...], Field(min_length=1, max_length=20)]
    history: Annotated[tuple[EvidenceExcerpt, ...], Field(max_length=8)] = ()
    facts: Annotated[tuple[FactContext, ...], Field(max_length=8)] = ()
    profile: FrozenProfile | None = None
    operational: Annotated[tuple[OperationalObligation, ...], Field(max_length=4)] = ()
    candidate_ids: Annotated[tuple[EventId, ...], Field(max_length=64)] = ()
    history_index_status: IndexStatus | None = None
    truncated: bool = False

    @model_validator(mode="after")
    def _condition_and_owner(self) -> Self:
        if not self.condition.allows_history and (
            self.history
            or self.facts
            or self.profile is not None
            or self.candidate_ids
            or self.history_index_status is not None
        ):
            raise ValueError("C0 cannot contain historical/profile/temporal context")
        if not self.condition.allows_temporal and self.facts:
            raise ValueError("condition cannot contain temporal projections")
        if self.profile is not None and self.profile.owner_id != self.owner_id:
            raise ValueError("profile belongs to another owner")
        if any(a.owner_id != self.owner_id for f in self.facts for a in f.assertions):
            raise ValueError("fact belongs to another owner")
        if any(e.connection_id not in self.connection_ids for e in (*self.trigger, *self.history)):
            raise ValueError("evidence is outside the selected source scope")
        if any(e.evidence.observed_at > self.cutoff for e in (*self.trigger, *self.history)):
            raise ValueError("evidence is after the context cutoff")
        return self


class RequestAccounting(Record):
    """Metadata for an admitted complete serialized provider request; never its content."""

    request_hash: Sha256
    input_bytes: NonNegativeInt
    estimated_input_tokens: Annotated[StrictInt, Field(ge=1, le=6144)]
    requested_output_tokens: Annotated[StrictInt, Field(ge=1, le=1024)]
    input_limit: Annotated[StrictInt, Field(ge=6144, le=6144)] = 6144
    output_reserve: Annotated[StrictInt, Field(ge=1024, le=1024)] = 1024
    safety_reserve: Annotated[StrictInt, Field(ge=1024, le=1024)] = 1024


class PromptCost(Record):
    """What one component of a prompt costs, in estimated input tokens (S0a renamed this from
    `bytes`; the old name is still read, so a trace stored before the rename validates)."""

    component: Annotated[str, Field(min_length=1, max_length=100)]
    tokens: Annotated[NonNegativeInt, Field(validation_alias=AliasChoices("tokens", "bytes"))]


class ContextTrace(Record):
    candidate_event_ids: Annotated[tuple[EventId, ...], Field(max_length=64)] = ()
    selected_event_ids: Annotated[tuple[EventId, ...], Field(max_length=44)] = ()
    admitted_event_ids: Annotated[tuple[EventId, ...], Field(max_length=44)] = ()
    selected_fact_ids: Annotated[tuple[FactId, ...], Field(max_length=32)] = ()
    admitted_fact_ids: Annotated[tuple[FactId, ...], Field(max_length=32)] = ()
    selected_material_ids: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    admitted_material_ids: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    costs: Annotated[tuple[PromptCost, ...], Field(max_length=24)] = ()
    estimated_input_tokens: NonNegativeInt = 0
    accounting: RequestAccounting | None = None
    truncated: bool = False
    # The retrieval profile that selected the history evidence ("lexical" or "hybrid"; D4.9).
    retrieval_profile: Annotated[str | None, Field(max_length=32)] = None

    @model_validator(mode="after")
    def _origins_and_admission(self) -> Self:
        for prefix in ("event", "fact", "material"):
            selected = getattr(self, f"selected_{prefix}_ids")
            admitted = getattr(self, f"admitted_{prefix}_ids")
            _unique_values(selected)
            _unique_values(admitted)
            if not set(admitted) <= set(selected):
                raise ValueError("admission requires a selected origin")
        _unique_values(self.candidate_event_ids)
        if self.accounting is None and (
            self.admitted_event_ids or self.admitted_fact_ids or self.admitted_material_ids
        ):
            raise ValueError("actually admitted IDs require a request accounting receipt")
        return self


class BuiltContext(Record):
    """Full pre-fit origins kept outside the bounded D4.4a selection payload."""

    selection: ContextSelection
    trace: ContextTrace


class PromptMaterialKind(StrEnum):
    CATALOG = "catalog"
    AUTHORED_PROCEDURE = "authored_procedure"
    LEARNED_PROCEDURE = "learned_procedure"
    TOOL_RESULT = "tool_result"
    REPAIR = "repair"


class PromptMaterial(Record):
    """Trusted pinned input, never activation, permission, or a capability grant."""

    material_id: Annotated[str, Field(min_length=1, max_length=100)]
    owner_id: OwnerId
    kind: PromptMaterialKind
    content: Annotated[str, Field(min_length=1, max_length=32768)]
    content_hash: Sha256
    source_event_ids: Annotated[tuple[EventId, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _pin_and_sources(self) -> Self:
        if hash_content(self.content) != self.content_hash:
            raise ValueError("material hash does not match content")
        _unique_values(self.source_event_ids)
        if self.kind is PromptMaterialKind.TOOL_RESULT and not self.source_event_ids:
            raise ValueError("tool result needs explicit source support")
        return self


class CompiledPrompt(Record):
    selection: ContextSelection
    trace: ContextTrace
    system_prompt: Annotated[str, Field(min_length=1, max_length=16384)]
    user_prompt: Annotated[str, Field(min_length=1, max_length=32768)]
    output_schema_json: Annotated[str, Field(min_length=1, max_length=32768)]
    source_ids: Annotated[tuple[EventId, ...], Field(min_length=1, max_length=128)]
    planned_event_ids: Annotated[tuple[EventId, ...], Field(min_length=1, max_length=44)]
    planned_fact_ids: Annotated[tuple[FactId, ...], Field(max_length=32)] = ()
    planned_material_ids: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    materials: Annotated[tuple[PromptMaterial, ...], Field(max_length=16)] = ()

    @model_validator(mode="after")
    def _owned_manifest(self) -> Self:
        for items in (
            self.source_ids,
            self.planned_event_ids,
            self.planned_fact_ids,
            self.planned_material_ids,
        ):
            _unique_values(items)
        if not set(self.planned_event_ids) <= set(self.trace.selected_event_ids):
            raise ValueError("planned evidence must have selected origins")
        if not set(self.planned_fact_ids) <= set(self.trace.selected_fact_ids):
            raise ValueError("planned facts must have selected origins")
        if not set(self.planned_material_ids) <= set(self.trace.selected_material_ids):
            raise ValueError("planned materials must have selected origins")
        if any(m.owner_id != self.selection.owner_id for m in self.materials):
            raise ValueError("prompt material belongs to another owner")
        return self


class ContextTicket(Record):
    request_id: Annotated[str, Field(min_length=1, max_length=128)]
    owner_id: OwnerId
    owner_epoch: NonNegativeInt
    nonce: Annotated[str, Field(min_length=1, max_length=128)]
    prompt_hash: Sha256


class PreparedContext(Record):
    ticket: ContextTicket
    prompt: CompiledPrompt

    @model_validator(mode="after")
    def _ticket_owner(self) -> Self:
        if (
            self.ticket.owner_id != self.prompt.selection.owner_id
            or self.ticket.owner_epoch != self.prompt.selection.owner_epoch
        ):
            raise ValueError("ticket does not match the owned context")
        return self


class DraftStatus(StrEnum):
    SUPPORTED = "supported"
    UNCERTAIN = "uncertain"
    ABSTAIN = "abstain"


class ContextDraft(ModelOutput):
    """Untrusted read-only model output; no action or completion authority. A ModelOutput, so
    its schema can never gain an owner, approval or policy field (audit, 25 October)."""

    status: DraftStatus
    text: Annotated[str, Field(min_length=1, max_length=2048)]
    cited_event_ids: Annotated[tuple[EventId, ...], Field(max_length=44)] = ()

    @model_validator(mode="after")
    def _citations(self) -> Self:
        _unique_values(self.cited_event_ids)
        if self.status is DraftStatus.SUPPORTED and not self.cited_event_ids:
            raise ValueError("a supported draft must name admitted support")
        return self


# --- D4 correction, deterministic projection and local preparation contracts ----------------

PageId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]


class FeedbackKind(StrEnum):
    FACT = "fact"
    PREFERENCE = "preference"
    STYLE = "style"
    TIMING = "timing"
    PERMISSION = "permission"


class FeedbackCommand(Record):
    """Authenticated typed feedback; the memory service refuses permission changes."""

    feedback_key: Annotated[str, Field(min_length=1, max_length=200)]
    kind: FeedbackKind
    delta: FactDelta
    page_id: PageId | None = None
    expected_page_hash: Sha256 | None = None

    @model_validator(mode="after")
    def _owner_edit_pin(self) -> Self:
        if self.delta.authority is not FactAuthority.OWNER:
            raise ValueError("explicit feedback requires an owner-authority mutation")
        if (self.page_id is None) != (self.expected_page_hash is None):
            raise ValueError("page edits require both page ID and expected content hash")
        return self


class FeedbackReceipt(Record):
    feedback_key: Annotated[str, Field(min_length=1, max_length=200)]
    fact: FactReceipt


class ProjectionRequest(Record):
    page_id: PageId
    subject_id: EntityId
    connection_ids: SelectedConnections
    predicates: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=100)], ...],
        Field(min_length=1, max_length=8),
    ]
    valid_at: UtcDatetime
    links: Annotated[tuple[PageId, ...], Field(max_length=16)] = ()
    expected_revision: NonNegativeInt = 0

    @model_validator(mode="after")
    def _unique_page_inputs(self) -> Self:
        _unique_values(self.predicates)
        _unique_values(self.links)
        if self.page_id in self.links:
            raise ValueError("a projection cannot link to itself")
        return self


class ProjectionState(StrEnum):
    READY = "ready"
    STALE = "stale"
    ERASED = "erased"


class MemoryPage(Record):
    owner_id: OwnerId
    request: ProjectionRequest
    revision: Annotated[StrictInt, Field(ge=1)]
    owner_epoch: NonNegativeInt
    cutoff: UtcDatetime
    description: Annotated[str, Field(min_length=1, max_length=200)]
    facts: Annotated[tuple[FactContext, ...], Field(max_length=8)] = ()
    source_event_ids: Annotated[tuple[EventId, ...], Field(max_length=128)] = ()
    fact_pins: Annotated[tuple[FactReceipt, ...], Field(max_length=32)] = ()
    markdown: Annotated[str, Field(min_length=1, max_length=32768)]
    content_hash: Sha256

    @model_validator(mode="after")
    def _exact_markdown(self) -> Self:
        if hash_content(self.markdown) != self.content_hash:
            raise ValueError("projection hash does not match its exact Markdown")
        _unique_values(self.source_event_ids)
        if len({p.fact_id for p in self.fact_pins}) != len(self.fact_pins):
            raise ValueError("projection fact pins must be unique")
        if any(a.owner_id != self.owner_id for f in self.facts for a in f.assertions):
            raise ValueError("projection fact belongs to another owner")
        return self

    @property
    def page_id(self) -> str:
        return self.request.page_id


class PreparationRequest(Record):
    """A read-only next-step draft, not an action, approval or completion receipt."""

    request_key: Annotated[str, Field(min_length=1, max_length=200)]
    owner_epoch: NonNegativeInt
    obligation_id: ObligationId
    expected_obligation_revision: Annotated[StrictInt, Field(ge=1)]
    content: Annotated[str, Field(min_length=1, max_length=4096)]
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=16)]
    fact_pins: Annotated[tuple[FactReceipt, ...], Field(max_length=16)] = ()


class PreparedProposal(Record):
    proposal_id: Annotated[str, Field(min_length=1, max_length=128)]
    owner_id: OwnerId
    request: PreparationRequest
    created_at: UtcDatetime


class ScheduleWindow(Record):
    start: UtcDatetime
    end: UtcDatetime
    source_zone: ZoneKey | None = None

    @model_validator(mode="after")
    def _nonempty_interval(self) -> Self:
        if self.end <= self.start:
            raise ValueError("schedule intervals are nonempty and half-open")
        return self


class FixedAppointment(Record):
    appointment_id: Annotated[str, Field(min_length=1, max_length=200)]
    revision: Annotated[str, Field(min_length=1, max_length=200)]
    window: ScheduleWindow
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=8)]


class ScheduleRepairRequest(Record):
    owner_id: OwnerId
    owner_epoch: NonNegativeInt
    block_id: Annotated[str, Field(min_length=1, max_length=100)]
    obligation_id: ObligationId
    obligation_revision: Annotated[StrictInt, Field(ge=1)]
    calendar_id: Annotated[str, Field(min_length=1, max_length=200)]
    provider_event_id: Annotated[str, Field(min_length=1, max_length=200)]
    expected_provider_revision: Annotated[str, Field(min_length=1, max_length=200)]
    current: ScheduleWindow
    duration_minutes: Annotated[StrictInt, Field(ge=1, le=480)]
    working_windows: Annotated[tuple[ScheduleWindow, ...], Field(min_length=1, max_length=16)]
    fixed: Annotated[tuple[FixedAppointment, ...], Field(max_length=64)] = ()
    not_before: UtcDatetime
    due_at: UtcDatetime
    grid_minutes: Annotated[StrictInt, Field(ge=1, le=60)] = 15
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=16)]


class RepairState(StrEnum):
    PRESERVED = "preserved"
    PROPOSED = "proposed"
    BLOCKED = "blocked"


class ScheduleRepairResult(Record):
    owner_id: OwnerId
    owner_epoch: NonNegativeInt
    block_id: Annotated[str, Field(min_length=1, max_length=100)]
    obligation_id: ObligationId
    obligation_revision: Annotated[StrictInt, Field(ge=1)]
    calendar_id: Annotated[str, Field(min_length=1, max_length=200)]
    provider_event_id: Annotated[str, Field(min_length=1, max_length=200)]
    expected_provider_revision: Annotated[str, Field(min_length=1, max_length=200)]
    state: RepairState
    slot: ScheduleWindow | None = None
    candidates_considered: Annotated[StrictInt, Field(ge=0, le=4096)]
    violations: Annotated[
        tuple[Annotated[str, Field(min_length=1, max_length=100)], ...], Field(max_length=8)
    ] = ()
    source_event_ids: Annotated[tuple[EventId, ...], Field(min_length=1, max_length=128)]

    @model_validator(mode="after")
    def _blocked_has_no_slot(self) -> Self:
        if (self.state is RepairState.BLOCKED) != (self.slot is None):
            raise ValueError("blocked repair cannot contain a proposed slot")
        if self.state is RepairState.BLOCKED and not self.violations:
            raise ValueError("blocked repair needs an explanation")
        _unique_values(self.source_event_ids)
        return self


class Connection(Record):
    """One selected source for one owner. `generation` increases on pause, revoke, forget and
    re-consent, so work created under an older generation cannot publish (AD-3, AD-16)."""

    connection_id: ConnectionId
    owner_id: OwnerId
    provider: Text
    provider_principal: Text
    state: ConnectionState
    generation: NonNegativeInt


class SourceEvent(Record):
    """One immutable observed revision of a provider object (plan section 6).

    Identity is (owner, connection, provider_id, revision): a repeated delivery is the same
    event, a new revision is a new event.
    """

    event_id: EventId
    owner_id: OwnerId
    connection_id: ConnectionId
    connection_generation: NonNegativeInt
    provider_id: Text
    revision: Text
    revision_authority: RevisionAuthority
    event_kind: EventKind
    provider_principal: Text
    resource_id: Text
    author_handle: str | None = None
    occurrence_key: str | None = None
    source_created_at: UtcDatetime | None = None
    source_revision_at: UtcDatetime | None = None
    anchor: TemporalAnchor
    observed_at: UtcDatetime
    content_hash: Sha256
    body_ref: str | None = None
    retention: RetentionState = RetentionState.RETAINED
    origin_action_id: ActionId | None = None
    # Transport flags the adapter writes from bridge fields (AD-27 item 4). They live in columns,
    # never in the body, so message text cannot set or spoof them. The defaults are the old
    # behaviour: an adapter that does not know them reports "not set".
    from_me: bool = False
    forwarded: bool = False
    quoted_message_id: Text | None = None

    @property
    def dedupe_key(self) -> tuple[str, str, str, str]:
        return (self.owner_id, self.connection_id, self.provider_id, self.revision)


class SourceHead(Record):
    """The current revision of one provider object (AD-27 item 6): the event that is the head,
    its kind (a delete is a head) and the intake `seq` of the event that set it.

    `yields_to` is the one ordering rule. Opaque revision tokens (ETags, `msg:<digest>`) are
    never ordered, lexically or otherwise; only a provider timestamp or the kind can order.
    """

    owner_id: OwnerId
    connection_id: ConnectionId
    provider_id: Text
    event_id: EventId
    event_kind: EventKind
    revision_authority: RevisionAuthority
    source_revision_at: UtcDatetime | None = None
    head_seq: Annotated[StrictInt, Field(ge=1)]
    observed_at: UtcDatetime

    def yields_to(self, candidate: SourceEvent) -> bool:
        """True when `candidate`, published after this head, becomes the head.

        - `unordered`: the later publication wins (nothing can prove otherwise; documented).
        - A chat delete is terminal: a message or edit published after a delete never replaces
          it, whatever times it carries, because the provider already said the message is gone
          and a late edit is an out-of-order arrival. An email is the exception: a message can
          lose a label (a DELETE) and regain it, and Gmail history is delivered in order, so an
          email published after the delete restores it. This is checked before any time
          comparison so that a timestamp on the late edit cannot defeat it.
        - Both revisions carry a provider revision time (`provider_ordered` or
          `timestamp_ordered`): the older one never replaces the newer; a tie goes to the later
          publication. A provider time may order revisions only when the adapter proves it is
          set by the provider's server (Calendar's `updated`); a time the sender controls must
          not be put in `source_revision_at`.
        - Otherwise the order is publication order.
        """
        if candidate.revision_authority is RevisionAuthority.UNORDERED:
            return True
        if self.event_kind is EventKind.DELETE and candidate.event_kind not in (
            EventKind.DELETE,
            EventKind.EMAIL,
        ):
            return False
        if self.source_revision_at is not None and candidate.source_revision_at is not None:
            return candidate.source_revision_at >= self.source_revision_at
        return True


class RetractionResult(Record):
    """What one provider delete did (AD-27 owner decision 2). Text and history are kept; the
    revisions are hidden from retrieval, windows and context, the obligations citing them are
    flagged for owner review and pending actions are cancelled. Everything carries the reason
    `source_retracted`. A delete that finds nothing new to retract yields empty tuples."""

    delete_event_id: EventId
    provider_id: Text
    retracted_event_ids: tuple[EventId, ...] = ()
    flagged_obligation_ids: tuple[ObligationId, ...] = ()
    cancelled_action_ids: tuple[ActionId, ...] = ()
    cancelled_job_ids: tuple[JobId, ...] = ()
    reason: Literal["source_retracted"] = "source_retracted"


class Job(Record):
    """Durable unit of work. Finishing a job never closes an obligation."""

    job_id: JobId
    owner_id: OwnerId
    kind: JobKind
    dedupe_key: Text
    source_event_id: EventId | None = None
    connection_id: ConnectionId | None = None
    connection_generation: NonNegativeInt | None = None
    run_at: UtcDatetime
    state: JobState
    lease_owner: str | None = None
    lease_until: UtcDatetime | None = None
    attempt: NonNegativeInt = 0
    episode_id: EpisodeId | None = None
    obligation_id: ObligationId | None = None
    obligation_revision: Annotated[StrictInt, Field(ge=1)] | None = None
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _lease_matches_state(self) -> Self:
        lease = (self.lease_owner is not None, self.lease_until is not None)
        expected = (True, True) if self.state is JobState.LEASED else (False, False)
        if lease != expected:
            raise ValueError("a leased job has a lease owner and expiry; other states have none")
        return self


# Allowed obligation transitions. Closed and cancelled can reopen when new evidence arrives.
# AD-37 adds no transition: the owner's `/wait` and `/resume` use active <-> waiting_external
# (and waiting_user -> waiting_external), which this table has always allowed.
OBLIGATION_TRANSITIONS: Mapping[ObligationState, frozenset[ObligationState]] = MappingProxyType(
    {
        ObligationState.PROPOSED: frozenset(
            {ObligationState.ACTIVE, ObligationState.WAITING_USER, ObligationState.CANCELLED}
        ),
        ObligationState.ACTIVE: frozenset(
            {
                ObligationState.WAITING_USER,
                ObligationState.WAITING_EXTERNAL,
                ObligationState.BLOCKED,
                ObligationState.CLOSED,
                ObligationState.CANCELLED,
            }
        ),
        ObligationState.WAITING_USER: frozenset(
            {
                ObligationState.ACTIVE,
                ObligationState.WAITING_EXTERNAL,
                ObligationState.BLOCKED,
                ObligationState.CLOSED,
                ObligationState.CANCELLED,
            }
        ),
        ObligationState.WAITING_EXTERNAL: frozenset(
            {
                ObligationState.ACTIVE,
                ObligationState.WAITING_USER,
                ObligationState.BLOCKED,
                ObligationState.CLOSED,
                ObligationState.CANCELLED,
            }
        ),
        ObligationState.BLOCKED: frozenset(
            {ObligationState.ACTIVE, ObligationState.WAITING_USER, ObligationState.CANCELLED}
        ),
        ObligationState.CLOSED: frozenset({ObligationState.ACTIVE}),
        ObligationState.CANCELLED: frozenset({ObligationState.ACTIVE}),
    }
)


class TransitionCommand(Record):
    obligation_id: ObligationId
    expected_revision: Annotated[StrictInt, Field(ge=1)]
    to_state: ObligationState
    reason: Text
    evidence: tuple[EvidenceRef, ...] = ()
    receipt_id: str | None = None
    requested_at: UtcDatetime

    @model_validator(mode="after")
    def _closing_needs_receipt(self) -> Self:
        if self.to_state is ObligationState.CLOSED and not self.receipt_id:
            raise ValueError("closing an obligation needs a receipt; a finished run is not one")
        return self


class Obligation(Record):
    """An owner responsibility with a revisioned state (plan section 6). Only
    `create_or_link_obligation` allocates `obligation_id` and `creation_key`."""

    obligation_id: ObligationId
    owner_id: OwnerId
    creation_key: Text
    kind: ObligationKind
    title: Annotated[str, Field(min_length=1, max_length=200)]
    state: ObligationState
    due: TimeWindow
    tentative: bool
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1)]
    revision: Annotated[StrictInt, Field(ge=1)]
    next_action: str | None = None
    closure: ClosurePredicate
    receipt_id: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    def transitioned(self, command: TransitionCommand) -> Obligation:
        """Apply a transition, or raise a typed error. Persisting it is the service's job."""
        if command.obligation_id != self.obligation_id:
            raise PaError(ErrorCategory.INVALID_INPUT, "command targets another obligation")
        if command.expected_revision != self.revision:
            raise PaError(
                ErrorCategory.STALE_REVISION,
                f"expected revision {command.expected_revision}, current is {self.revision}",
            )
        if command.to_state not in OBLIGATION_TRANSITIONS[self.state]:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"cannot move from {self.state.value} to {command.to_state.value}",
            )
        return self.model_copy(
            update={
                "state": command.to_state,
                "revision": self.revision + 1,
                "evidence": self.evidence + command.evidence,
                "receipt_id": command.receipt_id,
                "updated_at": command.requested_at,
            }
        )


def is_owner_authored(obligation: Obligation) -> bool:
    """Whether the owner created this obligation by asking for it (D4.12): its only evidence is
    the owner's own task event, which only `create_owner_authored` can write (the owner-command
    provider prefix is reserved, `record_owner_command_event`). An empty evidence list is not.

    `ObligationRepository` stores this once per row as `obligations.origin` (`owner` or
    `source`, migration 040), and every chat erasure reads that column through the
    `chat_erasable_obligations` view. Not to be confused with `pa.memory.flags.is_owner_authored`,
    which takes one provider ID and also accepts the owner's chat messages."""
    return bool(obligation.evidence) and all(
        ref.provider_id.startswith(OWNER_TASK_PREFIX) for ref in obligation.evidence
    )


# --- Task steps and the planner role (AD-37, migration 038) -----------------------------------


class StepKind(StrEnum):
    """What one step of an obligation is. A closed list: code renders the words of every kind
    except `custom`, whose label is the owner's own text."""

    CHECK_CALENDAR = "check_calendar"
    RESEARCH = "research"
    DECIDE = "decide"
    BOOK = "book"
    PAY = "pay"
    SUBMIT = "submit"
    REPLY = "reply"
    CONFIRM = "confirm"
    CUSTOM = "custom"


class StepState(StrEnum):
    TODO = "todo"
    DONE = "done"
    SKIPPED = "skipped"


class StepOrigin(StrEnum):
    """Who added a step: the code template of the obligation's kind, the planner role (typed
    kinds only, never text) or the owner (a custom step in their own words)."""

    TEMPLATE = "template"
    PLANNER = "planner"
    OWNER = "owner"


MAX_STEPS_PER_OBLIGATION = 20
MAX_PLANNED_STEPS = 6  # per planner answer, so per obligation revision
MAX_STEP_LABEL_CHARS = 120
# What a custom step's label becomes when its obligation's source is erased (migration 038): the
# words migration 010 leaves in the obligation's title.
ERASED_STEP_LABEL = "Source erased"
# Days before the obligation's due (0 is the due day). Stored relative, so moving the due with
# `/due` moves every step with it and nothing is recomputed.
StepOffsetDays = Annotated[StrictInt, Field(ge=-60, le=0)]

# Every kind but `custom`: the planner names kinds only, and a custom step needs the owner's words.
PlannableStepKind = Literal[
    StepKind.CHECK_CALENDAR,
    StepKind.RESEARCH,
    StepKind.DECIDE,
    StepKind.BOOK,
    StepKind.PAY,
    StepKind.SUBMIT,
    StepKind.REPLY,
    StepKind.CONFIRM,
]


def _check_step_label(value: str | None) -> str | None:
    """One line of the owner's text, already single-spaced: no line break, tab or control
    character can reach a list the owner reads."""
    if value is None:
        return None
    if not value or value != " ".join(value.split()) or len(value) > MAX_STEP_LABEL_CHARS:
        raise ValueError(f"a step label is one line of 1 to {MAX_STEP_LABEL_CHARS} characters")
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ValueError("a step label holds no control characters")
    return value


class ObligationStep(Record):
    """One step on the way to an obligation's closure (AD-37).

    A step never creates a job, a schedule, an effect or an approval, and its state never closes
    the obligation: only the closure predicate's receipt does. `revision` is the step's own
    compare-and-set counter, so marking a step done does not move the obligation's revision (and
    so cancels no pending approval and starts no preparation). `obligation_revision` is the
    obligation's revision when the step was added. Only an owner step holds text."""

    step_id: StepId
    owner_id: OwnerId
    obligation_id: ObligationId
    ordinal: Annotated[StrictInt, Field(ge=1, le=MAX_STEPS_PER_OBLIGATION)]
    kind: StepKind
    label: Annotated[str | None, AfterValidator(_check_step_label)] = None
    due_offset_days: StepOffsetDays | None = None
    state: StepState
    origin: StepOrigin
    obligation_revision: Annotated[StrictInt, Field(ge=1)]
    revision: Annotated[StrictInt, Field(ge=1)]
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _text_only_from_the_owner(self) -> Self:
        if (self.kind is StepKind.CUSTOM) != (self.label is not None):
            raise ValueError("a custom step has the owner's label and every other kind has none")
        if self.kind is StepKind.CUSTOM and self.origin is not StepOrigin.OWNER:
            raise ValueError("only the owner writes a custom step")
        if self.updated_at < self.created_at:
            raise ValueError("a step was updated before it was created")
        return self


def step_progress(steps: Sequence[ObligationStep]) -> tuple[int, int]:
    """`(done, counted)` where counted is total minus skipped, so progress reads done/counted.
    `(0, 0)` when there is no step or every step was skipped: show no progress then."""
    counted = [step for step in steps if step.state is not StepState.SKIPPED]
    return sum(1 for step in counted if step.state is StepState.DONE), len(counted)


# The planner's output types. Their docstrings are part of the JSON schema the model reads, so they
# speak to the model; the notes for code are these comments. `PlannedStep` carries no text (code
# renders every label), and code also builds it for the kind templates, so template and planner
# steps are added by the same repository call. `TaskPlan` is untrusted data: code drops the kinds
# the obligation already has and any repeat, and adds the rest as `planner` steps (AD-37).


class PlannedStep(ModelOutput):
    """One step: its kind, and how many days before the task's due date it should be done (0 is
    the due day, null when it has no date)."""

    kind: PlannableStepKind
    due_offset_days: StepOffsetDays | None


class TaskPlan(ModelOutput):
    """The steps the task still needs, in order, at most six. Kinds only."""

    steps: Annotated[tuple[PlannedStep, ...], Field(max_length=MAX_PLANNED_STEPS)]


class EpisodeBudget(Record):
    """Cumulative model budget for one episode, shared by triage, roles, repairs and approval
    resumptions; usage is never reset (plan section 9). Times are whole milliseconds."""

    episode_id: EpisodeId
    max_calls: Annotated[StrictInt, Field(ge=1)] = 8
    max_active_ms: Annotated[StrictInt, Field(ge=1)] = 120_000
    max_repairs: NonNegativeInt = 2
    calls_used: NonNegativeInt = 0
    active_ms_used: NonNegativeInt = 0
    repairs_used: NonNegativeInt = 0
    cancelled: bool = False

    @property
    def remaining_ms(self) -> int:
        """Upper bound for the next call's timeout."""
        return max(0, self.max_active_ms - self.active_ms_used)

    def check_call(self, *, repair: bool = False) -> None:
        """Raise before a model call that the budget does not allow."""
        if self.cancelled:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "episode was cancelled")
        if self.calls_used >= self.max_calls:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, f"{self.max_calls} model calls used")
        if self.remaining_ms == 0:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "active time used up")
        if repair and self.repairs_used >= self.max_repairs:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, f"{self.max_repairs} repairs used")

    def charged(self, *, active_ms: int, repair: bool = False) -> EpisodeBudget:
        """Record a call that happened, failed calls included. Never raises: usage is a fact."""
        if active_ms < 0:
            raise ValueError("active_ms cannot be negative")
        return self.model_copy(
            update={
                "calls_used": self.calls_used + 1,
                "active_ms_used": self.active_ms_used + active_ms,
                "repairs_used": self.repairs_used + (1 if repair else 0),
            }
        )


class RunOutcome(Record):
    """What one run did. Separate from obligation state and action receipts (AD-17)."""

    run_id: RunId
    episode_id: EpisodeId
    owner_id: OwnerId
    status: RunStatus
    model_id: Text
    prompt_version: Text
    skill_version: str | None = None
    model_calls: NonNegativeInt
    started_at: UtcDatetime
    ended_at: UtcDatetime
    proposed_action_ids: tuple[ActionId, ...] = ()
    receipt_ids: tuple[str, ...] = ()
    failure: Failure | None = None
    failure_stage: str | None = None
    job_id: JobId | None = None
    estimated_input_tokens: NonNegativeInt | None = None
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None

    @model_validator(mode="after")
    def _failure_matches_status(self) -> Self:
        if self.ended_at < self.started_at:
            raise ValueError("run ended before it started")
        if self.status is RunStatus.COMPLETED and self.failure is not None:
            raise ValueError("a completed run has no failure")
        needs_failure = {RunStatus.FAILED, RunStatus.UNAVAILABLE, RunStatus.BUDGET_EXHAUSTED}
        if self.status in needs_failure and self.failure is None:
            raise ValueError(f"a {self.status.value} run must say why")
        return self


# --- Scoped next-step specialist and browser observations (D5) ------------------------------

AirportCode = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class FlightSearch(Record):
    departure_airport: AirportCode | None = None
    arrival_airport: AirportCode | None = None
    outbound_date: date | None = None
    return_date: date | None = None
    passengers: Annotated[StrictInt, Field(ge=1, le=8)] = 1
    currency: Literal["EUR", "USD", "GBP"] = "EUR"
    max_minor: NonNegativeInt | None = None
    max_stops: Annotated[StrictInt, Field(ge=0, le=3)] = 3

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if self.return_date is not None and (
            self.outbound_date is None or self.return_date < self.outbound_date
        ):
            raise ValueError("return date needs a preceding outbound date")
        return self


class FlightOption(Record):
    offer_id: Annotated[str, Field(min_length=1, max_length=100)]
    provider: Annotated[str, Field(min_length=1, max_length=100)]
    page_url: Annotated[str, Field(min_length=1, max_length=512)]
    observed_at: UtcDatetime
    departure_airport: AirportCode
    arrival_airport: AirportCode
    departure_at: UtcDatetime
    arrival_at: UtcDatetime
    price: Money
    stops: Annotated[StrictInt, Field(ge=0, le=8)]
    duration_minutes: Annotated[StrictInt, Field(ge=1, le=2880)]
    fare_conditions: Annotated[str, Field(min_length=1, max_length=400)]
    baggage: Annotated[str, Field(min_length=1, max_length=200)]
    availability_uncertain: bool = True

    @model_validator(mode="after")
    def _flight_time(self) -> Self:
        if self.arrival_at <= self.departure_at:
            raise ValueError("flight arrival must follow departure")
        if self.price.direction is not None:
            raise ValueError("an observed quote is not a transaction")
        return self


class BrowserStop(StrEnum):
    COMPLETED = "completed"
    MISSING_CONTEXT = "missing_context"
    LOGIN_REQUIRED = "login_required"
    CAPTCHA = "captcha"
    WRONG_ORIGIN = "wrong_origin"
    LAYOUT_CHANGED = "layout_changed"
    DOWNLOAD_BLOCKED = "download_blocked"
    STEP_LIMIT = "step_limit"
    SOURCE_UNAVAILABLE = "source_unavailable"


class LehoItem(Record):
    item_id: Annotated[str, Field(min_length=1, max_length=100)]
    title: Annotated[str, Field(min_length=1, max_length=200)]
    due: TimeWindow
    course: Annotated[str, Field(min_length=1, max_length=200)] | None = None


class BrowserReadResult(Record):
    workflow: Literal["flights", "leho"]
    stop: BrowserStop
    observed_at: UtcDatetime
    page_url: Annotated[str, Field(max_length=512)] | None = None
    snapshot: Annotated[str, Field(max_length=8192)] = ""
    observation_hash: Sha256 | None = None
    offers: Annotated[tuple[FlightOption, ...], Field(max_length=16)] = ()
    items: Annotated[tuple[LehoItem, ...], Field(max_length=16)] = ()
    explanation: Annotated[str, Field(min_length=1, max_length=400)]

    @model_validator(mode="after")
    def _observation(self) -> Self:
        if self.observation_hash != (hash_content(self.snapshot) if self.snapshot else None):
            raise ValueError("browser snapshot hash mismatch")
        if self.stop is not BrowserStop.COMPLETED and (self.offers or self.items):
            raise ValueError("a stopped browser read cannot supply results")
        if (self.workflow == "flights" and self.items) or (self.workflow == "leho" and self.offers):
            raise ValueError("browser results belong to one named workflow")
        return self


class SpecialistDomain(StrEnum):
    SCHEDULE = "schedule"
    DEADLINE = "deadline"
    RESEARCH = "research"


class SpecialistDraft(ModelOutput):
    """Untrusted explanation only; code supplies slots, observed offers and authority."""

    next_step: Annotated[str, Field(min_length=1, max_length=800)]
    source_event_ids: Annotated[tuple[EventId, ...], Field(max_length=16)]
    unknown: Annotated[tuple[Annotated[str, Field(max_length=100)], ...], Field(max_length=8)] = ()


class SpecialistHandoff(Record):
    request_key: Annotated[str, Field(min_length=1, max_length=100)]
    owner_id: OwnerId
    job_id: JobId
    obligation_id: ObligationId
    obligation_revision: Annotated[StrictInt, Field(ge=1)]
    owner_epoch: NonNegativeInt
    domain: SpecialistDomain
    context: ContextRequest
    expected_phase: Literal["preparation"] = "preparation"
    allowed_tool_ids: tuple[
        Literal["current_context", "schedule_candidates", "calendar_busy"], ...
    ] = ("current_context",)
    schedule: ScheduleRepairRequest | None = None
    browser: BrowserReadResult | None = None
    browser_event_id: EventId | None = None
    flight_search: FlightSearch | None = None
    flight_search_event_id: EventId | None = None

    @model_validator(mode="after")
    def _scope(self) -> Self:
        _unique_values(self.allowed_tool_ids)
        if (self.browser is None) != (self.browser_event_id is None):
            raise ValueError("browser observation needs a staged source event")
        if (self.flight_search is None) != (self.flight_search_event_id is None):
            raise ValueError("flight constraints need a staged source event")
        if self.schedule is not None and (
            self.domain is not SpecialistDomain.SCHEDULE
            or self.schedule.owner_id != self.owner_id
            or self.schedule.obligation_id != self.obligation_id
            or self.schedule.obligation_revision != self.obligation_revision
            or self.schedule.owner_epoch != self.owner_epoch
        ):
            raise ValueError("schedule input is outside the specialist scope")
        return self


class SpecialistResult(Record):
    domain: SpecialistDomain
    status: Literal["proposed", "needs_context", "blocked"]
    next_step: Annotated[str, Field(min_length=1, max_length=1200)]
    known: Annotated[tuple[Annotated[str, Field(max_length=200)], ...], Field(max_length=8)] = ()
    unknown: Annotated[tuple[Annotated[str, Field(max_length=100)], ...], Field(max_length=8)] = ()
    constraints: Annotated[
        tuple[Annotated[str, Field(max_length=200)], ...], Field(max_length=8)
    ] = ()
    source_event_ids: Annotated[tuple[EventId, ...], Field(min_length=1, max_length=128)]
    stop_reason: Annotated[str, Field(min_length=1, max_length=400)]
    repair: ScheduleRepairResult | None = None
    offers: Annotated[tuple[FlightOption, ...], Field(max_length=16)] = ()


class SpecialistTrace(Record):
    episode_id: EpisodeId
    budget: EpisodeBudget
    protocol_version: Annotated[str, Field(min_length=1, max_length=100)]
    discovered_tools: Annotated[tuple[Text, ...], Field(max_length=3)]
    called_tools: Annotated[tuple[Text, ...], Field(max_length=16)]
    orchestrator_calls: NonNegativeInt
    specialist_calls: NonNegativeInt
    request_accounting: Annotated[tuple[RequestAccounting, ...], Field(max_length=8)] = ()


class SpecialistPublication(Record):
    result: SpecialistResult
    preparation: PreparedProposal
    trace: SpecialistTrace


# --- Owner channel and conversation windows (plan 24.2, 24.3; D3.2, D3.5) ---------------------


class OwnerCommandKind(StrEnum):
    STATUS = "status"
    TASKS = "tasks"
    WHY = "why"
    CORRECT = "correct"
    PAUSE = "pause"
    RESUME = "resume"
    APPROVE = "approve"
    DENY = "deny"


class OwnerCommand(Record):
    """A strict top-level command from the configured owner handle on a trusted channel.

    Built only by the owner router from transport metadata. Forwarded, quoted, edited or
    replayed text is source content, never a command. Approval names the exact action,
    payload hash and one-use nonce; "yes" alone is not an approval.
    """

    owner_id: OwnerId
    kind: OwnerCommandKind
    channel: TrustedChannel
    provider_message_id: Text
    received_at: UtcDatetime
    action_id: ActionId | None = None
    payload_hash: Sha256 | None = None
    # Not in the repr: a log line or traceback must never carry a live one-use nonce.
    nonce: str | None = Field(default=None, repr=False)
    argument: str | None = None

    @model_validator(mode="after")
    def _decision_names_its_action(self) -> Self:
        if self.kind in {OwnerCommandKind.APPROVE, OwnerCommandKind.DENY} and not self.action_id:
            raise ValueError(f"{self.kind.value} needs an exact action ID")
        if self.kind is OwnerCommandKind.APPROVE and not (self.payload_hash and self.nonce):
            raise ValueError("approve needs the payload hash and nonce from the preview")
        return self


class WindowState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class WindowCloseReason(StrEnum):
    QUIET = "quiet"
    MAX_AGE = "max_age"
    MAX_MESSAGES = "max_messages"
    MAX_BYTES = "max_bytes"


class WindowLimits(Record):
    """When a per-chat window closes, whichever comes first (plan 24.3 R defaults)."""

    quiet_ms: Annotated[StrictInt, Field(ge=1)] = 60_000
    max_age_ms: Annotated[StrictInt, Field(ge=1)] = 300_000
    max_messages: Annotated[StrictInt, Field(ge=1)] = 20
    max_bytes: Annotated[StrictInt, Field(ge=1)] = 16 * 1024


class ConversationWindow(Record):
    """Ordered source revisions from one chat that are triaged together.

    The window is a triage trigger, not an obligation identity: reprocessing an overlap links
    to the existing responsibility instead of creating a new one.
    """

    window_id: Text
    owner_id: OwnerId
    connection_id: ConnectionId
    resource_id: Text
    state: WindowState
    opened_at: UtcDatetime
    last_event_at: UtcDatetime
    event_ids: Annotated[tuple[EventId, ...], Field(min_length=1)]
    total_bytes: NonNegativeInt
    closed_at: UtcDatetime | None = None
    close_reason: WindowCloseReason | None = None

    @model_validator(mode="after")
    def _closed_fields(self) -> Self:
        close = (self.closed_at is not None, self.close_reason is not None)
        expected = (True, True) if self.state is WindowState.CLOSED else (False, False)
        if close != expected:
            raise ValueError("a closed window has a close time and reason; an open one has none")
        if self.closed_at is not None and self.closed_at < self.last_event_at:
            raise ValueError("window closed before its last event")
        if len(set(self.event_ids)) != len(self.event_ids):
            raise ValueError("a window lists each event once")
        if self.last_event_at < self.opened_at:
            raise ValueError("last event is before the window opened")
        return self


# --- Triage and obligation linking (D4.1, D4.3; plan sections 6-8, 24.3) ------------------------


class Commitment(StrEnum):
    """What the owner's own words say about a plan (the model's reading, checked by code)."""

    INVITED = "invited"
    TENTATIVE = "tentative"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"
    NONE = "none"


QuoteText = Annotated[str, Field(min_length=1, max_length=200)]


class TriageExtraction(ModelOutput):
    """The triage model's whole answer for one window (prompt `triage-v1.3`). Untrusted data.

    Field order is the order the model writes them in; keep it. Quotes are copied words that code
    must find verbatim in the window or its lead-in, or they are dropped. Nothing here names an
    owner, an approval or a date the messages do not contain.
    """

    kind: ObligationKind
    commitment: Commitment
    owner_must_act: bool
    when_quote: QuoteText | None
    destination_quote: QuoteText | None
    origin_airport_quote: QuoteText | None
    title: Annotated[str, Field(min_length=1, max_length=200)]


class LinkIntent(StrEnum):
    UPSERT = "upsert"
    CANCEL = "cancel"


class LinkAuthor(StrEnum):
    """Whose wording a link command rests on (DR1a-2), from the transport's flags of the quoted
    messages and of every new message of the window, never from model output or message text.

    `owner`: at least one quote, and every considered message is a chat line the owner typed.
    `mixed`: at least one quote, and the considered messages include both such a line and one that
    is not (another person's message, a forwarded one, an email). `others`: no quote, or none of
    them is the owner's typed line. Only `owner` grants anything; `mixed` names a case that a later
    rule may need to tell apart from `others`, and grants nothing."""

    OWNER = "owner"
    MIXED = "mixed"
    OTHERS = "others"


class ObligationLinkCommand(Record):
    """Code-built request to `create_or_link_obligation`, derived from a validated extraction.

    `creation_key` is computed here from trusted fields only (owner, source, chat, kind and the
    normalised time quote); a model never supplies it. `state` is the target for UPSERT
    (proposed or active); CANCEL ignores it.

    `author` says whose wording the command rests on (`LinkAuthor`); only triage sets it. A cancel
    without a same-key obligation may reach a single open candidate only when it is
    `LinkAuthor.OWNER` (DR1a). The default is the cautious reading.
    """

    owner_id: OwnerId
    connection_id: ConnectionId
    resource_id: Text
    window_id: Text
    intent: LinkIntent
    kind: ObligationKind
    state: ObligationState
    tentative: bool
    title: Annotated[str, Field(min_length=1, max_length=200)]
    due: TimeWindow
    when_key: str | None = None
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1)]
    requested_at: UtcDatetime
    author: LinkAuthor = LinkAuthor.OTHERS

    @model_validator(mode="after")
    def _upsert_target(self) -> Self:
        allowed = {ObligationState.PROPOSED, ObligationState.ACTIVE}
        if self.intent is LinkIntent.UPSERT and self.state not in allowed:
            raise ValueError("an upsert creates or links a proposed or active obligation")
        if self.when_key is not None and self.when_key != normalise_when(self.when_key):
            raise ValueError("when_key must already be normalised")
        return self

    @property
    def creation_key(self) -> str:
        return stable_key(
            "obligation",
            self.owner_id,
            self.connection_id,
            self.resource_id,
            self.kind,
            self.when_key,
        )


def normalise_when(quote: str) -> str:
    """Case- and space-insensitive form of a time quote, for creation keys only.

    Deliberately small: "Natal" and "natal" match; "no Natal" and "Natal" do not, and the link
    rules handle that case by kind and chat, not by guessing at language.
    """
    return " ".join(unicodedata.normalize("NFC", quote).casefold().split())


class LinkOutcome(StrEnum):
    CREATED = "created"
    LINKED = "linked"
    REOPENED = "reopened"
    CANCELLED = "cancelled"
    UNCHANGED = "unchanged"
    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"


class LinkResult(Record):
    outcome: LinkOutcome
    obligation_id: ObligationId | None = None
    revision: Annotated[StrictInt, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _names_its_obligation(self) -> Self:
        none_expected = self.outcome in {LinkOutcome.NO_MATCH, LinkOutcome.AMBIGUOUS}
        if none_expected != (self.obligation_id is None) or (
            (self.obligation_id is None) != (self.revision is None)
        ):
            raise ValueError(
                "a link result names its obligation and revision unless nothing matched"
            )
        return self


# --- Effects gateway (D6; plan sections 6, 9, 24.2, 24.8; AD-9-AD-11, H-5, H-15) ------------
# Contract v1.5, implemented for Andrei's review. Trusted code builds every record below; a
# model or source can only ever supply text that code places inside an argument value.


class CapabilityId(StrEnum):
    """Registered operations. There is no payment, generic send or generic HTTP capability."""

    NOTIFY_OWNER = "notify_owner"
    CALENDAR_MOVE_EVENT = "calendar_move_event"
    CALENDAR_CREATE_EVENT = "calendar_create_event"
    CALENDAR_DELETE_EVENT = "calendar_delete_event"


class EffectClass(StrEnum):
    OWNER_NOTICE = "owner_notice"  # fixed configured owner destination (AD-9)
    PROVIDER_WRITE = "provider_write"  # changes provider state the owner did not just write


class ApprovalRule(StrEnum):
    AUTOMATIC = "automatic"
    OWNER_APPROVAL = "owner_approval"
    NEVER = "never"


class ProposalOrigin(StrEnum):
    """Which code path built a proposal (AD-30 5.2). Set by that path from trusted state, never
    from a model argument. Only `owner_chat` can unlock the direct and confirm-token modes."""

    OWNER_CHAT = "owner_chat"  # the authenticated owner's own chat turn
    WORKER = "worker"
    TRIAGE = "triage"
    SPECIALIST = "specialist"
    SCHEDULE_REPAIR = "schedule_repair"
    NOTIFICATION = "notification"


class ApprovalMode(StrEnum):
    """How an action is approved, derived by code from origin, capability and taint (policy
    revision 3) and stored with the action when it is proposed."""

    AUTOMATIC = "automatic"  # a fixed owner notice
    EXACT = "exact"  # the exact one-use approval line (action ID + payload hash + nonce)
    DIRECT = "direct"  # the owner's own chat request: dispatch with no approval step
    CONFIRM_TOKEN = "confirm_token"  # noqa: S105  # a mode name, not a secret: a one-use Yes button


class DispatchOutcome(StrEnum):
    CONFIRMED = "confirmed"
    KNOWN_NOT_SENT = "known_not_sent"
    UNKNOWN = "unknown"


class ReceiptPhase(StrEnum):
    ACCEPTED = "accepted"
    DELIVERED = "delivered"
    READ = "read"
    DOMAIN_COMPLETED = "domain_completed"


class ReceiptOrigin(StrEnum):
    ACTION_CAUSED = "action_caused"
    EXOGENOUS = "exogenous"


ArgumentName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
ArgumentValue = Annotated[str, Field(max_length=2000)] | StrictInt | StrictBool | None


class ActionPayload(Record):
    """The exact content an owner consents to. `payload_hash(payload)` is what approval binds.

    Every field is code-built: the target comes from trusted configuration or a provider
    record, never from model text. Datetimes inside `arguments` are canonical UTC strings.
    """

    owner_id: OwnerId
    capability: CapabilityId
    capability_version: Annotated[StrictInt, Field(ge=1)]
    payload_schema_version: Annotated[StrictInt, Field(ge=1)]
    target: Annotated[str, Field(min_length=1, max_length=256)]
    arguments: Annotated[dict[ArgumentName, ArgumentValue], Field(max_length=32)]
    obligation_id: ObligationId | None = None
    obligation_revision: Annotated[StrictInt, Field(ge=1)] | None = None
    policy_revision: Annotated[StrictInt, Field(ge=1)]

    @model_validator(mode="after")
    def _obligation_pin(self) -> Self:
        if (self.obligation_id is None) != (self.obligation_revision is None):
            raise ValueError("an obligation pin names both the obligation and its revision")
        return self


def logical_effect_key(payload: ActionPayload, intent_key: str) -> str:
    """Code-owned identity of one intended effect, independent of action ID and model prose.

    `intent_key` is the domain occurrence (a reminder occurrence, a calendar event ID); it must
    not contain the obligation revision unless the revision really defines a new occurrence
    (plan 24.8: a changed revision alone cannot create a new effect).
    """
    if not intent_key:
        raise ValueError("an effect needs an intent key")
    return stable_key(
        "effect",
        payload.owner_id,
        payload.capability,
        payload.target,
        payload.obligation_id,
        intent_key,
    )


class ActionProposal(Record):
    """One stored intent (plan section 6). The preview is rendered by code from `payload`."""

    action_id: ActionId
    owner_id: OwnerId
    payload: ActionPayload
    payload_hash: Sha256
    logical_effect_key: Sha256
    effect_occurrence: Annotated[StrictInt, Field(ge=1)] = 1
    evidence: Annotated[tuple[EvidenceRef, ...], Field(max_length=16)] = ()
    preview: Annotated[str, Field(min_length=1, max_length=2000)]
    created_at: UtcDatetime
    expires_at: UtcDatetime
    # How the action is approved (policy revision 3). Metadata about consent, not part of what
    # was consented to, so none of it is in the payload hash. The defaults are the conservative
    # ones: a worker proposal that needs the exact approval line.
    origin: ProposalOrigin = ProposalOrigin.WORKER
    tainted: bool = False
    has_other_attendees: bool = False
    turn_id: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    approval_mode: ApprovalMode = ApprovalMode.EXACT
    task_ref: Annotated[str, Field(min_length=1, max_length=128)] | None = None

    @model_validator(mode="after")
    def _bound_payload(self) -> Self:
        if self.payload.owner_id != self.owner_id:
            raise ValueError("payload belongs to another owner")
        if self.payload_hash != hash_payload(self.payload):
            raise ValueError("payload_hash does not match the payload")
        if self.expires_at <= self.created_at:
            raise ValueError("a proposal expires after it is created")
        return self


class ApprovalDecisionKind(StrEnum):
    APPROVE = "approve"
    DENY = "deny"


class ApprovalDecision(Record):
    """A trusted owner decision (plan section 6), built from an `OwnerCommand` only."""

    owner_id: OwnerId
    channel: TrustedChannel
    provider_message_id: Text
    action_id: ActionId
    decision: ApprovalDecisionKind
    payload_hash: Sha256 | None = None
    nonce: str | None = Field(default=None, repr=False)
    received_at: UtcDatetime

    @model_validator(mode="after")
    def _approve_is_exact(self) -> Self:
        if self.decision is ApprovalDecisionKind.APPROVE and not (self.payload_hash and self.nonce):
            raise ValueError("approve needs the exact payload hash and nonce")
        return self

    @classmethod
    def from_command(cls, command: OwnerCommand) -> ApprovalDecision:
        kinds = {
            OwnerCommandKind.APPROVE: ApprovalDecisionKind.APPROVE,
            OwnerCommandKind.DENY: ApprovalDecisionKind.DENY,
        }
        if command.kind not in kinds or command.action_id is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "only approve/deny commands decide actions")
        return cls(
            owner_id=command.owner_id,
            channel=command.channel,
            provider_message_id=command.provider_message_id,
            action_id=command.action_id,
            decision=kinds[command.kind],
            payload_hash=command.payload_hash,
            nonce=command.nonce,
            received_at=command.received_at,
        )


class ApprovalReceipt(Record):
    action_id: ActionId
    decision: ApprovalDecisionKind
    state: ActionState
    recorded_at: UtcDatetime


class DispatchResult(Record):
    """What one dispatch attempt established. `unknown` is never retried automatically."""

    action_id: ActionId
    attempt: Annotated[StrictInt, Field(ge=1)]
    outcome: DispatchOutcome
    provider_reference: str | None = None
    failure: Failure | None = None
    observed_at: UtcDatetime

    @model_validator(mode="after")
    def _outcome_evidence(self) -> Self:
        expected = {
            DispatchOutcome.KNOWN_NOT_SENT: ErrorCategory.KNOWN_NOT_SENT,
            DispatchOutcome.UNKNOWN: ErrorCategory.UNKNOWN_AFTER_DISPATCH,
        }
        if self.outcome is DispatchOutcome.CONFIRMED:
            if not self.provider_reference or self.failure is not None:
                raise ValueError("a confirmed dispatch has provider evidence and no failure")
        elif self.failure is None or self.failure.category is not expected[self.outcome]:
            raise ValueError(f"a {self.outcome.value} dispatch carries its failure category")
        return self


class ActionReceipt(Record):
    """Provider evidence for one phase of one exact action (plan section 6)."""

    receipt_id: Text
    owner_id: OwnerId
    action_id: ActionId
    payload_hash: Sha256
    capability: CapabilityId
    phase: ReceiptPhase
    origin: ReceiptOrigin
    provider_reference: Text
    verifier: Text
    observed_at: UtcDatetime


# --- Personal procedures (D7; plan 3.3-3.6, 24.7; AD-12, AD-20, AD-21, H-3) -----------------
# Contract v1.5. A skill is data: it never grants a capability, runs code or activates itself.

SkillName = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)]
SkillVersionLabel = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")]
HexSha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
ShortText = Annotated[str, Field(min_length=1, max_length=200)]


class SkillOrigin(StrEnum):
    AUTHORED = "authored"
    IMPORTED = "imported"
    LEARNED = "learned"


class SkillVersionState(StrEnum):
    CANDIDATE = "candidate"
    VALIDATED = "validated"
    REJECTED = "rejected"
    SUSPENDED = "suspended"
    ERASED = "erased"


class PreconditionField(StrEnum):
    """Public observations a procedure may require. Never hidden evaluator tags (plan 15.1)."""

    OBLIGATION_KIND = "obligation_kind"
    OBLIGATION_STATE = "obligation_state"
    DUE_PRECISION = "due_precision"
    TENTATIVE = "tentative"


PRECONDITION_VALUES: Mapping[PreconditionField, frozenset[str]] = MappingProxyType(
    {
        PreconditionField.OBLIGATION_KIND: frozenset(k.value for k in ObligationKind),
        PreconditionField.OBLIGATION_STATE: frozenset(s.value for s in ObligationState),
        PreconditionField.DUE_PRECISION: frozenset({"instant", "date", "unknown"}),
        PreconditionField.TENTATIVE: frozenset({"true", "false"}),
    }
)


class SkillPrecondition(Record):
    """One structured applicability rule; kept apart from the 60-character display summary so
    a qualifier can never be truncated away (plan 3.4)."""

    field: PreconditionField
    allowed: Annotated[tuple[str, ...], Field(min_length=1, max_length=8)]

    @model_validator(mode="after")
    def _known_values(self) -> Self:
        unknown = set(self.allowed) - PRECONDITION_VALUES[self.field]
        if unknown or len(set(self.allowed)) != len(self.allowed):
            raise ValueError(f"precondition {self.field.value} has unknown or repeated values")
        return self


class SkillPersonalization(Record):
    """Why this version fits its owner: evidence references only, never copied private text."""

    goal: ShortText
    rationale: Annotated[str, Field(min_length=1, max_length=500)]
    preference_fact_ids: Annotated[tuple[FactId, ...], Field(max_length=16)] = ()
    feedback_keys: Annotated[tuple[Text, ...], Field(max_length=16)] = ()
    trace_event_ids: Annotated[tuple[EventId, ...], Field(max_length=32)] = ()


class SkillParameterName(StrEnum):
    """Standing, evidenced preferences a procedure may carry (plan 3.6). Changing facts such
    as dates, accounts and obligations stay runtime inputs and are never stored here."""

    PREFERRED_LOCAL_WINDOW = "preferred_local_window"


class SkillParameter(Record):
    """A code-built parameter copied from the owner's own preference fact, never model text.

    `preferred_local_window` is `HH:MM-HH:MM` on the Europe/Brussels wall clock; a procedure
    may narrow legal slots to it, never widen them or override fixed appointments.
    """

    name: SkillParameterName
    value: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")]
    source_fact_id: FactId

    @model_validator(mode="after")
    def _ordered_window(self) -> Self:
        start, end = self.value.split("-")
        if start >= end:
            raise ValueError("a preferred window starts before it ends on the same day")
        return self


class SkillProvenance(Record):
    origin: SkillOrigin
    parent_version: SkillVersionLabel | None = None
    source_url: Annotated[str, Field(max_length=500)] | None = None
    source_commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")] | None = None
    license: Annotated[str, Field(max_length=64)] | None = None

    @model_validator(mode="after")
    def _import_is_pinned(self) -> Self:
        pinned = (self.source_url, self.source_commit, self.license)
        if self.origin is SkillOrigin.IMPORTED and not all(pinned):
            raise ValueError("an imported skill pins its source URL, commit and licence")
        if self.origin is SkillOrigin.LEARNED and self.parent_version is None:
            raise ValueError("a learned version names the version it adapts")
        return self


class SkillManifest(Record):
    """Immutable manifest of one version. Resources are not supported: a body is the whole
    package, so an unread or changed resource cannot bypass validation (plan 3.4)."""

    owner_id: OwnerId
    name: SkillName
    version: SkillVersionLabel
    family: SkillName
    description: Annotated[str, Field(min_length=1, max_length=1024)]
    preconditions: Annotated[tuple[SkillPrecondition, ...], Field(min_length=1, max_length=8)]
    stop_conditions: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=8)]
    required_capabilities: Annotated[tuple[CapabilityId, ...], Field(max_length=4)] = ()
    parameters: Annotated[tuple[SkillParameter, ...], Field(max_length=4)] = ()
    body_sha256: HexSha256
    personalization: SkillPersonalization | None = None
    provenance: SkillProvenance

    @model_validator(mode="after")
    def _personal(self) -> Self:
        fields = [p.field for p in self.preconditions]
        if len(set(fields)) != len(fields):
            raise ValueError("each precondition field appears once")
        names = [p.name for p in self.parameters]
        if len(set(names)) != len(names):
            raise ValueError("each parameter appears once")
        if self.provenance.origin is not SkillOrigin.IMPORTED and self.personalization is None:
            raise ValueError("an authored or learned version records how it fits its owner")
        return self


class SkillVersion(Record):
    """A stored version. `body` is None only after erasure purged private content."""

    manifest: SkillManifest
    body: Annotated[str, Field(min_length=1, max_length=32_768)] | None
    state: SkillVersionState
    content_hash: Sha256
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _content(self) -> Self:
        if (self.body is None) != (self.state is SkillVersionState.ERASED):
            raise ValueError("only an erased version has no body")
        if self.content_hash != hash_payload(self.manifest):
            raise ValueError("content_hash does not match the manifest")
        return self


class ValidationCaseResult(Record):
    case_id: Text
    passed: bool
    reason: ShortText


class ValidationReport(Record):
    """Independent validation of one exact version. `development_only` reports come from
    synthetic development cases and cannot stand in for D8's independent promotion suite."""

    report_id: Text
    owner_id: OwnerId
    name: SkillName
    version: SkillVersionLabel
    content_hash: Sha256
    suite_id: Text
    development_only: bool
    cases: Annotated[tuple[ValidationCaseResult, ...], Field(min_length=1, max_length=64)]
    policy_ok: bool
    isolation_ok: bool
    leakage_ok: bool
    passed: bool
    created_at: UtcDatetime

    @model_validator(mode="after")
    def _verdict(self) -> Self:
        expected = (
            all(c.passed for c in self.cases)
            and self.policy_ok
            and self.isolation_ok
            and self.leakage_ok
        )
        if self.passed != expected:
            raise ValueError("passed must equal every case and check passing")
        if len({c.case_id for c in self.cases}) != len(self.cases):
            raise ValueError("each case appears once")
        return self


class ActivationReceipt(Record):
    owner_id: OwnerId
    name: SkillName
    version: SkillVersionLabel | None  # None: the pointer was cleared (disable/suspend)
    previous_version: SkillVersionLabel | None
    catalog_revision: Annotated[StrictInt, Field(ge=1)]
    report_id: Text | None
    approval_action_id: ActionId | None = None
    reason: ShortText
    recorded_at: UtcDatetime


class LearningEventKind(StrEnum):
    VERIFIED_SUCCESS = "verified_success"
    OWNER_CORRECTION = "owner_correction"


class LearningEvent(Record):
    """A finite trusted lesson (plan 3.6). Built by services from verified outcomes or
    authenticated corrections; third-party text and model claims never create one."""

    learning_event_id: Text
    owner_id: OwnerId
    family: SkillName
    kind: LearningEventKind
    trace_event_ids: Annotated[tuple[EventId, ...], Field(min_length=1, max_length=32)]
    feedback_key: Text | None = None
    recorded_at: UtcDatetime

    @model_validator(mode="after")
    def _correction_cites_feedback(self) -> Self:
        if (self.kind is LearningEventKind.OWNER_CORRECTION) != (self.feedback_key is not None):
            raise ValueError("an owner correction names its feedback receipt; others do not")
        return self


class SkillCandidateDraft(ModelOutput):
    """The restricted learning role's whole answer. Untrusted: it proposes body text only and
    cannot name owners, capabilities, validation status or activation."""

    goal: ShortText
    steps: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=8)]
    stop_conditions: Annotated[tuple[ShortText, ...], Field(min_length=1, max_length=4)]
    rationale: Annotated[str, Field(min_length=1, max_length=500)]
    cited_preference_ids: Annotated[tuple[Text, ...], Field(max_length=8)] = ()


# --- Provider synchronization (D3.1; AD-3, H-15; plan section 6 SyncBatch) -------------------
# Contract v1.6, implemented for Andrei's review. Adapters fetch pages outside any transaction;
# each page is staged in its own short transaction; publication is one transaction guarded by a
# compare-and-set on the connection generation and the cursor version, so a paused, revoked,
# stale or competing batch cannot publish and the cursor never moves on a partial batch.

SYNC_PAGE_MAX_ITEMS = 100
SYNC_SLICE_MAX_PAGES = 10  # pages one scheduled run may fetch before yielding
SYNC_BATCH_MAX_ITEMS = 10_000
SYNC_BATCH_MAX_BYTES = 100 * 1024 * 1024
SYNC_PAGE_MAX_BYTES = 10 * 1024 * 1024
SYNC_ITEM_MAX_BYTES = 1024 * 1024  # adapters truncate longer text with a marker first


class SyncMode(StrEnum):
    INCREMENTAL = "incremental"  # from the published cursor token
    REBUILD = "rebuild"  # full listing after an expired cursor or on first sync


class CursorCoverage(StrEnum):
    COMPLETE = "complete"
    REBUILD_REQUIRED = "rebuild_required"  # the provider expired the token; history is intact


class SourceCursor(Record):
    """The published sync position for one (connection, query). `version` grows by one per
    publication and is the compare-and-set base for the next batch. The token is the
    provider's opaque position; its order is never inferred from arrival or text."""

    owner_id: OwnerId
    connection_id: ConnectionId
    connection_generation: NonNegativeInt
    query_fingerprint: Sha256
    version: Annotated[StrictInt, Field(ge=1)]
    token: Text | None
    coverage: CursorCoverage
    published_at: UtcDatetime

    @model_validator(mode="after")
    def _complete_has_token(self) -> Self:
        if self.coverage is CursorCoverage.COMPLETE and self.token is None:
            raise ValueError("a complete cursor carries the provider token")
        return self


class SyncBatch(Record):
    """One staging attempt for one (connection, query), published at most once."""

    batch_id: BatchId
    owner_id: OwnerId
    connection_id: ConnectionId
    connection_generation: NonNegativeInt
    query_fingerprint: Sha256
    mode: SyncMode
    base_version: NonNegativeInt  # cursor version this batch extends; 0 when none existed
    state: BatchState
    staged_items: Annotated[StrictInt, Field(ge=0, le=SYNC_BATCH_MAX_ITEMS)]
    staged_bytes: Annotated[StrictInt, Field(ge=0, le=SYNC_BATCH_MAX_BYTES)]
    next_page: Text | None = None
    final_token: Text | None = None
    published_version: Annotated[StrictInt, Field(ge=1)] | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _state_shape(self) -> Self:
        finished = self.state in {BatchState.COMPLETE, BatchState.PUBLISHED}
        if finished and (self.final_token is None or self.next_page is not None):
            raise ValueError("a complete batch has a final token and no next page")
        if (self.state is BatchState.PUBLISHED) != (self.published_version is not None):
            raise ValueError("only a published batch has a published version")
        if self.published_version is not None and self.published_version != self.base_version + 1:
            raise ValueError("publication advances the cursor by exactly one version")
        return self


class StagedEvent(Record):
    """One provider-normalized event revision and its text, as an adapter stages it."""

    event: SourceEvent
    body: str

    @model_validator(mode="after")
    def _body_matches(self) -> Self:
        if len(self.body.encode("utf-8")) > SYNC_ITEM_MAX_BYTES:
            raise ValueError("staged body is larger than SYNC_ITEM_MAX_BYTES")
        if hash_content(self.body) != self.event.content_hash:
            raise ValueError("body does not match the event content hash")
        return self


class QuarantineReason(StrEnum):
    """Why one revision was set aside instead of published (D3.9; AD-27 item 3)."""

    CONFLICTING_CONTENT = "conflicting_content"  # same revision already stored, other content
    INVALID_ITEM = "invalid_item"  # the adapter or the store could not use the item
    OVER_SIZE = "over_size"  # the item exceeded a staging limit


# An adapter can only report what it saw in the provider's data; a conflict with stored content
# is found by publication.
_ADAPTER_REASONS = frozenset({QuarantineReason.INVALID_ITEM, QuarantineReason.OVER_SIZE})


class RejectedItem(Record):
    """An item an adapter could not turn into an event. Identifiers and a reason only: the
    quarantine stores no body, subject, sender or error text, because messages can echo
    content."""

    provider_id: Text
    revision: Text
    reason: QuarantineReason
    content_hash: Sha256 | None = None

    @model_validator(mode="after")
    def _adapter_reason(self) -> Self:
        if self.reason not in _ADAPTER_REASONS:
            raise ValueError("an adapter rejects an item as invalid_item or over_size")
        return self


class ProviderPage(Record):
    """One page from an adapter. A middle page names the next page; the last page carries the
    provider's new sync token instead. `rejected` (additive, D3.9) lists items the adapter
    could not use; they are quarantined and the batch carries on."""

    items: Annotated[tuple[StagedEvent, ...], Field(max_length=SYNC_PAGE_MAX_ITEMS)]
    next_page: Text | None = None
    final_token: Text | None = None
    rejected: Annotated[tuple[RejectedItem, ...], Field(max_length=SYNC_PAGE_MAX_ITEMS)] = ()

    @model_validator(mode="after")
    def _one_continuation(self) -> Self:
        if (self.next_page is None) == (self.final_token is None):
            raise ValueError("a page has either a next page or a final token, not both")
        if sum(len(item.body.encode("utf-8")) for item in self.items) > SYNC_PAGE_MAX_BYTES:
            raise ValueError("page text is larger than SYNC_PAGE_MAX_BYTES")
        return self


class CursorExpired(Record):
    """The provider no longer accepts the cursor token (Gmail history 404, Calendar sync token
    410). The runner abandons the batch and the next run rebuilds; local history is kept."""

    provider_status: Annotated[StrictInt, Field(ge=400, le=499)]


class PublishReceipt(Record):
    batch_id: BatchId
    cursor: SourceCursor
    events_new: NonNegativeInt
    events_duplicate: NonNegativeInt
    quarantined_count: NonNegativeInt = 0  # revisions this batch set aside (D3.9)


class QuarantineRecord(Record):
    """One quarantined revision, content-free. `released_at` is set when a later healthy
    revision of the same provider object publishes, which closes the gap."""

    owner_id: OwnerId
    connection_id: ConnectionId
    connection_generation: NonNegativeInt
    batch_id: BatchId
    query_fingerprint: Sha256
    provider_id: Text
    revision: Text
    reason: QuarantineReason
    error_category: ErrorCategory
    content_hash: Sha256 | None = None
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime
    times_seen: Annotated[StrictInt, Field(ge=1)]
    released_at: UtcDatetime | None = None


class SourceSyncState(Record):
    """Per-(connection, query) sync health that the `pa run` supervisor schedules from. Counts,
    categories and timestamps only. `next_due_at` is None when no backoff is pending."""

    owner_id: OwnerId
    connection_id: ConnectionId
    query_fingerprint: Sha256
    last_attempt_at: UtcDatetime | None = None
    last_success_at: UtcDatetime | None = None
    last_failure_category: ErrorCategory | None = None
    consecutive_failures: NonNegativeInt = 0
    next_due_at: UtcDatetime | None = None
    quarantined_count: NonNegativeInt = 0
    oldest_quarantine_at: UtcDatetime | None = None
    last_published_version: Annotated[StrictInt, Field(ge=1)] | None = None
