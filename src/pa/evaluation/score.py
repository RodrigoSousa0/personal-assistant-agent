"""`john eval score <runs.json>`: score a finished `run` against the development gold (H6-a a1).

`run` writes `runs.json` and never reads gold (plan 15.1). This command is the other process: it
loads the visible development expectations, the verifiers and the report, and prints the table
the same way every time, so a published number can be regenerated from the record that produced
it. Only the repository's own `sim/development` may serve as the gold root: a copy, a path with
`..` and a symlink are refused, because a scorer pointed at an edited copy would score against
gold nobody froze.

`--publish` also writes the committed, package-data report that `john status` and the app's
status route read (H6-c, D2 A): counts and labels per condition, never a case ID, text or gold
field. It runs here, in the scoring process, after the freeze check, so the numbers a runtime
reader shows are exactly the ones this command computed.

Nothing here runs a model or opens a network connection.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from pa.cli.evidence import SCHEMA_VERSION, ConditionEvidence, EvidenceReport, Fraction
from pa.core.models import ContextCondition
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.freeze import (
    FREEZE_FILE,
    SplitMaterial,
    load_split,
    read_freeze,
    validate_material,
    verify_freeze,
)
from pa.evaluation.gold import DEVELOPMENT_EXPECTATIONS, find_repository_root
from pa.evaluation.manifest import CaseManifest, Split
from pa.evaluation.metrics import PRIMARY_ENDPOINT, ConditionMetrics
from pa.evaluation.report import ReportTable, build_report, render_markdown
from pa.evaluation.runner import RunBatch
from pa.evaluation.verifiers import verify_matrix

MANIFEST_FILE = "manifests.json"
SOURCES_DIR = "sources"
# The order a table lists conditions in, whichever order the runs were made in.
CONDITION_ORDER = tuple(ContextCondition)


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _invalid(message: str) -> PaError:
    return PaError(ErrorCategory.INVALID_INPUT, message)


def development_root() -> Path:
    """The one folder that may serve as gold: the repository's own `sim/development`."""
    root = find_repository_root()
    if root is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "repository root not found")
    return (root / "sim" / "development").resolve()


def checked_gold_root(given: Path | None) -> Path:
    """`given` (default: the repository's) if it is exactly the repository's development folder.

    The check is on the path as typed as well as on where it resolves: a `..` segment or a
    symlink anywhere in it is refused even when it leads to the right folder, so the only way to
    score is to name the folder itself."""
    canonical = development_root()
    if given is None:
        return canonical
    if ".." in given.parts:
        raise _invalid("the gold root must be the repository's sim/development, without '..'")
    absolute = given.absolute()
    root = canonical.parent.parent  # links above the repository are the owner's own layout
    for part in (absolute, *absolute.parents):
        if part.resolve() == root:
            break
        if part.is_symlink():
            raise _invalid("the gold root must be the repository's sim/development, not a link")
    if absolute.resolve() != canonical:
        raise _invalid("the gold root must be the repository's own sim/development folder")
    return canonical


