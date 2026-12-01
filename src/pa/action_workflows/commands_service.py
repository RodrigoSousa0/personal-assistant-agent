"""`/workflows` and `john workflows`: what John AI learned to do, and the owner's switches for it
(AD-35 sections 3.7 and 11; D7.6e).

One service behind three interfaces. Telegram and the terminal session reach it through the owner
router, `john workflows ...` through the same session line, the app through the command branch H1c
adds. The words are written by code from stored records and are language-neutral; the model's
`use_when` is shown as fenced data, never as an instruction. The owner is the transport's `ctx`;
a name only picks one of that owner's own workflows (exact match, no fuzzy one), and an unknown
name, another owner's, and a state that does not allow the verb all get the same refusal.

`on` never switches a `changes` workflow on: it asks the desk for a `workflow_on` item (the
owner's typed code, held by the interface that asked), through `WorkflowOffers`. A read-only
session (`writes` false) may list and show; every other verb answers "unavailable here" first.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from pa.action_workflows.lifecycle import (
    ActionWorkflowLifecycle,
    NullWorkflowIndex,
    StoreLifecycle,
    WorkflowIndex,
)
from pa.action_workflows.offers import OfferStatus, UnbuiltOffers, WorkflowOffers
from pa.action_workflows.review import asks_often, current_version
from pa.action_workflows.signals import by_workflow
from pa.action_workflows.store import (
    REMOVED_SHAPE_DAYS,
    ActionWorkflowStore,
    SqliteActionWorkflowStore,
)
from pa.core.action_workflows import (
    ActionStep,
    ActionStepKind,
    ActionWorkflowState,
    ActivationVia,
    Binding,
    ConstValue,
    EffectClass,
    HistoryActor,
    InputRef,
    PickedRef,
    StepField,
    StoredActionWorkflow,
)
from pa.core.clock import Clock
from pa.core.models import OwnerInterface, TrustedContext
from pa.core.results import ErrorCategory, PaError
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel

__all__ = ["REFUSED", "UNAVAILABLE_HERE", "WorkflowCommands", "WorkflowsReply"]

_BRUSSELS = ZoneInfo("Europe/Brussels")
_S = ActionWorkflowState


class Verb(StrEnum):
    """The verbs of the router's `WorkflowsAction`, by value (a test keeps the two equal)."""

    LIST = "list"
    ALL = "all"
    DETAIL = "detail"
    OFF = "off"
    ON = "on"
    DELETE = "delete"
    PIN = "pin"
    UNPIN = "unpin"


MAX_LISTED = 20  # entries one reply shows; the rest is one count line
_ORDER = (_S.ACTIVE, _S.CHECKED, _S.DRAFT, _S.OFF, _S.STALE, _S.ARCHIVED)
# One sentence for an unknown name, another owner's workflow and a wrong state, so the refusal
# tells nobody which of the three it was.
REFUSED = "✗ No workflow of that name, or it cannot be changed that way."
UNAVAILABLE_HERE = "✗ Unavailable here: this view only reads. Use the chat or the terminal."
NO_ASK_HERE = "✗ Cannot ask for your confirmation here. Try again from the chat."
_BOUNDS = 120  # characters of any model-written or source-derived text shown


@dataclass(frozen=True, slots=True)
class WorkflowsReply:
    """What a workflows command answers. `refused` is a refusal the owner reads, not an error."""

    text: str
    refused: bool = False


def _clean(text: str) -> str:
    """Drop control and format characters and backticks (a code span or fence cannot be closed
    from inside), and bound the length."""
    kept = "".join(
        "'" if ch == "`" else ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf"}
    )
    return kept[:_BOUNDS]


def _day(value: datetime) -> str:
    local = value.astimezone(_BRUSSELS)
    return f"{local.day} {local:%b}"


def _bound(binding: Binding) -> str:
    if isinstance(binding, InputRef):
        return f"<{binding.name}>"
    if isinstance(binding, ConstValue):
        return f"`{_clean(str(binding.value))}`"
    if isinstance(binding, StepField):
        return f"<step {binding.step} {binding.field.value}>"
    if isinstance(binding, PickedRef):
        return f"<picked in step {binding.step}>"
    return "<?>"


def _step_line(step: ActionStep) -> str:
    args = ", ".join(f"{name}={_bound(b)}" for name, b in sorted(step.args.items()))
    match step.kind:
        case ActionStepKind.PICK if step.pick is not None:
            return f"pick one from step {step.pick.from_step}"
        case ActionStepKind.USE if step.use is not None:
            return f"use {step.use.value}({args})"
        case ActionStepKind.STOP_BEFORE_EFFECT if step.stop is not None:
            return f"stop before the effect ({step.stop.value})"
        case _ if step.tool is not None:
            return f"{step.kind.value} {step.tool.value}({args})"
    return step.kind.value


