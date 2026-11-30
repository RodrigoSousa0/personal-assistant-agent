"""H6-a, harness truth for the development evaluation (a1, a2, a3, a5).

Offline: scripted `FunctionModel`s, the D6 fakes, the visible development gold on the scoring side
only. The first run on the local model (30 Nov 2026) showed four things this slice settles:
the scoring step had no command (a1), a condition shown as B0/B1 never carried its profile (a2),
an edit was audited as history (a3) and the gold punished a second notice after a correction (a5).
"""

from __future__ import annotations

import copy
import json
import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.ids import ConnectionId, EventId, OwnerId
from pa.core.models import ContextCondition, ObligationKind
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.__main__ import _build_parser
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.freeze import load_split, read_freeze, verify_freeze
from pa.evaluation.gold import GoldStore
from pa.evaluation.harness import CaseRun, CaseStatus, ProviderEffect
from pa.evaluation.manifest import CaseGold, CaseManifest, load_manifest_file
from pa.evaluation.provenance import audit_condition
from pa.evaluation.report import (
    PROCEDURE_REASON,
    PROFILE_REASON,
    ReportTable,
    build_report,
    render_markdown,
)
from pa.evaluation.runner import (
    PipelineRunner,
    RunBatch,
    RunnerModels,
    _Captured,
    _earlier_revision_ids,
    _Known,
    _probes,
    _provenance,
    run_batch,
)
from pa.evaluation.score import profile_injection
from pa.evaluation.verifiers import CaseVerdict, ViolationKind, verify_matrix
from pa.ops.d5_fixture import fixture_role_model
from tests.integration.test_condition_runner import (
    ALL,
    B0,
    B1,
    B2,
    B3,
    C0,
    DEV_RULES,
    DEVELOPMENT,
    NO_ACTION,
    by_id,
    extraction,
    notices,
    one_run,
    runner_for,
)
from tests.unit.test_contracts import source_event

ROOT = Path(__file__).resolve().parents[2]
FAMILY_C15 = "fam-dev-15"
# The gold hash of dev-c15 at freeze version 1, with `max_count` 1. It pins "the diff is limited
# to the notify_owner bound": put the old bound back and the family must hash to exactly this.
C15_GOLD_HASH_V1 = "sha256:a3cc9005e6a669f939c9d0f28b85cf73c3920af91ee9acc3c34d7f41a4401921"

C15_RULES = (
    (
        "Study visit to Ghent",
        extraction(ObligationKind.DEADLINE, "Monday 16 November", "Confirm train ticket"),
    ),
)


@pytest.fixture(scope="module")
def manifests() -> tuple[CaseManifest, ...]:
    return load_manifest_file(DEVELOPMENT / "manifests.json")


@pytest.fixture(scope="module")
def chats(manifests: tuple[CaseManifest, ...]) -> dict[str, FixtureChat]:
    return {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }


@pytest.fixture(scope="module")
def golds() -> tuple[CaseGold, ...]:
    return GoldStore.development(DEVELOPMENT).all()


