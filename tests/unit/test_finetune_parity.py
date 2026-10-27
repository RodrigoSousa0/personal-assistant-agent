"""D10 labels and prompts agree with the application's own contracts.

`finetune/` may not import `pa`, so its copies of the prompt, the field names and the output schema
are pinned here against `pa.core.models.TriageExtraction` and `pa.ingest.triage_prompt`. If the
application changes either, this file fails until the finetune copies and the dataset are updated
together (and the label review is repeated).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from pa.core.models import Commitment, ObligationKind, TriageExtraction
from pa.ingest.triage_prompt import PROMPT_VERSION, SYSTEM_PROMPT, message_line, render_user_prompt

FINETUNE = Path(__file__).resolve().parents[2] / "finetune"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(
        f"pa_finetune_{name}_parity", FINETUNE / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ds = _load("dataset")
evaluate = _load("evaluate")


@pytest.fixture(scope="module")
def dataset() -> Any:
    return ds.build_dataset()


# --- (3) TriageExtraction parity ---------------------------------------------------------------


def test_label_fields_are_exactly_the_triage_extraction_fields_in_order() -> None:
    assert tuple(TriageExtraction.model_fields) == ds.LABEL_FIELDS
    assert set(ds.QUOTE_FIELDS) <= set(ds.LABEL_FIELDS)
    assert all(f.endswith("_quote") for f in ds.QUOTE_FIELDS)
    assert {f for f in ds.LABEL_FIELDS if f.endswith("_quote")} == set(ds.QUOTE_FIELDS)


def test_enum_values_match_the_application() -> None:
    assert {kind.value for kind in ObligationKind} == ds.KINDS
    assert {commitment.value for commitment in Commitment} == ds.COMMITMENTS
    assert evaluate.KINDS == ds.KINDS and evaluate.COMMITMENTS == ds.COMMITMENTS


def test_every_label_and_every_training_answer_validates_as_triage_extraction(
    dataset: Any,
) -> None:
    for window in dataset.windows:
        parsed = TriageExtraction.model_validate(dict(window.label))
        assert parsed.model_dump(mode="json") == dict(window.label)
    for row in ds.train_rows(dataset):
        answer = row["messages"][-1]["content"]
        parsed = TriageExtraction.model_validate_json(answer)
        window = next(w for w in dataset.windows if w.window_id == row["id"])
        assert parsed.model_dump(mode="json") == dict(window.label)
        assert answer == json.dumps(
            dict(window.label), ensure_ascii=False, separators=(",", ":")
        )  # compact, in field order
    for row in ds.check_label_rows(dataset):
        TriageExtraction.model_validate(row["label"])


def test_every_non_null_quote_occurs_verbatim_in_its_rendered_window(dataset: Any) -> None:
    for window in dataset.windows:
        rendered = ds.render_user_prompt(window)
        for field in ds.QUOTE_FIELDS:
            quote = window.label[field]
            if quote is not None:
                assert quote in rendered, (window.window_id, field, quote)
                assert quote in window.message_text()


def test_the_strict_output_checker_agrees_with_the_application_model(dataset: Any) -> None:
    good = dict(dataset.windows[0].label)
    assert evaluate.validate_output(json.dumps(good)) == (good, None)
    bad_outputs = [
        {**good, "kind": "party"},
        {**good, "commitment": "maybe"},
        {**good, "title": ""},
        {**good, "when_quote": ""},
        {**good, "when_quote": "x" * 201},
        {**good, "extra": 1},
        {k: v for k, v in good.items() if k != "title"},
    ]
    # Pydantic's lax mode would coerce the string "true"; the scorer is deliberately stricter,
    # because the model is asked for JSON and a string where a boolean belongs is a wrong output.
    assert evaluate.validate_output(json.dumps({**good, "owner_must_act": "true"}))[0] is None
    for bad in bad_outputs:
        with pytest.raises(ValueError):
            TriageExtraction.model_validate(bad)
        assert evaluate.validate_output(json.dumps(bad))[0] is None, bad


def test_the_hand_written_output_schema_matches_the_model_json_schema() -> None:
    real = TriageExtraction.model_json_schema()
    mine = evaluate.OUTPUT_SCHEMA
    assert set(mine["properties"]) == set(real["properties"])
    assert set(mine["required"]) == set(real["required"])
    assert mine["additionalProperties"] is real["additionalProperties"] is False
    defs = real.get("$defs", {})
    for field in ("kind", "commitment"):
        prop = real["properties"][field]
        reference = (prop.get("$ref") or prop["allOf"][0]["$ref"]).rsplit("/", 1)[-1]
        assert set(mine["properties"][field]["enum"]) == set(defs[reference]["enum"])
    for field in ds.QUOTE_FIELDS:
        types = {branch["type"] for branch in real["properties"][field]["anyOf"]}
        assert types == {"string", "null"}
        assert {b["type"] for b in mine["properties"][field]["anyOf"]} == types
    assert mine["properties"]["owner_must_act"]["type"] == "boolean"


# --- prompt parity -------------------------------------------------------------------------------


def test_prompt_is_the_applications_triage_prompt_and_the_dataset_version_is_known() -> None:
    assert ds.SYSTEM_PROMPT == SYSTEM_PROMPT
    # triage-v1.2 (D3.12) changed only how WhatsApp bodies and flagged messages render. The
    # dataset's instructions and unflagged user turns are byte-identical (the next test), so its
    # own label stays v1.1 until the dataset is regenerated; this pins the pair so that a
    # further prompt change cannot pass unnoticed.
    assert (ds.PROMPT_VERSION, PROMPT_VERSION) == ("triage-v1.1", "triage-v1.2")


def test_every_user_turn_is_what_the_application_would_render(dataset: Any) -> None:
    for window in dataset.windows:
        earlier = [message_line(m.author, m.time, m.text) for m in window.earlier]
        new = [message_line(m.author, m.time, m.text) for m in window.new]
        assert ds.render_user_prompt(window) == render_user_prompt(earlier, new), window.window_id
    # The same strings are what the files carry.
    contents = {
        row["id"]: row["messages"][1]["content"]
        for row in (*ds.train_rows(dataset), *ds.check_input_rows(dataset))
    }
    for window in dataset.windows:
        assert contents[window.window_id] == ds.render_user_prompt(window)
