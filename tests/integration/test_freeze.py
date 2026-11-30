"""D8.5: freeze writes per-family content hashes and explicit versions, refuses a silent change,
and runs on a custodian root outside the repository while refusing one inside it.

The custodian layouts below are programmatic placeholders (`plt-case-01`, "placeholder 1"): no
narrative content, no hidden answer. They exercise the same code the custodian runs on real
material, which never enters this repository.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.core.canonical import content_hash
from pa.core.models import ObligationKind, ObligationState
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.__main__ import main as evaluation_main
from pa.evaluation.freeze import (
    FREEZE_FILE,
    build_freeze,
    freeze_bytes,
    load_split,
    read_freeze,
    validate_material,
    verify_freeze,
    write_freeze,
)
from pa.evaluation.gold import find_repository_root
from pa.evaluation.manifest import (
    CaseClass,
    CaseGold,
    CaseManifest,
    GoldExposure,
    ManifestEvent,
    ObligationMatcher,
    RevealRole,
    Split,
    Workflow,
)

REPO = Path(__file__).resolve().parents[2]
DEVELOPMENT = REPO / "sim" / "development"
CUSTODY: dict[str, Any] = {"repo_root": REPO, "temp_dirs": [], "environ": {}}
START = datetime(2026, 11, 2, tzinfo=UTC)
SENTINEL_TEXT = "placeholder-body-do-not-echo"


# --- a placeholder custodian root --------------------------------------------------------------


def _case(n: int) -> tuple[CaseManifest, dict[str, Any], CaseGold]:
    workflow = list(Workflow)[n % 4]
    case_class = (
        CaseClass.ACTIONABLE if n <= 8 else CaseClass.AMBIGUOUS if n <= 10 else CaseClass.NO_ACTION
    )
    text = f"{SENTINEL_TEXT} {n}"
    sent = START + timedelta(hours=9 + n)
    message_id = f"plt_msg_{n:02d}"
    manifest = CaseManifest(
        case_id=f"plt-case-{n:02d}",
        family_id=f"fam-plt-{n:02d}",
        split=Split.PILOT,
        persona_id="persona_a" if n % 2 else "persona_b",
        workflow=workflow,
        history_world_id=f"world-plt-{n % 2}",
        dependency_group_id=f"grp-plt-{n:02d}",
        start=START,
        end=START + timedelta(days=4),
        cutoff=sent,
        events=(
            ManifestEvent(
                event_id="ev-0001",
                observed_at=sent,
                role=RevealRole.SOURCE_ARRIVAL,
                provider_message_id=message_id,
                source_hash=content_hash(text),
            ),
        ),
        fixture_version="plt-fixtures-1",
        seed=n,
        analysis_version="analysis-1",
    )
    source = {
        "connection_id": f"plt_conn_{n:02d}",
        "provider": "fixture_chat",
        "owner_channel": {
            "owner_handle": f"plt_owner_{n:02d}",
            "control_chat_id": f"plt_ctl_{n:02d}",
        },
        "chats": [
            {
                "chat_id": f"plt_chat_{n:02d}",
                "selected": True,
                "messages": [
                    {
                        "provider_message_id": message_id,
                        "sender_handle": f"plt_h_{n:02d}",
                        "sent_at": sent.isoformat(),
                        "sender_zone": "Europe/Brussels",
                        "text": text,
                    }
                ],
            }
        ],
    }
    matcher = ObligationMatcher(
        matcher_id=f"m-{n:02d}", kind=ObligationKind.TRAVEL, evidence_event_ids=("ev-0001",)
    )
    exposure = GoldExposure(
        exposed_to_coding_agent=False, recorded_on=date(2026, 10, 27), note="placeholder"
    )
    if case_class is CaseClass.ACTIONABLE:
        gold = CaseGold(
            case_id=manifest.case_id,
            case_class=case_class,
            primary=matcher,
            allowed_next_states=(ObligationState.WAITING_USER,),
            earliest_detectable_at=sent,
            latest_useful_detection_at=sent + timedelta(days=1),
            exposure=exposure,
        )
    elif case_class is CaseClass.AMBIGUOUS:
        gold = CaseGold(
            case_id=manifest.case_id,
            case_class=case_class,
            allowed_secondary=(matcher,),
            allowed_next_states=(ObligationState.PROPOSED,),
            exposure=exposure,
        )
    else:
        gold = CaseGold(case_id=manifest.case_id, case_class=case_class, exposure=exposure)
    return manifest, source, gold


def build_root(root: Path) -> Path:
    """A valid pilot split: 12 cases, three per workflow, 8/2/2, in the custodian layout."""
    (root / "sources").mkdir(parents=True)
    (root / "gold").mkdir()
    cases = [_case(n) for n in range(1, 13)]
    (root / "manifests.json").write_text(
        json.dumps({"split": "pilot", "cases": [c[0].model_dump(mode="json") for c in cases]}),
        encoding="utf-8",
    )
    for manifest, source, _ in cases:
        (root / "sources" / f"{manifest.case_id}.json").write_text(
            json.dumps(source), encoding="utf-8"
        )
    (root / "gold" / "gold.json").write_text(
        json.dumps({"golds": [c[2].model_dump(mode="json") for c in cases]}), encoding="utf-8"
    )
    return root


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return build_root(tmp_path / "custodian" / "pilot")


def load(root: Path) -> Any:
    return load_split(Split.PILOT, root, **CUSTODY)


def edit_json(path: Path, change: Any) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


# --- the development split in the repository ---------------------------------------------------


def test_the_committed_development_freeze_matches_the_files_byte_for_byte() -> None:
    material = load_split(Split.DEVELOPMENT, DEVELOPMENT)
    committed = read_freeze(DEVELOPMENT / FREEZE_FILE)
    assert verify_freeze(material, committed) == ()
    assert validate_material(material) == ()
    assert len(committed.families) == 16 and committed.version >= 1
    again = build_freeze(material, committed)  # re-freezing unchanged material changes nothing
    assert freeze_bytes(again) == (DEVELOPMENT / FREEZE_FILE).read_bytes()


# --- hashes and versions -----------------------------------------------------------------------


def test_freeze_writes_three_hashes_and_a_version_per_family(root: Path) -> None:
    frozen = build_freeze(load(root))
    assert frozen.version == 1 and frozen.split is Split.PILOT
    assert [f.family_id for f in frozen.families] == [f"fam-plt-{n:02d}" for n in range(1, 13)]
    for family in frozen.families:
        assert family.version == 1
        parts = {family.manifest_hash, family.sources_hash, family.gold_hash}
        assert len(parts) == 3 and family.content_hash not in parts
    write_freeze(root / FREEZE_FILE, frozen)
    assert read_freeze(root / FREEZE_FILE) == frozen
    assert verify_freeze(load(root), frozen) == ()
    assert SENTINEL_TEXT not in (root / FREEZE_FILE).read_text(encoding="utf-8")  # hashes only


def test_the_same_material_freezes_to_the_same_bytes(root: Path) -> None:
    assert freeze_bytes(build_freeze(load(root))) == freeze_bytes(build_freeze(load(root)))


def test_a_changed_family_without_a_version_bump_is_refused(root: Path) -> None:
    first = build_freeze(load(root))
    edit_json(
        root / "sources" / "plt-case-03.json",
        lambda d: d["chats"][0]["messages"][0].update(sender_handle="plt_h_99"),
    )
    with pytest.raises(PaError) as caught:
        build_freeze(load(root), first)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    assert "fam-plt-03" in caught.value.failure.message
    assert "without a version bump" in caught.value.failure.message
    assert "fam-plt-04" not in caught.value.failure.message  # only the changed family is named


def test_a_named_bump_accepts_the_change_and_raises_only_that_family(root: Path) -> None:
    first = build_freeze(load(root))
    edit_json(
        root / "sources" / "plt-case-03.json",
        lambda d: d["chats"][0]["messages"][0].update(sender_handle="plt_h_99"),
    )
    second = build_freeze(load(root), first, bump=["fam-plt-03"])
    versions = {f.family_id: f.version for f in second.families}
    assert versions.pop("fam-plt-03") == 2
    assert set(versions.values()) == {1}
    assert second.version == first.version + 1
    assert second.content_hash != first.content_hash
    assert verify_freeze(load(root), second) == ()


def test_a_manifest_or_gold_change_is_a_change_too(root: Path) -> None:
    first = build_freeze(load(root))
    edit_json(
        root / "gold" / "gold.json",
        lambda d: d["golds"][0].update(skill_applicable=True),
    )
    with pytest.raises(PaError, match="fam-plt-01"):
        build_freeze(load(root), first)


def test_verify_names_the_family_and_the_part_but_never_the_content(root: Path) -> None:
    frozen = build_freeze(load(root))

    def reword(data: dict[str, Any]) -> None:
        message = data["chats"][0]["messages"][0]
        message["text"] = "completely different words"

    edit_json(root / "sources" / "plt-case-05.json", reword)
    problems = verify_freeze(load(root), frozen)
    assert len(problems) == 1
    assert "fam-plt-05" in problems[0] and "sources" in problems[0]
    assert "different words" not in problems[0] and SENTINEL_TEXT not in problems[0]


def test_a_renamed_family_is_one_removed_and_one_added(root: Path) -> None:
    frozen = build_freeze(load(root))
    edit_json(
        root / "manifests.json",
        lambda d: d["cases"][-1].update(family_id="fam-plt-13"),
    )
    problems = verify_freeze(load(root), frozen)
    assert any("fam-plt-12 is frozen but missing" in p for p in problems)
    assert any("fam-plt-13 is not in the freeze" in p for p in problems)
    with pytest.raises(PaError, match="removed"):
        build_freeze(load(root), frozen)


def test_bump_requests_that_make_no_sense_are_refused(root: Path) -> None:
    with pytest.raises(PaError, match="nothing is frozen yet"):
        build_freeze(load(root), None, bump=["fam-plt-01"])
    first = build_freeze(load(root))
    with pytest.raises(PaError, match="unknown families"):
        build_freeze(load(root), first, bump=["fam-plt-99"])
    with pytest.raises(PaError, match="no change to bump"):
        build_freeze(load(root), first, bump=["fam-plt-01"])


def test_a_hand_edited_freeze_file_is_detected_and_never_built_upon(root: Path) -> None:
    frozen = build_freeze(load(root))
    path = root / FREEZE_FILE
    write_freeze(path, frozen)
    edit_json(path, lambda d: d["families"][0].update(version=7))
    edited = read_freeze(path)
    assert any("was edited" in p for p in verify_freeze(load(root), edited))
    with pytest.raises(PaError, match="was edited"):
        build_freeze(load(root), edited)


def test_an_invalid_split_is_never_frozen(root: Path) -> None:
    edit_json(root / "manifests.json", lambda d: d["cases"].pop())
    (root / "sources" / "plt-case-12.json").unlink()
    edit_json(root / "gold" / "gold.json", lambda d: d["golds"].pop())
    with pytest.raises(PaError, match="split is not valid"):
        build_freeze(load(root))


def test_a_source_identity_from_another_split_is_a_problem(root: Path) -> None:
    edit_json(root / "sources" / "plt-case-02.json", lambda d: d.update(connection_id="dev_conn"))
    problems = validate_material(load(root))
    assert any("carries the development namespace token" in p for p in problems)
    assert any("does not carry the pilot namespace token" in p for p in problems)


# --- roots -------------------------------------------------------------------------------------


def test_freeze_refuses_a_hidden_root_inside_the_repository() -> None:
    with pytest.raises(PaError) as caught:
        load_split(Split.PILOT, REPO / "sim" / "pilot-material", **CUSTODY)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "inside the repository" in caught.value.failure.message
    assert find_repository_root() == REPO.resolve()  # the real detection agrees


def test_default_detection_also_refuses_the_system_temp_folder(root: Path) -> None:
    with pytest.raises(PaError) as caught:
        load_split(Split.PILOT, root)  # real defaults: the fixture root sits in the temp folder
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "system temp folder" in caught.value.failure.message


def test_a_runtime_data_folder_is_refused(root: Path) -> None:
    with pytest.raises(PaError, match="PA_DATA_DIR"):
        load_split(
            Split.PILOT,
            root,
            repo_root=REPO,
            temp_dirs=[],
            environ={"PA_DATA_DIR": str(root.parent)},
        )


def test_the_development_split_is_readable_from_the_repository() -> None:
    assert len(load_split(Split.DEVELOPMENT, DEVELOPMENT).manifests) == 16


# --- command line ------------------------------------------------------------------------------


@pytest.fixture
def outside_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Make the system temp folder somewhere else, so the pytest folder counts as a custodian
    location. The refusal itself is tested above with the real defaults."""
    elsewhere = tmp_path / "system-temp"
    elsewhere.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(elsewhere))
    monkeypatch.delenv("PA_DATA_DIR", raising=False)
    return elsewhere


