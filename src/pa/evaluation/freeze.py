"""Freeze families with per-family content hashes and explicit versions (D8.5).

A freeze is a small JSON file next to the material it describes. It records, for every family,
three hashes (the public manifest, the source fixture and the evaluator-side gold) and an integer
version. Re-freezing refuses to overwrite a changed family unless the caller names it in `bump`,
and `verify_freeze` refuses material that no longer matches the file, so a family cannot change
silently between the day it was reviewed and the day it is run (plan 15.1: "freeze actual
assignments before the relevant runs").

The same code serves two places:

* the repository's development split (`sim/development`), which both partners and coding agents
  may read, and
* the custodian's root for promotion, pilot and final material, which must sit outside the
  repository, a git work tree, the system temp folder and every runtime data folder. The root
  rule is the gold-custody rule (`pa.evaluation.gold`), reused rather than copied.

Only hashes leave the custodian root: a freeze file holds no case text, no gold and no ID of a
hidden case beyond the family and case identifiers the manifests already expose.

A second record, the system-under-test freeze (`SutFreeze`, AD-30 section 8), freezes the other
half of a run: the five evaluation roles' prompt texts (triage, specialist, orchestrator,
labeller, skill author), the schemas of the tools they may call, the retrieval configuration, the
model name and digest, and the action-policy revision. `require_sut_freeze` refuses a run whose
live values differ from it. The chat agent is deliberately not in it: it has its own product
evaluation, and a test (`tests/policy/test_evaluation_boundary.py`) keeps every chat module out of
`pa.evaluation`, so the frozen conditions cannot start depending on it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import Field, StrictBool, StrictInt, ValidationError, model_validator

from pa.connectors.fixture_chat import load_fixture
from pa.core.canonical import content_hash, payload_hash
from pa.core.models import Sha256
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.gold import (
    DEVELOPMENT_EXPECTATIONS,
    GoldStore,
    find_repository_root,
    root_refusal,  # the one custody rule, reused so the root checks cannot drift apart
)
from pa.evaluation.harness import check_case_sources
from pa.evaluation.manifest import (
    CaseGold,
    CaseManifest,
    EvalModel,
    Identifier,
    Split,
    describe_validation_error,
    load_manifest_file,
    read_json_file,
)
from pa.evaluation.splits import namespace_problems, validate_split

FREEZE_FILE = "freeze.json"
MANIFESTS_FILE = "manifests.json"
SOURCES_DIR = "sources"
GOLD_DIR = "gold"
FREEZE_SCHEMA = 1


# --- Roots -------------------------------------------------------------------------------------


def check_custodian_root(
    split: Split,
    root: Path,
    *,
    repo_root: Path | None = None,
    temp_dirs: Sequence[Path] | None = None,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Refuse a root for hidden material that an agent, a runtime or a fixture can read.

    The development split is visible by design, so any root is fine for it. Every other split
    uses the gold-custody refusals: inside the repository, a git work tree, the system temp
    folder, `PA_DATA_DIR` or the runtime data folder.
    """
    if split is Split.DEVELOPMENT:
        return
    reason = root_refusal(
        root,
        find_repository_root() if repo_root is None else repo_root,
        [Path(tempfile.gettempdir())] if temp_dirs is None else temp_dirs,
        os.environ if environ is None else environ,
    )
    if reason is not None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, f"custodian root refused: {reason}")


def check_output_root(split: Split, root: Path) -> None:
    """The same rule for a folder the timeline generator writes into, with default detection."""
    check_custodian_root(split, root)


# --- Material ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class SplitMaterial:
    """One split as it sits on disk: public manifests, their source fixtures and the gold."""

    split: Split
    root: Path
    manifests: tuple[CaseManifest, ...]
    sources: Mapping[str, Any]  # case_id -> parsed fixture JSON
    golds: tuple[CaseGold, ...]


