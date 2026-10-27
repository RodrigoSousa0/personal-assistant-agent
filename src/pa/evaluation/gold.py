"""Gold custody (D8.3, D8.4; plan 15.1, 24.8, architecture H-17).

Gold lives outside every directory an agent, a runtime or a fixture can read. `GoldStore` refuses
to open a root that is inside the repository, a git work tree, the system temp folder that tests
and fixtures use, or a runtime data folder. The one exception is `GoldStore.development`, which
reads the development expectations that are visible to both partners by design.

Nothing here is imported by the harness. The harness hands a runner a `CaseManifest` and the
revealed events and no gold, so there is no code path from this module to a model request.
"""

from __future__ import annotations

import os
import random
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import ValidationError

from pa.core.results import ErrorCategory, PaError
from pa.evaluation.manifest import (
    CaseGold,
    Split,
    describe_validation_error,
    read_json_file,
)

DEVELOPMENT_EXPECTATIONS = "expected.json"


def find_repository_root(start: Path | None = None) -> Path | None:
    """Nearest parent of this package (or `start`) that holds `pyproject.toml` or `.git`; None
    when running from an installed wheel."""
    here = (start or Path(__file__)).resolve()
    for parent in (here, *here.parents):
        if (parent / "pyproject.toml").is_file() or (parent / ".git").exists():
            return parent
    return None


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _refusal(
    root: Path,
    repo_root: Path | None,
    temp_dirs: Sequence[Path],
    environ: Mapping[str, str],
) -> str | None:
    """Why `root` may not hold gold, or None when it may."""
    resolved = root.resolve()
    if repo_root is not None and _inside(resolved, repo_root.resolve()):
        return "inside the repository"
    if any(_inside(resolved, folder.resolve()) for folder in temp_dirs):
        return "inside the system temp folder"
    data_dir = environ.get("PA_DATA_DIR")
    if data_dir and _inside(resolved, Path(data_dir).resolve()):
        return "inside PA_DATA_DIR"
    local = environ.get("LOCALAPPDATA")
    if local and _inside(resolved, (Path(local) / "personal-assistant-agent").resolve()):
        return "inside the runtime data folder"
    # The marker walk comes last: the checks above name their reason deterministically.
    if any((ancestor / ".git").exists() for ancestor in (resolved, *resolved.parents)):
        return "inside a git work tree"
    return None


# Public name for the one custody rule, so the freeze tooling reuses it without importing a
# private symbol (additive; the function itself is unchanged).
root_refusal = _refusal


def _parse_gold_file(path: Path) -> list[CaseGold]:
    """A file holds one gold object, or `{"golds": [...]}`. Errors name fields, never values."""
    data = read_json_file(path)
    items = data["golds"] if isinstance(data, dict) and "golds" in data else [data]
    if not isinstance(items, list):
        raise PaError(ErrorCategory.INVALID_INPUT, f"{path.name}: golds must be a list")
    try:
        return [CaseGold.model_validate(item) for item in items]
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{path.name}: {describe_validation_error(exc)}"
        ) from exc


def _index(golds: Sequence[CaseGold]) -> dict[str, CaseGold]:
    indexed: dict[str, CaseGold] = {}
    for gold in golds:
        if gold.case_id in indexed:
            raise PaError(ErrorCategory.INVALID_INPUT, f"duplicate gold for {gold.case_id}")
        indexed[gold.case_id] = gold
    return indexed


class GoldStore:
    """Read-only gold for the evaluator process. Open it only from the custodian's session."""

    def __init__(
        self,
        root: Path,
        *,
        repo_root: Path | None = None,
        temp_dirs: Sequence[Path] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        reason = _refusal(
            root,
            find_repository_root() if repo_root is None else repo_root,
            [Path(tempfile.gettempdir())] if temp_dirs is None else temp_dirs,
            os.environ if environ is None else environ,
        )
        if reason is not None:
            raise PaError(ErrorCategory.PERMISSION_DENIED, f"gold root refused: {reason}")
        if not root.is_dir():
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gold root is not a folder")
        golds: list[CaseGold] = []
        for path in sorted(root.glob("*.json")):
            golds.extend(_parse_gold_file(path))
        if not golds:
            # An empty custodian folder must never read as "all cases have no expectations".
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "gold root holds no gold")
        self._golds = _index(golds)

    @classmethod
    def development(cls, sim_dir: Path) -> GoldStore:
        """Load the visible development expectations (`expected.json` under `sim/development`).
        The file must label itself `split: development`; any other label is refused, so hidden
        splits can never be read through the repository path."""
        path = sim_dir / DEVELOPMENT_EXPECTATIONS
        data = read_json_file(path)
        if not isinstance(data, dict) or data.get("split") != Split.DEVELOPMENT.value:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                f"{path.name} is not labelled as development expectations",
            )
        store = object.__new__(cls)
        golds = _parse_gold_file(path)
        if not golds:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, f"{path.name} holds no gold")
        store._golds = _index(golds)
        return store

    def get(self, case_id: str) -> CaseGold:
        try:
            return self._golds[case_id]
        except KeyError:
            raise PaError(ErrorCategory.INVALID_INPUT, f"no gold for case {case_id}") from None

    def all(self) -> tuple[CaseGold, ...]:
        return tuple(self._golds[case_id] for case_id in sorted(self._golds))


def permute_evaluator_tags(golds: Sequence[CaseGold], seed: int) -> tuple[CaseGold, ...]:
    """Label-permutation diagnostic (plan 15.1, 24.8): shuffle `skill_applicable` across the
    golds. A runner's captured inputs must be byte-identical before and after, because that
    tag never routes tools, selects a procedure or enters a model request. The result differs
    from the input whenever the tag is not constant, so the diagnostic cannot pass vacuously."""
    ordered = sorted(golds, key=lambda gold: gold.case_id)
    tags = [gold.skill_applicable for gold in ordered]
    shuffled = list(tags)
    random.Random(seed).shuffle(shuffled)  # noqa: S311  # reproducible diagnostic, not security
    if shuffled == tags and len(set(tags)) > 1:
        shuffled = shuffled[1:] + shuffled[:1]  # a rotation of a non-constant list differs
    return tuple(
        gold.model_copy(update={"skill_applicable": tag})
        for gold, tag in zip(ordered, shuffled, strict=True)
    )