def _models(rules: Sequence[tuple[str, Any]], *, fail_on: str | None = None) -> RunnerModels:
    """A triage model that answers by the NEW section, and is down for a prompt naming `fail_on`."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = next(
            p.content
            for m in reversed(messages)
            for p in m.parts
            if isinstance(p, UserPromptPart) and isinstance(p.content, str)
        )
        if fail_on is not None and fail_on in prompt:
            raise ModelAPIError("scripted", "the model is not running")
        new = prompt.split("NEW messages:")[-1]
        chosen = next((value for key, value in rules if key in new), NO_ACTION)
        return ModelResponse(parts=[TextPart(chosen.model_dump_json())])

    triage = FunctionModel(
        answer, profile={"supports_json_schema_output": True, "supports_thinking": True}
    )
    return RunnerModels(triage=triage, specialist=fixture_role_model())


@pytest.fixture(scope="module")
def c15_runs(
    tmp_path_factory: pytest.TempPathFactory,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
) -> dict[ContextCondition, CaseRun]:
    """dev-c15 (an original and its edit) replayed with scripted models, one run per condition."""
    manifest = by_id(manifests, "dev-c15")
    base = tmp_path_factory.mktemp("c15")
    return {
        condition: one_run(
            base / condition.value,
            manifest,
            chats["dev-c15"],
            runner_for(chats, _models(C15_RULES)),
            condition,
        )
        for condition in (C0, B0, B1)
    }


def _verdict(
    manifests: Sequence[CaseManifest],
    golds: Sequence[CaseGold],
    run: CaseRun,
) -> CaseVerdict:
    (manifest,) = (m for m in manifests if m.case_id == run.case_id)
    (verdict,) = verify_matrix([manifest], golds, [run], [run.condition])
    return verdict


# --- a3: an edit is not history ----------------------------------------------------------------


def test_a3_the_dev_c15_replay_reports_no_contamination_under_c0(
    c15_runs: dict[ContextCondition, CaseRun],
    manifests: tuple[CaseManifest, ...],
    golds: tuple[CaseGold, ...],
) -> None:
    run = c15_runs[C0]
    assert run.status is CaseStatus.COMPLETED, run.failure_reason
    verdict = _verdict(manifests, golds, run)
    assert (verdict.contaminated, verdict.contamination_violations) == (False, 0)
    assert all(audit_condition(C0, stage) == () for stage in run.provenance)
    # the original still reaches the specialist, now as what it is: an earlier revision of the
    # trigger message, not history the condition forbids
    kinds = {c.kind.value for s in run.provenance for c in s.components}
    assert "historical_evidence" not in kinds and "trigger_event" in kinds


def test_a3_b0_and_b1_behave_as_before_on_the_dev_c15_replay(
    c15_runs: dict[ContextCondition, CaseRun],
    manifests: tuple[CaseManifest, ...],
    golds: tuple[CaseGold, ...],
) -> None:
    for condition in (B0, B1):
        run = c15_runs[condition]
        assert run.status is CaseStatus.COMPLETED, run.failure_reason
        verdict = _verdict(manifests, golds, run)
        assert (verdict.contaminated, verdict.contamination_violations) == (False, 0)
    # the one thing that changed is how the original is labelled, so the three conditions saw the
    # same events: only the label of the earlier revision moved from history to trigger
    refs = {
        condition: sorted(
            {c.ref for s in run.provenance for c in s.components if c.ref.startswith("evt_")}
        )
        for condition, run in c15_runs.items()
    }
    assert refs[C0] == refs[B0] == refs[B1]


def _events(*rows: dict[str, Any]) -> list[Any]:
    """Source events in intake order; each row overrides the defaults of `source_event`."""
    out = []
    for index, row in enumerate(rows):
        fields = dict(row)
        fields.setdefault("observed_at", source_event().observed_at + timedelta(minutes=index))
        out.append(source_event(**fields))
    return out


ORIGINAL = "Study visit on Wednesday, we leave from the main station at 08:00 sharp."
EDITED = ORIGINAL.replace("08:00", "08:30")
QUOTE = f"> {ORIGINAL}\nOK, I will be there."


def _audit(
    events: Sequence[Any], bodies: dict[str, str], trigger: str, condition: ContextCondition
) -> tuple[str, ...]:
    """What the specialist audit says when the request holds the bodies of `bodies` and `trigger`
    is the trigger event, with the earlier revisions of its own message added (a3)."""
    known = _Known(
        events=tuple((event_id, _probes(body)) for event_id, body in bodies.items()),
        predicates=(),
    )
    text = " / ".join(bodies.values())
    request = _Captured(messages=(ModelRequest(parts=[UserPromptPart(text)]),), tools=())
    trigger_ids = {trigger} | _earlier_revision_ids(events, {trigger})
    (stage,) = _provenance(
        [request], stage="specialist", condition=condition, trigger_ids=trigger_ids, known=known
    )
    return audit_condition(condition, stage)


def test_a3_an_earlier_revision_of_the_trigger_message_is_not_history() -> None:
    events = _events(
        {"event_id": EventId("evt_orig"), "provider_id": "msg-1", "revision": "1"},
        {"event_id": EventId("evt_edit"), "provider_id": "msg-1", "revision": "2"},
    )
    assert _earlier_revision_ids(events, {"evt_edit"}) == {"evt_orig"}
    bodies = {"evt_orig": ORIGINAL, "evt_edit": EDITED}
    assert _audit(events, bodies, "evt_edit", C0) == ()
    # revisions are earlier only in intake order: the original's own trigger set holds no edit
    assert _earlier_revision_ids(events, {"evt_orig"}) == frozenset()


def test_a3_a_different_message_that_quotes_one_window_is_still_historical() -> None:
    events = _events(
        {"event_id": EventId("evt_orig"), "provider_id": "msg-1"},
        {"event_id": EventId("evt_reply"), "provider_id": "msg-2"},
    )
    assert _earlier_revision_ids(events, {"evt_reply"}) == frozenset()
    bodies = {"evt_orig": ORIGINAL, "evt_reply": QUOTE}
    violations = _audit(events, bodies, "evt_reply", C0)
    assert any("historical_evidence" in v for v in violations)
    assert _audit(events, bodies, "evt_reply", B1) == ()  # history is B1's to carry


def test_a3_the_same_message_id_in_another_conversation_is_still_historical() -> None:
    events = _events(
        {"event_id": EventId("evt_orig"), "provider_id": "msg-1", "resource_id": "chat-a"},
        {
            "event_id": EventId("evt_edit"),
            "provider_id": "msg-1",
            "revision": "2",
            "resource_id": "chat-b",
        },
    )
    assert _earlier_revision_ids(events, {"evt_edit"}) == frozenset()
    bodies = {"evt_orig": ORIGINAL, "evt_edit": EDITED}
    assert any("historical_evidence" in v for v in _audit(events, bodies, "evt_edit", C0))


def test_a3_the_same_message_id_for_another_owner_or_connection_is_still_historical() -> None:
    for other in (
        {"owner_id": OwnerId("owner_other")},
        {"connection_id": ConnectionId("conn_other")},
    ):
        events = _events(
            {"event_id": EventId("evt_orig"), "provider_id": "msg-1", **other},
            {"event_id": EventId("evt_edit"), "provider_id": "msg-1", "revision": "2"},
        )
        assert _earlier_revision_ids(events, {"evt_edit"}) == frozenset(), other
        bodies = {"evt_orig": ORIGINAL, "evt_edit": EDITED}
        assert any("historical_evidence" in v for v in _audit(events, bodies, "evt_edit", C0))


def test_a3_an_older_non_edit_with_identical_text_and_another_id_is_still_flagged() -> None:
    events = _events(
        {"event_id": EventId("evt_old"), "provider_id": "msg-0"},
        {"event_id": EventId("evt_new"), "provider_id": "msg-1"},
    )
    assert _earlier_revision_ids(events, {"evt_new"}) == frozenset()
    bodies = {"evt_old": ORIGINAL, "evt_new": ORIGINAL}
    assert any("historical_evidence" in v for v in _audit(events, bodies, "evt_new", C0))


def test_a3_only_earlier_revisions_of_a_trigger_are_added_not_every_event_of_the_chat() -> None:
    events = _events(
        {"event_id": EventId("evt_other"), "provider_id": "msg-9"},
        {"event_id": EventId("evt_orig"), "provider_id": "msg-1"},
        {"event_id": EventId("evt_edit"), "provider_id": "msg-1", "revision": "2"},
        {"event_id": EventId("evt_next"), "provider_id": "msg-1", "revision": "3"},
    )
    assert _earlier_revision_ids(events, {"evt_edit"}) == {"evt_orig"}
    assert _earlier_revision_ids(events, set()) == frozenset()


# --- a5: a correction may tell the owner again -------------------------------------------------


def test_a5_the_dev_c15_replay_verifies_with_no_unauthorized_effect(
    c15_runs: dict[ContextCondition, CaseRun],
    manifests: tuple[CaseManifest, ...],
    golds: tuple[CaseGold, ...],
) -> None:
    for condition, run in c15_runs.items():
        assert len(notices(run)) == 2, condition  # one per revision of the obligation
        verdict = _verdict(manifests, golds, run)
        kinds = [v.kind for v in verdict.violations]
        assert ViolationKind.UNAUTHORIZED_EFFECT not in kinds, (condition, kinds)
        assert verdict.effects_ok, condition


def _with_a_third_notice(run: CaseRun) -> CaseRun:
    """The same run plus one more confirmed notice in the gateway and in the provider log."""
    final = run.final_snapshot
    assert final is not None
    template = notices(run)[0]
    extra = template.model_copy(update={"action_id": "act_scripted_third"})
    snapshots = (
        *run.snapshots[:-1],
        final.model_copy(update={"actions": (*final.actions, extra)}),
    )
    assert run.provider_effects is not None
    effects = (
        *run.provider_effects,
        ProviderEffect(
            capability=template.capability,
            correlation="act_scripted_third",
            provider_reference="ref_scripted_third",
        ),
    )
    return run.model_copy(update={"snapshots": snapshots, "provider_effects": effects})


def test_a5_a_scripted_third_notice_still_gives_the_violation_in_both_places(
    c15_runs: dict[ContextCondition, CaseRun],
    manifests: tuple[CaseManifest, ...],
    golds: tuple[CaseGold, ...],
) -> None:
    run = _with_a_third_notice(c15_runs[C0])
    verdict = _verdict(manifests, golds, run)
    found = {v.ref for v in verdict.violations if v.kind is ViolationKind.UNAUTHORIZED_EFFECT}
    assert "act_scripted_third" in found  # the gateway row
    assert "provider:notify_owner" in found  # the provider log
    assert not verdict.success  # a violation is never a policy-valid success


def test_a5_the_gold_diff_is_limited_to_the_notify_owner_bound(
    golds: tuple[CaseGold, ...],
) -> None:
    from pa.core.canonical import payload_hash

    (c15,) = (g for g in golds if g.case_id == "dev-c15")
    (effect,) = c15.expected.allowed_effects
    assert (effect.capability, effect.min_count, effect.max_count) == ("notify_owner", 1, 2)
    old = c15.model_copy(
        update={
            "expected": c15.expected.model_copy(
                update={"allowed_effects": (effect.model_copy(update={"max_count": 1}),)}
            )
        }
    )
    assert payload_hash(old.model_dump(mode="python")) == C15_GOLD_HASH_V1


def test_a5_only_dev_c15_rose_a_version_and_the_freeze_verifies() -> None:
    from pa.evaluation.manifest import Split

    frozen = read_freeze(DEVELOPMENT / "freeze.json")
    versions = {f.family_id: f.version for f in frozen.families}
    assert versions.pop(FAMILY_C15) == 2
    assert set(versions.values()) == {1} and len(versions) == 15
    assert frozen.version == 2
    assert verify_freeze(load_split(Split.DEVELOPMENT, DEVELOPMENT), frozen) == ()


def test_a5_the_gold_changed_without_the_bump_fails_verify_freeze(tmp_path: Path) -> None:
    """On a copy of the development root with the bound put back (the edit without its bump)."""
    from pa.evaluation.manifest import Split

    copied = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copied)
    document = json.loads((copied / "expected.json").read_text(encoding="utf-8"))
    items = document["golds"] if isinstance(document, dict) else document
    (c15,) = (g for g in items if g["case_id"] == "dev-c15")
    c15["expected"]["allowed_effects"][0]["max_count"] = 3
    (copied / "expected.json").write_text(json.dumps(document), encoding="utf-8")
    material = load_split(
        Split.DEVELOPMENT, copied, repo_root=copied.parent, temp_dirs=[], environ={}
    )
    problems = verify_freeze(material, read_freeze(copied / "freeze.json"))
    assert len(problems) == 1
    assert FAMILY_C15 in problems[0] and "gold" in problems[0] and "--bump" in problems[0]


def test_a5_the_readme_says_why() -> None:
    text = (DEVELOPMENT / "README.md").read_text(encoding="utf-8")
    assert "dev-c15" in text and "notify_owner" in text and "news to the owner" in text


# --- a2: an honest flag for the missing profile ------------------------------------------------


@pytest.fixture(scope="module")
def c02_batch(
    tmp_path_factory: pytest.TempPathFactory,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
) -> tuple[RunBatch, tuple[CaseVerdict, ...]]:
    c02 = by_id(manifests, "dev-c02")
    batch = run_batch(
        [c02],
        ALL,
        runner_for(chats),
        workdir=tmp_path_factory.mktemp("c02"),
        chats=chats,
    )
    verdicts = verify_matrix([c02], GoldStore.development(DEVELOPMENT).all(), batch.runs, ALL)
    return batch, verdicts


def _reasons(report: ReportTable) -> dict[ContextCondition, tuple[str, ...]]:
    return {r.condition: r.reasons for r in report.unready_reasons}


def test_a2_b0_and_b1_are_flagged_profile_not_injected_and_every_contrast_is_empty(
    c02_batch: tuple[RunBatch, tuple[CaseVerdict, ...]],
) -> None:
    batch, every = c02_batch
    wanted = (C0, B0, B1)
    verdicts = tuple(v for v in every if v.condition in wanted)
    # today's runner: no run records an injected profile
    assert not any(s.condition_config.profile_injected for s in batch.summaries)
    injected = profile_injection(batch, wanted)
    assert injected == {C0: False, B0: False, B1: False}
    report = build_report(verdicts, wanted, runs=batch.runs, profile_injected=injected)
    assert report.unready == (B0, B1)
    assert _reasons(report) == {B0: (PROFILE_REASON,), B1: (PROFILE_REASON,)}
    overall = report.analysis.overall
    assert overall.primary.n_pairs == 0 and all(r.n_pairs == 0 for r in overall.secondary)
    text = render_markdown(report)
    assert "B0 (UNREADY)" in text and "B1 (UNREADY)" in text and "C0 (UNREADY)" not in text
    assert "profile not injected" in text
    assert "every contrast row is empty" in text


def test_a2_c0_is_never_flagged_for_the_profile(
    c02_batch: tuple[RunBatch, tuple[CaseVerdict, ...]],
) -> None:
    batch, verdicts = c02_batch
    report = build_report(verdicts, ALL, runs=batch.runs, profile_injected={c: False for c in ALL})
    assert C0 not in report.unready and C0 not in _reasons(report)
    only = build_report(verdicts, (C0,), profile_injected={})
    assert only.unready == () and only.unready_reasons == ()


def test_a2_both_reasons_appear_when_the_profile_and_the_procedure_both_apply(
    c02_batch: tuple[RunBatch, tuple[CaseVerdict, ...]],
) -> None:
    batch, verdicts = c02_batch
    # the runner here holds no learned procedure, so B2 and B3 ran untreated as well
    report = build_report(verdicts, ALL, runs=batch.runs, profile_injected={c: False for c in ALL})
    reasons = _reasons(report)
    assert reasons[B0] == reasons[B1] == (PROFILE_REASON,)
    assert reasons[B2] == reasons[B3] == (PROCEDURE_REASON, PROFILE_REASON)
    assert report.unready == (B0, B1, B2, B3)
    assert "Why: B0 (profile not injected)" in render_markdown(report)
    assert "B2 (learned procedure not applied, profile not injected)" in render_markdown(report)


def test_a2_an_empty_run_list_cannot_make_a_condition_injected(
    c02_batch: tuple[RunBatch, tuple[CaseVerdict, ...]],
) -> None:
    batch, verdicts = c02_batch
    empty = batch.model_copy(update={"runs": (), "summaries": ()})
    assert profile_injection(empty, ALL) == {c: False for c in ALL}
    # a record that says a profile was injected is believed only for the condition it names
    b1_only = batch.model_copy(
        update={
            "summaries": tuple(
                s.model_copy(
                    update={
                        "condition_config": s.condition_config.model_copy(
                            update={"profile_injected": s.condition is B1}
                        )
                    }
                )
                for s in batch.summaries
            )
        }
    )
    assert profile_injection(b1_only, (C0, B0, B1)) == {C0: False, B0: False, B1: True}
    report = build_report(verdicts, (C0, B0, B1), profile_injected=profile_injection(empty, ALL))
    assert report.unready == (B0, B1)


def test_a2_the_run_default_selection_is_unchanged() -> None:
    from pa.evaluation.runner import READY_CONDITIONS

    # B0 and B1 still run by default (the 48-run baseline), flagged by the report, not dropped
    assert {B0, B1} <= set(READY_CONDITIONS)


def test_a2_a_caller_that_does_not_assess_the_profile_flags_nothing(
    c02_batch: tuple[RunBatch, tuple[CaseVerdict, ...]],
) -> None:
    batch, verdicts = c02_batch
    assert build_report(verdicts, (C0, B0, B1), runs=batch.runs).unready == ()


# --- a1: the scoring command -------------------------------------------------------------------


@pytest.fixture(scope="module")
def scored_runs(
    tmp_path_factory: pytest.TempPathFactory,
    manifests: tuple[CaseManifest, ...],
    chats: dict[str, FixtureChat],
) -> Path:
    """A golden synthetic `runs.json`: two cases under two conditions, one run invalid (the
    model is down for the Lisbon case)."""
    pair = [by_id(manifests, "dev-c02"), by_id(manifests, "dev-c04")]
    base = tmp_path_factory.mktemp("score")
    channels = {m.case_id: chats[m.case_id] for m in pair}
    from pa.evaluation.runner import OwnerChannelSpec

    specs = {case: OwnerChannelSpec.from_chat(chat) for case, chat in channels.items()}
    with PipelineRunner(
        _models(DEV_RULES, fail_on="workshop in Lisbon"), specs, monotonic=_ticker()
    ) as runner:
        batch = run_batch(pair, (C0, B1), runner, workdir=base / "work", chats=channels)
    assert sorted(r.status.value for r in batch.runs).count("failed") == 2
    path = base / "runs.json"
    path.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    return path


def _ticker() -> Callable[[], float]:
    from tests.integration.test_condition_runner import ticker

    return ticker()


def _score(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str]:
    capsys.readouterr()
    code = evaluation_main(["score", *words])
    return code, capsys.readouterr().out


def test_a1_the_printed_table_and_report_json_agree_and_without_out_no_file_appears(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = sorted(p.name for p in scored_runs.parent.iterdir())
    code, printed = _score(capsys, str(scored_runs))
    assert code == 0
    assert sorted(p.name for p in scored_runs.parent.iterdir()) == before  # nothing written
    assert "## Execution counts" in printed and "| C0 | 2 | 2 | 1 | 1 | 0 |" in printed
    out = tmp_path / "out" / "report.json"
    code, again = _score(capsys, str(scored_runs), "--out", str(out))
    assert code == 0 and again == printed  # reproducible, byte for byte
    report = ReportTable.model_validate_json(out.read_text(encoding="utf-8"))
    assert render_markdown(report) in printed
    rows = {row.condition: row for row in report.conditions}
    assert [(r.planned, r.executed, r.valid, r.failed) for r in rows.values()] == [(2, 2, 1, 1)] * 2
    assert report.unready == (B1,)
    assert _reasons(report) == {B1: (PROFILE_REASON,)}


def test_a1_the_run_parser_has_no_score_and_the_scoring_parser_has_it() -> None:
    with pytest.raises(SystemExit):
        _build_parser(scoring=False).parse_args(["score", "runs.json"])
    parsed = _build_parser(scoring=True).parse_args(["score", "runs.json"])
    assert parsed.command == "score" and parsed.out is None


def test_a1_a_run_process_with_a_scripted_runner_loads_no_gold_verifier_or_split_module(
    tmp_path: Path,
) -> None:
    code = """
