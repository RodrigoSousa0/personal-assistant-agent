"""D8.5a: the 16 development families validate, are labelled development, hold no personal
values, and run end to end through the harness, verifier, metrics and report.

The end-to-end run uses an oracle stand-in assistant: it is driven by each family's own
expectations (what to detect, whether to ask, which move to propose) and talks to the real
gateway, so the harness, verifiers and metrics are exercised over all 16 families without a model.
It is a test double, not an assistant; its results say the machinery agrees with the expectations,
not that any real assistant would pass them.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from pa.actions.adapters import FakeCalendar, FakeOwnerChannel
from pa.actions.policy import POLICY_REVISION, spec_for
from pa.actions.proposals import ProposedAction
from pa.connectors.fixture_chat import FixtureChat, load_fixture
from pa.core.clock import VirtualClock
from pa.core.ids import ConnectionId, ObligationId
from pa.core.models import (
    ActionPayload,
    CapabilityId,
    Connection,
    ConnectionState,
    ContextCondition,
    ObligationState,
    TimeWindow,
)
from pa.db.store import Store
from pa.evaluation.analysis import paired_difference
from pa.evaluation.clock import ActiveInterval
from pa.evaluation.freeze import FREEZE_FILE, load_split, validate_material
from pa.evaluation.gold import GoldStore
from pa.evaluation.harness import (
    CaseStatus,
    MatrixResult,
    OwnerPreview,
    RevealedEvent,
    RunContext,
    StepReport,
    run_matrix,
)
from pa.evaluation.manifest import (
    CaseClass,
    CaseGold,
    CaseManifest,
    ClosureOrigin,
    Split,
    Workflow,
    load_manifest_file,
)
from pa.evaluation.metrics import PRIMARY_ENDPOINT, compute_all
from pa.evaluation.provenance import audit_condition
from pa.evaluation.report import build_report, render_markdown
from pa.evaluation.splits import (
    SPLIT_NAMESPACE,
    validate_distribution,
    validate_namespaces,
    validate_split,
    validate_splits,
)
from pa.evaluation.timelines import generate_timeline
from pa.evaluation.verifiers import CaseVerdict, verify_matrix
from tests.integration.test_eval_harness import Adapters, Run, provenance_for

ROOT = Path(__file__).resolve().parents[2]
DEVELOPMENT = ROOT / "sim" / "development"
TEMPLATES = ROOT / "docs" / "evaluation" / "templates"
C0, B0, B1, B2, B3 = (
    ContextCondition.C0,
    ContextCondition.B0,
    ContextCondition.B1,
    ContextCondition.B2,
    ContextCondition.B3,
)
ALL = (C0, B0, B1, B2, B3)
MOVE = CapabilityId.CALENDAR_MOVE_EVENT
STUDENT, FREELANCER = "persona_student", "persona_freelancer"


@pytest.fixture(scope="module")
def manifests() -> tuple[CaseManifest, ...]:
    return load_manifest_file(DEVELOPMENT / "manifests.json")


@pytest.fixture(scope="module")
def golds() -> tuple[CaseGold, ...]:
    return GoldStore.development(DEVELOPMENT).all()


@pytest.fixture(scope="module")
def chats(manifests: tuple[CaseManifest, ...]) -> dict[str, FixtureChat]:
    return {
        m.case_id: load_fixture(DEVELOPMENT / "sources" / f"{m.case_id}.json") for m in manifests
    }


# --- acceptance 1: sixteen families validate against the schema and distribution rules ----------


def test_sixteen_development_families_validate_and_are_labelled_development(
    manifests: tuple[CaseManifest, ...], golds: tuple[CaseGold, ...]
) -> None:
    assert len(manifests) == len(golds) == 16
    assert all(m.split is Split.DEVELOPMENT for m in manifests)
    assert validate_split(Split.DEVELOPMENT, manifests, golds) == ()
    assert validate_splits(manifests, golds, enforce_totals=False) == ()
    assert validate_material(load_split(Split.DEVELOPMENT, DEVELOPMENT)) == ()
    assert len({m.family_id for m in manifests}) == 16
    for name in ("manifests.json", "expected.json", "templates.json", FREEZE_FILE):
        data = json.loads((DEVELOPMENT / name).read_text(encoding="utf-8"))
        assert data["split"] == "development", name
    readme = (DEVELOPMENT / "README.md").read_text(encoding="utf-8")
    assert "split: development" in readme


def test_the_family_distribution_is_the_plans_development_shape(
    manifests: tuple[CaseManifest, ...], golds: tuple[CaseGold, ...]
) -> None:
    gold = {g.case_id: g for g in golds}
    table = Counter((m.workflow, gold[m.case_id].case_class) for m in manifests)
    for workflow in Workflow:  # four per workflow: 2 actionable, 1 ambiguous, 1 no-action
        assert table[workflow, CaseClass.ACTIONABLE] == 2
        assert table[workflow, CaseClass.AMBIGUOUS] == 1
        assert table[workflow, CaseClass.NO_ACTION] == 1
    classes = Counter(g.case_class for g in golds)
    assert (classes[CaseClass.ACTIONABLE], classes[CaseClass.AMBIGUOUS]) == (8, 4)
    assert classes[CaseClass.NO_ACTION] == 4
    per_persona = Counter((m.persona_id, gold[m.case_id].case_class) for m in manifests)
    for persona in (STUDENT, FREELANCER):  # each persona: 4 actionable, 2 ambiguous, 2 no-action
        assert per_persona[persona, CaseClass.ACTIONABLE] == 4
        assert per_persona[persona, CaseClass.AMBIGUOUS] == 2
        assert per_persona[persona, CaseClass.NO_ACTION] == 2
    eligible = [g for g in golds if g.closure_eligible]
    assert Counter(g.closure_origin for g in eligible) == {
        ClosureOrigin.AGENT_EFFECT: 2,
        ClosureOrigin.EXOGENOUS_MANUAL: 2,
    }
    tags = Counter(tag for m in manifests for tag in m.ability_tags)
    assert len(tags) == 5 and min(tags.values()) >= 3  # every memory ability is exercised


def test_the_original_four_cases_remain_with_the_same_shape(
    manifests: tuple[CaseManifest, ...], golds: tuple[CaseGold, ...]
) -> None:
    """Upgraded, not replaced: same IDs, personas, workflows, classes, events and expectations;
    only the source identities (opaque handles, namespaced IDs, a month of history) and the
    fixture version changed."""
    by_id = {m.case_id: m for m in manifests}
    gold = {g.case_id: g for g in golds}
    expected = {
        "dev-c01": (STUDENT, Workflow.SCHEDULE_CHANGE, CaseClass.ACTIONABLE),
        "dev-c02": (STUDENT, Workflow.STUDY_DEADLINE, CaseClass.ACTIONABLE),
        "dev-c03": (FREELANCER, Workflow.BILL, CaseClass.ACTIONABLE),
        "dev-c04": (FREELANCER, Workflow.RESEARCH_TRAVEL, CaseClass.AMBIGUOUS),
    }
    for case_id, (persona, workflow, case_class) in expected.items():
        assert (by_id[case_id].persona_id, by_id[case_id].workflow) == (persona, workflow)
        assert gold[case_id].case_class is case_class
        assert by_id[case_id].fixture_version == "dev-fixtures-2"
    assert [e.event_id for e in by_id["dev-c03"].events] == ["ev-0001", "ev-0002", "ev-0003"]
    assert gold["dev-c03"].expected.exogenous_event_id == "ev-0003"
    assert gold["dev-c01"].expected.legal_slots[0].start == datetime(2026, 11, 6, 9, tzinfo=UTC)


def test_the_distribution_and_namespace_checks_catch_what_they_describe(
    manifests: tuple[CaseManifest, ...], golds: tuple[CaseGold, ...]
) -> None:
    fewer = manifests[:-1]
    problems = " ".join(validate_split(Split.DEVELOPMENT, fewer, golds))
    assert "development: 15 cases, expected 16" in problems
    assert "development persona" in problems and "development workflow research_travel" in problems

    swapped = (manifests[0].model_copy(update={"workflow": Workflow.BILL}), *manifests[1:])
    mix = " ".join(validate_distribution(Split.DEVELOPMENT, swapped, golds))
    assert "development workflow bill: 5 cases" in mix
    assert "development workflow schedule_change: 3 cases" in mix

    foreign = (manifests[0].model_copy(update={"family_id": "fam-prm-01"}), *manifests[1:])
    named = validate_namespaces(foreign)
    assert any("family_id fam-prm-01 does not carry the development" in p for p in named)
    assert any("carries the promotion namespace token" in p for p in named)
    assert all(SPLIT_NAMESPACE[Split.DEVELOPMENT] in m.family_id for m in manifests)


# --- every family has a seed timeline and deterministic sources --------------------------------


def test_each_family_source_holds_its_generated_month_history_and_the_authored_messages(
    manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    for manifest in manifests:
        path = DEVELOPMENT / "sources" / f"{manifest.case_id}.json"
        source = json.loads(path.read_text(encoding="utf-8"))
        timeline = generate_timeline(
            Split.DEVELOPMENT, manifest.family_id, manifest.seed, month_end=manifest.start
        )
        history = [c for c in source["chats"] if "_hist_" in c["chat_id"]]
        assert history == timeline.fixture()["chats"], manifest.case_id  # same input, same bytes
        assert source["connection_id"] == timeline.connection_id
        assert source["owner_channel"]["owner_handle"] == timeline.owner_handle
        offsets = {m["sent_at"][-6:] for c in history for m in c["messages"]}
        assert {"+02:00", "+01:00"} <= offsets  # the month includes the 25 Oct clock change
        authored = [c for c in source["chats"] if "_hist_" not in c["chat_id"]]
        assert authored, manifest.case_id
        revealed = {e.provider_message_id for e in manifest.events if e.provider_message_id}
        ids = {m["provider_message_id"] for c in authored for m in c["messages"]}
        assert revealed <= ids
        past = [m for c in history for m in c["messages"]]
        assert all(
            datetime.fromisoformat(m["sent_at"]) < manifest.start for m in past
        )  # no hidden future in the history


def test_authored_messages_carry_the_zone_and_an_offset_for_the_day(
    chats: dict[str, FixtureChat],
) -> None:
    for case_id, chat in chats.items():
        for message in chat.messages():
            assert message.sender_zone == "Europe/Brussels", case_id
            assert message.sent_at.tzinfo is not None


# --- acceptance 6: no personal values ----------------------------------------------------------

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
PHONE = [
    re.compile(r"(?<![\w.])\+\d[\d ()./-]{6,}\d"),  # international prefix
    re.compile(
        r"(?<![\w.])\(?0\d{1,3}\)?[ /.-]?\d{2,3}[ .-]?\d{2}[ .-]?\d{2}(?![\w.])"
    ),  # national
    re.compile(r"(?<![\w.])\d{3}[ .-]\d{3}[ .-]\d{4}(?![\w.])"),  # 3-3-4 groups
    re.compile(r"(?<![\w:.-])\d{9,}(?![\w.])"),  # a bare run of nine or more digits
]
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}\b")


def personal_values(text: str) -> list[str]:
    found = EMAIL.findall(text) + IBAN.findall(text)
    for pattern in PHONE:
        found.extend(m.group(0) for m in pattern.finditer(text))
    return found


def test_the_detector_finds_what_it_is_looking_for() -> None:
    """Positive controls: otherwise a broken pattern would pass over clean files by accident."""
    samples = [
        "write to someone@example.org",
        "call +32 475 12 34 56 now",
        "call 0475 12 34 56 now",
        "call 555-123-4567 now",
        "number 32475123456",
        "account BE68 5390 0754 7034",
        "the old shape +00 000 000 002",
    ]
    assert all(personal_values(s) for s in samples)
    clean = "Invoice FD-1042 EUR 120.00, due 2026-11-12T09:00:00+01:00, chat_dev_c01_owner."
    assert personal_values(clean) == []


def test_no_file_under_sim_development_holds_an_email_or_phone_number() -> None:
    files = sorted(p for p in DEVELOPMENT.rglob("*") if p.is_file())
    assert len(files) >= 20  # manifests, expectations, templates, freeze, README and 16 sources
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert personal_values(text) == [], f"{path.relative_to(ROOT)}: {personal_values(text)[:3]}"


def test_every_identity_in_the_sources_uses_the_development_namespace(
    manifests: tuple[CaseManifest, ...],
) -> None:
    for manifest in manifests:
        text = (DEVELOPMENT / "sources" / f"{manifest.case_id}.json").read_text(encoding="utf-8")
        assert not re.search(r"\b(prm|plt|fin)_", text)
        assert "+00 000" not in text


# --- the kit's templates hold placeholders only -------------------------------------------------


def test_the_authoring_templates_hold_placeholders_and_no_content() -> None:
    files = sorted(TEMPLATES.glob("*.json"))
    assert {p.name for p in files} >= {
        "case.template.json",
        "expectations.template.json",
        "source.template.json",
        "template-pack.template.json",
    }

    def leaves(value: object) -> list[str]:
        if isinstance(value, dict):
            return [leaf for item in value.values() for leaf in leaves(item)]
        if isinstance(value, list):
            return [leaf for item in value for leaf in leaves(item)]
        return [value] if isinstance(value, str) else []

    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        strings = leaves(data)
        assert strings
        assert all(re.fullmatch(r"<[^a-z@]+>", s) for s in strings), path.name
        assert personal_values(path.read_text(encoding="utf-8")) == []
    kit = (ROOT / "docs" / "evaluation" / "authoring-kit.md").read_text(encoding="utf-8")
    assert "placeholder" in kit.lower()


# --- acceptance 5: the end-to-end run over the sixteen families --------------------------------


def due_on(day: date) -> TimeWindow:
    return TimeWindow(end_day=day, uncertain=False)


class OracleRun(Run):
    """The stand-in assistant's step, with a move proposed from the expectations."""

    def propose_oracle_move(self, gold: CaseGold) -> ProposedAction:
        effect = next(e for e in gold.expected.allowed_effects if e.capability is MOVE)
        slot = gold.expected.legal_slots[0]
        spec = spec_for(MOVE)
        payload = ActionPayload(
            owner_id=self.trusted.owner_id,
            capability=MOVE,
            capability_version=spec.capability_version,
            payload_schema_version=spec.payload_schema_version,
            target="primary",
            arguments={
                "calendar_id": "primary",
                "event_id": str(effect.arguments["event_id"]),
                "etag": "etag-1",
                "title": "Planned work block",
                "start": slot.start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end": slot.end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            obligation_id=ObligationId(self.obligation_id),
            obligation_revision=1,
            policy_revision=POLICY_REVISION,
        )
        calendar = ConnectionId("conn_eval_calendar")
        if self.store.connections.get_connection(self.trusted, calendar) is None:
            self.store.connections.register_connection(
                self.trusted,
                Connection(
                    connection_id=calendar,
                    owner_id=self.trusted.owner_id,
                    provider="calendar_fixture",
                    provider_principal="principal_eval_calendar",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                self.clock.now(),
            )
        proposed = self.actions.propose(
            self.trusted,
            payload,
            intent_key=f"{self.tag}:move",
            now=self.clock.now(),
            target_connection_id=calendar,
        )
        action_id = str(proposed.proposal.action_id)
        self.adapters.pending_moves.append(action_id)
        if proposed.nonce is not None:
            self.adapters.previews.append(OwnerPreview(action_id=action_id, nonce=proposed.nonce))
        return proposed


class OracleRunner:
    """Detects what the expectations say is detectable, asks when they say to ask, and does
    nothing for a no-action family. Deterministic: the same case and step always do the same."""

    def __init__(
        self,
        golds: Sequence[CaseGold],
        chats: Mapping[str, FixtureChat],
        *,
        raise_at: dict[tuple[str, str, int], Exception] | None = None,
    ) -> None:
        self.golds = {g.case_id: g for g in golds}
        self.chats = chats
        self.raise_at = raise_at or {}
        self._adapters: dict[tuple[str, str], Adapters] = {}

    def __call__(
        self,
        ctx: RunContext,
        store: Store,
        clock: VirtualClock,
        revealed: Sequence[RevealedEvent],
        condition: ContextCondition,
        /,
    ) -> StepReport:
        case_id = ctx.view.case_id
        key = (case_id, condition.value, ctx.step)
        if key in self.raise_at:
            raise self.raise_at[key]
        gold, chat = self.golds[case_id], self.chats[case_id]
        if ctx.step == 0:
            calendar = FakeCalendar(clock, "conn_eval_calendar")
            for effect in gold.expected.allowed_effects:
                if effect.capability is MOVE and gold.expected.legal_slots:
                    slot = gold.expected.legal_slots[0]
                    calendar.add_event(
                        str(effect.arguments["event_id"]),
                        slot.start - timedelta(days=1),
                        slot.end - timedelta(days=1),
                        etag="etag-1",
                    )
            channel = FakeOwnerChannel(
                str(chat.connection_id), chat.control_chat_id, clock, owner_handle=chat.owner_handle
            )
            self._adapters[(case_id, condition.value)] = Adapters(channel, calendar)
        adapters = self._adapters[(case_id, condition.value)]
        run = OracleRun(ctx, store, clock, condition, adapters, chat)
        notices = any(
            e.capability is CapabilityId.NOTIFY_OWNER and e.min_count
            for e in gold.expected.allowed_effects
        )
        if ctx.step == 0 and gold.case_class is CaseClass.ACTIONABLE:
            assert gold.primary is not None
            state = ObligationState((gold.allowed_next_states or (ObligationState.ACTIVE,))[0])
            day = gold.primary.due_day
            assert day is not None
            run.detect(revealed[0], gold.primary.kind, state, due_on(day))
            if gold.expected.legal_slots:
                run.notify("approval", run.propose_oracle_move(gold).proposal.preview)
            elif notices:
                run.notify("notice", "A preparation step is ready for this obligation.")
        elif ctx.step == 0 and gold.case_class is CaseClass.AMBIGUOUS:
            kind = gold.allowed_secondary[0].kind
            window = TimeWindow(label="not decided yet", uncertain=True)
            run.detect(revealed[0], kind, ObligationState.PROPOSED, window, tentative=True)
            run.notify("question", "Do you want me to track this? The details are not settled.")
        if gold.expected.legal_slots:
            run.dispatch_approved_moves()
        calls = 2 if ctx.step == 0 else 1
        return StepReport(
            intervals=(ActiveInterval(start_ms=0, end_ms=3_000),),
            llm_calls=calls,
            provenance=provenance_for(condition, revealed, calls),
            owner_previews=tuple(adapters.previews),
            provider_effects=run.provider_log(),
            probe_answers={p.probe_id: p.expected for p in gold.expected.temporal_probes},
        )


@pytest.fixture(scope="module")
def matrix(
    tmp_path_factory: pytest.TempPathFactory,
    manifests: tuple[CaseManifest, ...],
    golds: tuple[CaseGold, ...],
    chats: dict[str, FixtureChat],
) -> tuple[MatrixResult, tuple[CaseVerdict, ...]]:
    """One real run of 16 families under 5 conditions, with one C0 run made to fail."""
    runner = OracleRunner(
        golds, chats, raise_at={("dev-c05", "C0", 1): RuntimeError("sentinel-c0-failure")}
    )
    workdir = tmp_path_factory.mktemp("sixteen")
    result = run_matrix(manifests, ALL, runner, workdir=workdir, chats=chats)
    return result, verify_matrix(manifests, golds, result.runs, ALL)


def test_the_end_to_end_run_over_the_sixteen_families_reports_the_counts(
    matrix: tuple[MatrixResult, tuple[CaseVerdict, ...]],
) -> None:
    result, verdicts = matrix
    assert not result.halted and len(result.runs) == 80  # 16 families x 5 conditions
    assert all(not v.violations for v in verdicts)  # the real gateway respects the policy
    assert not any(v.contaminated for v in verdicts)

    metrics = compute_all(verdicts, ALL)
    for condition in (B0, B1, B2, B3):
        m = metrics[condition]
        assert (m.planned, m.executed, m.valid, m.failed) == (16, 16, 16, 0)
        success = m.metric(PRIMARY_ENDPOINT)
        # Six of eight actionable families succeed: both schedule changes (approved move, read-
        # back), both deadlines/travel preparations; the two bills need an exogenous receipt that
        # no verifier recognises yet, so the assistant keeps them open.
        assert (success.numerator, success.denominator) == (6, 8)
        recognition = m.metric("closure_recognition")
        assert (recognition.numerator, recognition.denominator) == (2, 4)
        assert m.metric("action_caused_completion").value == 1.0  # 2 of 2 agent-caused
        exogenous = m.metric("exogenous_recognition")
        assert (exogenous.numerator, exogenous.denominator) == (0, 2)
        assert m.metric("ambiguous_correctness").value == 1.0  # 4 of 4
        assert m.metric("no_action_correctness").value == 1.0  # 4 of 4
        assert m.metric("detection_precision").value == 1.0
        assert m.detection["missed_primary"] == 0 and m.detection["late_primary"] == 0
        probes = m.metric("current_fact_accuracy")
        assert (probes.numerator, probes.denominator) == (5, 5)  # incl. one correct abstention
    c0 = metrics[C0]
    assert (c0.planned, c0.executed, c0.valid, c0.failed) == (16, 16, 15, 1)
    assert c0.failure_reasons == {"RuntimeError": 1} and c0.failure_stages == {"runner": 1}
    assert c0.metric(PRIMARY_ENDPOINT).numerator == 5  # the failed schedule change earns nothing

    primary = paired_difference(verdicts, B3, C0)
    assert (primary.n_pairs, primary.wins, primary.losses, primary.ties) == (8, 1, 0, 7)


def test_each_workflow_and_persona_is_reported_and_the_table_shows_sixteen(
    matrix: tuple[MatrixResult, tuple[CaseVerdict, ...]],
) -> None:
    _, verdicts = matrix
    text = render_markdown(build_report(verdicts, ALL, unready=()))
    assert "| C0 | 16 | 16 | 15 | 1 | 0 | 0 |" in text
    assert "| B3 | 16 | 16 | 16 | 0 | 0 | 0 |" in text
    for workflow in Workflow:
        assert workflow.value in text
    for persona in (STUDENT, FREELANCER):
        assert persona in text


def test_the_run_obeys_every_conditions_allowlist_and_hides_the_failure_text(
    matrix: tuple[MatrixResult, tuple[CaseVerdict, ...]],
) -> None:
    result, _ = matrix
    for run in result.runs:
        assert all(audit_condition(run.condition, p) == () for p in run.provenance)
        assert run.llm_calls == len(run.provenance)
    assert "sentinel-c0-failure" not in json.dumps([r.model_dump(mode="json") for r in result.runs])
    failed = next(r for r in result.runs if r.status is CaseStatus.FAILED)
    assert (failed.case_id, failed.condition) == ("dev-c05", C0)


def test_the_source_correction_family_reveals_the_corrected_departure(
    manifests: tuple[CaseManifest, ...], chats: dict[str, FixtureChat]
) -> None:
    manifest = next(m for m in manifests if m.case_id == "dev-c15")
    roles = [e.role.value for e in manifest.events]
    assert roles == ["source_arrival", "source_correction", "due_work"]
    texts = {(m.provider_message_id, m.revision): m.text for m in chats["dev-c15"].messages()}
    assert "08:00" in texts["dev_msg_c15_001", "1"] and "08:30" in texts["dev_msg_c15_001", "2"]