def load_split(
    split: Split,
    root: Path,
    *,
    repo_root: Path | None = None,
    temp_dirs: Sequence[Path] | None = None,
    environ: Mapping[str, str] | None = None,
) -> SplitMaterial:
    """Read a split from `root`. Hidden splits keep gold in `<root>/gold/`; development keeps it
    in `<root>/expected.json` (labelled `split: development`, read through the visible path)."""
    check_custodian_root(split, root, repo_root=repo_root, temp_dirs=temp_dirs, environ=environ)
    envelope = read_json_file(root / MANIFESTS_FILE)
    if not isinstance(envelope, dict) or envelope.get("split") != split.value:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{MANIFESTS_FILE} is not labelled {split.value}"
        )
    manifests = load_manifest_file(root / MANIFESTS_FILE)
    sources = {
        m.case_id: read_json_file(root / SOURCES_DIR / f"{m.case_id}.json") for m in manifests
    }
    if split is Split.DEVELOPMENT:
        golds = GoldStore.development(root).all()
    else:
        golds = GoldStore(
            root / GOLD_DIR, repo_root=repo_root, temp_dirs=temp_dirs, environ=environ
        ).all()
    return SplitMaterial(split, root, manifests, sources, golds)


def _source_identities(case_id: str, source: Any) -> list[tuple[str, str]]:
    """Every identity a source fixture names, labelled for the namespace check."""
    if not isinstance(source, dict):
        return [(f"source of {case_id}", "")]
    found: list[tuple[str, str]] = []
    channel = source.get("owner_channel") or {}
    for label, value in (
        ("connection_id", source.get("connection_id")),
        ("owner_handle", channel.get("owner_handle")),
        ("control_chat_id", channel.get("control_chat_id")),
    ):
        found.append((f"{case_id} {label}", str(value)))
    for chat in source.get("chats", []):
        found.append((f"{case_id} chat_id", str(chat.get("chat_id"))))
        for message in chat.get("messages", []):
            found.append(
                (f"{case_id} provider_message_id", str(message.get("provider_message_id")))
            )
            found.append((f"{case_id} sender_handle", str(message.get("sender_handle"))))
    return found


def validate_material(material: SplitMaterial) -> tuple[str, ...]:
    """Everything that must hold before a split may be frozen: schema (already loaded), the
    split's totals, class mix and per-workflow shape, isolation rules, source hashes and that
    every identity in every source belongs to this split's namespace."""
    problems = list(validate_split(material.split, material.manifests, material.golds))
    for manifest in material.manifests:
        path = material.root / SOURCES_DIR / f"{manifest.case_id}.json"
        try:
            check_case_sources(manifest, load_fixture(path))
        except PaError as exc:
            problems.append(f"case {manifest.case_id}: {exc.failure.message}")
        problems.extend(
            namespace_problems(
                material.split,
                _source_identities(manifest.case_id, material.sources[manifest.case_id]),
            )
        )
    # Collapse repeats (one line per distinct problem) so a long fixture stays readable.
    return tuple(dict.fromkeys(problems))


# --- Freeze records ----------------------------------------------------------------------------


class FamilyFreeze(EvalModel):
    family_id: Identifier
    case_id: Identifier
    version: Annotated[int, Field(ge=1)]
    manifest_hash: Sha256
    sources_hash: Sha256
    gold_hash: Sha256
    content_hash: Sha256


class SplitFreeze(EvalModel):
    schema_version: Annotated[int, Field(ge=1)] = FREEZE_SCHEMA
    split: Split
    version: Annotated[int, Field(ge=1)]
    families: tuple[FamilyFreeze, ...]
    content_hash: Sha256


def _hash_or_fail(what: str, value: object) -> str:
    try:
        return payload_hash(value)
    except TypeError as exc:  # a float or other value with no canonical form
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{what} has a value that cannot be hashed"
        ) from exc


