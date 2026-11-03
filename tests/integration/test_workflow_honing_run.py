"""The daily honing pass, its one notice with Accept and Dismiss, and the CLI lines (D5.6c, part 2).

Real SQLite, the real tap handler over the fake Bot API, and a scripted `FunctionModel` behind the
real `LabelSession`. Nothing is activated by code: only a tap (or the CLI) approves, by the exact
stored payload hash. Synthetic data only.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pa import app
from pa.actions.notice_buttons import ButtonKind
from pa.channel.button_tap import TapAnswer
from pa.channel.workflow_notices import (
    matches,
    parse_workflow_ref,
    render_workflow_notice,
    workflow_ref,
)
from pa.core.models import RuntimeMode, TrustedChannel, TrustedContext, issue_trusted_context
from pa.core.results import ErrorCategory, PaError
from pa.ops.honing_run import HoningReport, HoningState, run_honing
from pa.workflows.approval import archive_state, list_line
from pa.workflows.locators import named_digest
from pa.workflows.model import (
    FingerprintState,
    Locator,
    LocatorKind,
    StepOutcome,
    Workflow,
    WorkflowRunResult,
    WorkflowState,
    WorkflowStop,
)
from pa.workflows.store import WorkflowStore
from tests.integration.d6_support import OWNER
from tests.integration.tap_support import TapRig, build_tap_rig
from tests.integration.workflow_support import workflow_b

FORM = '- form:\n  - textbox "From"\n  - textbox "To"\n'
FORM_RENAMED = '- form:\n  - textbox "Origin airport"\n  - textbox "To"\n'


async def inline[T](fn: Callable[[], T]) -> T:
    return fn()


def worker() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)


def owner() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.FIXTURE)


def model(
    pick: str, *, seen: list[bool] | None = None, lock: anyio.Lock | None = None
) -> FunctionModel:
    """A labeller model that answers `i1`; records whether `lock` was held at the call."""

    async def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if seen is not None and lock is not None:
            seen.append(lock.locked())
        body = json.dumps({"assignments": [{"slot": "departure_airport", "element": pick}]})
        return ModelResponse(
            parts=[TextPart(body)], usage=RequestUsage(input_tokens=10, output_tokens=10)
        )

    return FunctionModel(fn, model_name="honing-run", profile={"supports_json_schema_output": True})


class Honing:
    def __init__(self, rig: TapRig) -> None:
        self.rig = rig
        self.workflows = WorkflowStore(rig.w.store, rig.w.clock)
        self.state = HoningState()
        self.lock = anyio.Lock()

    def approve(self, workflow: Workflow) -> Workflow:
        stored = self.workflows.save_candidate(worker(), workflow)
        self.workflows.approve(
            owner(), workflow.workflow_id, workflow.version, expected_hash=stored.payload_hash
        )
        return workflow

    def run(
        self, workflow: Workflow, region: str, state: FingerprintState, **outcome: object
    ) -> None:
        clock = self.rig.w.clock
        step = StepOutcome.model_validate({"index": 1, "op": "fill", **outcome})
        result = WorkflowRunResult(
            run_id=f"run_{clock.now().timestamp()}",
            workflow_id=workflow.workflow_id,
            version=workflow.version,
            stop=WorkflowStop.COMPLETED,
            steps=(step,),
            started_at=clock.now(),
            finished_at=clock.now(),
        )
        self.workflows.record_run(worker(), result, {1: (region, state)})
        clock.advance(timedelta(minutes=1))

    async def pass_(
        self, *, labeller: FunctionModel | None = None, notify: bool = True
    ) -> HoningReport:
        return await run_honing(
            worker(),
            self.rig.w.store,
            self.rig.w.clock,
            self.state,
            model=labeller,
            blocking=inline,
            model_lock=self.lock,
            adapter=self.rig.adapter if notify else None,
        )

    def versions(self) -> list[tuple[int, str]]:
        return [
            (v.workflow.version, v.state.value)
            for v in self.workflows.versions(worker(), "flights_b")
        ]


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path)
    yield built
    built.close()


@pytest.fixture
def honing(rig: TapRig) -> Honing:
    return Honing(rig)


def pinned() -> Workflow:
    base = workflow_b()
    steps = list(base.steps)
    steps[1] = steps[1].model_copy(update={"fingerprint": named_digest(FORM)})
    return base.model_copy(update={"steps": tuple(steps)})


# --- The pass ---------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_a_tightening_candidate_needs_no_model_and_is_never_active(honing: Honing) -> None:
    workflow = honing.approve(workflow_b())
    honing.run(workflow, FORM, FingerprintState.UNRECORDED, rung=1, rungs_tried=2)
    report = await honing.pass_(labeller=None)
    assert report.proposed == (("flights_b", 2),) and report.model_calls == 0
    assert honing.versions() == [(1, "approved"), (2, "candidate")]
    live = honing.workflows.load_runnable(worker(), "flights_b")
    assert live.workflow.version == 1  # nothing was activated
    assert honing.workflows.origin(worker(), "flights_b", 2) == (
        "honed from version 1: ladders and fingerprints tightened"
    )


@pytest.mark.anyio
async def test_a_drifted_step_is_relabelled_under_the_model_lock(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM, FingerprintState.MATCH)
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    held: list[bool] = []
    report = await honing.pass_(labeller=model("i1", seen=held, lock=honing.lock))
    assert report.proposed == (("flights_b", 2),) and report.model_calls == 1
    assert held == [True]  # the labeller ran inside the model lock
    assert honing.versions() == [(1, "approved"), (2, "candidate")]
    assert "healed from version 1: step 2 re-labelled" in str(
        honing.workflows.origin(worker(), "flights_b", 2)
    )


@pytest.mark.anyio
async def test_a_workflow_is_honed_at_most_once_a_day_even_after_a_restart(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    calls: list[bool] = []
    first = await honing.pass_(labeller=model("i1", seen=calls, lock=honing.lock))
    assert len(first.proposed) == 1
    again = await honing.pass_(labeller=model("i1", seen=calls, lock=honing.lock))
    assert again.examined == 0 and len(calls) == 1  # the same process: stamped
    honing.state = HoningState()  # a restart forgets the stamp, the candidate row does not
    restarted = await honing.pass_(labeller=model("i1", seen=calls, lock=honing.lock))
    assert restarted.examined == 0 and len(calls) == 1


@pytest.mark.anyio
async def test_no_signal_means_no_look_and_no_model_call(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM, FingerprintState.MATCH)  # clean run: no drift, fallback or failure
    held: list[bool] = []
    report = await honing.pass_(labeller=model("i1", seen=held, lock=honing.lock))
    assert report.examined == 0 and held == [] and honing.versions() == [(1, "approved")]


@pytest.mark.anyio
async def test_drift_without_a_model_leaves_the_workflow_alone(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    report = await honing.pass_(labeller=None)
    assert report.proposed == () and honing.versions() == [(1, "approved")]


@pytest.mark.anyio
async def test_a_labeller_that_picks_an_unoffered_element_makes_no_candidate_and_no_notice(
    honing: Honing, rig: TapRig
) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    report = await honing.pass_(labeller=model("i99"))
    assert report.proposed == () and report.failed == 1 and report.notified == 0
    assert honing.versions() == [(1, "approved")] and rig.fake.sent == []


# --- The notice and the tap -------------------------------------------------------------------


async def candidate_notice(honing: Honing, rig: TapRig) -> None:
    workflow = honing.approve(workflow_b())
    honing.run(workflow, FORM, FingerprintState.UNRECORDED, rung=1, rungs_tried=2)
    report = await honing.pass_(labeller=None)
    assert report.proposed == (("flights_b", 2),) and report.notified == 1


@pytest.mark.anyio
async def test_a_new_candidate_is_announced_once_with_accept_and_dismiss(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    assert len(rig.fake.sent) == 1
    assert list(rig.buttons_on()) == [ButtonKind.ACCEPT, ButtonKind.DISMISS]
    again = await honing.pass_(labeller=None)  # a repeat pass finds the stored notice
    assert again.notified == 0 and len(rig.fake.sent) == 1
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None
    ref = parse_workflow_ref(workflow_ref(stored))
    assert ref is not None and ref[:2] == ("flights_b", 2)


@pytest.mark.anyio
async def test_accept_approves_the_exact_payload_hash_and_retires_the_old_version(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None
    rig.tap(rig.buttons_on()[ButtonKind.ACCEPT])
    rig.poll()
    assert [b["text"] for b in rig.fake.answers] == [TapAnswer.OK.value]
    assert honing.versions() == [(1, "retired"), (2, "approved")]
    approved = honing.workflows.load_runnable(worker(), "flights_b")
    assert approved.payload_hash == stored.payload_hash
    # A second tap on the same notice changes nothing.
    rig.tap(rig.buttons_on()[ButtonKind.ACCEPT])
    rig.poll()
    assert rig.fake.answers[-1]["text"] == TapAnswer.NO.value
    assert honing.versions() == [(1, "retired"), (2, "approved")]


@pytest.mark.anyio
async def test_dismiss_retires_the_candidate_and_keeps_the_live_version(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    rig.tap(rig.buttons_on()[ButtonKind.DISMISS])
    rig.poll()
    assert rig.fake.answers[-1]["text"] == TapAnswer.OK.value
    assert honing.versions() == [(1, "approved"), (2, "retired")]


@pytest.mark.anyio
async def test_a_tap_for_a_candidate_that_was_replaced_approves_nothing(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    # The owner approved the candidate by the CLI path first; the notice's button is now stale.
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None
    honing.workflows.approve(owner(), "flights_b", 2, expected_hash=stored.payload_hash)
    rig.tap(rig.buttons_on()[ButtonKind.DISMISS])
    rig.poll()
    assert rig.fake.answers[-1]["text"] == TapAnswer.NO.value
    assert honing.versions() == [(1, "retired"), (2, "approved")]  # a dismiss cannot retire it


@pytest.mark.anyio
async def test_a_ref_binds_the_tap_to_the_stored_payload_hash(honing: Honing, rig: TapRig) -> None:
    await candidate_notice(honing, rig)
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None
    ref = parse_workflow_ref(workflow_ref(stored))
    assert ref is not None and matches(stored, ref)
    assert not matches(stored, (ref[0], ref[1], "0" * 32))  # other content
    assert not matches(stored, (ref[0], 3, ref[2]))  # other version
    assert parse_workflow_ref("task_123") is None and parse_workflow_ref(None) is None
    assert parse_workflow_ref("wf:flights_b:x:abc") is None


@pytest.mark.anyio
async def test_the_pass_runs_as_the_worker_and_cannot_approve_what_it_proposes(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None and stored.state is WorkflowState.CANDIDATE
    with pytest.raises(PaError) as denied:
        honing.workflows.approve(worker(), "flights_b", 2, expected_hash=stored.payload_hash)
    assert denied.value.category is ErrorCategory.PERMISSION_DENIED


# --- The CLI lines ----------------------------------------------------------------------------


@pytest.mark.anyio
async def test_list_shows_origin_and_archive_state(honing: Honing, rig: TapRig) -> None:
    await candidate_notice(honing, rig)
    rig.tap(rig.buttons_on()[ButtonKind.DISMISS])
    rig.poll()
    lines = [
        list_line(honing.workflows, worker(), v) for v in honing.workflows.list_versions(worker())
    ]
    assert "version 1 approved workflow" in lines[0] and "origin: authored or unknown" in lines[0]
    assert lines[0].endswith("| active")
    assert "version 2 retired" in lines[1]
    assert "origin: honed from version 1" in lines[1] and "| archived 2026-" in lines[1]
    stored = honing.workflows.get(worker(), "flights_b", 1)
    assert stored is not None and archive_state(stored) == "active"


@pytest.mark.anyio
async def test_the_cli_list_verb_prints_origin_and_archive_state(
    honing: Honing, rig: TapRig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    await honing.pass_(labeller=model("i1"), notify=False)
    rig.w.store.close()
    capsys.readouterr()
    assert app.main(["workflow", "list", "--db", str(tmp_path / "pa.db"), "--owner", OWNER]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert any("version 1 approved" in line and line.endswith("| active") for line in printed)
    assert any(
        "version 2 candidate" in line
        and "origin: healed from version 1: step 2 re-labelled" in line
        and line.endswith("| awaiting approval")
        for line in printed
    )


# --- Fix round: the notice names the controls, one attempt a day, parent and race checks ---------


@pytest.mark.anyio
async def test_a_healed_notice_names_the_step_role_and_new_name(
    honing: Honing, rig: TapRig
) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    report = await honing.pass_(labeller=model("i1"))
    assert report.notified == 1
    text = str(rig.fake.sent[0]["text"])
    assert 'Step 2: textbox "Origin airport"' in text
    # Review B, L4: the control it replaces is shown too, so Accept is an informed choice.
    assert 'Step 2: textbox "Origin airport" (was label "From")' in text


@pytest.mark.anyio
async def test_a_honed_notice_keeps_the_plain_text(honing: Honing, rig: TapRig) -> None:
    await candidate_notice(honing, rig)
    assert "Step " not in str(rig.fake.sent[0]["text"])


@pytest.mark.anyio
async def test_a_hostile_name_in_a_healed_line_is_cleaned_and_capped(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    await honing.pass_(labeller=model("i1"), notify=False)
    stored = honing.workflows.get(worker(), "flights_b", 2)
    assert stored is not None
    hostile = Locator.model_construct(
        kind=LocatorKind.ROLE, value="textbox", name="Pay\u202e\nnow\x00" + "x" * 80
    )
    steps = list(stored.workflow.steps)
    steps[1] = steps[1].model_copy(update={"locators": (hostile,)})
    forged = dataclasses.replace(
        stored, workflow=stored.workflow.model_copy(update={"steps": tuple(steps)})
    )
    text = render_workflow_notice(forged, "healed", (1,)).text
    line = next(row for row in text.splitlines() if row.startswith("Step 2"))
    assert "\u202e" not in text and "\x00" not in text and "\n" not in line
    # The one-line title sanitiser turns control characters into spaces, then the cap applies.
    assert line == 'Step 2: textbox "' + ("Pay now " + "x" * 80)[:40] + '"'


@pytest.mark.anyio
async def test_a_failed_heal_is_not_retried_after_a_restart_the_same_day(honing: Honing) -> None:
    workflow = honing.approve(pinned())
    honing.run(workflow, FORM_RENAMED, FingerprintState.DRIFT, fingerprint=FingerprintState.DRIFT)
    calls: list[bool] = []
    first = await honing.pass_(labeller=model("i9", seen=calls, lock=honing.lock))  # unoffered
    assert first.proposed == () and first.failed == 1 and len(calls) == 1
    honing.state = HoningState()  # a restart forgets the in-memory stamp
    again = await honing.pass_(labeller=model("i1", seen=calls, lock=honing.lock))
    assert again.examined == 0 and len(calls) == 1
    honing.rig.w.clock.advance(timedelta(days=1, minutes=1))
    next_day = await honing.pass_(labeller=model("i1", seen=calls, lock=honing.lock))
    assert next_day.examined == 1


@pytest.mark.anyio
async def test_a_dismissed_candidate_is_not_proposed_again_the_next_day(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    rig.tap(rig.buttons_on()[ButtonKind.DISMISS])
    rig.poll()
    rig.w.clock.advance(timedelta(days=2))
    honing.state = HoningState()
    again = await honing.pass_(labeller=None)
    assert again.examined == 0 and honing.versions() == [(1, "approved"), (2, "retired")]


@pytest.mark.anyio
async def test_accept_refuses_when_the_parent_is_no_longer_the_active_version(
    honing: Honing, rig: TapRig
) -> None:
    await candidate_notice(honing, rig)
    honing.workflows.retire(owner(), "flights_b", 1)
    rig.tap(rig.buttons_on()[ButtonKind.ACCEPT])
    rig.poll()
    assert rig.fake.answers[-1]["text"] == TapAnswer.NO.value
    assert honing.versions() == [(1, "retired"), (2, "candidate")]


@pytest.mark.anyio
async def test_dismiss_cannot_retire_a_version_approved_after_the_tap_was_read(
    honing: Honing, rig: TapRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await candidate_notice(honing, rig)
    stale = honing.workflows.get(worker(), "flights_b", 2)
    assert stale is not None and stale.state is WorkflowState.CANDIDATE
    honing.workflows.approve(owner(), "flights_b", 2, expected_hash=stale.payload_hash)
    monkeypatch.setattr(WorkflowStore, "get", lambda self, ctx, wid, version: stale)
    rig.tap(rig.buttons_on()[ButtonKind.DISMISS])
    rig.poll()
    assert rig.fake.answers[-1]["text"] == TapAnswer.NO.value
    monkeypatch.undo()
    assert honing.versions() == [(1, "retired"), (2, "approved")]
    with pytest.raises(PaError) as refused:
        honing.workflows.retire(owner(), "flights_b", 2, expected_state=WorkflowState.CANDIDATE)
    assert refused.value.category is ErrorCategory.STALE_REVISION