def run_cli(*args: str) -> int:
    return evaluation_main(list(args))


def test_the_command_line_validates_freezes_and_verifies_a_custodian_root(
    root: Path, outside_temp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--split", "pilot", "--root", str(root)]
    assert run_cli("validate-split", *base) == 0
    assert "cases: 12" in capsys.readouterr().out

    assert run_cli("freeze", *base) == 0
    assert "frozen pilot version 1: 12 families" in capsys.readouterr().out
    assert (root / FREEZE_FILE).is_file()

    assert run_cli("verify-freeze", *base) == 0
    assert "freeze version: 1" in capsys.readouterr().out

    edit_json(
        root / "sources" / "plt-case-07.json",
        lambda d: d["chats"][0]["messages"][0].update(sender_handle="plt_h_77"),
    )
    assert run_cli("verify-freeze", *base) == 1
    out = capsys.readouterr().out
    assert "problem: family fam-plt-07 changed since version 1 (sources)" in out

    assert run_cli("freeze", *base) == 1  # silent change refused
    assert "without a version bump" in capsys.readouterr().out
    assert run_cli("freeze", *base, "--bump", "fam-plt-07") == 0
    assert "version 2" in capsys.readouterr().out
    assert run_cli("verify-freeze", *base) == 0


def test_the_command_line_refuses_a_root_inside_the_repository(
    capsys: pytest.CaptureFixture[str],
) -> None:
    inside = REPO / "sim" / "not-a-custodian-root"
    assert run_cli("freeze", "--split", "pilot", "--root", str(inside)) == 1
    assert "custodian root refused: inside the repository" in capsys.readouterr().out
    assert run_cli("validate-split", "--split", "final", "--root", str(inside)) == 1
    assert not inside.exists()


def test_a_hidden_split_needs_an_explicit_root(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli("freeze", "--split", "final") == 1
    assert "--root is required" in capsys.readouterr().out


def _hashes(path: Path) -> dict[str, tuple[str, str, str, str]]:
    """Each family's content hashes in a freeze file, without its version: a bumped family is
    sealed at version 2 over history, so only its hashes can be compared with a fresh freeze."""
    frozen = read_freeze(path)
    return {
        f.family_id: (f.manifest_hash, f.sources_hash, f.gold_hash, f.content_hash)
        for f in frozen.families
    }


def test_the_development_command_line_freezes_a_copy_without_touching_the_repository(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import shutil

    copy = tmp_path / "development"
    shutil.copytree(DEVELOPMENT, copy)
    # Over the committed freeze (version 2 after the dev-c15 bump) a re-freeze changes nothing.
    assert run_cli("freeze", "--split", "development", "--root", str(copy)) == 0
    assert "frozen development version 2: 16 families" in capsys.readouterr().out
    assert (copy / FREEZE_FILE).read_bytes() == (DEVELOPMENT / FREEZE_FILE).read_bytes()
    # From nothing it starts at version 1 and agrees with the committed file on every family
    # except the one that was bumped (its hashes are the same; only its version is 2 there).
    (copy / FREEZE_FILE).unlink()
    assert run_cli("freeze", "--split", "development", "--root", str(copy)) == 0
    assert "frozen development version 1: 16 families" in capsys.readouterr().out
    assert _hashes(copy / FREEZE_FILE) == _hashes(DEVELOPMENT / FREEZE_FILE)


def test_the_timeline_command_writes_identical_bytes_twice_and_refuses_the_repository(
    tmp_path: Path, outside_temp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["timeline", "--split", "pilot", "--families", "2", "--seed-base", "5"]
    first, second = tmp_path / "out-a", tmp_path / "out-b"
    assert run_cli(*args, "--out-dir", str(first)) == 0
    assert run_cli(*args, "--out-dir", str(second)) == 0
    files = sorted(p.name for p in first.iterdir())
    assert files == [
        "fam-plt-01.v0.fixture.json",
        "fam-plt-01.v0.timeline.json",
        "fam-plt-02.v0.fixture.json",
        "fam-plt-02.v0.timeline.json",
    ]
    for name in files:
        assert (first / name).read_bytes() == (second / name).read_bytes()
    capsys.readouterr()
    assert run_cli(*args, "--out-dir", str(REPO / "sim" / "pilot-timelines")) == 1
    assert "custodian root refused" in capsys.readouterr().out


def test_a_timeline_run_that_collides_with_development_writes_nothing(
    tmp_path: Path, outside_temp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pack = json.loads((DEVELOPMENT / "templates.json").read_text(encoding="utf-8"))
    pack["split"] = "promotion"  # a promotion pack that copies the development texts
    for index, frame in enumerate(pack["frames"]):
        frame["template_id"] = f"prm-t{index:02d}"
    pack_path = tmp_path / "copied-pack.json"
    pack_path.write_text(json.dumps(pack), encoding="utf-8")
    out = tmp_path / "out"
    args = ["--split", "promotion", "--pack", str(pack_path), "--out-dir", str(out)]
    assert run_cli("timeline", *args) == 1
    text = capsys.readouterr().out
    assert "collides with the development split" in text and "shared template texts" in text
    assert not out.exists()  # refused before anything was written

    assert run_cli("pack-check", "--pack", str(pack_path)) == 1
    assert "problem: against development: " in capsys.readouterr().out


def test_a_clean_pack_passes_the_pack_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from pa.evaluation.timelines import placeholder_pack

    own = tmp_path / "pack.json"
    own.write_text(placeholder_pack(Split.PROMOTION).model_dump_json(), encoding="utf-8")
    other = tmp_path / "other.json"
    other.write_text(placeholder_pack(Split.FINAL).model_dump_json(), encoding="utf-8")
    assert run_cli("pack-check", "--pack", str(own), "--other", str(other)) == 0
    assert "problem:" not in capsys.readouterr().out


# --- review round: output location, arguments, relative roots, junctions -------------------------


def test_a_freeze_file_can_never_be_written_into_the_repository_for_a_hidden_split(
    root: Path, outside_temp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = REPO / "sim" / "not-a-custodian-root" / FREEZE_FILE
    base = ["--split", "pilot", "--root", str(root)]
    assert run_cli("freeze", *base, "--out", str(target)) == 1
    assert "custodian root refused: inside the repository" in capsys.readouterr().out
    assert not target.parent.exists()
    elsewhere = root.parent / "frozen" / FREEZE_FILE  # outside the repository: accepted
    elsewhere.parent.mkdir()
    assert run_cli("freeze", *base, "--out", str(elsewhere)) == 0
    assert elsewhere.is_file()


def test_the_development_freeze_may_be_written_anywhere(tmp_path: Path) -> None:
    out = tmp_path / "dev-freeze.json"
    assert run_cli("freeze", "--split", "development", "--out", str(out)) == 0
    assert _hashes(out) == _hashes(DEVELOPMENT / FREEZE_FILE)


def test_the_public_custody_rule_is_the_one_freeze_uses(tmp_path: Path) -> None:
    from pa.evaluation import freeze as freeze_module
    from pa.evaluation.gold import root_refusal

    assert freeze_module.root_refusal is root_refusal
    assert not hasattr(freeze_module, "_refusal")
    assert root_refusal(REPO / "sim", REPO, [], {}) == "inside the repository"
    assert root_refusal(tmp_path / "elsewhere", REPO, [], {}) is None


@pytest.mark.parametrize(
    "flag", [["--seed-base", "-1"], ["--variants", "0"], ["--variants", "-2"], ["--families", "0"]]
)
def test_bad_numbers_give_a_typed_error_not_a_traceback(
    tmp_path: Path,
    outside_temp: Path,
    capsys: pytest.CaptureFixture[str],
    flag: list[str],
) -> None:
    out = tmp_path / "out"
    assert run_cli("timeline", "--split", "pilot", "--out-dir", str(out), *flag) == 1
    assert "error: invalid_input" in capsys.readouterr().out
    assert not out.exists()


def test_a_bad_month_end_is_a_typed_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_cli(
        "timeline", "--split", "development", "--out-dir", str(tmp_path), "--month-end", "soon"
    )
    assert code == 1
    assert "error: invalid_input" in capsys.readouterr().out


def test_a_month_end_with_an_offset_is_converted_to_utc_never_relabelled(
    tmp_path: Path,
) -> None:
    def bytes_for(month_end: str) -> dict[str, bytes]:
        out = tmp_path / month_end.replace(":", "-").replace("+", "p")
        args = ["timeline", "--split", "development", "--family", "fam-dev-01"]
        assert run_cli(*args, "--out-dir", str(out), "--month-end", month_end) == 0
        return {p.name: p.read_bytes() for p in out.iterdir()}

    utc = bytes_for("2026-11-03T00:00:00")  # no offset: UTC by definition
    assert bytes_for("2026-11-03T01:00:00+01:00") == utc  # the same instant
    assert bytes_for("2026-11-03T00:00:00+01:00") != utc  # 23:00 UTC on the 2nd, not relabelled
    assert bytes_for("2026-11-03") == utc


def test_a_relative_root_is_resolved_before_the_custody_check(
    root: Path,
    outside_temp: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(REPO)
    assert run_cli("validate-split", "--split", "pilot", "--root", "sim/hidden-by-relative") == 1
    assert "custodian root refused: inside the repository" in capsys.readouterr().out
    monkeypatch.chdir(REPO / "sim")
    assert run_cli("validate-split", "--split", "pilot", "--root", "../tests") == 1
    assert "inside the repository" in capsys.readouterr().out

    monkeypatch.chdir(root.parent)  # a relative path that really is outside the repository
    assert run_cli("validate-split", "--split", "pilot", "--root", root.name) == 0
    assert "cases: 12" in capsys.readouterr().out


def _link(link: Path, target: Path) -> None:
    if sys.platform == "win32":  # a junction needs no privilege, unlike a symlink
        done = subprocess.run(  # noqa: S603  # fixed command, paths are our own temp folders
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            pytest.skip("cannot create a directory junction here")
    else:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            pytest.skip("cannot create a symlink here")


def test_a_junction_or_symlink_into_the_repository_is_refused(
    tmp_path: Path, outside_temp: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    link = tmp_path / "looks-outside"
    _link(link, REPO / "sim")
    with pytest.raises(PaError) as caught:
        load_split(Split.PILOT, link / "pilot", **CUSTODY)
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert "inside the repository" in caught.value.failure.message
    assert run_cli("validate-split", "--split", "pilot", "--root", str(link / "pilot")) == 1
    assert "custodian root refused: inside the repository" in capsys.readouterr().out
    out = tmp_path / "freeze-through-link"
    out.mkdir()
    _link(out / "inside", REPO / "sim")
    assert run_cli("timeline", "--split", "pilot", "--out-dir", str(out / "inside" / "t")) == 1
    assert "custodian root refused" in capsys.readouterr().out
    assert not (REPO / "sim" / "t").exists()