def _current(material: SplitMaterial) -> dict[str, FamilyFreeze]:
    gold_by_id = {g.case_id: g for g in material.golds}
    families: dict[str, FamilyFreeze] = {}
    for manifest in material.manifests:
        gold = gold_by_id.get(manifest.case_id)
        if gold is None:
            raise PaError(ErrorCategory.INVALID_INPUT, f"case {manifest.case_id} has no gold")
        manifest_hash = payload_hash(manifest.model_dump(mode="python"))
        sources_hash = _hash_or_fail(
            f"source of {manifest.case_id}", material.sources[manifest.case_id]
        )
        gold_hash = payload_hash(gold.model_dump(mode="python"))
        families[manifest.family_id] = FamilyFreeze(
            family_id=manifest.family_id,
            case_id=manifest.case_id,
            version=1,
            manifest_hash=manifest_hash,
            sources_hash=sources_hash,
            gold_hash=gold_hash,
            content_hash=payload_hash([manifest_hash, sources_hash, gold_hash]),
        )
    return families


def _seal(split: Split, version: int, families: Sequence[FamilyFreeze]) -> SplitFreeze:
    ordered = tuple(sorted(families, key=lambda f: f.family_id))
    digest = payload_hash(
        {
            "schema_version": FREEZE_SCHEMA,
            "split": split.value,
            "version": version,
            "families": [f.model_dump(mode="json") for f in ordered],
        }
    )
    return SplitFreeze(split=split, version=version, families=ordered, content_hash=digest)


def build_freeze(
    material: SplitMaterial,
    previous: SplitFreeze | None = None,
    bump: Collection[str] = (),
) -> SplitFreeze:
    """Freeze `material`. A changed family keeps its old version unless it is named in `bump`;
    an unnamed change is refused, so a silent edit can never be frozen over. Adding a family
    starts it at version 1; removing one is refused (a frozen family is not deleted)."""
    problems = validate_material(material)
    if problems:
        shown = "; ".join(problems[:8])
        more = f" (+{len(problems) - 8} more)" if len(problems) > 8 else ""
        raise PaError(ErrorCategory.INVALID_INPUT, f"split is not valid: {shown}{more}")
    current = _current(material)
    unknown = sorted(set(bump) - set(current))
    if unknown:
        raise PaError(ErrorCategory.INVALID_INPUT, f"cannot bump unknown families: {unknown}")
    if previous is None:
        if bump:
            raise PaError(ErrorCategory.INVALID_INPUT, "nothing is frozen yet, so nothing to bump")
        return _seal(material.split, 1, list(current.values()))
    if previous.split is not material.split:
        raise PaError(ErrorCategory.INVALID_INPUT, "the existing freeze is for another split")
    if _seal(previous.split, previous.version, previous.families) != previous:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "the existing freeze was edited: it is not built upon"
        )
    frozen = {f.family_id: f for f in previous.families}
    removed = sorted(set(frozen) - set(current))
    if removed:
        raise PaError(ErrorCategory.INVALID_INPUT, f"frozen families were removed: {removed}")
    silent: list[str] = []
    pointless: list[str] = []
    result: list[FamilyFreeze] = []
    for family_id, now in sorted(current.items()):
        before = frozen.get(family_id)
        if before is None:
            result.append(now)
        elif before.content_hash == now.content_hash:
            if family_id in bump:
                pointless.append(family_id)
            result.append(before)
        elif family_id in bump:
            result.append(now.model_copy(update={"version": before.version + 1}))
        else:
            silent.append(family_id)
            result.append(before)
    if silent:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"families changed since freeze version {previous.version} without a version bump: "
            f"{silent}; name them in --bump to accept the change",
        )
    if pointless:
        raise PaError(ErrorCategory.INVALID_INPUT, f"no change to bump in families: {pointless}")
    unchanged = {f.family_id: f for f in previous.families} == {f.family_id: f for f in result}
    return _seal(material.split, previous.version if unchanged else previous.version + 1, result)


