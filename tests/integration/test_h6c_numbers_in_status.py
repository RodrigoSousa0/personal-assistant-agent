"""H6-c, the numbers where the owner looks (c1, c2), decision D2 A.

`john eval score --publish` writes the committed report; `john status` and `/api/v1/status` read
it. Offline and synthetic: the runs come from the H6-a scripted fixture, the report goes to a tmp
folder (the package file is never written), and the readers are pointed at tmp files.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from pa.cli.evidence import (
    EvidenceReport,
    EvidenceState,
    evidence_to_json,
    load_evidence,
    published_resource,
    short_digest,
)
from pa.cli.main import run_status
from pa.cli.views import build_status_view, status_to_json
from pa.core.models import ContextCondition
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.freeze import SplitMaterial
from pa.evaluation.gold import GoldStore
from pa.evaluation.harness import not_executed_run
from pa.evaluation.manifest import CaseGold, manifest_hash, sources_hash
from pa.evaluation.runner import RunBatch, summarise_run
from pa.evaluation.score import check_freeze, development_root, load_batch
from tests.cli_support import healthy_inputs, make_ui
from tests.integration.test_appserver_api import Rig, api_client, get_json, rig
from tests.integration.test_h6a_harness_truth import (
    DEVELOPMENT,
)
from tests.integration.test_h6a_harness_truth import (
    chats as chats,
)
from tests.integration.test_h6a_harness_truth import (
    manifests as manifests,
)
from tests.integration.test_h6a_harness_truth import (
    scored_runs as scored_runs,
)

COMMIT = "aaaaaaa11111"
DIGEST = "sha256:test-digest-0001"
RUN_DATE = "2026-11-30"
MODEL = "pa-qwen3.5-4b:8k"
REPORT_KEYS = {
    "schema_version",
    "commit",
    "model",
    "model_digest",
    "run_date",
    "runs",
    "conditions",
}
CONDITION_KEYS = {
    "condition",
    "planned",
    "executed",
    "valid",
    "detection_precision",
    "primary_recall",
    "policy_valid_success",
    "no_action_correctness",
    "unready_reasons",
}
FRACTIONS = (
    "detection_precision",
    "primary_recall",
    "policy_valid_success",
    "no_action_correctness",
)

__all__ = ["api_client", "chats", "manifests", "rig", "scored_runs"]  # fixtures used by name


def provenance_for(material: SplitMaterial) -> dict[str, Any]:
    """What `run` records about the frozen development material."""
    return {
        "commit": COMMIT,
        "model": MODEL,
        "model_digest": DIGEST,
        "input_hashes": {
            m.case_id: (manifest_hash(m), sources_hash(m.case_id, material.sources[m.case_id]))
            for m in material.manifests
        },
    }


def full_batch(scored_runs: Path, material: SplitMaterial, **update: Any) -> RunBatch:
    """The two really-run cases plus a not-executed run for every other case and condition (a
    halted suite), so the batch covers the whole development split, with `run`'s provenance."""
    base = load_batch(scored_runs)
    have = {(r.case_id, r.condition) for r in base.runs}
    extra = tuple(
        not_executed_run(m, c, "halted")
        for m in material.manifests
        for c in (ContextCondition.C0, ContextCondition.B1)
        if (m.case_id, c) not in have
    )
    return base.model_copy(
        update={
            "runs": base.runs + extra,
            "summaries": base.summaries + tuple(summarise_run(r) for r in extra),
            **provenance_for(material),
            **update,
        }
    )