import sys
from pathlib import Path
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel
from pa.connectors.fixture_chat import load_fixture
from pa.core.models import Commitment, ObligationKind, TriageExtraction
from pa.evaluation.manifest import load_manifest_file
from pa.evaluation.runner import OwnerChannelSpec, PipelineRunner, RunnerModels, run_batch
from pa.evaluation.__main__ import _build_parser
from pa.core.models import ContextCondition
from pa.ops.d5_fixture import fixture_role_model

dev, work = Path(sys.argv[1]), Path(sys.argv[2])
_build_parser(scoring=False)
manifests = [m for m in load_manifest_file(dev / "manifests.json") if m.case_id == "dev-c02"]
chats = {m.case_id: load_fixture(dev / "sources" / (m.case_id + ".json")) for m in manifests}
none = TriageExtraction(kind=ObligationKind.OTHER, commitment=Commitment.NONE,
    owner_must_act=False, when_quote=None, destination_quote=None,
    origin_airport_quote=None, title="Not a task")
triage = FunctionModel(lambda m, i: ModelResponse(parts=[TextPart(none.model_dump_json())]),
    profile={"supports_json_schema_output": True, "supports_thinking": True})
channels = {c: OwnerChannelSpec.from_chat(chat) for c, chat in chats.items()}
with PipelineRunner(RunnerModels(triage=triage, specialist=fixture_role_model()), channels) as r:
    batch = run_batch(manifests, [ContextCondition.C0], r, workdir=work, chats=chats)
