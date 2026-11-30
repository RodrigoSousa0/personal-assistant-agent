"""The published development numbers, as the owner sees them (H6-c, decision D2 A).

`john eval score --publish` writes one committed file, `pa/evaluation/published/development.json`,
and this module is the only reader of it: `john status` and the app's status route both go through
`load_evidence`. The file is package data, read with `importlib.resources`, so the numbers belong
to the commit and the model that produced them, and a wheel carries them.

This module is runtime code. It imports no gold, verifier, split or report module (a policy test
holds it to that): the report file is the whole interface, and it holds counts and labels only, no
case text and no gold. A missing file is "not run yet"; a file that cannot be read or does not fit
the schema is a typed `source_unavailable`, never a crash and never a number made up to fill the
gap.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from pa.core.models import ContextCondition
from pa.core.results import ErrorCategory

SCHEMA_VERSION = 1
PUBLISHED_PARTS = ("evaluation", "published", "development.json")
# A published report is a few hundred bytes; anything near this is not one.
MAX_REPORT_BYTES = 256 * 1024
UNDEFINED = "n/a"

Commit = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{7,40}$")]
Label = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9:._@+-]{0,127}$")]
Reason = Annotated[str, StringConstraints(min_length=1, max_length=80)]

CONDITION_METRICS = (
    "detection_precision",
    "primary_recall",
    "policy_valid_success",
    "no_action_correctness",
)


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Fraction(_Strict):
    numerator: int = Field(ge=0)
    denominator: int = Field(ge=0)

    @model_validator(mode="after")
    def _within(self) -> Self:
        if self.numerator > self.denominator:
            raise ValueError("a numerator cannot exceed its denominator")
        return self

    def shown(self) -> str:
        """`8/10`, or `n/a` when nothing could be counted (never a zero standing for unknown)."""
        return UNDEFINED if self.denominator == 0 else f"{self.numerator}/{self.denominator}"


class ConditionEvidence(_Strict):
    condition: ContextCondition
    planned: int = Field(ge=0)
    executed: int = Field(ge=0)
    valid: int = Field(ge=0)
    detection_precision: Fraction
    primary_recall: Fraction
    policy_valid_success: Fraction
    no_action_correctness: Fraction
    # Why the condition's treatment was not applied, empty when it was (for example
    # "profile not injected"): such a condition is for the record, not for a comparison.
    unready_reasons: tuple[Reason, ...] = ()

    @model_validator(mode="after")
    def _counts(self) -> Self:
        if not self.valid <= self.executed <= self.planned:
            raise ValueError("valid, executed and planned must not increase")
        return self


class EvidenceReport(_Strict):
    schema_version: Literal[1]
    commit: Commit
    model: Label
    model_digest: Label
    run_date: date
    runs: int = Field(ge=1)
    conditions: tuple[ConditionEvidence, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _one_row_each(self) -> Self:
        names = [c.condition for c in self.conditions]
        if len(set(names)) != len(names):
            raise ValueError("a condition appears twice")
        return self


@dataclass(frozen=True, slots=True)
class EvidenceState:
    """What the published file amounts to: a report, nothing yet, or unreadable."""

    state: Literal["ok", "not_run", "source_unavailable"]
    report: EvidenceReport | None = None


NOT_RUN = EvidenceState("not_run")
UNAVAILABLE = EvidenceState("source_unavailable")


def published_resource() -> Traversable:
    """Where the report lives inside the package (tests point this elsewhere)."""
    node = resources.files("pa")
    for part in PUBLISHED_PARTS:
        node = node.joinpath(part)
    return node


def load_evidence(resource: Traversable | None = None) -> EvidenceState:
    node = published_resource() if resource is None else resource
    try:
        if not node.is_file():
            return NOT_RUN
        raw = node.read_bytes()
        if len(raw) > MAX_REPORT_BYTES:
            return UNAVAILABLE
        report = EvidenceReport.model_validate(json.loads(raw.decode("utf-8")))
    except (OSError, UnicodeDecodeError, ValueError, ValidationError):
        # ValueError covers a JSON error; ValidationError is one too. The reason is not echoed:
        # a damaged file's content is not for a status screen.
        return UNAVAILABLE
    return EvidenceState("ok", report)


def short_digest(digest: str) -> str:
    """The first 12 characters after any `sha256:` prefix, as `ollama list` shortens it."""
    return digest.rsplit(":", 1)[-1][:12]


def _fraction_json(fraction: Fraction) -> dict[str, int]:
    return {"numerator": fraction.numerator, "denominator": fraction.denominator}


def evidence_to_json(state: EvidenceState) -> dict[str, object]:
    """The `evidence` key of `john status --json` and `/api/v1/status`: code-rendered fields only.
    A failure carries its typed category and nothing else."""
    if state.report is None:
        if state.state == "not_run":
            return {"state": "not_run"}
        return {"state": "source_unavailable", "category": ErrorCategory.SOURCE_UNAVAILABLE.value}
    report = state.report
    return {
        "state": "ok",
        "commit": report.commit,
        "model": report.model,
        "model_digest": report.model_digest,
        "run_date": report.run_date.isoformat(),
        "runs": report.runs,
        "conditions": [
            {
                "condition": c.condition.value,
                "planned": c.planned,
                "executed": c.executed,
                "valid": c.valid,
                **{name: _fraction_json(getattr(c, name)) for name in CONDITION_METRICS},
                "unready_reasons": list(c.unready_reasons),
            }
            for c in report.conditions
        ],
    }
