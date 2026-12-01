"""The development evaluation families of AD-35 section 7 (D7.6e): the run side.

Six synthetic families, each run first without a workflow (the plain tool loop) and then with one
active (the nth run), over a scripted turn. This module reads `sim/action-workflows/manifest.json`
and writes what a runner observed to `runs.json`; it never reads `expected.json`, never scores and
never opens the network. `eval_score` is the other process: it holds the expected results and the
verdicts. A runner is anything that answers `Runner`: `ScriptedRunner` here (offline, from the
manifest), and the orchestrator's real-model runner on the GPU, which is not built in this slice.

The scripted numbers are fixtures that make the harness testable. They are not measurements, and
nothing may be quoted from them as evidence for AD-35 section 7.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from pa.core.results import ErrorCategory, PaError

SCHEMA = 1
FAMILY_IDS = (
    "find_message",
    "find_free_time",
    "move_event",
    "study_block_after_event",
    "create_task",
    "flight_offers",
)
DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "sim" / "action-workflows"
_NO_WORKFLOW = None


class Mode(StrEnum):
    FIRST = "first"  # no workflow: the plain tool loop
    NTH = "nth"  # the family's workflow is active


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Scripted(_Model):
    """What a scripted model does in one mode: the tools it calls and its cost."""

    tools: tuple[str, ...]
    model_calls: int = Field(ge=0)
    tokens: int = Field(ge=0)
    seconds: float = Field(ge=0)
    workflow: str | None = None
    drafts_admitted: int = Field(default=0, ge=0)
    drafts_rejected: int = Field(default=0, ge=0)


class Family(_Model):
    family_id: str
    request: str  # a synthetic owner request
    result: dict[str, str | int]  # the typed result the scripted turn ends with
    first: Scripted
    nth: Scripted


class Manifest(_Model):
    schema_version: int = Field(alias="schema")
    repeats: int = Field(ge=1, le=10)
    families: tuple[Family, ...]


class Observed(_Model):
    """One run, as it happened. Success is not decided here: the scorer compares `tools` and
    `result` with the expected ones."""

    family_id: str
    mode: Mode
    repeat: int = Field(ge=0)
    tools: tuple[str, ...]
    result: dict[str, str | int]
    model_calls: int = Field(ge=0)
    tokens: int = Field(ge=0)
    seconds: float = Field(ge=0)
    workflow: str | None = None
    drafts_admitted: int = Field(default=0, ge=0)
    drafts_rejected: int = Field(default=0, ge=0)


class Runner(Protocol):
    def play(self, family: Family, mode: Mode, repeat: int) -> Observed: ...


class ScriptedRunner:
    """Replays the manifest's own script: deterministic, offline, no model."""

    def play(self, family: Family, mode: Mode, repeat: int) -> Observed:
        script = family.first if mode is Mode.FIRST else family.nth
        return Observed(
            family_id=family.family_id,
            mode=mode,
            repeat=repeat,
            tools=script.tools,
            result=family.result,
            model_calls=script.model_calls,
            tokens=script.tokens,
            seconds=script.seconds,
            workflow=script.workflow,
            drafts_admitted=script.drafts_admitted,
            drafts_rejected=script.drafts_rejected,
        )


def load_manifest(root: Path = DEFAULT_ROOT) -> Manifest:
    try:
        manifest = Manifest.model_validate_json((root / "manifest.json").read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "the family manifest cannot be read") from exc
    ids = tuple(f.family_id for f in manifest.families)
    if (
        manifest.schema_version != SCHEMA
        or set(ids) != set(FAMILY_IDS)
        or len(ids) != len(FAMILY_IDS)
    ):
        raise PaError(ErrorCategory.INVALID_INPUT, "the manifest is not the six AD-35 families")
    return manifest


def run_families(
    runner: Runner, root: Path = DEFAULT_ROOT, families: Sequence[str] | None = None
) -> tuple[Observed, ...]:
    """Every family, first then nth, `repeats` times each, in manifest order."""
    manifest = load_manifest(root)
    wanted = set(families) if families is not None else None
    runs: list[Observed] = []
    for family in manifest.families:
        if wanted is not None and family.family_id not in wanted:
            continue
        for repeat in range(manifest.repeats):
            runs += [runner.play(family, mode, repeat) for mode in (Mode.FIRST, Mode.NTH)]
    return tuple(runs)


def write_runs(runs: Sequence[Observed], out: Path) -> None:
    body = {"schema": SCHEMA, "runs": [json.loads(r.model_dump_json()) for r in runs]}
    out.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