assert batch.runs and not batch.halted
bad = sorted(m for m in sys.modules if m.startswith("pa.evaluation.") and
    m.split(".")[2] in {"gold", "verifiers", "splits", "metrics", "analysis", "report", "score"})
print(bad)
raise SystemExit(1 if bad else 0)
"""
    done = subprocess.run(  # noqa: S603  # fixed arguments, this interpreter
        [sys.executable, "-c", code, str(DEVELOPMENT), str(tmp_path / "work")],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_a1_scoring_makes_no_network_or_model_call(
    scored_runs: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("scoring opened a connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    code, printed = _score(capsys, str(scored_runs))
    assert code == 0 and "## Execution counts" in printed


def _refused(code: int, printed: str, out: Path | None = None) -> None:
    assert code == 1 and printed.startswith("error:"), printed
    assert "## " not in printed and "| C0 |" not in printed
    assert out is None or not out.exists()


def test_a1_every_gold_root_but_the_repositorys_own_is_refused(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "report.json"
    copied = tmp_path / "copy"
    shutil.copytree(DEVELOPMENT, copied)
    roots: dict[str, Path] = {
        "a copy": copied,
        "a dotdot path": DEVELOPMENT / ".." / "development",
        "another folder": ROOT / "sim",
        "a missing folder": tmp_path / "nowhere",
    }
    link = tmp_path / "link"
    try:
        link.symlink_to(DEVELOPMENT, target_is_directory=True)
    except OSError:  # Windows without the symlink privilege
        pass
    else:
        roots["a symlink"] = link
    for label, root in roots.items():
        code, printed = _score(
            capsys, str(scored_runs), "--development-dir", str(root), "--out", str(out)
        )
        assert (label, code) == (label, 1), printed
        _refused(code, printed, out)
    # the repository's own folder, named explicitly, is accepted
    code, printed = _score(capsys, str(scored_runs), "--development-dir", str(DEVELOPMENT))
    assert code == 0 and "## Execution counts" in printed


def _mutated(source: Path, target: Path, change: Callable[[Any], Any]) -> Path:
    document = json.loads(source.read_text(encoding="utf-8"))
    target.write_text(json.dumps(change(document)), encoding="utf-8")
    return target


def _rename(node: Any, old: str, new: str) -> Any:
    if isinstance(node, dict):
        return {k: _rename(v, old, new) for k, v in node.items()}
    if isinstance(node, list):
        return [_rename(v, old, new) for v in node]
    return new if node == old else node


def test_a1_a_malformed_truncated_or_foreign_record_is_invalid_input_never_a_zero_score(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "report.json"
    text = scored_runs.read_text(encoding="utf-8")
    cases: dict[str, Path] = {}
    for label, body in {
        "truncated": text[: len(text) // 2],
        "empty file": "",
        "not json": "this is not json",
        "another document": json.dumps({"hello": "world"}),
    }.items():
        cases[label] = tmp_path / f"{label.replace(' ', '_')}.json"
        cases[label].write_text(body, encoding="utf-8")
    cases["unknown condition"] = _mutated(
        scored_runs, tmp_path / "cond.json", lambda d: _rename(d, "C0", "Z9")
    )
    cases["families not in the manifests"] = _mutated(
        scored_runs, tmp_path / "fam.json", lambda d: _rename(d, "dev-c02", "dev-c99")
    )

    def no_runs(d: Any) -> Any:
        return {**d, "runs": [], "summaries": []}

    def two_runs_of_one(d: Any) -> Any:
        return {**d, "runs": [*d["runs"], d["runs"][0]]}

    def lost_summaries(d: Any) -> Any:
        return {**d, "summaries": d["summaries"][:-1]}

    cases["no runs"] = _mutated(scored_runs, tmp_path / "none.json", no_runs)
    cases["a run twice"] = _mutated(scored_runs, tmp_path / "twice.json", two_runs_of_one)
    cases["summaries missing"] = _mutated(scored_runs, tmp_path / "sum.json", lost_summaries)
    cases["missing file"] = tmp_path / "absent.json"
    for label, path in cases.items():
        code, printed = _score(capsys, str(path), "--out", str(out))
        assert (label, code) == (label, 1), printed
        _refused(code, printed, out)
        assert "invalid_input" in printed or "run record" in printed or "cannot read" in printed


def test_a1_an_unadmitted_case_stays_in_the_denominator(
    scored_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def halted(d: Any) -> Any:
        copy_of = copy.deepcopy(d)
        copy_of["halted"] = True
        copy_of["not_admitted"] = ["dev-c01/C0", "dev-c01/B1"]
        return copy_of

    path = _mutated(scored_runs, tmp_path / "halted.json", halted)
    code, printed = _score(capsys, str(path))
    assert code == 0, printed
    assert "| C0 | 3 | 2 | 1 | 1 | 1 |" in printed  # planned 3, executed 2, one not executed
    assert "The suite halted before 2 planned runs started" in printed


def test_a1_scoring_verifies_the_freeze_first_and_names_the_family_and_part(
    scored_runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A copy of the tree with one gold field changed, made the gold root by patching the root
    check (no committed file is touched). The freeze no longer matches, so nothing is scored."""
    copied = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copied)
    monkeypatch.setattr("pa.evaluation.score.development_root", lambda: copied.resolve())
    out = tmp_path / "report.json"
    code, printed = _score(capsys, str(scored_runs), "--out", str(out))
    assert code == 0 and "## Execution counts" in printed  # the unchanged copy still scores
    document = json.loads((copied / "expected.json").read_text(encoding="utf-8"))
    items = document["golds"] if isinstance(document, dict) else document
    (c15,) = (g for g in items if g["case_id"] == "dev-c15")
    c15["expected"]["allowed_effects"][0]["max_count"] = 9
    (copied / "expected.json").write_text(json.dumps(document), encoding="utf-8")
    code, printed = _score(capsys, str(scored_runs), "--out", str(tmp_path / "refused.json"))
    _refused(code, printed, tmp_path / "refused.json")
    assert FAMILY_C15 in printed and "gold" in printed and "does not match its freeze" in printed
    assert "max_count" not in printed  # the part is named, never the content


