"""The system-under-test freeze (AD-30 section 8).

A freeze of the cases (`pa.evaluation.freeze`) pins what is asked; this one pins what answers: the
prompt texts of the five evaluation roles (triage, specialist, orchestrator, labeller, skill
author), the schemas of the tools the specialist may call, the retrieval configuration, the model
name and digest and the action-policy revision. `require_sut_freeze` refuses a run whose live
values differ, and `check_run` is what the evaluation entry point calls: without a freeze file
a development run only warns, and a promotion, pilot or final run is refused.

The chat agent is deliberately not in it: it has its own product evaluation, and a policy test
keeps every chat module out of `pa.evaluation`.

The record's `content_hash` is an unkeyed digest. It detects an accidental edit of the file (a
hash changed by hand, a field dropped) and nothing more: whoever can write the file can also
recompute it. The protection against a deliberate change is where the file lives (the custodian's
root for the hidden splits, version control for the development one), not the digest.

This module imports nothing from the gold store, so the `run` command (which executes the
assistant and must never have gold in its process, plan 15.1) can use it.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import Field, StrictBool, StrictInt, ValidationError, model_validator

from pa.core.canonical import content_hash, payload_hash
from pa.core.models import Sha256
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.local_only import require_local_provider_value
from pa.evaluation.manifest import (
    EvalModel,
    Identifier,
    Split,
    describe_validation_error,
    read_json_file,
)
from pa.ops.config import ModelProvider


def _hash_or_fail(what: str, value: object) -> str:
    try:
        return payload_hash(value)
    except TypeError as exc:  # a float or other value with no canonical form
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{what} has a value that cannot be hashed"
        ) from exc


# The modules whose source holds retrieval behaviour that no setting names (review B, M6): the
# trigger-only AND fallback and the exclusion of the trigger (D4.4), the cold embedding timeout and
# the dense lane (D4.4), the fusion constants, the context builder's selection and the
# shown-source filter of the specialist's result (D4.4r). Their source is hashed whole, so any
# edit is a new freeze; a formatting-only edit costs a re-freeze, which is the cheap side.
RETRIEVAL_SOURCES = (
    "pa.memory.retrieval",
    "pa.memory.dense",
    "pa.memory.fusion",
    "pa.agents.context_builder",
    "pa.agents.runtime",
)
EMBEDDER_UNRECORDED = "unrecorded"


def retrieval_source_hash() -> str:
    """One hash over the source text of `RETRIEVAL_SOURCES`, found without importing them (the
    evaluation process keeps its import closure small)."""
    parts: dict[str, str] = {}
    for name in RETRIEVAL_SOURCES:
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            raise PaError(ErrorCategory.INVALID_INPUT, f"cannot find the source of {name}")
        parts[name] = content_hash(Path(spec.origin).read_text(encoding="utf-8"))
    return payload_hash(parts)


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
    model_provider: ModelProvider | None = None,
) -> SutFreeze:
    """Hash the live (or about-to-be-frozen) system under test into a record.

    `prompts` maps each of the five evaluation roles to its prompt text; a missing or extra role
    is refused. `tool_schemas` maps a tool name to its JSON schema. `retrieval` holds the
    retrieval configuration as strings, integers and booleans (a float has no canonical form: write
    it as text). The same function builds the frozen record and the live one, so the two can only
    differ because the system did.

    Only the local model can be frozen: a hosted one has no digest and can change behind the same
    ID. A caller that holds settings passes their `model_provider` and a hosted one is refused
    (AD-34 section 5). None means the caller has no provider; nothing here reads the
    environment, so the record depends only on its arguments."""
    _refuse_hosted(model_provider)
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
    if (
        require_model_digest
        and frozen.retrieval.get("profile") == "hybrid"
        and frozen.retrieval.get("embedder_digest", EMBEDDER_UNRECORDED) == EMBEDDER_UNRECORDED
    ):
        problems.append("the embedder digest is not recorded in the freeze (fill it on the laptop)")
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
    frozen: SutFreeze,
    live: SutFreeze,
    *,
    require_model_digest: bool = True,
    model_provider: ModelProvider | None = None,
) -> None:
    """Refuse the run (`invalid_input`) unless the live system under test is the frozen one;
    `permission_denied` when the provider is hosted."""
    _refuse_hosted(model_provider)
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


# --- The live system -----------------------------------------------------------------------------


def live_sut_freeze(
    *,
    model_name: str,
    model_digest: str | None,
    retrieval_profile: str,
    embedder_model: str | None = None,
    embedder_digest: str | None = None,
    embed_cold_timeout_s: float | None = None,
    embed_query_timeout_s: float | None = None,
    dense_min_cosine: float | None = None,
    model_provider: ModelProvider | None = None,
) -> SutFreeze:
    """The system under test as this checkout would run it: the real prompt texts and tool
    descriptors, the retrieval profile the runner uses, the model it was told to use and the
    current action-policy revision. `model_digest` comes from the laptop (the Ollama model's
    digest); this machine has no model to ask. The same goes for `embedder_digest`.

    The retrieval entry holds the profile, the settings D4.4 tuned (cold and warm embedding
    timeouts, the dense floor), the embedder's name and digest and the hash of the retrieval
    source. A setting left out is the product default, which is what a pinned evaluation run uses
    (`pinned_settings` reads no `.env`)."""
    from pa.actions.policy import POLICY_REVISION
    from pa.agents.runtime import _ORCHESTRATOR, specialist_instructions  # pyright: ignore[reportPrivateUsage]  # the live text is the only honest source
    from pa.ingest.triage_prompt import SYSTEM_PROMPT
    from pa.mcp_servers.context import DESCRIPTIONS, _descriptor  # pyright: ignore[reportPrivateUsage]  # the pinned descriptors are the live schemas
    from pa.skills.learning import INSTRUCTIONS as SKILL_AUTHOR
    from pa.workflows.distill import INSTRUCTIONS as LABELLER

    tools = ("current_context", "schedule_candidates", "calendar_busy")
    # The specialist's text depends on the tools a handoff offers; every combination is hashed.
    specialist = "\n".join(
        specialist_instructions(offered)
        for offered in ((), ("calendar_busy",), ("schedule_candidates",), tools)
    )
    return build_sut_freeze(
        prompts={
            "triage": SYSTEM_PROMPT,
            "specialist": specialist,
            "orchestrator": _ORCHESTRATOR,
            "labeller": LABELLER,
            "skill_author": SKILL_AUTHOR,
        },
        tool_schemas={name: _descriptor(name) for name in sorted(DESCRIPTIONS)},
        retrieval={
            "profile": retrieval_profile,
            "embedder_model": embedder_model or _default("embedding_model"),
            "embedder_digest": embedder_digest or EMBEDDER_UNRECORDED,
            # Floats have no canonical form: written as text.
            "embed_cold_timeout_s": str(embed_cold_timeout_s or _default("embed_cold_timeout_s")),
            "embed_query_timeout_s": str(
                embed_query_timeout_s or _default("embed_query_timeout_s")
            ),
            "dense_min_cosine": str(
                dense_min_cosine if dense_min_cosine is not None else _default("dense_min_cosine")
            ),
            "retrieval_source": retrieval_source_hash(),
        },
        model_name=model_name,
        model_digest=model_digest,
        policy_revision=POLICY_REVISION,
        model_provider=model_provider,
    )


def _refuse_hosted(provider: ModelProvider | None) -> None:
    if provider is not None:
        require_local_provider_value(provider)


def _default(field: str) -> Any:
    from pa.ops.config import Settings

    return Settings.model_fields[field].default


# --- The check a run makes ---------------------------------------------------------------------


def check_run(
    splits: Collection[Split],
    freeze_path: Path | None,
    live: SutFreeze,
    *,
    say: Callable[[str], None],
    model_provider: ModelProvider | None = None,
) -> None:
    """Hold a run against its system-under-test freeze.

    A run that touches the promotion, pilot or final split needs the file and a live system that
    matches it, else `invalid_input`. A development-only run is not stopped: it says there is no
    file, or what differs, and goes on. Either way the digest in the file is required, because a
    freeze without the model it was made with pins half a system."""
    _refuse_hosted(model_provider)
    hidden = sorted(split.value for split in splits if split is not Split.DEVELOPMENT)
    if freeze_path is None:
        message = "no system-under-test freeze file was given (--sut-freeze)"
        if hidden:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                f"{message}; a {'/'.join(hidden)} run is refused without one",
            )
        say(f"warning: {message}; this development run is not pinned to a frozen system")
        return
    frozen = read_sut_freeze(freeze_path)
    if hidden:
        require_sut_freeze(frozen, live)
        return
    problems = sut_problems(frozen, live)
    for problem in problems:
        say(f"warning: {problem}")


# --- Command line --------------------------------------------------------------------------------


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _write_command(args: argparse.Namespace) -> int:
    live = live_sut_freeze(
        model_name=args.model,
        model_digest=args.model_digest,
        retrieval_profile=args.retrieval_profile,
        embedder_model=args.embedder_model,
        embedder_digest=args.embedder_digest,
    )
    out: Path = args.out
    write_sut_freeze(out, live)
    _say(f"wrote {out.name}: policy revision {live.policy_revision}, {live.content_hash}")
    if live.model_digest is None:
        _say("warning: no --model-digest: fill it on the laptop; real runs refuse without it")
    return 0


def add_sut_commands(commands: Any) -> None:
    """Register `freeze-sut` on the evaluation command line."""
    parser = commands.add_parser(
        "freeze-sut", help="write the system-under-test freeze of this checkout"
    )
    parser.add_argument("--out", type=Path, default=Path(SUT_FREEZE_FILE))
    parser.add_argument("--model", default="pa-qwen3.5-4b:8k")
    parser.add_argument("--model-digest", default=None, help="the Ollama model digest (laptop)")
    parser.add_argument("--retrieval-profile", default="lexical")
    parser.add_argument("--embedder-model", default=None, help="default: the product's")
    parser.add_argument("--embedder-digest", default=None, help="the embedder digest (laptop)")
    parser.set_defaults(handler=_write_command)