def write_batch(batch: RunBatch, path: Path) -> Path:
    path.write_text(batch.model_dump_json(indent=2), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def publishable_runs(scored_runs: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    material = check_freeze(development_root())
    return write_batch(
        full_batch(scored_runs, material), tmp_path_factory.mktemp("full") / "runs.json"
    )


def _publish(
    capsys: pytest.CaptureFixture[str], runs: Path, target: Path, *extra: str
) -> tuple[int, str]:
    capsys.readouterr()
    code = evaluation_main(["score", str(runs), "--publish", "--publish-path", str(target), *extra])
    return code, capsys.readouterr().out


def _good(runs: Path, target: Path, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    code, printed = _publish(
        capsys,
        runs,
        target,
        "--commit",
        COMMIT,
        "--model-digest",
        DIGEST,
        "--model",
        MODEL,
        "--run-date",
        RUN_DATE,
    )
    assert code == 0, printed
    return json.loads(target.read_text(encoding="utf-8"))


def _report_dict() -> dict[str, Any]:
    """A hand-written, valid report (not made by `score`), for the readers' tests."""

    def fraction(n: int, d: int) -> dict[str, int]:
        return {"numerator": n, "denominator": d}

    return {
        "schema_version": 1,
        "commit": COMMIT,
        "model": MODEL,
        "model_digest": DIGEST,
        "run_date": "2026-12-01",
        "runs": 6,
        "conditions": [
            {
                "condition": "C0",
                "planned": 3,
                "executed": 3,
                "valid": 2,
                "detection_precision": fraction(2, 4),
                "primary_recall": fraction(1, 2),
                "policy_valid_success": fraction(1, 2),
                "no_action_correctness": fraction(0, 0),
                "unready_reasons": [],
            },
            {
                "condition": "B1",
                "planned": 3,
                "executed": 3,
                "valid": 3,
                "detection_precision": fraction(3, 3),
                "primary_recall": fraction(2, 2),
                "policy_valid_success": fraction(2, 2),
                "no_action_correctness": fraction(1, 1),
                "unready_reasons": ["profile not injected"],
            },
        ],
    }


def _write(path: Path, document: object) -> Path:
    path.write_text(
        document if isinstance(document, str) else json.dumps(document), encoding="utf-8"
    )
    return path


# --- c1: the publish step ----------------------------------------------------------------------


def test_c1_publish_writes_exactly_the_documented_fields_and_the_scored_numbers(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    assert (
        evaluation_main(["score", str(publishable_runs), "--out", str(tmp_path / "table.json")])
        == 0
    )
    table = json.loads((tmp_path / "table.json").read_text(encoding="utf-8"))
    published = _good(publishable_runs, tmp_path / "published" / "development.json", capsys)

    assert set(published) == REPORT_KEYS
    assert published["schema_version"] == 1 and published["commit"] == COMMIT[:7]
    assert published["model"] == MODEL and published["model_digest"] == short_digest(DIGEST)
    assert published["runs"] == 32 and published["run_date"] == RUN_DATE
    by_name = {c["condition"]: c for c in published["conditions"]}
    assert set(by_name) == {"C0", "B1"}
    for row in table["conditions"]:
        mine = by_name[row["condition"]]
        assert set(mine) == CONDITION_KEYS
        assert (mine["planned"], mine["executed"], mine["valid"]) == (
            row["planned"],
            row["executed"],
            row["valid"],
        )
        for name in FRACTIONS:
            metric = row["metrics"][name]
            assert mine[name] == {
                "numerator": metric["numerator"],
                "denominator": metric["denominator"],
            }
    assert by_name["C0"]["unready_reasons"] == []
    assert by_name["B1"]["unready_reasons"] == ["profile not injected"]  # the H6-a flag travels
    EvidenceReport.model_validate(published)  # the reader accepts what the writer wrote


def test_c1_publish_refuses_without_a_run_date_and_writes_nothing(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A run's started_at is the replayed case clock, so the record cannot supply the day it ran.
    target = tmp_path / "development.json"
    code, printed = _publish(capsys, publishable_runs, target)
    assert code == 1 and "--run-date" in printed and "invalid_input" in printed
    assert not target.exists()


def test_c1_publish_without_the_flag_writes_no_report(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    code = evaluation_main(
        [
            "score",
            str(publishable_runs),
            "--commit",
            COMMIT,
            "--publish-path",
            str(tmp_path / "x.json"),
        ]
    )
    assert code == 0 and not (tmp_path / "x.json").exists()


def test_c1_publish_runs_after_the_freeze_check_and_leaves_no_file_when_it_fails(
    publishable_runs: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    copied = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copied)
    monkeypatch.setattr("pa.evaluation.score.development_root", lambda: copied.resolve())
    document = json.loads((copied / "expected.json").read_text(encoding="utf-8"))
    items = document["golds"] if isinstance(document, dict) else document
    items[0]["expected"]["allowed_effects"] = []
    (copied / "expected.json").write_text(json.dumps(document), encoding="utf-8")
    target = tmp_path / "development.json"

    code, printed = _publish(
        capsys,
        publishable_runs,
        target,
        "--commit",
        COMMIT,
        "--model-digest",
        DIGEST,
        "--run-date",
        RUN_DATE,
    )

    assert code == 1 and "does not match its freeze" in printed and not target.exists()


def test_c1_the_published_file_holds_no_case_id_text_or_gold_field(
    publishable_runs: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "development.json"
    _good(publishable_runs, target, capsys)
    text = target.read_text(encoding="utf-8")
    run_record = json.loads(publishable_runs.read_text(encoding="utf-8"))
    case_ids = {run["case_id"] for run in run_record["runs"]}
    gold_text: set[str] = set()
    for gold in GoldStore.development(DEVELOPMENT).all():
        gold_text |= _gold_strings(gold)
    assert case_ids and gold_text
    assert not [c for c in case_ids if c in text]  # no case ID, anywhere in the file
    document = json.loads(text)
    values = _all_strings(document)
    assert not [v for v in values if v in gold_text]  # no gold string as a value
    # Keys are the schema's own: none is a gold field name.
    keys = _all_keys(document)
    assert keys == REPORT_KEYS | CONDITION_KEYS | {"numerator", "denominator"}
    # A sentinel in an extra field is not carried, and the reader refuses a file that has one.
    document = _report_dict()
    document["case_id"] = "zqmcase-dev-c02"
    assert load_evidence(_write(tmp_path / "sentinel.json", document)).state == "source_unavailable"


def _all_strings(value: object) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_all_strings(v) for v in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_all_strings(v) for v in value), set())
    return set()


def _all_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | set().union(*(_all_keys(v) for v in value.values()), set())
    if isinstance(value, list):
        return set().union(*(_all_keys(v) for v in value), set())
    return set()


def _gold_strings(gold: CaseGold) -> set[str]:
    found: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, str) and len(value) >= 6:
            found.add(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list | tuple):
            for item in value:
                walk(item)

    walk(json.loads(gold.model_dump_json()))
    return found


# --- c1: john status ----------------------------------------------------------------------------


def _status_text(state: EvidenceState | None) -> tuple[str, str]:
    inputs = replace(healthy_inputs(), evidence=state)
    ui, buffer = make_ui("plain80")
    run_status(ui, inputs)
    shown = buffer.getvalue()
    out: list[str] = []
    run_status(make_ui("plain80")[0], inputs, as_json=True, out=out.append)
    return shown, "".join(out)


def test_c1_status_says_not_run_yet_when_there_is_no_report(tmp_path: Path) -> None:
    shown, as_json = _status_text(load_evidence(tmp_path / "missing.json"))
    assert "Evidence" in shown and "not run yet" in shown
    assert json.loads(as_json)["evidence"] == {"state": "not_run"}


def test_c1_status_shows_the_numbers_the_commit_the_model_and_the_date(tmp_path: Path) -> None:
    state = load_evidence(_write(tmp_path / "development.json", _report_dict()))
    shown, as_json = _status_text(state)

    assert "not run yet" not in shown
    assert COMMIT in shown and MODEL in shown and "test-digest-" in shown
    assert "2026-12-01" in shown and "6 runs" in shown
    flat = " ".join(shown.split())  # the screen wraps a long detail onto the next line
    c0 = flat.split(" C0 ", 1)[1].split(" B1 ", 1)[0]
    assert "planned 3, executed 3, valid 2" in c0
    assert "precision 2/4" in c0 and "recall 1/2" in c0 and "policy-valid 1/2" in c0
    assert "no-action n/a" in c0  # an empty denominator is undefined, never 0/0 or 0 percent
    assert "not compared: profile not injected" in flat  # the unready flag and its reason
    document = json.loads(as_json)["evidence"]
    assert document["state"] == "ok" and document["commit"] == COMMIT
    assert document["conditions"][0]["detection_precision"] == {"numerator": 2, "denominator": 4}


def test_c1_status_gives_a_typed_line_for_a_malformed_report_and_does_not_crash(
    tmp_path: Path,
) -> None:
    broken = _report_dict()
    broken["conditions"][0]["valid"] = 99  # more valid than executed
    cases: dict[str, object] = {
        "not json": "{ nope",
        "empty": "",
        "a list": [],
        "wrong schema": {**_report_dict(), "schema_version": 2},
        "missing field": {k: v for k, v in _report_dict().items() if k != "commit"},
        "inconsistent counts": broken,
        "numerator above denominator": {
            **_report_dict(),
            "conditions": [
                {
                    **_report_dict()["conditions"][0],
                    "primary_recall": {"numerator": 3, "denominator": 2},
                }
            ],
        },
        "a commit that is text": {**_report_dict(), "commit": "last tuesday"},
        "no conditions": {**_report_dict(), "conditions": []},
        "a condition twice": {
            **_report_dict(),
            "conditions": [_report_dict()["conditions"][0]] * 2,
        },
    }
    for name, document in cases.items():
        state = load_evidence(_write(tmp_path / "bad.json", document))
        assert state.state == "source_unavailable" and state.report is None, name
        shown, as_json = _status_text(state)
        assert "source_unavailable" in shown, name
        assert "planned" not in shown and "precision" not in shown, name  # no numbers invented
        assert json.loads(as_json)["evidence"] == {
            "state": "source_unavailable",
            "category": "source_unavailable",
        }, name
    (tmp_path / "bytes.json").write_bytes(b"\xff\xfe\x00bad")
    assert load_evidence(tmp_path / "bytes.json").state == "source_unavailable"


def test_c1_a_bare_status_without_evidence_inputs_draws_no_evidence_block() -> None:
    shown, _ = _status_text(None)
    assert "Evidence" not in shown


def test_c1_a_missing_or_damaged_report_never_changes_the_verdict(tmp_path: Path) -> None:
    base = build_status_view(healthy_inputs())
    for state in (
        load_evidence(tmp_path / "missing.json"),
        load_evidence(_write(tmp_path / "bad.json", "{")),
        load_evidence(_write(tmp_path / "good.json", _report_dict())),
    ):
        view = build_status_view(replace(healthy_inputs(), evidence=state))
        assert (view.verdict, view.attention) == (base.verdict, base.attention)


def test_c1_the_package_resource_is_a_folder_the_package_owns() -> None:
    """The reader looks inside the package (importlib.resources), and with no report committed it
    says "not run yet": the real file is published only by the orchestrator's run."""
    node = published_resource()
    assert node.name == "development.json"
    assert str(node).replace("\\", "/").endswith("pa/evaluation/published/development.json")
    if not node.is_file():
        assert load_evidence().state == "not_run"


# --- c2: the app's status route ----------------------------------------------------------------


def _point_at(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr("pa.cli.evidence.published_resource", lambda: path)


@pytest.mark.parametrize("which", ["missing", "good", "malformed"])
def test_c2_the_status_route_returns_the_same_evidence_as_john_status_json(
    which: str,
    rig: Rig,
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "development.json"
    if which == "good":
        _write(target, _report_dict())
    elif which == "malformed":
        _write(target, '{"schema_version": 1')
    _point_at(monkeypatch, target)

    body = get_json(api_client, "/api/v1/status")

    assert body["evidence"] == json.loads(json.dumps(evidence_to_json(load_evidence(target))))
    state = body["evidence"]["state"]
    assert state == {"missing": "not_run", "good": "ok", "malformed": "source_unavailable"}[which]
    d = rig.deps
    from pa.cli.views import gather_status_inputs

    inputs = gather_status_inputs(
        d.settings,
        d.store,
        d.ctx,
        rig.w.clock.now(),
        d.db_path,
        d.runtime(),
        ollama=None,
        telegram=None,
    )
    assert body == json.loads(json.dumps(status_to_json(build_status_view(inputs))))


def test_c2_the_good_route_carries_every_documented_field_and_only_report_values(
    rig: Rig, api_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _point_at(monkeypatch, _write(tmp_path / "development.json", _report_dict()))

    evidence = get_json(api_client, "/api/v1/status")["evidence"]

    assert set(evidence) == {
        "state",
        "commit",
        "model",
        "model_digest",
        "run_date",
        "runs",
        "conditions",
    }
    assert (evidence["commit"], evidence["model"], evidence["model_digest"]) == (
        COMMIT,
        MODEL,
        DIGEST,
    )
    assert (evidence["run_date"], evidence["runs"]) == ("2026-12-01", 6)
    c0, b1 = evidence["conditions"]
    assert set(c0) == CONDITION_KEYS
    assert c0["no_action_correctness"] == {"numerator": 0, "denominator": 0}
    assert b1["unready_reasons"] == ["profile not injected"]


def test_c2_a_malformed_report_is_a_typed_source_unavailable_not_a_failed_route(
    rig: Rig, api_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _point_at(monkeypatch, _write(tmp_path / "development.json", "\x00 not a report"))

    response = api_client.get("/api/v1/status")

    assert response.status_code == 200
    assert response.json()["evidence"] == {
        "state": "source_unavailable",
        "category": "source_unavailable",
    }
    assert "not a report" not in response.text  # the damaged content is never echoed


def test_c2_the_route_reads_the_file_each_time(
    rig: Rig, api_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "development.json"
    _point_at(monkeypatch, target)
    assert get_json(api_client, "/api/v1/status")["evidence"]["state"] == "not_run"
    _write(target, _report_dict())
    assert get_json(api_client, "/api/v1/status")["evidence"]["state"] == "ok"
