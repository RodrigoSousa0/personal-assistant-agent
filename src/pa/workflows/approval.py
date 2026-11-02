"""Owner approval of learned workflows, and the `pa workflow` verbs (D5.6b; AD-25 item 4).

`show` renders exactly what approval covers: the hosts, the path templates over typed fields, the
outbound fields, any `stop_before_effect` step, the steps in order and the payload hash. `approve`
takes that hash back. The store compares it with the hash it recomputes from the stored
definition and refuses any other (`verifier_failed`), a version that is no longer a candidate
(`stale_revision`) and any channel but an owner's, so a candidate that changed is a new version
with a new hash and needs a new approval. The CLI is a trusted transport: the owner comes from
the `--owner` the operator runs it as, never from a model.

Approval also indexes the workflow in workflow memory, and retirement removes it, so the corpus
follows the store. A crash between the two is healed by `WorkflowMemory.sync`.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from pa.core.clock import SystemClock
from pa.core.ids import OwnerId
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.db.store import open_store
from pa.workflows.bundled import is_bundled, seed_bundled_flights
from pa.workflows.memory import WorkflowMemory
from pa.workflows.model import (
    AssertStep,
    ClickStep,
    ExtractListStep,
    FillStep,
    GotoStep,
    Locator,
    SelectStep,
    StopBeforeEffectStep,
    UseStep,
    WaitForStep,
    Workflow,
    WorkflowState,
)
from pa.workflows.store import StoredWorkflow, WorkflowStore

WORKFLOW_VERBS = ("list", "show", "approve", "retire", "seed")
SEEDABLE = ("flights",)


PAGE_TEXT_CHARS = 40


def quote_page_text(text: str) -> str:
    """Page text as the owner sees it: in quotes, capped, and never mistaken for our own words."""
    shown = text if len(text) <= PAGE_TEXT_CHARS else text[:PAGE_TEXT_CHARS] + "..."
    return '"' + shown.replace('"', "'") + '"'


def _first_locator(ladder: tuple[Locator, ...]) -> str:
    """The first rung, with the part that came from the page quoted and labelled as such."""
    first = ladder[0]
    value = quote_page_text(first.value)
    if first.name is not None:
        value += " " + quote_page_text(first.name)
    more = f" (+{len(ladder) - 1} fallback)" if len(ladder) > 1 else ""
    return f"{first.kind.value} {value} [page text]{more}"


def _fingerprint(digest: str | None) -> str:
    return f"fingerprint {digest[:19]}..." if digest else "fingerprint: none (unproven)"


def _describe_step(step: object) -> str:
    match step:
        case GotoStep():
            return f"goto {step.host} {step.path_template}"
        case FillStep():
            target = _first_locator(step.locators)
            return f"fill {step.input_field} into {target}; {_fingerprint(step.fingerprint)}"
        case SelectStep():
            source = step.input_field or f"constant {step.constant}"
            return f"select {source} in {_first_locator(step.locators)}"
        case ClickStep():
            return f"click {_first_locator(step.locators)}; {_fingerprint(step.fingerprint)}"
        case WaitForStep() | AssertStep():
            return f"{step.op} {step.postcondition.kind.value}; {_fingerprint(step.fingerprint)}"
        case ExtractListStep():
            return (
                f"extract_list {step.record_type} from {_first_locator(step.container_locators)}"
                f"; {_fingerprint(step.fingerprint)}"
            )
        case UseStep():
            return f"use {step.sub_workflow_id} version {step.sub_workflow_version}"
        case StopBeforeEffectStep():
            return f"stop_before_effect {step.kind.value}"
        case _:
            return type(step).__name__


def _binding_lines(step: object) -> list[str]:
    """One line per record field of an extract step: which element feeds it. Two fields of the
    same shape swapped by a mistaken labelling still validate, so the owner is shown the map."""
    if not isinstance(step, ExtractListStep):
        return []
    lines: list[str] = []
    for binding in step.fields:
        where = "the row itself" if not binding.locators else _first_locator(binding.locators)
        how = f", attribute {binding.attribute}" if binding.attribute else ""
        lines.append(f"       {binding.field} <- {where}{how}")
    return lines


def render_candidate(stored: StoredWorkflow, origin: str | None = None) -> str:
    """What the owner sees before approving. Everything approval grants is on this page, and
    everything that came from the page is quoted and labelled as page text."""
    workflow: Workflow = stored.workflow
    effects = [s.kind.value for s in workflow.steps if isinstance(s, StopBeforeEffectStep)]
    lines = [
        f"workflow {workflow.workflow_id} version {workflow.version} ({stored.state.value})",
        f"payload hash {stored.payload_hash}",
        f"family {workflow.task_family}, site {workflow.site_key}",
        "approved hosts: " + ", ".join(workflow.approved_hosts),
        "path templates:",
        *(f"  {template}" for template in workflow.approved_path_templates),
        "outbound typed fields: " + (", ".join(workflow.outbound_fields) or "none"),
        "stop_before_effect: " + (", ".join(effects) or "none"),
        "origin: " + (origin or "authored or unknown"),
        "steps:",
    ]
    for index, step in enumerate(workflow.steps, 1):
        lines.append(f"  {index}. {_describe_step(step)}")
        lines.extend(_binding_lines(step))
    if stored.state.value == "candidate":
        lines.append(
            f"approve with: john workflow approve {workflow.workflow_id} {workflow.version} "
            f"{stored.payload_hash}"
        )
    return "\n".join(lines)


def archive_state(stored: StoredWorkflow) -> str:
    """Whether a version is live, waiting, or archived (retired, by the owner or the curator)."""
    if stored.retired_at is not None:
        return f"archived {stored.retired_at.date().isoformat()}"
    return "awaiting approval" if stored.state.value == "candidate" else "active"


def list_line(workflows: WorkflowStore, ctx: TrustedContext, stored: StoredWorkflow) -> str:
    """One `list` line: IDs, states and the closed words of origin and archive state. Page text
    never appears (an origin names step numbers, not names)."""
    w = stored.workflow
    origin = workflows.origin(ctx, w.workflow_id, w.version) or "authored or unknown"
    return (
        f"{w.workflow_id} version {w.version} {stored.state.value} {w.role.value} "
        f"{w.task_family} {w.site_key} | origin: {origin} | {archive_state(stored)}"
    )


class WorkflowApprovals:
    def __init__(self, workflows: WorkflowStore, memory: WorkflowMemory) -> None:
        self._workflows = workflows
        self._memory = memory

    def show(self, ctx: TrustedContext, workflow_id: str, version: int) -> str:
        stored = self._workflows.get(ctx, workflow_id, version)
        if stored is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "unknown workflow version")
        return render_candidate(stored, self._workflows.origin(ctx, workflow_id, version))

    def approve(
        self, ctx: TrustedContext, workflow_id: str, version: int, payload_hash: str
    ) -> StoredWorkflow:
        """Approve exactly the payload the owner was shown, then index it for retrieval."""
        stored = self._workflows.approve(ctx, workflow_id, version, expected_hash=payload_hash)
        self._memory.refresh(ctx, workflow_id)
        return stored

    def retire(
        self,
        ctx: TrustedContext,
        workflow_id: str,
        version: int,
        *,
        expected_state: WorkflowState | None = None,
    ) -> None:
        self._workflows.retire(ctx, workflow_id, version, expected_state=expected_state)
        self._memory.refresh(ctx, workflow_id)


# --- `pa workflow ...` ------------------------------------------------------------------------


def add_workflow_subcommands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    workflow = commands.add_parser(
        "workflow", help="learned workflows: list, show, approve, retire"
    )
    verbs = workflow.add_subparsers(dest="workflow_command", required=True)
    helps = {
        "list": "list the owner's workflow versions and their states",
        "show": "show the hosts, path templates, outbound fields and steps a version covers",
        "approve": "approve one candidate version by its exact payload hash",
        "retire": "retire a version so it can no longer run or be found",
        "seed": "store the workflow that ships with John AI for the synthetic flight site "
        "(a candidate; add --approve, or approve it by its hash)",
    }
    for verb in WORKFLOW_VERBS:
        sub = verbs.add_parser(verb, help=helps[verb])
        # Left out, they come from the settings (PA_RUN_OWNER and the default database), so the
        # owner runs `john workflow seed flights` with nothing else to remember.
        sub.add_argument("--db", type=Path, default=None, help="SQLite file to use")
        sub.add_argument("--owner", default=None, help="owner ID")
        if verb == "seed":
            sub.add_argument("name", choices=SEEDABLE, help="which bundled workflow to store")
            sub.add_argument(
                "--approve",
                action="store_true",
                help="also approve it now: your own yes to the page this prints",
            )
        elif verb != "list":
            sub.add_argument("workflow_id", help="workflow ID")
            sub.add_argument("version", type=int, help="version number")
        if verb == "approve":
            sub.add_argument("payload_hash", help="the payload hash `show` printed")


def run_workflow_command(args: argparse.Namespace, out: Callable[[str], None]) -> int:
    """`pa workflow list|show|approve|retire`. Prints IDs, states and the approval page; never
    page text. Refusals print `<category>: <message>` and exit 1."""
    if not args.owner or args.db is None:
        out("workflow: set PA_RUN_OWNER or pass --owner")
        return 1
    ctx = issue_trusted_context(OwnerId(args.owner), TrustedChannel.CLI, RuntimeMode.FIXTURE)
    if not args.db.is_file():
        out("workflow: no database at that path; nothing was created")
        return 1
    clock = SystemClock()
    try:
        with open_store(args.db) as store:
            workflows = WorkflowStore(store, clock)
            approvals = WorkflowApprovals(workflows, WorkflowMemory(store, workflows, clock))
            match args.workflow_command:
                case "list":
                    for stored in workflows.list_versions(ctx):
                        out(list_line(workflows, ctx, stored))
                case "show":
                    out(approvals.show(ctx, args.workflow_id, args.version))
                case "seed":
                    stored = seed_bundled_flights(workflows, ctx)
                    out(render_candidate(stored, "ships with John AI; reads a synthetic site"))
                    if not is_bundled(stored):
                        out(
                            f"note: the stored {stored.workflow.workflow_id} version "
                            f"{stored.workflow.version} is not the workflow that ships with John "
                            "AI; review it with `show`"
                        )
                        if args.approve:
                            out("refused: --approve only approves the workflow that ships")
                            return 1
                    if stored.state.value == "candidate" and args.approve:
                        done = approvals.approve(
                            ctx, stored.workflow.workflow_id, stored.workflow.version,
                            stored.payload_hash,
                        )  # fmt: skip
                        out(f"approved {stored.workflow.workflow_id} version "
                            f"{stored.workflow.version} {done.payload_hash}")  # fmt: skip
                    elif stored.state.value != "candidate":
                        out(f"it is already {stored.state.value}; nothing changed")
                case "approve":
                    done = approvals.approve(ctx, args.workflow_id, args.version, args.payload_hash)
                    out(f"approved {args.workflow_id} version {args.version} {done.payload_hash}")
                case _:
                    approvals.retire(ctx, args.workflow_id, args.version)
                    out(f"retired {args.workflow_id} version {args.version}")
        return 0
    except PaError as exc:
        out(f"{exc.category.value}: {exc.failure.message}")
        return 1