class WorkflowCommands:
    """Reads and switches the action workflows of one owner."""

    def __init__(
        self,
        store: ActionWorkflowStore,
        lifecycle: ActionWorkflowLifecycle,
        offers: WorkflowOffers,
    ) -> None:
        self._store = store
        self._lifecycle = lifecycle
        self._offers = offers

    @classmethod
    def over(
        cls,
        store: Store,
        clock: Clock,
        *,
        index: WorkflowIndex | None = None,
        offers: WorkflowOffers | None = None,
    ) -> WorkflowCommands:
        """The service over the database. Without an index or a desk (a process that has neither)
        nothing is nominated and a `changes` switch-on says it cannot ask; D7.6c's are passed in."""
        workflows = SqliteActionWorkflowStore(store, clock)
        lifecycle = StoreLifecycle(workflows, index if index is not None else NullWorkflowIndex())
        return cls(workflows, lifecycle, offers if offers is not None else UnbuiltOffers())

    def handle(
        self,
        ctx: TrustedContext,
        action: str,
        argument: str,
        *,
        interface: OwnerInterface,
        resource_id: str,
        writes: bool = True,
    ) -> WorkflowsReply:
        """Answer one parsed `/workflows` command (`action` is the router's `WorkflowsAction`
        value). Who is asking is `ctx`, which the transport built; the argument only names one."""
        require_owner_channel(ctx)
        try:
            verb = Verb(action)
        except ValueError:
            raise PaError(ErrorCategory.INVALID_INPUT, "not a workflows command") from None
        if verb in (Verb.LIST, Verb.ALL):
            return WorkflowsReply(self.render(ctx, archived=verb is Verb.ALL))
        if verb is Verb.DETAIL:
            return self.detail(ctx, argument)
        if not writes:
            return WorkflowsReply(UNAVAILABLE_HERE, refused=True)
        found = self._find(ctx, argument)
        if found is None:
            return WorkflowsReply(REFUSED, refused=True)
        try:
            return self._change(ctx, verb, found, interface, resource_id)
        except PaError as exc:
            if exc.category in (ErrorCategory.INVALID_INPUT, ErrorCategory.STALE_REVISION):
                return WorkflowsReply(REFUSED, refused=True)
            raise

    # --- the lookup ------------------------------------------------------------------------

    def _visible(self, ctx: TrustedContext) -> list[StoredActionWorkflow]:
        """One row per workflow: the version the owner means, none for a removed workflow."""
        chosen = (current_version(v) for v in by_workflow(self._store.list(ctx)).values())
        return sorted(
            (c for c in chosen if c is not None and c.state is not _S.REMOVED),
            key=lambda c: (c.workflow.name, c.workflow.workflow_id),
        )

    def _find(self, ctx: TrustedContext, name: str) -> StoredActionWorkflow | None:
        hits = [c for c in self._visible(ctx) if name in (c.workflow.name, c.workflow.workflow_id)]
        return hits[0] if len(hits) == 1 else None  # two of one name: the owner uses the ID

    # --- the verbs -------------------------------------------------------------------------

    def _change(
        self,
        ctx: TrustedContext,
        action: Verb,
        found: StoredActionWorkflow,
        interface: OwnerInterface,
        resource_id: str,
    ) -> WorkflowsReply:
        wf = found.workflow
        name, state = _clean(wf.name), found.state
        actor = HistoryActor.OWNER_COMMAND
        if action in (Verb.PIN, Verb.UNPIN):
            self._store.set_pinned(ctx, wf.workflow_id, action is Verb.PIN)
            if action is Verb.PIN:
                return WorkflowsReply(f"✓ {name} is pinned: John AI never retires it by itself.")
            return WorkflowsReply(f"✓ {name} is not pinned.")
        if action is Verb.OFF:
            if state is not _S.ACTIVE:
                return WorkflowsReply(REFUSED, refused=True)
            self._lifecycle.deactivate(ctx, wf.workflow_id, wf.version, actor)
            return WorkflowsReply(f"✓ {name} is off. /workflows on {name} turns it back on.")
        if action is Verb.DELETE:
            if state not in (_S.CHECKED, _S.ACTIVE, _S.OFF, _S.STALE, _S.ARCHIVED):
                return WorkflowsReply(REFUSED, refused=True)
            if state is _S.ARCHIVED:  # the one legal way out of the archive is through `checked`
                self._store.set_state(
                    ctx,
                    wf.workflow_id,
                    wf.version,
                    _S.CHECKED,
                    found.payload_hash,
                    reason="restored",
                    actor=actor,
                )
            self._lifecycle.remove(ctx, wf.workflow_id, wf.version, actor)
            return WorkflowsReply(
                f"✓ {name} is deleted. John AI will not learn that routine again for "
                f"{REMOVED_SHAPE_DAYS} days."
            )
        return self._on(ctx, found, name, interface, resource_id)

    def _on(
        self,
        ctx: TrustedContext,
        found: StoredActionWorkflow,
        name: str,
        interface: OwnerInterface,
        resource_id: str,
    ) -> WorkflowsReply:
        wf = found.workflow
        if found.state is _S.ARCHIVED:  # checked again, with a fresh dry run, before any switch-on
            self._store.set_state(
                ctx,
                wf.workflow_id,
                wf.version,
                _S.CHECKED,
                found.payload_hash,
                reason="restored",
                actor=HistoryActor.OWNER_COMMAND,
            )
            return WorkflowsReply(f"✓ {name} is being checked again before it switches on.")
        if found.state not in (_S.OFF, _S.STALE, _S.CHECKED):
            return WorkflowsReply(REFUSED, refused=True)
        if wf.effect_class is EffectClass.READS:
            self._lifecycle.activate(
                ctx, found, ActivationVia.OWNER_COMMAND, expected_hash=found.payload_hash
            )
            return WorkflowsReply(f"✓ {name} is on. /workflows off {name} turns it off.")
        offered = self._offers.offer_switch_on(ctx, found, interface, resource_id)
        if offered.status is not OfferStatus.HELD:
            return WorkflowsReply(NO_ASK_HERE, refused=True)
        return WorkflowsReply(f"✓ Confirm in the list: {name} changes things, so it needs it.")

    # --- the views -------------------------------------------------------------------------

    def render(self, ctx: TrustedContext, *, archived: bool = False) -> str:
        """The list, live ones first and at most `MAX_LISTED`, then a count of the rest. The
        archived ones are left out unless `archived` (`/workflows all`)."""
        everything = self._visible(ctx)
        visible = sorted(
            (c for c in everything if archived or c.state is not _S.ARCHIVED),
            key=lambda c: (_ORDER.index(c.state), c.workflow.name, c.workflow.workflow_id),
        )
        hidden = len(everything) - len(visible)
        shown = visible[:MAX_LISTED]
        open_reviews = {r.workflow_id for r in self._store.reviews(ctx)}
        on = sum(c.state is _S.ACTIVE for c in everything)
        lines = [
            "Workflows · routines John AI learned from what you asked",
            "",
            f"✓ {len(everything)} learned, {on} on. One that changes things asks for your "
            "confirmation before it switches on.",
            "",
        ]
        for c in shown:
            wf = c.workflow
            parts = [_clean(wf.name), wf.effect_class.value, c.state.value]
            if c.pinned:
                parts.append("pinned")
            used = "never" if c.last_used_at is None else _day(c.last_used_at)
            parts += [f"last used {used}", f"{c.use_count} uses"]
            signals = self._store.signals(ctx, wf.workflow_id)
            if wf.workflow_id in open_reviews and asks_often(signals, wf.version):
                parts.append("asks often")
            if c.state is _S.CHECKED and wf.effect_class is EffectClass.CHANGES:
                parts.append("needs your confirmation")
            lines.append("  " + " · ".join(parts))
        if not visible:
            lines.append("  none yet: John AI learns one when you do the same thing twice")
        if len(visible) > len(shown):
            lines.append(f"  and {len(visible) - len(shown)} more; /workflows <name> shows one")
        if hidden:
            lines.append(f"  {hidden} archived: /workflows all lists them")
        lines += [
            "",
            "/workflows <name> shows one; /workflows off|on|delete|pin|unpin <name> changes it.",
        ]
        return "\n".join(lines)

    def detail(self, ctx: TrustedContext, name: str) -> WorkflowsReply:
        found = self._find(ctx, name)
        if found is None:
            return WorkflowsReply(REFUSED, refused=True)
        wf = found.workflow
        used = "never" if found.last_used_at is None else _day(found.last_used_at)
        lines = [
            f"{_clean(wf.name)} · {wf.effect_class.value} · {found.state.value}"
            f" · v{wf.version}" + (" · pinned" if found.pinned else ""),
            "",
            "When it applies (its own words, shown as data):",
            "```",
            _clean(wf.use_when),
            "```",
        ]
        if wf.inputs:
            slots = [f"{slot.name} ({dict(slot)['type']})" for slot in wf.inputs]
            lines.append("Inputs: " + ", ".join(slots))
        lines.append("Steps:")
        lines += [f"  {step.index}. {_step_line(step)}" for step in wf.steps]
        lines.append(f"Used {found.use_count} times, last {used}.")
        return WorkflowsReply("\n".join(lines))