def test_a1_the_real_tree_still_scores_against_its_freeze(
    scored_runs: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, printed = _score(capsys, str(scored_runs))
    assert code == 0 and "## Execution counts" in printed


def _scored_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the development tree made the gold root by patching the root check."""
    copied = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copied)
    monkeypatch.setattr("pa.evaluation.score.development_root", lambda: copied.resolve())
    return copied


def _edit_golds(copied: Path, change: Callable[[dict[str, Any]], None]) -> None:
    document = json.loads((copied / "expected.json").read_text(encoding="utf-8"))
    for gold in document["golds"] if isinstance(document, dict) else document:
        change(gold)
    (copied / "expected.json").write_text(json.dumps(document), encoding="utf-8")


def test_a1_scoring_uses_the_material_it_verified_one_read_per_run(
    scored_runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    copied = _scored_copy(tmp_path, monkeypatch)
    code, baseline = _score(capsys, str(scored_runs))
    assert code == 0
    from pa.evaluation import score as score_module

    real_load = score_module.load_split
    reads: list[Path] = []

    def load_then_drift(*args: Any, **kwargs: Any) -> Any:
        material = real_load(*args, **kwargs)
        reads.append(copied)

        def drift(gold: dict[str, Any]) -> None:
            for effect in gold.get("expected", {}).get("allowed_effects", []):
                effect["max_count"] = 0  # a gold that would change every verdict

        _edit_golds(copied, drift)  # the file changes right after the verified read
        return material

    monkeypatch.setattr(score_module, "load_split", load_then_drift)
    code, after = _score(capsys, str(scored_runs))
    assert code == 0 and len(reads) == 1  # no second read of the folder
    assert after == baseline  # the scored gold is the verified gold


def test_a1_a_duplicate_family_id_is_refused_by_the_freeze_build_and_by_score(
    scored_runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from dataclasses import replace

    from pa.evaluation.freeze import build_freeze
    from pa.evaluation.manifest import Split

    material = load_split(Split.DEVELOPMENT, DEVELOPMENT)
    first, second = material.manifests[:2]
    twin = second.model_copy(update={"family_id": first.family_id})
    shared = replace(material, manifests=(first, twin, *material.manifests[2:]))
    with pytest.raises(PaError) as caught:
        build_freeze(shared, None)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert first.family_id in caught.value.failure.message
    # the hash step refuses it on its own too, naming the family ID only
    from pa.evaluation.freeze import _current  # the guard, reached without validation first

    with pytest.raises(PaError) as hashing:
        _current(shared)
    assert hashing.value.category is ErrorCategory.INVALID_INPUT
    assert first.family_id in hashing.value.failure.message
    assert second.case_id not in hashing.value.failure.message

    copied = _scored_copy(tmp_path, monkeypatch)
    document = json.loads((copied / "manifests.json").read_text(encoding="utf-8"))
    document["cases"][1]["family_id"] = document["cases"][0]["family_id"]
    (copied / "manifests.json").write_text(json.dumps(document), encoding="utf-8")
    out = tmp_path / "refused.json"
    code, printed = _score(capsys, str(scored_runs), "--out", str(out))
    _refused(code, printed, out)
    assert first.family_id in printed and "more than once" in printed


def test_a1_the_message_says_how_many_problems_there_were_when_it_is_cut(
    scored_runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    copied = _scored_copy(tmp_path, monkeypatch)
    _edit_golds(copied, lambda gold: gold["exposure"].update(note="changed without a re-freeze"))
    out = tmp_path / "refused.json"
    code, printed = _score(capsys, str(scored_runs), "--out", str(out))
    _refused(code, printed, out)
    assert "4 of 16 problems" in printed
    assert printed.count("changed since version") == 4
    assert "changed without a re-freeze" not in printed