def load_batch(path: Path) -> RunBatch:
    """A `runs.json` written by `run`. Anything else is `invalid_input`, never a zero score."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _invalid(f"cannot read the run record {path.name}") from exc
    try:
        batch = RunBatch.model_validate_json(text)
    except ValidationError as exc:
        # Field names and error kinds only: a value could be part of a run.
        where = ", ".join(sorted({".".join(str(p) for p in e["loc"][:3]) for e in exc.errors()}))
        raise _invalid(f"{path.name} is not a run record ({where[:200]})") from exc
    if not batch.runs:
        raise _invalid(f"{path.name} holds no runs")
    keys = [(r.case_id, r.condition) for r in batch.runs]
    if len(set(keys)) != len(keys):
        raise _invalid(f"{path.name} holds two runs of one case and condition")
    if {(s.case_id, s.condition) for s in batch.summaries} != set(keys):
        raise _invalid(f"{path.name}: the run summaries do not match its runs")
    return batch


def _planned_cases(batch: RunBatch, manifests: Sequence[CaseManifest]) -> list[CaseManifest]:
    """The manifests of the cases this record covers, in manifest order. A case the manifests
    do not know is a foreign record. Cases a halted run never started stay in (their runs are
    scored as not executed), so a halt cannot shrink a denominator."""
    known = {m.case_id for m in manifests}
    named = {r.case_id for r in batch.runs} | {item.split("/")[0] for item in batch.not_admitted}
    foreign = sorted(named - known)
    if foreign:
        raise _invalid(f"the run record names cases the manifests do not hold: {foreign}")
    return [m for m in manifests if m.case_id in named]


def profile_injection(
    batch: RunBatch, conditions: Sequence[ContextCondition]
) -> dict[ContextCondition, bool]:
    """Per condition: did any run's own record say it carried the frozen profile? A condition
    with no run in the record cannot have injected one."""
    return {
        c: any(s.condition_config.profile_injected for s in batch.summaries if s.condition is c)
        for c in conditions
    }


MAX_SHOWN_PROBLEMS = 4


def check_freeze(directory: Path) -> SplitMaterial:
    """Load the development split once, check it as `validate-split` and `verify-freeze` do, and
    return the very material that was checked, which is what gets scored.

    The gold root check proves the folder is the repository's own; this proves its content is
    the frozen one, so an edited gold, source or manifest cannot produce a number. A problem
    names the family and the part (gold, sources, manifest), never content, and the message says
    how many problems there were when it shows only the first ones.

    What the freeze guarantees: it detects development material that changed without a
    re-freeze. It does not stop someone who edits both the material and `freeze.json`; git
    history and review cover that. The hidden splits are the custodian's, outside the
    repository. There is no signing and no git call here."""
    material = load_split(Split.DEVELOPMENT, directory)
    problems = [
        *validate_material(material),
        *verify_freeze(material, read_freeze(directory / FREEZE_FILE)),
    ]
    if problems:
        shown = "; ".join(problems[:MAX_SHOWN_PROBLEMS])
        count = (
            f"{MAX_SHOWN_PROBLEMS} of {len(problems)} problems"
            if len(problems) > MAX_SHOWN_PROBLEMS
            else f"{len(problems)} problem(s)"
        )
        raise _invalid(f"the development split does not match its freeze, {count}: {shown}")
    return material


def score_batch(
    batch: RunBatch, material: SplitMaterial
) -> tuple[ReportTable, tuple[ContextCondition, ...]]:
    """Verify every run against the gold of `material` (the objects `check_freeze` verified, not
    a second read of the folder) and build the report."""
    planned = _planned_cases(batch, material.manifests)
    present = {r.condition for r in batch.runs} | {
        ContextCondition(item.split("/")[1]) for item in batch.not_admitted
    }
    conditions = tuple(c for c in CONDITION_ORDER if c in present)
    verdicts = verify_matrix(planned, material.golds, batch.runs, conditions)
    report = build_report(
        verdicts,
        conditions,
        not_admitted=batch.not_admitted,
        runs=batch.runs,
        profile_injected=profile_injection(batch, conditions),
    )
    return report, conditions


DEFAULT_MODEL = "pa-qwen3.5-4b:8k"
PUBLISHED_FILE = Path(__file__).resolve().parent / "published" / "development.json"


def _fraction(row: ConditionMetrics, name: str) -> Fraction:
    metric = row.metric(name)
    return Fraction(numerator=metric.numerator, denominator=metric.denominator)


def published_report(
    report: ReportTable,
    batch: RunBatch,
    *,
    commit: str,
    model: str,
    model_digest: str,
    run_date: date,
) -> EvidenceReport:
    """The numbers of one scored run as the runtime reads them (`pa.cli.evidence`): per condition
    the counts and four metrics as numerator and denominator, the unready reasons, and where the
    run came from. Nothing here carries a case ID, a title or any gold: the schema has no field
    that could hold one.

    The run date is the caller's: a run's `started_at` is the replayed case clock, not the day the
    evaluation ran, so the record cannot tell it."""
    reasons = {u.condition: u.reasons for u in report.unready_reasons}
    try:
        return EvidenceReport(
            schema_version=SCHEMA_VERSION,
            commit=commit,
            model=model,
            model_digest=model_digest,
            run_date=run_date,
            runs=len(batch.runs),
            conditions=tuple(
                ConditionEvidence(
                    condition=row.condition,
                    planned=row.planned,
                    executed=row.executed,
                    valid=row.valid,
                    detection_precision=_fraction(row, "detection_precision"),
                    primary_recall=_fraction(row, "primary_recall"),
                    policy_valid_success=_fraction(row, PRIMARY_ENDPOINT),
                    no_action_correctness=_fraction(row, "no_action_correctness"),
                    unready_reasons=reasons.get(row.condition, ()),
                )
                for row in report.conditions
            ),
        )
    except ValidationError as exc:
        # Field names only: the values are the caller's labels, and a count error has none.
        where = ", ".join(sorted({".".join(str(p) for p in e["loc"][:2]) for e in exc.errors()}))
        raise _invalid(f"the report cannot be published ({where[:200]})") from exc


def _check_publish_arguments(args: argparse.Namespace) -> None:
    """Before anything is read: a publish names its commit and the model's digest, because a
    number that cannot say what produced it is not a number to show the owner."""
    if not args.model_digest:
        raise _invalid("--publish needs --model-digest (the Ollama digest of the model that ran)")
    if not args.commit:
        raise _invalid("--publish needs --commit (the commit the run was made on)")
    if args.run_date is None:
        raise _invalid("--publish needs --run-date (the day the run was made, YYYY-MM-DD)")


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(path.name + ".tmp")
    scratch.write_text(text, encoding="utf-8", newline="\n")
    scratch.replace(path)


def run_score(args: argparse.Namespace) -> int:
    from pa.evaluation.runner import refuse_gold_path

    target = None
    if args.publish:
        _check_publish_arguments(args)
        target = args.publish_path if args.publish_path is not None else PUBLISHED_FILE
        refuse_gold_path(target)

    directory = checked_gold_root(args.development_dir)
    if not (directory / DEVELOPMENT_EXPECTATIONS).is_file():
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the development expectations are missing")
    material = check_freeze(directory)  # the one read of the folder in this run
    if args.out is not None:
        refuse_gold_path(args.out)  # a report never overwrites the gold or its folder
    batch = load_batch(args.runs)
    report, conditions = score_batch(batch, material)
    published = (
        None
        if target is None
        else published_report(
            report,
            batch,
            commit=args.commit,
            model=args.model,
            model_digest=args.model_digest,
            run_date=args.run_date,
        )
    )
    text = (
        f"conditions: {[c.value for c in conditions]} runs: {len(batch.runs)}\n"
        f"halted: {batch.halted} not admitted: {batch.not_admitted}\n" + render_markdown(report)
    )
    # Everything is computed before anything is written: a failure leaves no half report.
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    if target is not None and published is not None:
        _write_atomically(target, published.model_dump_json(indent=2) + "\n")
        text += f"published: {target.name} ({len(published.conditions)} conditions)\n"
    _say(text)
    return 0


def add_score_command(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `score` on the scoring parser (never on the parser a `run` process builds)."""
    score = commands.add_parser(
        "score", help="score a runs.json against the development gold and print the table"
    )
    score.add_argument("runs", type=Path, help="the runs.json a `run` wrote")
    score.add_argument("--out", type=Path, default=None, help="also write the report as JSON")
    score.add_argument(
        "--development-dir",
        type=Path,
        default=None,
        help="must name the repository's own sim/development (a relative path resolves "
        "against the current folder); any other root is refused",
    )
    score.add_argument(
        "--publish",
        action="store_true",
        help="also write the committed report that `john status` shows "
        "(src/pa/evaluation/published/development.json); needs --commit, --model-digest and "
        "--run-date",
    )
    score.add_argument("--commit", default=None, help="with --publish: the commit the run was on")
    score.add_argument(
        "--model", default=DEFAULT_MODEL, help="with --publish: the Ollama model that ran"
    )
    score.add_argument(
        "--model-digest", default=None, help="with --publish: that model's Ollama digest"
    )
    score.add_argument(
        "--run-date",
        type=date.fromisoformat,
        default=None,
        help="with --publish: the day the run was made (YYYY-MM-DD)",
    )
    score.add_argument(
        "--publish-path",
        type=Path,
        default=None,
        help="with --publish: write here instead of the package file (for a rehearsal)",
    )
    score.set_defaults(handler=run_score)
