"""D10 dataset builder: determinism, split discipline, leakage and permutation.

`finetune/dataset.py` is standard-library only and is loaded by file path (the finetune project is
not installed in the root environment). The checks that need the application's own types live in
`test_finetune_parity.py`.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

DATASET_PATH = Path(__file__).resolve().parents[2] / "finetune" / "dataset.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pa_finetune_dataset_under_test", DATASET_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


ds = _load()


@pytest.fixture(scope="module")
def dataset() -> Any:
    return ds.build_dataset(ds.DEFAULT_SEED)


# --- (1) deterministic build ---------------------------------------------------------------------


def test_same_seed_gives_identical_bytes_and_other_seed_differs(tmp_path: Path) -> None:
    first = ds.render_files(ds.build_dataset(7))
    second = ds.render_files(ds.build_dataset(7))
    assert first == second  # every file, manifest included, byte for byte
    other = ds.render_files(ds.build_dataset(8))
    assert other[ds.TRAIN_FILE] != first[ds.TRAIN_FILE]  # the seed is actually used

    ds.write_dataset(ds.build_dataset(7), tmp_path / "a")
    ds.write_dataset(ds.build_dataset(7), tmp_path / "b")
    for name in first:
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
        assert (tmp_path / "a" / name).read_bytes() == first[name]
    assert b"\r" not in b"".join(first.values())  # LF only, so hashes match on Windows


def test_default_seed_output_is_pinned() -> None:
    """A template or label edit changes these hashes. Update them on purpose, with Andrei's
    label review, never to make the test pass. 28 Oct: train and checks.inputs moved with the
    `triage-v1.3` system prompt; the labels file is unchanged."""
    files = ds.render_files(ds.build_dataset())
    assert {n: ds.sha256_hex(files[n]) for n in ds.HASHED_FILES} == {
        # pragma: allowlist nextline secret
        "train.jsonl": "bcab858342943ebee443f73ceaf2a15cb1b5cab366ec756570284630d673d9a4",
        # pragma: allowlist nextline secret
        "checks.inputs.jsonl": "c9635cab9d9247658363e858058b569490abb4f9d36cbdfd9654810683ddaaad",
        # pragma: allowlist nextline secret
        "checks.labels.jsonl": "a970e9c6243f748e7888aabd378dcc671d83f20539f02700be218bd56d4d94d9",
    }


def test_command_line_writes_the_files_and_prints_the_hashes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ds.main(["--out", str(tmp_path / "out")]) == 0
    printed = capsys.readouterr().out
    for name in ds.HASHED_FILES:
        assert ds.sha256_hex((tmp_path / "out" / name).read_bytes()) in printed
    assert ds.main(["--out", str(tmp_path / "again")]) == 0
    assert (tmp_path / "out" / ds.MANIFEST_FILE).read_bytes() == (
        tmp_path / "again" / ds.MANIFEST_FILE
    ).read_bytes()


# --- (2) counts and disjointness -----------------------------------------------------------------


def test_twenty_train_and_eight_check_windows(dataset: Any) -> None:
    assert len(dataset.split("train")) == 20
    assert len(dataset.split("check")) == 8
    assert len(dataset.windows) == 28
    assert [w.window_id for w in dataset.split("train")] == [f"train-{n:03d}" for n in range(1, 21)]
    assert [w.window_id for w in dataset.split("check")] == [f"check-{n:03d}" for n in range(1, 9)]


def test_splits_share_no_template_family(dataset: Any) -> None:
    train = {w.family for w in dataset.split("train")}
    check = {w.family for w in dataset.split("check")}
    assert train and check
    assert train.isdisjoint(check)


def test_splits_share_no_synthetic_identity_in_metadata_or_text(dataset: Any) -> None:
    train, check = dataset.split("train"), dataset.split("check")
    assert ds.TRAIN_POOL.values().isdisjoint(ds.CHECK_POOL.values())
    train_ids = {t for w in train for t in w.identities}
    check_ids = {t for w in check for t in w.identities}
    assert train_ids and check_ids
    assert train_ids.isdisjoint(check_ids)
    # The text itself, not only the metadata a template declares, must be free of the other side.
    train_text = "\n".join(w.message_text() for w in train)
    check_text = "\n".join(w.message_text() for w in check)
    assert not [t for t in train_ids if t in check_text]
    assert not [t for t in check_ids if t in train_text]
    # Every pool value that a window used is accounted for as an identity of that window.
    for w in dataset.windows:
        pool = ds.TRAIN_POOL if w.split == "train" else ds.CHECK_POOL
        used = {v for v in pool.values() if v in w.message_text()}
        assert used <= set(w.identities), (w.window_id, used - set(w.identities))


def test_validation_rejects_an_identity_leaking_across_splits(dataset: Any) -> None:
    leaky = dataset.split("check")[0]
    leaked_name = sorted(t for w in dataset.split("train") for t in w.identities)[0]
    message = dataclasses.replace(leaky.new[0], text=f"{leaky.new[0].text} {leaked_name}")
    windows = tuple(
        dataclasses.replace(w, new=(message,)) if w.window_id == leaky.window_id else w
        for w in dataset.windows
    )
    # The leak is in the text only: the template did not declare it in `identities`.
    with pytest.raises(ValueError, match="occurs in a check window"):
        ds.validate_dataset(dataclasses.replace(dataset, windows=windows))


def test_validation_rejects_a_shared_family(dataset: Any) -> None:
    check = dataset.split("check")[0]
    clash = dataclasses.replace(check, family=dataset.split("train")[0].family)
    windows = tuple(clash if w.window_id == check.window_id else w for w in dataset.windows)
    with pytest.raises(ValueError, match="template families in both splits"):
        ds.validate_dataset(dataclasses.replace(dataset, windows=windows))


def test_coverage_of_kinds_abstention_and_the_natal_case(dataset: Any) -> None:
    for split in ("train", "check"):
        kinds = {w.label["kind"] for w in dataset.split(split)}
        assert kinds == {"travel", "bill", "deadline", "meeting", "other"}, split
        assert {w.label["commitment"] for w in dataset.split(split)} >= {"invited", "none"}
    train = dataset.split("train")
    # A holiday name stays an uncertain label: "Natal" is copied, never turned into a date, and
    # at least one Natal window has no destination.
    natal = [w for w in train if "Natal" in w.message_text()]
    assert natal
    assert all(w.label["when_quote"] == "Natal" for w in natal)
    assert any(w.label["destination_quote"] is None for w in natal)
    # Abstention: some travel window keeps every quote null instead of inventing one.
    assert any(
        w.label["kind"] == "travel" and all(w.label[f] is None for f in ds.QUOTE_FIELDS)
        for w in train
    )
    check_easter = [w for w in dataset.split("check") if "Páscoa" in w.message_text()]
    assert check_easter
    assert all(w.label["when_quote"] == "Páscoa" for w in check_easter)


# --- labels and quotes (stdlib validators) -------------------------------------------------------


def test_every_non_null_quote_occurs_verbatim_and_validators_bite(dataset: Any) -> None:
    for w in dataset.windows:
        for field in ds.QUOTE_FIELDS:
            quote = w.label[field]
            assert quote is None or quote in w.message_text(), (w.window_id, field)
        ds.validate_label(w.label, w.message_text())
    label = dict(dataset.split("train")[0].label)
    with pytest.raises(ValueError, match="verbatim"):
        ds.validate_label({**label, "when_quote": "25 December"}, "o Natal")
    with pytest.raises(ValueError, match="fields"):
        ds.validate_label({k: label[k] for k in reversed(ds.LABEL_FIELDS)}, "text")
    with pytest.raises(ValueError, match="kind"):
        ds.validate_label({**label, "kind": "party"}, "text")
    with pytest.raises(ValueError, match="boolean"):
        ds.validate_label({**label, "owner_must_act": "yes"}, "text")


def test_files_have_the_declared_shapes(tmp_path: Path, dataset: Any) -> None:
    hashes = ds.write_dataset(dataset, tmp_path)
    train = ds.read_jsonl(tmp_path / ds.TRAIN_FILE)
    inputs = ds.read_jsonl(tmp_path / ds.CHECK_INPUTS_FILE)
    labels = ds.read_jsonl(tmp_path / ds.CHECK_LABELS_FILE)
    assert (len(train), len(inputs), len(labels)) == (20, 8, 8)
    for row in train:
        assert set(row) == {"id", "messages"}
        assert [m["role"] for m in row["messages"]] == ["system", "user", "assistant"]
        assert row["messages"][0]["content"] == ds.SYSTEM_PROMPT
        answer = json.loads(row["messages"][2]["content"])
        assert tuple(answer) == ds.LABEL_FIELDS  # field order is the model's writing order
    for row in inputs:
        assert set(row) == {"id", "messages"}
        assert [m["role"] for m in row["messages"]] == ["system", "user"]
    assert [r["id"] for r in labels] == [r["id"] for r in inputs]
    assert all(set(r) == {"id", "label"} for r in labels)
    manifest = json.loads((tmp_path / ds.MANIFEST_FILE).read_text(encoding="utf-8"))
    assert manifest["files"] == hashes
    assert manifest["counts"] == {"train": 20, "check": 8}
    assert manifest["prompt_version"] == ds.PROMPT_VERSION
    assert len(manifest["windows"]) == 28


# --- manifest hashes -----------------------------------------------------------------------------


def test_manifest_hashes_match_files_and_tampering_is_caught(tmp_path: Path, dataset: Any) -> None:
    ds.write_dataset(dataset, tmp_path)
    manifest = ds.verify_manifest(tmp_path)
    for name in ds.HASHED_FILES:
        assert manifest["files"][name] == ds.sha256_hex((tmp_path / name).read_bytes())
    train_file = tmp_path / ds.TRAIN_FILE
    train_file.write_bytes(train_file.read_bytes().replace(b"Natal", b"Pascoa", 1))
    with pytest.raises(ValueError, match="does not match the manifest"):
        ds.verify_manifest(tmp_path)
    with pytest.raises(ValueError, match="does not match the manifest"):
        ds.load_check_requests(tmp_path, n_shots=1)  # few-shot reads train.jsonl


# --- (5) duplicates ------------------------------------------------------------------------------


def test_a_duplicate_window_across_splits_is_rejected_ignoring_case_and_spacing() -> None:
    window = (
        "EARLIER messages (context only):\n  (none)\nNEW messages:\n  contact 10:00: Hello there"
    )
    ds.reject_duplicates([window], [window.replace("Hello", "Bye")])  # distinct: accepted
    with pytest.raises(ValueError, match="duplicate window"):
        ds.reject_duplicates([window], [window])
    with pytest.raises(ValueError, match="duplicate window"):
        ds.reject_duplicates([window], [window.upper().replace(" ", "  ")])
    with pytest.raises(ValueError, match="duplicate window"):  # also inside one split
        ds.reject_duplicates([window, window], [])


def test_a_check_window_copied_from_training_fails_validation(dataset: Any) -> None:
    # The copy trips the identity rule before the duplicate rule (it carries the donor's names);
    # the duplicate rule itself is covered above. Either way a leaked window cannot be built.
    donor = dataset.split("train")[0]
    check = dataset.split("check")[0]
    copy = dataclasses.replace(
        check,
        family=donor.family + "_copy",
        earlier=donor.earlier,
        new=donor.new,
        label=donor.label,
        identities=donor.identities,
    )
    windows = tuple(copy if w.window_id == check.window_id else w for w in dataset.windows)
    with pytest.raises(ValueError):
        ds.validate_dataset(dataclasses.replace(dataset, windows=windows))


# --- (4) leakage and label permutation -----------------------------------------------------------


def _permuted_copy(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst)
    labels = ds.read_jsonl(src / ds.CHECK_LABELS_FILE)
    rotated = [
        {"id": row["id"], "label": labels[(i + 3) % len(labels)]["label"]}
        for i, row in enumerate(labels)
    ]
    (dst / ds.CHECK_LABELS_FILE).write_bytes(ds.serialize_jsonl(rotated))


@pytest.mark.parametrize("n_shots", [0, 3])
def test_permuting_the_labels_leaves_the_requests_byte_identical(
    tmp_path: Path, dataset: Any, n_shots: int
) -> None:
    ds.write_dataset(dataset, tmp_path / "orig")
    _permuted_copy(tmp_path / "orig", tmp_path / "perm")
    # Not vacuous: the evaluator-side labels really differ ...
    assert (tmp_path / "orig" / ds.CHECK_LABELS_FILE).read_bytes() != (
        tmp_path / "perm" / ds.CHECK_LABELS_FILE
    ).read_bytes()
    with pytest.raises(ValueError, match="does not match the manifest"):
        ds.load_check_labels(tmp_path / "perm")
    # ... while the model-facing requests are the same bytes.
    before = ds.serialize_requests(ds.load_check_requests(tmp_path / "orig", n_shots))
    after = ds.serialize_requests(ds.load_check_requests(tmp_path / "perm", n_shots))
    assert before == after
    assert len(ds.load_check_requests(tmp_path / "orig", n_shots)) == 8


def test_building_requests_never_opens_the_labels_file(
    tmp_path: Path, dataset: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds.write_dataset(dataset, tmp_path)
    opened: list[str] = []
    real_read_bytes, real_read_text = Path.read_bytes, Path.read_text

    def spy_bytes(self: Path) -> bytes:
        opened.append(self.name)
        return real_read_bytes(self)

    def spy_text(self: Path, *args: Any, **kwargs: Any) -> str:
        opened.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", spy_bytes)
    monkeypatch.setattr(Path, "read_text", spy_text)
    ds.load_check_requests(tmp_path, n_shots=2)
    assert opened, "the spy saw no reads, so it proves nothing"
    assert ds.CHECK_LABELS_FILE not in opened


def test_no_label_string_occurs_in_the_request_bytes_beyond_the_window_text(
    tmp_path: Path, dataset: Any
) -> None:
    ds.write_dataset(dataset, tmp_path)
    requests = ds.load_check_requests(tmp_path)
    labels = ds.load_check_labels(tmp_path)
    blob = ds.serialize_requests(requests).decode("utf-8")
    scaffolding = blob
    for request in requests:
        for message in request["messages"]:
            scaffolding = scaffolding.replace(
                json.dumps(message["content"], ensure_ascii=False), ""
            )
    for label in labels.values():
        # Titles are written by the labeller, never by a window, so they are absent everywhere.
        assert label["title"] not in blob
        for value in (label["kind"], label["commitment"], label["title"]):
            assert value not in scaffolding
        for field in ds.QUOTE_FIELDS:
            if label[field] is not None:
                assert label[field] not in scaffolding
    # The ids, which are all that is left, carry no family or kind.
    assert [r["id"] for r in requests] == [f"check-{n:03d}" for n in range(1, 9)]
    families = {w.family for w in dataset.windows}
    assert not [f for f in families if f in blob]


def test_request_builder_refuses_rows_that_carry_anything_but_the_source_window(
    tmp_path: Path, dataset: Any
) -> None:
    ds.write_dataset(dataset, tmp_path)
    inputs = ds.read_jsonl(tmp_path / ds.CHECK_INPUTS_FILE)
    labels = ds.read_jsonl(tmp_path / ds.CHECK_LABELS_FILE)
    assert len(ds.build_check_requests(inputs)) == 8
    with pytest.raises(ValueError, match="id and messages only"):
        ds.build_check_requests([{**inputs[0], "label": labels[0]["label"]}])
    with pytest.raises(ValueError, match="id and messages only"):
        ds.build_check_requests([{**inputs[0], "family": "easter_plan"}])
    swapped = {
        **inputs[0],
        "messages": [dict(inputs[0]["messages"][0]), *inputs[0]["messages"][1:]],
    }
    swapped["messages"][0]["content"] += " The answer is travel."
    with pytest.raises(ValueError, match="declared system prompt"):
        ds.build_check_requests([swapped])
    assistant = {"role": "assistant", "content": labels[0]["label"]["title"]}
    with pytest.raises(ValueError, match="exactly system, user"):
        ds.build_check_requests([{**inputs[0], "messages": [*inputs[0]["messages"], assistant]}])
    train = ds.read_jsonl(tmp_path / ds.TRAIN_FILE)
    with pytest.raises(ValueError, match="system, user, assistant"):
        ds.build_check_requests(inputs, shots=[inputs[0]])  # a check is never a few-shot example
    shot_request = ds.build_check_requests(inputs[:1], shots=train[:2])[0]["messages"]
    assert [m["role"] for m in shot_request] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert shot_request[-1] == inputs[0]["messages"][1]  # the window to judge comes last
