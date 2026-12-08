"""`/skills`: the skills John AI has, and the owner's switches for them (D4.17c, D11.7g, AD-30).

The listing shows three groups: the skills that ship with John AI (read-only package data), the
text skills John AI wrote for the owner (the `chat` scope, with size and date), and the procedure
skills the registry holds that are not shipped ("Installed by you"). The owner can read one, turn
a chat or procedure skill off and on, and, on their own computer only, delete a skill John AI
wrote. It is the same text in the Telegram chat and in the terminal, written by code from stored
records, and it is language-neutral.

A skill never gives John AI a tool, so turning one on or off has no consent card (AD-30 11.3). The
one exception is a learned procedure skill: it turns on through `SkillRegistry.activate` with an
`OwnerConsent` that `issue_owner_consent` makes from the owner's own channel (the context comes
from the transport binding, never from the command's text). The worker never calls this module.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from pa.actions.policy import is_effect_bearing
from pa.agents.shipped_skills import ShippedSkill, shipped_skills
from pa.core.clock import Clock
from pa.core.models import SkillVersion, SkillVersionState, TrustedChannel, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.core.tokens import estimate_tokens
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.skills.registry import (
    ChatSkill,
    LearningMode,
    SkillRegistry,
    SkillScope,
    issue_owner_consent,
)

__all__ = ["SkillListing", "SkillsReply"]

_BRUSSELS = ZoneInfo("Europe/Brussels")
# `john skills delete` runs on the owner's computer; a chat message cannot delete a skill.
_DELETING_CHANNELS = frozenset({TrustedChannel.CLI, TrustedChannel.FIXTURE})
DELETE_TURN_ID = "owner_cli_delete"
SWITCH_REASON = "the owner turned this skill on"


@dataclass(frozen=True, slots=True)
class SkillsReply:
    """What a skills command answers. `refused` is a refusal the owner reads, not an error."""

    text: str
    refused: bool = False


@dataclass(frozen=True, slots=True)
class _Procedure:
    """One procedure-scope skill the registry holds, as the listing shows it."""

    name: str
    version: SkillVersion  # the active one, else the newest validated one
    on: bool

    @property
    def does(self) -> str:
        return (
            "changes" if is_effect_bearing(self.version.manifest.required_capabilities) else "reads"
        )


def _clean(text: str) -> str:
    """Drop control and format (bidi, zero-width) characters from text a model wrote."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf"})


def _day(value: datetime) -> str:
    local = value.astimezone(_BRUSSELS)
    return f"{local.day} {local:%b}"


def _long_day(value: datetime) -> str:
    local = value.astimezone(_BRUSSELS)
    return f"{local:%a} {local.day} {local:%b}"


