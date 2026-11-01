"""The built-in chat skills and the owner's commands to turn them on and off (D4.15, AD-28).

A chat skill teaches the model how to fill the slots of one tool. The tools are code
(`pa.agents.chat_slots`); a skill is a SKILL.md in the strict subset that ships with John AI
(`pa/skills/builtin/<name>/SKILL.md`). Nothing here lets a skill add or grant anything:

- the tie from a skill to its tool is its **name**, looked up in the closed list in code. A file
  whose name is not in the list is refused when it is read, and a stored skill whose name is not
  in it is never offered (`ChatSkills.refuse_unregistered`, `catalog` in the channel layer);
- an effect tool's skill names its capability in `required_capabilities`, so the registry treats it
  as action-bearing: it activates only on the owner's own command from their own channel
  (a typed `OwnerConsent`, plan 3.6), and the model can never switch a skill on (H-3);
- each version is stored once, hash-pinned, validated by `validate_builtin` (no model call) and
  switched on by `ChatSkills.enable`, which is the owner's `/skills enable <name>`. A newer shipped
  version is never switched on for them: they run `/skills enable <name>` again.

`/skills`, `/skills enable <name>` and `/skills disable <name>` are the same command in the
Telegram chat and in the John AI CLI; `ChatSkillCommands.handle` is the one implementation.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path

from pa.agents.chat_slots import (
    CHAT_SKILL_FAMILY,
    CHAT_TOOLS,
    ChatTool,
    slot_fields,
    tool_for_skill,
)
from pa.core.canonical import payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import new_id
from pa.core.models import (
    PreconditionField,
    SkillManifest,
    SkillOrigin,
    SkillPersonalization,
    SkillPrecondition,
    SkillProvenance,
    SkillVersion,
    SkillVersionState,
    TrustedContext,
    ValidationCaseResult,
    ValidationReport,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.skills.registry import LearningMode, SkillRegistry, issue_owner_consent
from pa.skills.skillmd import ParsedSkill, SkillFormatError, body_problems, parse_skill_md

SUITE_ID = "builtin-chat"
# The read tools: they answer from the owner's own data and change nothing, so they are on from
# the start (D4.16) and the owner can still switch each off. A tool that writes a task or changes
# the calendar is never in this list; `enable_defaults` checks that again before it acts.
DEFAULT_ON = ("agenda-lookup", "task-list")
# The slot prompt carries the whole body, so a built-in body stays small enough to fit it.
MAX_BUILTIN_BODY_BYTES = 4_096
_ADDRESS = re.compile(r"\S+@\S+\.\S+|\b[a-z][a-z0-9+.-]*://", re.IGNORECASE)


class SkillsAction(StrEnum):
    LIST = "list"
    ENABLE = "enable"
    DISABLE = "disable"


@dataclass(frozen=True, slots=True)
class BuiltinSkill:
    """A shipped skill file, parsed, with the tool its name is tied to."""

    tool: ChatTool
    parsed: ParsedSkill

    @property
    def name(self) -> str:
        return self.parsed.name

    @property
    def version(self) -> str:
        return self.parsed.version


def builtin_from_bytes(data: bytes) -> BuiltinSkill:
    """Read one SKILL.md with the strict reader and tie it to its tool by name.

    Refused (`invalid_input`): a file the strict reader refuses, a name that is no tool of the
    closed list, or a family other than `chat-tools`. A skill file can name only what code
    already has."""
    try:
        parsed = parse_skill_md(data)
    except SkillFormatError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"chat skill refused: {exc}") from exc
    tool = tool_for_skill(parsed.name)
    if tool is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "chat skill refused: no tool has that name")
    if parsed.family != CHAT_SKILL_FAMILY:
        raise PaError(ErrorCategory.INVALID_INPUT, "chat skill refused: wrong family")
    if len(parsed.body.encode("utf-8")) > MAX_BUILTIN_BODY_BYTES:
        raise PaError(ErrorCategory.INVALID_INPUT, "chat skill refused: the body is too long")
    return BuiltinSkill(tool, parsed)


# The shipped files sit beside this module; read as bytes and parsed by the strict SKILL.md reader.
_BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"


@cache
def load_builtin_skills() -> tuple[BuiltinSkill, ...]:
    """The shipped skills, one per tool of the closed list, in tool order."""
    root = _BUILTIN_DIR
    found: list[BuiltinSkill] = []
    for name in CHAT_TOOLS:
        data = (root / name / "SKILL.md").read_bytes()
        skill = builtin_from_bytes(data)
        if skill.name != name:
            raise PaError(ErrorCategory.INVALID_INPUT, "chat skill refused: file and name differ")
        found.append(skill)
    return tuple(found)


def manifest_for(ctx: TrustedContext, skill: BuiltinSkill) -> SkillManifest:
    """The manifest code builds for a shipped skill: authored by John AI, no personal data, and a
    capability only if its tool is an effect tool."""
    parsed, tool = skill.parsed, skill.tool
    return SkillManifest(
        owner_id=ctx.owner_id,
        name=parsed.name,
        version=parsed.version,
        family=parsed.family,
        description=parsed.description,
        preconditions=tuple(
            SkillPrecondition(field=PreconditionField(field), allowed=allowed)
            for field, allowed in parsed.preconditions
        ),
        stop_conditions=parsed.stop_conditions,
        required_capabilities=(tool.capability,) if tool.capability is not None else (),
        parameters=(),
        body_sha256=hashlib.sha256(parsed.body.encode("utf-8")).hexdigest(),
        personalization=SkillPersonalization(
            goal="Teach the model to fill the slots of one chat tool",
            rationale="Shipped with John AI. It holds no personal data and grants nothing.",
        ),
        provenance=SkillProvenance(origin=SkillOrigin.AUTHORED),
    )


def shipped_content_hash(ctx: TrustedContext, skill: BuiltinSkill) -> str:
    """The content hash the packaged file has for this owner. A stored version is the shipped one
    only if its hash equals this, so a learned or imported version that borrows the name and the
    version number is not it."""
    return payload_hash(manifest_for(ctx, skill))


class SkillNameTaken(PaError):
    """A different skill is stored under the name and version of a shipped one."""

    def __init__(self) -> None:
        super().__init__(
            ErrorCategory.INVALID_INPUT,
            "a different skill is stored under the name and version of this shipped skill",
        )


def builtin_cases(manifest: SkillManifest, body: str) -> tuple[ValidationCaseResult, ...]:
    """The text checks on one built-in skill. Pure: nothing is read or written."""
    tool = tool_for_skill(manifest.name)

    def case(case_id: str, passed: bool, reason: str) -> ValidationCaseResult:
        return ValidationCaseResult(case_id=case_id, passed=passed, reason=reason)

    named = tool is not None
    wanted = () if tool is None or tool.capability is None else (tool.capability,)
    return (
        case("plain-prose", not body_problems(body), "plain procedure prose, no code or links"),
        case("tool-registered", named, "its name is a tool of the closed list"),
        case(
            "slots-taught",
            tool is not None and all(field in body for field in slot_fields(tool)),
            "the body names every slot the tool has",
        ),
        case(
            "capability-matches",
            manifest.required_capabilities == wanted,
            "it names the tool's capability and no other",
        ),
        case(
            "fits-the-prompt",
            len(body.encode("utf-8")) <= MAX_BUILTIN_BODY_BYTES,
            "the body leaves room in the 8k request",
        ),
    )


def builtin_problem(ctx: TrustedContext, skill: BuiltinSkill) -> str | None:
    """Why the packaged skill would not pass its checks, or None. Run before anything is stored,
    so a skill that cannot pass leaves no row, no report and no policy behind."""
    manifest = manifest_for(ctx, skill)
    failed = [c.case_id for c in builtin_cases(manifest, skill.parsed.body) if not c.passed]
    if _ADDRESS.search(skill.parsed.body) is not None:
        failed.append("leakage")
    return ", ".join(failed) or None


def validate_builtin(
    registry: SkillRegistry, ctx: TrustedContext, version: SkillVersion
) -> ValidationReport:
    """Validate one stored candidate and record the report. No model is called: the checks are on
    the text and on its tie to code."""
    manifest = version.manifest
    body = version.body or ""
    cases = builtin_cases(manifest, body)
    policy_ok = all(c.passed for c in cases)
    isolation_ok = manifest.owner_id == ctx.owner_id
    leakage_ok = _ADDRESS.search(body) is None
    report = ValidationReport(
        report_id=new_id("report"),
        owner_id=ctx.owner_id,
        name=manifest.name,
        version=manifest.version,
        content_hash=version.content_hash,
        suite_id=SUITE_ID,
        development_only=True,
        cases=cases,
        policy_ok=policy_ok,
        isolation_ok=isolation_ok,
        leakage_ok=leakage_ok,
        passed=policy_ok and isolation_ok and leakage_ok,
        created_at=ensure_utc(registry.clock.now()),
    )
    return registry.record_validation(ctx, report)


@dataclass(frozen=True, slots=True)
class SkillStatus:
    """One line of `/skills`."""

    name: str
    summary: str
    effect: bool
    active_version: str | None
    shipped_version: str

    @property
    def on(self) -> bool:
        return self.active_version is not None

    @property
    def update_available(self) -> bool:
        return self.on and self.active_version != self.shipped_version


class ChatSkills:
    """Stores, validates, switches on and off the shipped chat skills for one owner."""

    def __init__(self, store: Store, clock: Clock, registry: SkillRegistry | None = None) -> None:
        self._store = store
        self.registry = registry or SkillRegistry(store, clock)
        self._builtin = {skill.name: skill for skill in load_builtin_skills()}

    # --- reads ---------------------------------------------------------------------------

    def entries(self, ctx: TrustedContext) -> tuple[SkillStatus, ...]:
        active = {v.manifest.name: v.manifest.version for v in self.registry.active(ctx)}
        return tuple(
            SkillStatus(
                skill.name,
                skill.tool.summary,
                skill.tool.effect,
                active.get(skill.name),
                skill.version,
            )
            for skill in self._builtin.values()
        )

    def refuse_unregistered(self, ctx: TrustedContext, name: str) -> None:
        """Raise unless `name` is a skill of the closed list (a stored skill of another name is
        never a chat skill)."""
        if name not in self._builtin:
            raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")

    # --- storing and validating ----------------------------------------------------------

    def ensure_validated(self, ctx: TrustedContext, name: str) -> SkillVersion:
        """The shipped version of `name`, stored and validated (idempotent). A version that failed
        validation is returned as stored and cannot be switched on."""
        self.refuse_unregistered(ctx, name)
        skill = self._builtin[name]
        stored = self.registry.store_version(
            ctx, manifest_for(ctx, skill), skill.parsed.body, support_event_ids=()
        )
        if stored.state is SkillVersionState.CANDIDATE:
            validate_builtin(self.registry, ctx, stored)
            refreshed = self.registry.get_version(ctx, name, skill.version)
            if refreshed is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the skill version is unavailable")
            return refreshed
        return stored

    # --- the owner's consent -------------------------------------------------------------

    def enable(self, ctx: TrustedContext, name: str) -> bool:
        """Switch `name` on to its shipped version, on the owner's own command. True when it
        changed, False when that version was already on. Never callable by a worker or a model:
        an owner channel is required, and the typed consent the registry needs is made here and
        nowhere else.

        The learning policy is never touched: the registry lets an owner-consented activation of
        exactly the packaged skill through without the `development` mode, and a paused or frozen
        policy still refuses it. Everything that can fail is checked before the first write."""
        require_owner_channel(ctx)
        self.refuse_unregistered(ctx, name)
        policy = self.registry.learning_policy(ctx)
        if policy is not None and policy.mode is not LearningMode.DEVELOPMENT:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "skill changes are paused or frozen")
        skill = self._builtin[name]
        problem = builtin_problem(ctx, skill)
        if problem is not None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "the skill did not pass its checks")
        expected = shipped_content_hash(ctx, skill)
        held = self.registry.get_version(ctx, name, skill.version)
        if held is not None and held.content_hash != expected:
            raise SkillNameTaken
        version = self.ensure_validated(ctx, name)
        if version.state is not SkillVersionState.VALIDATED:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "the skill did not pass its checks")
        current = self.registry.active_version(ctx, name)
        if current == version.manifest.version:
            return False
        report_id = self.registry.passed_report_id(ctx, name, version.manifest.version)
        if report_id is None:
            raise PaError(ErrorCategory.VERIFIER_FAILED, "the skill has no passed report")
        self.registry.activate(
            ctx,
            name,
            version.manifest.version,
            report_id=report_id,
            expected_active_version=current,
            expected_catalog_revision=self.registry.catalog_revision(ctx),
            reason="the owner turned this skill on",
            consent=issue_owner_consent(ctx, name),
            shipped_content_hash=expected,
        )
        return True

    def enable_defaults(self, ctx: TrustedContext) -> tuple[str, ...]:
        """Switch the read-only skills on for an owner who has never decided about them, through
        the same shipped-skill path as `/skills enable` (which needs no development learning
        policy). Returns the names switched on now.

        A skill is touched only once: any activation record for it, on or off, means the owner or
        an earlier run already decided, so one the owner turned off stays off. A skill with an
        effect is never defaulted, and a paused or frozen policy, a name taken by another skill or
        a failed check leaves a skill off without an error: this is a convenience, not a gate."""
        require_owner_channel(ctx)
        decided = {receipt.name for receipt in self.registry.audit(ctx)}
        switched: list[str] = []
        for name in DEFAULT_ON:
            skill = self._builtin.get(name)
            if skill is None or skill.tool.effect or skill.tool.capability is not None:
                continue
            if name in decided or self.registry.active_version(ctx, name) is not None:
                continue
            try:
                if self.enable(ctx, name):
                    switched.append(name)
            except PaError:
                continue
        return tuple(switched)

    def disable(self, ctx: TrustedContext, name: str) -> bool:
        """Switch `name` off. True when it was on."""
        require_owner_channel(ctx)
        self.refuse_unregistered(ctx, name)
        if self.registry.active_version(ctx, name) is None:
            return False
        self.registry.disable(
            ctx,
            name,
            expected_catalog_revision=self.registry.catalog_revision(ctx),
            reason="the owner turned this skill off",
        )
        return True


class ChatSkillCommands:
    """`/skills`, `/skills enable <name>`, `/skills disable <name>`: the owner's list and switches,
    the same text in Telegram and in the John AI CLI."""

    def __init__(self, skills: ChatSkills) -> None:
        self._skills = skills

    def handle(self, ctx: TrustedContext, action: SkillsAction, name: str | None) -> str:
        require_owner_channel(ctx)
        if action is SkillsAction.LIST:
            return self._list(ctx)
        if name is None or name not in CHAT_TOOLS:
            return (
                f"John AI has no skill called {name or 'that'}. "
                "Send /skills to see the names, then /skills enable <name>."
            )
        if action is SkillsAction.ENABLE:
            return self._enable(ctx, name)
        return self._disable(ctx, name)

    def _list(self, ctx: TrustedContext) -> str:
        lines = ["Skills John AI can use when you ask in plain words:"]
        for entry in self._skills.entries(ctx):
            state = "on" if entry.on else "off"
            effect = ", needs your OK for every change" if entry.effect else ""
            update = (
                " (a newer version is shipped: /skills enable again)"
                if entry.update_available
                else ""
            )
            lines.append(f"{entry.name}: {state} - {entry.summary}{effect}{update}")
        lines.append("Turn one on with /skills enable <name>, off with /skills disable <name>.")
        return "\n".join(lines)

    def _enable(self, ctx: TrustedContext, name: str) -> str:
        tool = CHAT_TOOLS[name]
        try:
            changed = self._skills.enable(ctx, name)
        except SkillNameTaken:
            return (
                f"A different skill with the name {name} is stored, so John AI cannot turn the "
                "one it ships on. Nothing was changed."
            )
        if not changed:
            return f"{name} is already on."
        if tool.effect:
            return (
                f"{name} is on. John AI can now prepare a calendar change when you ask for one; "
                "nothing changes until you send the exact /approve line. "
                f"/skills disable {name} turns it off."
            )
        return (
            f"{name} is on. It only reads your data and changes nothing. "
            f"/skills disable {name} turns it off."
        )

    def _disable(self, ctx: TrustedContext, name: str) -> str:
        if not self._skills.disable(ctx, name):
            return f"{name} is already off."
        return f"{name} is off. John AI will not use it until you turn it on again."


def format_catalog_line(name: str, summary: str) -> str:
    """One line of the catalog the classifier sees: the skill name and its plain summary."""
    return f"{name}: {summary}"


__all__ = [
    "DEFAULT_ON",
    "MAX_BUILTIN_BODY_BYTES",
    "SUITE_ID",
    "BuiltinSkill",
    "ChatSkillCommands",
    "ChatSkills",
    "SkillNameTaken",
    "SkillStatus",
    "SkillsAction",
    "builtin_from_bytes",
    "format_catalog_line",
    "load_builtin_skills",
    "manifest_for",
    "shipped_content_hash",
    "validate_builtin",
]