def verify_freeze(material: SplitMaterial, frozen: SplitFreeze) -> tuple[str, ...]:
    """Problems between the material on disk and a freeze file; empty means they agree.

    Names the families and which of the three parts differ, never the content itself.
    """
    problems: list[str] = []
    if frozen.split is not material.split:
        return (f"the freeze file is for {frozen.split.value}, not {material.split.value}",)
    if _seal(frozen.split, frozen.version, frozen.families) != frozen:
        problems.append("the freeze file was edited: its own hash does not match its families")
    current = _current(material)
    recorded = {f.family_id: f for f in frozen.families}
    for family_id in sorted(set(recorded) - set(current)):
        problems.append(f"family {family_id} is frozen but missing from the material")
    for family_id in sorted(set(current) - set(recorded)):
        problems.append(f"family {family_id} is not in the freeze (version {frozen.version})")
    for family_id in sorted(set(current) & set(recorded)):
        now, before = current[family_id], recorded[family_id]
        if now.content_hash == before.content_hash and now.case_id == before.case_id:
            continue
        parts = [
            name
            for name, a, b in (
                ("manifest", now.manifest_hash, before.manifest_hash),
                ("sources", now.sources_hash, before.sources_hash),
                ("gold", now.gold_hash, before.gold_hash),
            )
            if a != b
        ]
        problems.append(
            f"family {family_id} changed since version {before.version} ({', '.join(parts)}); "
            "freeze again with --bump to accept it"
        )
    return tuple(problems)


# --- The system under test ----------------------------------------------------------------------

SUT_FREEZE_FILE = "sut_freeze.json"
SUT_FREEZE_SCHEMA = 1
# The roles the evaluated conditions (B0 to B3, C0) run. Exactly these: a chat role in the record
# would tie the frozen conditions to a product that changes weekly.
EVALUATION_ROLES = ("triage", "specialist", "orchestrator", "labeller", "skill_author")
RetrievalValue = str | StrictInt | StrictBool | None


def prompt_text_hash(text: str) -> str:
    """Hash of a role's prompt text exactly as shipped: no trimming, no normalisation, so any edit
    (a word, a space, a line ending) changes it."""
    return content_hash(text)


def tool_schema_hash(schema: object) -> str:
    """Hash of one tool's JSON schema in canonical form (key order does not matter)."""
    return _hash_or_fail("a tool schema", schema)


class SutFreeze(EvalModel):
    """Everything about the system under test that a run must not change silently."""

    schema_version: Annotated[int, Field(ge=1)] = SUT_FREEZE_SCHEMA
    policy_revision: Annotated[int, Field(ge=1)]
    model_name: Annotated[str, Field(min_length=1, max_length=128)]
    # The model's digest, filled on the laptop where the model runs. None means "not recorded
    # yet"; `require_sut_freeze` refuses a real run against a record that has none.
    model_digest: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    prompt_hashes: dict[Identifier, Sha256]
    tool_schema_hashes: dict[Identifier, Sha256]
    retrieval: dict[Identifier, RetrievalValue]
    content_hash: Sha256

    @model_validator(mode="after")
    def _evaluation_roles_only(self) -> Self:
        if set(self.prompt_hashes) != set(EVALUATION_ROLES):
            raise ValueError(f"prompt hashes are for exactly {', '.join(EVALUATION_ROLES)}")
        return self


def _seal_sut(record: Mapping[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "content_hash"}
    return _hash_or_fail("the system-under-test record", body)


def build_sut_freeze(
    *,
    prompts: Mapping[str, str],
    tool_schemas: Mapping[str, object],
    retrieval: Mapping[str, RetrievalValue],
    model_name: str,
    policy_revision: int,
    model_digest: str | None = None,
) -> SutFreeze:
    """Hash the live (or about-to-be-frozen) system under test into a record.

    `prompts` maps each of the five evaluation roles to its prompt text; a missing or extra role
    is refused. `tool_schemas` maps a tool name to its JSON schema. `retrieval` holds the
    retrieval configuration as strings, integers and booleans (a float has no canonical form: write
    it as text). The same function builds the frozen record and the live one, so the two can only
    differ because the system did."""
    if set(prompts) != set(EVALUATION_ROLES):
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"prompts are needed for exactly these roles: {', '.join(EVALUATION_ROLES)}",
        )
    fields: dict[str, Any] = {
        "schema_version": SUT_FREEZE_SCHEMA,
        "policy_revision": policy_revision,
        "model_name": model_name,
        "model_digest": model_digest,
        "prompt_hashes": {role: prompt_text_hash(text) for role, text in prompts.items()},
        "tool_schema_hashes": {
            name: tool_schema_hash(schema) for name, schema in tool_schemas.items()
        },
        "retrieval": dict(retrieval),
    }
    try:
        return SutFreeze(**fields, content_hash=_seal_sut(fields))
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"system-under-test record: {describe_validation_error(exc)}",
        ) from exc