class SkillListing:
    """Reads and switches the skills for one owner."""

    def __init__(
        self,
        store: Store,
        clock: Clock,
        shipped: Sequence[ShippedSkill] | None = None,
        *,
        unready_tools: Callable[[], Mapping[str, str]] = dict,
    ) -> None:
        self._registry = SkillRegistry(store, clock)
        # The tools that exist but cannot run yet (web search without a key), so a built-in
        # skill that reveals one says so, as `john sources` does, instead of a bare "on".
        self._unready_tools = unready_tools
        # By name, whatever order the caller or the file system gave: every channel lists the same.
        self._shipped = tuple(
            sorted(shipped_skills() if shipped is None else shipped, key=lambda s: s.name)
        )

    def handle(self, ctx: TrustedContext, action: str, argument: str) -> SkillsReply:
        """Answer one parsed `/skills` command (`action` is the router's `SkillsAction` value).
        Who is asking is `ctx`, which the transport built; the argument only names a skill."""
        match action:
            case "list":
                return SkillsReply(self.render(ctx))
            case "detail":
                return self.detail(ctx, argument)
            case "enable":
                name, _, version = argument.partition(" ")
                return self.switch(ctx, name, on=True, version=version or None)
            case "disable":
                return self.switch(ctx, argument, on=False)
            case "learning":
                return self.set_learning(ctx, on=argument == "on")
        raise PaError(ErrorCategory.INVALID_INPUT, "not a skills command")

    # --- the list -------------------------------------------------------------------------

    def render(self, ctx: TrustedContext) -> str:
        require_owner_channel(ctx)
        chat = self._registry.chat_skills(ctx)
        procedures = self._procedures(ctx)
        on = len(self._shipped) + sum(1 for s in chat if s.enabled) + sum(p.on for p in procedures)
        off = sum(1 for s in chat if not s.enabled) + sum(not p.on for p in procedures)
        lines = [
            "Skills · notes that tell John AI which tool to use",
            "",
            f"✓ {on} on"
            + (f", {off} off" if off else "")
            + ". A skill adds no tool: it only says when to use one.",
            "",
            "Built in",
        ]
        unready = self._unready_tools()
        for skill in self._shipped:
            why = next((unready[tool] for tool in skill.tools if tool in unready), None)
            lines.append(f"  {skill.name} · on" + (f", but {why}" if why else ""))
            lines.append(f"    {_clean(skill.description)}")
        lines.append("Written by John AI")
        if chat:
            for written in chat:
                lines.append(
                    f"  {written.name} · {'on' if written.enabled else 'off'} · text"
                    f" · v{written.version}"
                )
                lines.append(f"    {_day(written.updated_at)}, {self._tokens(written)} tokens")
        else:
            lines.append("  none yet: it writes one when you teach it a routine")
        lines.append("Installed by you")
        if procedures:
            for item in procedures:
                lines.append(
                    f"  {item.name} · {'on' if item.on else 'off'} · {item.does}"
                    f" · v{item.version.manifest.version}"
                )
                lines.append(f"    {_clean(item.version.manifest.description)}")
        else:
            lines.append("  none installed")
        lines += [
            "",
            "/skills enable <skill> turns one on, /skills disable <skill> turns it off.",
            "/skills <skill> shows one.",
        ]
        return "\n".join(lines)

    def _unready_note(self, tools: Sequence[str]) -> str:
        unready = self._unready_tools()
        why = next((unready[tool] for tool in tools if tool in unready), None)
        return f" Its tool is {why}: john sources shows why." if why else ""

    def detail(self, ctx: TrustedContext, name: str) -> SkillsReply:
        require_owner_channel(ctx)
        shipped = next((s for s in self._shipped if s.name == name), None)
        if shipped is not None:
            return SkillsReply(
                "\n".join(
                    [
                        f"{name} · built-in skill",
                        "",
                        "✓ On. It ships with John AI." + self._unready_note(shipped.tools),
                        "",
                        f"  What it does      {_clean(shipped.description)}",
                        f"  Tools it reveals  {', '.join(shipped.tools)}",
                    ]
                )
            )
        written = self._registry.get_chat_skill(ctx, name)
        if written is not None:
            marker = "✓ On." if written.enabled else "- Off."
            lines = [
                f"{name} · skill written by John AI, v{written.version}",
                "",
                f"{marker} It is text only and adds no tool.",
                "",
                f"  What it does      {_clean(written.description)}",
                f"  Written           {_long_day(written.updated_at)} ·"
                f" {self._tokens(written)} tokens",
            ]
            if written.written_in_tainted_turn:
                lines.append("  Note              written in a turn that read someone else's text")
            lines.append(
                f"  Remove            ask John AI to forget it, or: john skills delete {name}"
            )
            return SkillsReply("\n".join(lines))
        found = next((p for p in self._procedures(ctx) if p.name == name), None)
        if found is not None:
            manifest = found.version.manifest
            marker = "✓ On." if found.on else "- Off."
            return SkillsReply(
                "\n".join(
                    [
                        f"{name} · skill you installed, v{manifest.version}",
                        "",
                        marker,
                        "",
                        f"  What it does      {_clean(manifest.description)}",
                        f"  Does              {found.does}",
                    ]
                )
            )
        return _unknown(name)

    # --- the switches ---------------------------------------------------------------------

    def switch(
        self, ctx: TrustedContext, name: str, *, on: bool, version: str | None = None
    ) -> SkillsReply:
        """`/skills enable|disable <skill>`, from an owner channel. `version` (`enable x v3`) is
        the version the owner read; a different newest version is refused, never switched on
        under a consent given for another."""
        require_owner_channel(ctx)
        if any(s.name == name for s in self._shipped):
            return SkillsReply(f"✗ {name} ships with John AI and has no switch.", refused=True)
        scope = self._registry.scope_of(ctx, name)
        if scope is SkillScope.CHAT:
            self._registry.set_chat_skill_enabled(ctx, name, on)
            return SkillsReply(_switched(name, on))
        if scope is SkillScope.PROCEDURE:
            return self._switch_procedure(ctx, name, on, version)
        return _unknown(name)

    def set_learning(self, ctx: TrustedContext, *, on: bool) -> SkillsReply:
        """`/skills learning on|off`, from an owner channel: whether John AI may draft and test
        workflows by itself (AD-33). It never switches a workflow on. A frozen catalog (an
        evaluation freeze) is not the owner's to thaw from here."""
        require_owner_channel(ctx)
        policy = self._registry.learning_policy(ctx)
        if policy is not None and policy.mode is LearningMode.FROZEN:
            return SkillsReply("\u2717 Learning is frozen for an evaluation run.", refused=True)
        self._registry.set_learning_policy(
            ctx,
            LearningMode.DEVELOPMENT if on else LearningMode.PAUSED,
            auto_activate_non_effect=False,
        )
        return SkillsReply(
            "\u2713 John AI drafts and tests workflows by itself; you switch each one on."
            if on
            else "\u2713 John AI stops drafting workflows. Skills already on stay on."
        )

    def switch_on_offered(
        self, ctx: TrustedContext, name: str, version: str, content_hash: str
    ) -> SkillsReply:
        """The one tap on a workflow notice (AD-33 part 2): switch on exactly the version the
        owner was shown. Refused, and nothing written, unless that version is still stored with
        the hash shown, is validated, and is the newest one whose own report passed, and the
        skill has no active version. The context is built by the transport from the owner's own
        channel; `/skills enable` reaches the same registry call."""
        require_owner_channel(ctx)
        stored = self._registry.get_version(ctx, name, version)
        if (
            stored is None
            or stored.content_hash != content_hash
            or stored.state is not SkillVersionState.VALIDATED
            or any(s.name == name for s in self._shipped)
            or self._registry.scope_of(ctx, name) is not SkillScope.PROCEDURE
            or self._registry.active_version(ctx, name) is not None
            or not self._registry.support_intact(ctx, name, version)
        ):
            return SkillsReply(f"\u2717 {name} cannot be turned on as shown.", refused=True)
        return self._switch_procedure(ctx, name, True, version)

    def _switch_procedure(
        self, ctx: TrustedContext, name: str, on: bool, asked: str | None = None
    ) -> SkillsReply:
        current = self._registry.active_version(ctx, name)
        if not on:
            if current is not None:
                self._registry.disable(
                    ctx,
                    name,
                    expected_catalog_revision=self._registry.catalog_revision(ctx),
                    reason="the owner turned this skill off",
                )
            return SkillsReply(_switched(name, False))
        if current is not None:
            return SkillsReply(_switched(name, True))
        # The newest version that is validated and whose own report passed: a candidate or a
        # rejected one has not passed its checks and is never offered.
        for version in reversed(self._registry.list_versions(ctx)):
            label = version.manifest.version
            if version.manifest.name != name or version.state is not SkillVersionState.VALIDATED:
                continue
            report_id = self._registry.passed_report_id(ctx, name, label)
            if report_id is None:
                continue
            if asked is not None and asked not in {label, f"v{label}"}:
                return SkillsReply(
                    f"\u2717 {name} cannot be turned on as {asked}: the newest version that "
                    f"passed its checks is v{label}.\n"
                    f"\u2192 /skills enable {name} v{label} turns that one on.",
                    refused=True,
                )
            self._registry.activate(
                ctx,
                name,
                label,
                report_id=report_id,
                expected_active_version=None,
                expected_catalog_revision=self._registry.catalog_revision(ctx),
                reason=SWITCH_REASON,
                consent=issue_owner_consent(ctx, name, label),
            )
            does = (
                "changes" if is_effect_bearing(version.manifest.required_capabilities) else "reads"
            )
            return SkillsReply(
                f"\u2713 {name} v{label} ({does}) is on. John AI uses it when it fits."
            )
        return SkillsReply(
            f"✗ {name} cannot be turned on: it did not pass its checks.", refused=True
        )

    def delete(self, ctx: TrustedContext, name: str) -> SkillsReply:
        """`john skills delete <skill>`: the owner's computer only. The history rows stay."""
        require_owner_channel(ctx)
        if ctx.channel not in _DELETING_CHANNELS:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "a skill is deleted on the owner's computer"
            )
        if self._registry.get_chat_skill(ctx, name) is None:
            if self._registry.scope_of(ctx, name) is None and not any(
                s.name == name for s in self._shipped
            ):
                return _unknown(name)
            return SkillsReply(
                f"✗ {name} is not a skill John AI wrote, so it cannot be deleted.",
                refused=True,
            )
        self._registry.remove_chat_skill(ctx, name, turn_id=DELETE_TURN_ID)
        return SkillsReply(f"✓ {name} is deleted. What it said stays in the history of changes.")

    # --- helpers --------------------------------------------------------------------------

    @staticmethod
    def _tokens(skill: ChatSkill) -> int:
        return estimate_tokens(skill.body)

    def _procedures(self, ctx: TrustedContext) -> tuple[_Procedure, ...]:
        """The procedure skills that can be shown: one that is on, or has a validated version."""
        shipped = {s.name for s in self._shipped}
        by_name: dict[str, list[SkillVersion]] = {}
        for version in self._registry.list_versions(ctx):
            if version.manifest.name not in shipped and version.body is not None:
                by_name.setdefault(version.manifest.name, []).append(version)
        found: list[_Procedure] = []
        for name in sorted(by_name):
            active = self._registry.active_version(ctx, name)
            versions = by_name[name]
            chosen = next((v for v in versions if v.manifest.version == active), None)
            if chosen is None:
                valid = [v for v in versions if v.state is SkillVersionState.VALIDATED]
                if not valid:
                    continue
                chosen = valid[-1]
            found.append(_Procedure(name, chosen, active is not None))
        return tuple(found)


def _unknown(name: str) -> SkillsReply:
    return SkillsReply(f"✗ no skill is called {name}.", refused=True)


def _switched(name: str, on: bool) -> str:
    if on:
        return f"✓ {name} is on. John AI reads it again when it fits."
    return (
        f"✓ {name} is off. John AI no longer reads it.\n→ /skills enable {name} turns it on again."
    )
