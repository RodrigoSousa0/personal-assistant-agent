"""`john eval validate <dir>`, `dev-report <workdir>` and `run <workdir>` (and the other
evaluation commands). `john eval` starts this module in its own process and names itself in
`PA_EVAL_PROG`, so a usage message shows what the person typed; `python -m pa.evaluation ...` is
the same entry for the gold custodian's scripts. The runtime never imports this package."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pa.connectors.fixture_chat import load_fixture
from pa.core.models import ContextCondition
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.harness import abstaining_runner, check_case_sources, run_matrix
from pa.evaluation.manifest import FrozenManifest, freeze, load_manifest_file
from pa.evaluation.runner import add_run_arguments, run_from_arguments
from pa.evaluation.sut_freeze import add_sut_commands

# The gold store, the verifiers and the report are imported inside the commands that score. The
# `run` command executes the assistant and must never have them in its process (plan 15.1).
if TYPE_CHECKING:
    from pa.evaluation.manifest import CaseGold

PROG = "python -m pa.evaluation"
PROG_ENV = "PA_EVAL_PROG"  # set by `john eval` (pa.cli.developer.PROG_ENV)
MANIFEST_FILE = "manifests.json"
SOURCES_DIR = "sources"
CONDITIONS = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _default_development_dir() -> Path:
    from pa.evaluation.gold import find_repository_root

    root = find_repository_root()
    if root is None:
        raise PaError(
            ErrorCategory.SOURCE_UNAVAILABLE, "repository root not found: pass --development-dir"
        )
    return root / "sim" / "development"


def _load_frozen(path: Path | None) -> FrozenManifest | None:
    if path is None:
        return None
    try:
        return FrozenManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"cannot read the frozen manifest {path.name}"
        ) from exc


def validate(directory: Path) -> int:
    """Check a manifest folder: schema, source hashes, isolation rules and the frozen hash.

    Counts (16/12/12/40) are not enforced here because a folder holds one split; the full
    layout check is `validate_splits` with every split loaded.
    """
    from pa.evaluation.gold import DEVELOPMENT_EXPECTATIONS, GoldStore
    from pa.evaluation.splits import validate_splits

    manifests = load_manifest_file(directory / MANIFEST_FILE)
    golds: tuple[CaseGold, ...] = ()
    if (directory / DEVELOPMENT_EXPECTATIONS).is_file():
        golds = GoldStore.development(directory).all()
    problems = list(validate_splits(manifests, golds, enforce_totals=False))
    if not manifests:
        problems.append("the manifest file holds no cases")
    if not golds:
        # Hidden splits keep their gold with the custodian: absence is expected, not a defect.
        problems = [p for p in problems if not p.endswith("has no gold")]
    for manifest in manifests:
        chat_path = directory / SOURCES_DIR / f"{manifest.case_id}.json"
        try:
            check_case_sources(manifest, load_fixture(chat_path))
        except PaError as exc:
            problems.append(f"case {manifest.case_id}: {exc.failure.message}")
    _say(f"cases: {len(manifests)}")
    _say(f"content hash: {freeze(manifests, version='check').content_hash}")
    for problem in problems:
        _say(f"problem: {problem}")
    return 1 if problems else 0


def dev_report(
    workdir: Path,
    development_dir: Path | None = None,
    frozen: FrozenManifest | None = None,
) -> int:
    """Run the development cases under all five conditions with the abstaining control runner
    and print the table. A real runner plugs in through `run_matrix`; this is the control."""
    from pa.evaluation.gold import GoldStore
    from pa.evaluation.report import build_report, render_markdown
    from pa.evaluation.verifiers import verify_matrix

    directory = development_dir or _default_development_dir()
    manifests = load_manifest_file(directory / MANIFEST_FILE)
    golds = GoldStore.development(directory).all()
    chats = {
        m.case_id: load_fixture(directory / SOURCES_DIR / f"{m.case_id}.json") for m in manifests
    }
    result = run_matrix(
        manifests, CONDITIONS, abstaining_runner, workdir=workdir, chats=chats, frozen=frozen
    )
    verdicts = verify_matrix(manifests, golds, result.runs, CONDITIONS)
    report = build_report(verdicts, CONDITIONS, not_admitted=result.not_admitted, runs=result.runs)
    _say(render_markdown(report))
    return 0


def _build_parser(*, scoring: bool, prog: str | None = None) -> argparse.ArgumentParser:
    """The command line. The `run` command executes the assistant, so a process started with it
    gets a parser that registers only `run`: the scoring commands live in modules that import the
    gold store, the verifiers and the splits, and those never enter that process (plan 15.1)."""
    parser = argparse.ArgumentParser(prog=prog or os.environ.get(PROG_ENV) or PROG)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run", help="replay development cases through the real pipeline (no gold is read)"
    )
    add_run_arguments(run)
    run.set_defaults(handler=run_from_arguments)
    add_sut_commands(commands)  # freeze-sut: imports no gold, so `run` may carry it
    if not scoring:
        return parser
    check = commands.add_parser("validate", help="validate a manifest folder")
    check.add_argument("directory", type=Path)
    report = commands.add_parser("dev-report", help="run the development cases with the control")
    report.add_argument("workdir", type=Path)
    report.add_argument("--development-dir", type=Path, default=None)
    report.add_argument(
        "--frozen",
        type=Path,
        default=None,
        help="a FrozenManifest JSON file; the cases are verified against it before any run",
    )
    from pa.evaluation.freeze import add_freeze_commands
    from pa.evaluation.score import add_score_command
    from pa.evaluation.timelines import add_timeline_command

    add_freeze_commands(commands)  # validate-split, freeze, verify-freeze (D8.5a)
    add_score_command(commands)  # score (H6-a): the process that reads gold, never `run`
    add_timeline_command(commands)  # timeline (D8.2)
    return parser


def main(argv: Sequence[str] | None = None, *, prog: str | None = None) -> int:
    """Run one evaluation command. `prog` is the name a usage message shows."""
    words = list(sys.argv[1:] if argv is None else argv)
    args = _build_parser(scoring=words[:1] != ["run"], prog=prog).parse_args(words)
    try:
        handler = getattr(args, "handler", None)
        if handler is not None:
            return int(handler(args))
        if args.command == "validate":
            return validate(args.directory)
        return dev_report(args.workdir, args.development_dir, _load_frozen(args.frozen))
    except PaError as exc:
        _say(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