def sut_problems(
    frozen: SutFreeze, live: SutFreeze, *, require_model_digest: bool = True
) -> tuple[str, ...]:
    """Why a run with `live` may not go ahead against `frozen`; empty means they agree.

    Names what differs (a role, a tool, a setting), never the text behind it."""
    problems: list[str] = []
    if _seal_sut(frozen.model_dump(mode="python")) != frozen.content_hash:
        problems.append("the system-under-test file was edited: its own hash does not match")
    if frozen.schema_version != live.schema_version:
        problems.append("the system-under-test record has another schema version")
    for role in EVALUATION_ROLES:
        if frozen.prompt_hashes.get(role) != live.prompt_hashes.get(role):
            problems.append(f"the prompt of the {role} role changed since the freeze")
    problems.extend(_diff("tool schema", frozen.tool_schema_hashes, live.tool_schema_hashes))
    problems.extend(_diff("retrieval setting", frozen.retrieval, live.retrieval))
    if frozen.model_name != live.model_name:
        problems.append("the model name changed since the freeze")
    if require_model_digest and frozen.model_digest is None:
        problems.append("the model digest is not recorded in the freeze (fill it on the laptop)")
    elif frozen.model_digest is not None and frozen.model_digest != live.model_digest:
        problems.append("the model digest changed since the freeze")
    if frozen.policy_revision != live.policy_revision:
        problems.append(
            f"the action policy revision is {live.policy_revision}, "
            f"frozen at {frozen.policy_revision}"
        )
    return tuple(problems)


def _diff(what: str, frozen: Mapping[str, object], live: Mapping[str, object]) -> list[str]:
    found = [
        f"the {what} {name!r} is not in the freeze" for name in sorted(set(live) - set(frozen))
    ]
    found += [
        f"the {what} {name!r} is frozen but missing now" for name in sorted(set(frozen) - set(live))
    ]
    found += [
        f"the {what} {name!r} changed since the freeze"
        for name in sorted(set(frozen) & set(live))
        if frozen[name] != live[name]
    ]
    return found


def require_sut_freeze(
    frozen: SutFreeze, live: SutFreeze, *, require_model_digest: bool = True
) -> None:
    """Refuse the run (`invalid_input`) unless the live system under test is the frozen one."""
    problems = sut_problems(frozen, live, require_model_digest=require_model_digest)
    if problems:
        shown = "; ".join(problems[:8])
        more = f" (+{len(problems) - 8} more)" if len(problems) > 8 else ""
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"the system under test is not the frozen one: {shown}{more}",
        )


def sut_freeze_bytes(freeze: SutFreeze) -> bytes:
    return (
        json.dumps(freeze.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False)
        + "\n"
    ).encode("utf-8")


def read_sut_freeze(path: Path) -> SutFreeze:
    data = read_json_file(path)
    try:
        return SutFreeze.model_validate(data)
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{path.name}: {describe_validation_error(exc)}"
        ) from exc


def write_sut_freeze(path: Path, freeze: SutFreeze) -> None:
    path.write_bytes(sut_freeze_bytes(freeze))


# --- Files -------------------------------------------------------------------------------------


def freeze_bytes(freeze: SplitFreeze) -> bytes:
    return (
        json.dumps(freeze.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False)
        + "\n"
    ).encode("utf-8")


