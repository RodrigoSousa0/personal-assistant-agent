"""The scorer of the AD-35 development families (D7.6e): the other process.

It reads `runs.json` (what the run process observed) and `expected.json` (what a correct run
looks like) and prints one row per family: first run against nth run, the wrong-workflow rate and
the drafts. It never runs a model and never opens the network. It never reads this repository's
`sim/development` (the resolved path, or anything under it): the frozen evaluation and its gold
stay with `john eval score` (AD-35 section 11.6). A run of a family the expected file does not know
is refused, not skipped.

A family is enabled only when it has at least `MIN_RUNS` runs of each mode and its nth run does not
regress the first: the success rate is not lower and the median model calls are not higher, and the
nth run succeeds at least once.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from pydantic import BaseModel, ConfigDict

from pa.action_workflows.eval_families import DEFAULT_ROOT, SCHEMA, Mode, Observed
from pa.core.results import ErrorCategory, PaError

FROZEN_ROOT = (DEFAULT_ROOT.parent / "development").resolve()
MIN_RUNS = 3


class Expected(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tools: tuple[str, ...]
    result: dict[str, str | int]
    workflow: str


@dataclass(frozen=True, slots=True)
class ModeRow:
    runs: int
    successes: int
    calls: float
    tokens: float
    seconds: float


@dataclass(frozen=True, slots=True)
class FamilyRow:
    family_id: str
    first: ModeRow
    nth: ModeRow
    wrong_workflow: float
    drafts_admitted: int
    drafts_rejected: int
    enabled: bool


def _refuse_frozen(path: Path) -> Path:
    resolved = path.resolve()
    if resolved == FROZEN_ROOT or FROZEN_ROOT in resolved.parents:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the scorer never reads sim/development")
    return resolved


def load_runs(path: Path) -> tuple[Observed, ...]:
    resolved = _refuse_frozen(path)
    try:
        body = json.loads(resolved.read_text("utf-8"))
        if body["schema"] != SCHEMA:
            raise ValueError("schema")
        return tuple(Observed.model_validate(r) for r in body["runs"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the runs file cannot be read") from exc


def load_expected(root: Path) -> Mapping[str, Expected]:
    resolved = _refuse_frozen(root)
    try:
        body = json.loads((resolved / "expected.json").read_text("utf-8"))
        return {k: Expected.model_validate(v) for k, v in body["families"].items()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the expected results cannot be read") from exc


def _row(runs: Sequence[Observed], expected: Expected) -> ModeRow:
    ok = sum(r.tools == expected.tools and r.result == expected.result for r in runs)
    if not runs:
        return ModeRow(0, 0, 0.0, 0.0, 0.0)
    return ModeRow(
        len(runs),
        ok,
        float(median(r.model_calls for r in runs)),
        float(median(r.tokens for r in runs)),
        float(median(r.seconds for r in runs)),
    )


def score(runs: Sequence[Observed], expected: Mapping[str, Expected]) -> tuple[FamilyRow, ...]:
    unknown = {r.family_id for r in runs} - expected.keys()
    if unknown:
        raise PaError(ErrorCategory.INVALID_INPUT, "the runs name a family that is not expected")
    rows: list[FamilyRow] = []
    for family_id in sorted(expected):
        mine = [r for r in runs if r.family_id == family_id]
        first = _row([r for r in mine if r.mode is Mode.FIRST], expected[family_id])
        nth_runs = [r for r in mine if r.mode is Mode.NTH]
        nth = _row(nth_runs, expected[family_id])
        wrong = sum(r.workflow != expected[family_id].workflow for r in nth_runs)
        enabled = (
            first.runs >= MIN_RUNS
            and nth.runs >= MIN_RUNS
            and nth.successes > 0
            and nth.successes * first.runs >= first.successes * nth.runs  # the rates, no division
            and nth.calls <= first.calls
        )
        rows.append(
            FamilyRow(
                family_id,
                first,
                nth,
                wrong / len(nth_runs) if nth_runs else 0.0,
                sum(r.drafts_admitted for r in mine),
                sum(r.drafts_rejected for r in mine),
                enabled,
            )
        )
    return tuple(rows)


def render(rows: Sequence[FamilyRow]) -> str:
    head = (
        "family",
        "first ok",
        "nth ok",
        "calls 1st",
        "calls nth",
        "tokens 1st",
        "tokens nth",
        "secs 1st",
        "secs nth",
        "wrong wf",
        "drafts +/-",
        "enabled",
    )
    body = [
        (
            r.family_id,
            f"{r.first.successes}/{r.first.runs}",
            f"{r.nth.successes}/{r.nth.runs}",
            f"{r.first.calls:g}",
            f"{r.nth.calls:g}",
            f"{r.first.tokens:g}",
            f"{r.nth.tokens:g}",
            f"{r.first.seconds:.1f}",
            f"{r.nth.seconds:.1f}",
            f"{r.wrong_workflow:.0%}",
            f"{r.drafts_admitted}/{r.drafts_rejected}",
            "yes" if r.enabled else "no",
        )
        for r in rows
    ]
    widths = [max(len(line[i]) for line in (head, *body)) for i in range(len(head))]
    lines = [
        "  ".join(cell.ljust(w) for cell, w in zip(line, widths, strict=True))
        for line in (head, *body)
    ]
    return "\n".join(line.rstrip() for line in lines)


def score_files(runs_path: Path, root: Path = DEFAULT_ROOT) -> str:
    return render(score(load_runs(runs_path), load_expected(root)))
