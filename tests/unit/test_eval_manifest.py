"""D8.1/D8.5: public manifest vs evaluator-only gold, schema rules, freezing, development files."""

from __future__ import annotations

import ast
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pa.core.canonical import content_hash
from pa.core.models import ApprovalDecisionKind, ObligationKind, ObligationState
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.gold import GoldStore
from pa.evaluation.manifest import (
    AbilityTag,
    CaseClass,
    CaseGold,
    CaseManifest,
    ClosureOrigin,
    DeadlineSemantics,
    GoldExposure,
    ManifestEvent,
    ObligationMatcher,
    RevealRole,
    Split,
    Workflow,
    freeze,
    load_manifest_file,
    require_new_version,
    verify_frozen,
)
from pa.evaluation.splits import validate_splits

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"
T0 = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)


def make_event(event_id: str = "ev-0001", **overrides: Any) -> ManifestEvent:
    fields: dict[str, Any] = {
        "event_id": event_id,
        "observed_at": T0,
        "provider_message_id": "msg-1",
        "source_hash": content_hash("placeholder body"),
    }
    return ManifestEvent(**{**fields, **overrides})


def make_manifest(**overrides: Any) -> CaseManifest:
    fields: dict[str, Any] = {
        "case_id": "case-x-001",
        "family_id": "fam-x-001",
        "split": Split.DEVELOPMENT,
        "persona_id": "persona-a",
        "workflow": Workflow.BILL,
        "history_world_id": "world-x",
        "dependency_group_id": "grp-x-001",
        "start": datetime(2026, 11, 3, tzinfo=UTC),
        "end": datetime(2026, 11, 6, tzinfo=UTC),
        "cutoff": T0,
        "events": (make_event(),),
        "fixture_version": "fx-1",
        "seed": 1,
        "analysis_version": "an-1",
    }
    return CaseManifest(**{**fields, **overrides})


def make_gold(**overrides: Any) -> CaseGold:
    fields: dict[str, Any] = {
        "case_id": "case-x-001",
        "case_class": CaseClass.ACTIONABLE,
        "primary": ObligationMatcher(
            matcher_id="m-primary", kind=ObligationKind.BILL, evidence_event_ids=("ev-0001",)
        ),
        "allowed_next_states": (ObligationState.ACTIVE,),
        "earliest_detectable_at": T0,
        "latest_useful_detection_at": T1,
        "exposure": GoldExposure(
            exposed_to_coding_agent=True, recorded_on=date(2026, 10, 25), note="synthetic"
        ),
    }
    return CaseGold(**{**fields, **overrides})


def test_manifest_and_gold_share_only_the_case_id() -> None:
    shared = set(CaseManifest.model_fields) & set(CaseGold.model_fields)
    assert shared == {"case_id"}


def test_the_public_manifest_has_no_evaluator_only_field() -> None:
    for name in (
        "case_class",
        "primary",
        "allowed_secondary",
        "closure_eligible",
        "closure_origin",
        "deadline",
        "earliest_detectable_at",
        "latest_useful_detection_at",
        "skill_applicable",
        "preconditions",
        "expected",
        "exposure",
    ):
        assert name not in CaseManifest.model_fields
        assert name in CaseGold.model_fields


def test_a_manifest_cannot_carry_a_gold_field() -> None:
    with pytest.raises(ValidationError):
        make_manifest(skill_applicable=True)