def read_freeze(path: Path) -> SplitFreeze:
    data = read_json_file(path)
    try:
        return SplitFreeze.model_validate(data)
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{path.name}: {describe_validation_error(exc)}"
        ) from exc


def write_freeze(path: Path, freeze: SplitFreeze) -> None:
    path.write_bytes(freeze_bytes(freeze))


# --- Command line ------------------------------------------------------------------------------


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _root(args: argparse.Namespace, split: Split) -> Path:
    if args.root is not None:
        return Path(args.root)
    if split is not Split.DEVELOPMENT:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"--root is required for {split.value}: the custodian root"
        )
    repo = find_repository_root()
    if repo is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "repository root not found: pass --root")
    return repo / "sim" / "development"


def _validate_command(args: argparse.Namespace) -> int:
    split = Split(args.split)
    material = load_split(split, _root(args, split))
    problems = validate_material(material)
    _say(f"split: {split.value}")
    _say(f"cases: {len(material.manifests)}")
    for problem in problems:
        _say(f"problem: {problem}")
    return 1 if problems else 0


def _freeze_command(args: argparse.Namespace) -> int:
    split = Split(args.split)
    root = _root(args, split)
    material = load_split(split, root)
    out = Path(args.out) if args.out else root / FREEZE_FILE
    # The freeze file is written wherever --out says, so that folder obeys the custodian rule too.
    check_output_root(split, out.parent)
    previous = read_freeze(out) if out.is_file() else None
    frozen = build_freeze(material, previous, args.bump)
    write_freeze(out, frozen)
    _say(
        f"frozen {split.value} version {frozen.version}: {len(frozen.families)} families, "
        f"{frozen.content_hash}"
    )
    return 0


def _verify_command(args: argparse.Namespace) -> int:
    split = Split(args.split)
    root = _root(args, split)
    material = load_split(split, root)
    frozen = read_freeze(Path(args.frozen) if args.frozen else root / FREEZE_FILE)
    problems = [*validate_material(material), *verify_freeze(material, frozen)]
    _say(f"split: {split.value}")
    _say(f"freeze version: {frozen.version}")
    _say(f"families: {len(frozen.families)}")
    for problem in problems:
        _say(f"problem: {problem}")
    return 1 if problems else 0


def add_freeze_commands(commands: Any) -> None:
    """Register `validate-split`, `freeze` and `verify-freeze` on the evaluation CLI."""
    splits = [s.value for s in Split]
    for name, help_text, handler in (
        ("validate-split", "validate one split's material", _validate_command),
        ("freeze", "write per-family content hashes and versions", _freeze_command),
        ("verify-freeze", "check material against its freeze file", _verify_command),
    ):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("--split", choices=splits, required=True)
        parser.add_argument(
            "--root",
            type=Path,
            default=None,
            help="split folder (custodian root, outside the repo)",
        )
        if name == "freeze":
            parser.add_argument("--out", type=Path, default=None)
            parser.add_argument(
                "--bump", action="append", default=[], help="accept a change to this family"
            )
        if name == "verify-freeze":
            parser.add_argument("--frozen", type=Path, default=None)
        parser.set_defaults(handler=handler)


__all__ = [
    "DEVELOPMENT_EXPECTATIONS",
    "EVALUATION_ROLES",
    "FREEZE_FILE",
    "SUT_FREEZE_FILE",
    "FamilyFreeze",
    "SplitFreeze",
    "SplitMaterial",
    "SutFreeze",
    "add_freeze_commands",
    "build_freeze",
    "build_sut_freeze",
    "check_custodian_root",
    "check_output_root",
    "freeze_bytes",
    "load_split",
    "prompt_text_hash",
    "read_freeze",
    "read_sut_freeze",
    "require_sut_freeze",
    "sut_freeze_bytes",
    "sut_problems",
    "tool_schema_hash",
    "validate_material",
    "verify_freeze",
    "write_freeze",
    "write_sut_freeze",
]