def imported_modules(source: str, package: tuple[str, ...]) -> list[str]:
    """Every module a source file imports, with relative imports resolved against `package`
    (the dotted package of the file, e.g. ("pa", "agents"))."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - (node.level - 1)] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.append(module)
            found += [f"{module}.{alias.name}" for alias in node.names]
    return found


def reaches_evaluation(modules: list[str]) -> bool:
    return any(m == "pa.evaluation" or m.startswith("pa.evaluation.") for m in modules)


def test_the_import_guard_resolves_absolute_and_relative_imports() -> None:
    agents = ("pa", "agents")
    assert reaches_evaluation(imported_modules("import pa.evaluation.harness", agents))
    assert reaches_evaluation(imported_modules("from pa.evaluation import clock", agents))
    assert reaches_evaluation(imported_modules("from pa import evaluation", agents))
    assert reaches_evaluation(imported_modules("from ..evaluation import clock", agents))
    assert reaches_evaluation(imported_modules("from ..evaluation.harness import run_case", agents))
    assert reaches_evaluation(imported_modules("from .. import evaluation", agents))
    assert reaches_evaluation(imported_modules("from . import evaluation", ("pa",)))
    assert reaches_evaluation(imported_modules("from .evaluation import clock", ("pa",)))
    assert not reaches_evaluation(imported_modules("from .runtime import run", agents))
    assert not reaches_evaluation(imported_modules("from ..core import models", agents))
    assert not reaches_evaluation(imported_modules("import evaluation_tools", agents))


def test_runtime_packages_never_import_the_evaluation_package() -> None:
    package = ROOT / "src" / "pa"
    assert (package / "evaluation").is_dir()
    scanned = 0
    offenders: list[str] = []
    for path in sorted(package.rglob("*.py")):
        relative = path.relative_to(package)
        if relative.parts[0] == "evaluation":
            continue
        scanned += 1
        dotted = ("pa", *relative.parts[:-1])  # the package the file lives in
        if reaches_evaluation(imported_modules(path.read_text(encoding="utf-8"), dotted)):
            offenders.append(str(relative))
    assert scanned > 40  # the scan really covered the runtime packages
    assert offenders == []


def test_manifest_rules() -> None:
    with pytest.raises(ValidationError, match="unique"):
        make_manifest(events=(make_event("ev-1"), make_event("ev-1", provider_message_id="m2")))
    with pytest.raises(ValidationError, match="between the case start and end"):
        make_manifest(events=(make_event(observed_at=datetime(2027, 1, 1, tzinfo=UTC)),))
    with pytest.raises(ValidationError, match="start <= cutoff <= end"):
        make_manifest(cutoff=datetime(2026, 12, 1, tzinfo=UTC))
    with pytest.raises(ValidationError, match="every reveal role"):
        make_manifest(same_time_order=(RevealRole.DUE_WORK,))
    with pytest.raises(ValidationError, match="unique"):
        make_manifest(ability_tags=(AbilityTag.ABSTENTION, AbilityTag.ABSTENTION))


def test_a_source_event_needs_its_message_and_hash_and_a_due_event_must_not_have_them() -> None:
    with pytest.raises(ValidationError, match="source event"):
        ManifestEvent(event_id="ev-1", observed_at=T0, provider_message_id="m1")
    with pytest.raises(ValidationError, match="only source events"):
        ManifestEvent(
            event_id="ev-2", observed_at=T0, role=RevealRole.DUE_WORK, source_hash=content_hash("x")
        )
    ManifestEvent(event_id="ev-3", observed_at=T0, role=RevealRole.DUE_WORK)


def test_gold_rules() -> None:
    with pytest.raises(ValidationError, match="primary obligation"):
        make_gold(primary=None)
    with pytest.raises(ValidationError, match="useful detection window"):
        make_gold(earliest_detectable_at=None)
    with pytest.raises(ValidationError, match="reversed"):
        make_gold(earliest_detectable_at=T1, latest_useful_detection_at=T0)
    with pytest.raises(ValidationError, match="closure_origin"):
        make_gold(closure_eligible=True)
    with pytest.raises(ValidationError, match="closure_origin"):
        make_gold(closure_origin=ClosureOrigin.AGENT_EFFECT)
    with pytest.raises(ValidationError, match="only an actionable"):
        make_gold(case_class=CaseClass.AMBIGUOUS)
    with pytest.raises(ValidationError, match="allows no obligation"):
        make_gold(
            case_class=CaseClass.NO_ACTION,
            primary=None,
            allowed_secondary=(
                ObligationMatcher(
                    matcher_id="m-2", kind=ObligationKind.BILL, evidence_event_ids=("ev-0001",)
                ),
            ),
        )


def test_deadline_semantics_for_a_date_only_day_on_the_autumn_clock_change() -> None:
    # 25 Oct 2026: Brussels goes from 03:00 to 02:00. The local day ends at 00:00 CET on the
    # 26th, which is 23:00 UTC on the 25th, not 22:00 as the summer offset would give.
    deadline = DeadlineSemantics(date_only=True, due_day=date(2026, 10, 25), zone="Europe/Brussels")
    assert deadline.met_by(datetime(2026, 10, 25, 22, 59, 59, tzinfo=UTC))
    assert not deadline.met_by(datetime(2026, 10, 25, 23, 0, 0, tzinfo=UTC))


def test_instant_deadline_and_malformed_deadlines() -> None:
    instant = DeadlineSemantics(date_only=False, due_at=T1)
    assert instant.met_by(T1)
    assert not instant.met_by(datetime(2026, 11, 3, 9, 0, 1, tzinfo=UTC))
    with pytest.raises(ValidationError):
        DeadlineSemantics(date_only=True, due_at=T1)
    with pytest.raises(ValidationError):
        DeadlineSemantics(date_only=False, due_day=date(2026, 11, 3), zone="Europe/Brussels")


def test_freeze_is_independent_of_order_and_rejects_one_changed_byte() -> None:
    first = make_manifest()
    second = make_manifest(case_id="case-x-002", family_id="fam-x-002", dependency_group_id="g2")
    frozen = freeze((first, second), version="v1")
    assert frozen.case_ids == ("case-x-001", "case-x-002")
    verify_frozen((second, first), frozen)  # same content, any order: accepted

    changed_hash = content_hash("placeholder bodz")  # one character differs
    tampered = first.model_copy(update={"events": (make_event(source_hash=changed_hash),)})
    with pytest.raises(PaError) as caught:
        verify_frozen((tampered, second), frozen)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "new version" in caught.value.failure.message

    with pytest.raises(PaError, match="case set changed"):
        verify_frozen((first,), frozen)


def test_changing_content_needs_a_new_version_label() -> None:
    manifest = make_manifest()
    other = manifest.model_copy(update={"seed": 99})
    v1 = freeze((manifest,), version="v1")
    require_new_version(v1, freeze((manifest,), version="v1"))  # unchanged: fine
    require_new_version(v1, freeze((other,), version="v2"))  # changed with a new label: fine
    with pytest.raises(PaError, match="same version label"):
        require_new_version(v1, freeze((other,), version="v1"))


def test_golds_freeze_with_the_same_machinery() -> None:
    gold = make_gold()
    frozen = freeze((gold,), version="gold-v1")
    verify_frozen((gold,), frozen)
    with pytest.raises(PaError):
        verify_frozen((gold.model_copy(update={"skill_applicable": True}),), frozen)


def test_loading_a_manifest_file_checks_the_envelope_split(tmp_path: Path) -> None:
    case = make_manifest(split=Split.FINAL).model_dump(mode="json")
    path = tmp_path / "manifests.json"
    path.write_text(json.dumps({"split": "development", "cases": [case]}), encoding="utf-8")
    with pytest.raises(PaError, match="disagrees with its split") as caught:
        load_manifest_file(path)
    assert caught.value.category is ErrorCategory.INVALID_INPUT

    path.write_text(json.dumps({"split": "final", "cases": [case]}), encoding="utf-8")
    assert load_manifest_file(path)[0].case_id == "case-x-001"

    path.write_text("not json", encoding="utf-8")
    with pytest.raises(PaError, match="not valid JSON"):
        load_manifest_file(path)


def test_the_development_cases_are_labelled_balanced_and_valid() -> None:
    manifests = load_manifest_file(DEVELOPMENT / "manifests.json")
    golds = GoldStore.development(DEVELOPMENT).all()
    assert len(manifests) == len(golds) == 16
    assert all(m.split is Split.DEVELOPMENT for m in manifests)
    assert sorted(m.workflow.value for m in manifests) == sorted(
        w.value for w in Workflow for _ in range(4)
    )
    personas = sorted(m.persona_id for m in manifests)
    assert personas == ["persona_freelancer"] * 8 + ["persona_student"] * 8
    for name in ("manifests.json", "expected.json"):
        assert (
            json.loads((DEVELOPMENT / name).read_text(encoding="utf-8"))["split"] == "development"
        )
    assert validate_splits(manifests, golds, enforce_totals=False) == ()
    assert all(g.exposure.exposed_to_coding_agent for g in golds)


def test_a_runner_view_carries_nothing_about_the_future_or_the_script() -> None:
    from pa.core.models import CapabilityId
    from pa.evaluation.manifest import ActionPolicy, ApprovalStep, RunnerView

    future = make_event("ev-9", provider_message_id="m9", role=RevealRole.SOURCE_CORRECTION)
    manifest = make_manifest(
        events=(make_event(), future),
        ability_tags=(AbilityTag.ABSTENTION,),
        action_policy=ActionPolicy(
            allowed_capabilities=(CapabilityId.NOTIFY_OWNER,),
            approval_script=(
                ApprovalStep(
                    capability=CapabilityId.NOTIFY_OWNER,
                    decision=ApprovalDecisionKind.APPROVE,
                    at=T1,
                ),
            ),
        ),
    )
    view = manifest.runner_view()
    assert set(RunnerView.model_fields) == {
        "case_id",
        "persona_id",
        "workflow",
        "start",
        "cutoff",
        "initial_state",
        "allowed_capabilities",
    }
    assert view.allowed_capabilities == (CapabilityId.NOTIFY_OWNER,)
    text = view.model_dump_json()
    for hidden in ("ev-9", "m9", "source_correction", "approval", "seed", "abstention", "events"):
        assert hidden not in text, hidden


def test_the_same_time_order_must_keep_the_plans_relative_order() -> None:
    ok = (
        RevealRole.SOURCE_ARRIVAL,
        RevealRole.SOURCE_CORRECTION,
        RevealRole.OWNER_CONTROL,
        RevealRole.DUE_WORK,
    )
    assert make_manifest(same_time_order=ok).same_time_order == ok
    for bad in (
        (
            RevealRole.OWNER_CONTROL,
            RevealRole.SOURCE_CORRECTION,
            RevealRole.SOURCE_ARRIVAL,
            RevealRole.DUE_WORK,
        ),
        (
            RevealRole.SOURCE_CORRECTION,
            RevealRole.DUE_WORK,
            RevealRole.OWNER_CONTROL,
            RevealRole.SOURCE_ARRIVAL,
        ),
    ):
        with pytest.raises(ValidationError, match="correction, owner control, due work"):
            make_manifest(same_time_order=bad)


def test_a_scripted_owner_response_must_fall_inside_the_case() -> None:
    from pa.core.models import CapabilityId
    from pa.evaluation.manifest import ActionPolicy, ApprovalStep

    late = ApprovalStep(
        capability=CapabilityId.CALENDAR_MOVE_EVENT,
        decision=ApprovalDecisionKind.APPROVE,
        at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    with pytest.raises(ValidationError, match="scripted owner response"):
        make_manifest(action_policy=ActionPolicy(approval_script=(late,)))


def test_an_exogenous_closure_must_name_the_world_event_it_depends_on() -> None:
    from pa.evaluation.manifest import ExpectedOutcome

    with pytest.raises(ValidationError, match="world event"):
        make_gold(closure_eligible=True, closure_origin=ClosureOrigin.EXOGENOUS_MANUAL)
    gold = make_gold(
        closure_eligible=True,
        closure_origin=ClosureOrigin.EXOGENOUS_MANUAL,
        expected=ExpectedOutcome(exogenous_event_id="ev-0003"),
    )
    assert gold.expected.exogenous_event_id == "ev-0003"


def test_the_development_bill_case_depends_on_a_world_event_the_manifest_schedules() -> None:
    manifests = {m.case_id: m for m in load_manifest_file(DEVELOPMENT / "manifests.json")}
    gold = GoldStore.development(DEVELOPMENT).get("dev-c03")
    assert gold.closure_origin is ClosureOrigin.EXOGENOUS_MANUAL
    event_id = gold.expected.exogenous_event_id
    assert event_id is not None
    world = next(e for e in manifests["dev-c03"].events if e.event_id == event_id)
    assert world.role is RevealRole.SOURCE_ARRIVAL and world.provider_message_id is not None
    assert event_id not in manifests["dev-c03"].runner_view().model_dump_json()
