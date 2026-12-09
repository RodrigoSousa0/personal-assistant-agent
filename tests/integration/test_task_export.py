"""SF-c idea 5: `john task export` writes one self-contained, escaped HTML proof file. Synthetic
data only; the world is the one `test_john_entry` uses."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from pa.cli.task_export import render_proof_html, write_proof
from pa.core.results import PaError
from pa.obligations.service import ObligationService
from tests.integration.test_command_parity import Rig, build
from tests.integration.test_john_entry import TITLE, call
from tests.integration.test_owner_commands import day, seed_obligation

NOW = datetime(2026, 12, 6, 9, 30, tzinfo=UTC)
ATTACK = '<script>alert("x")</script> & <img src=x onerror=1>'


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "home")
    seed_obligation(made.w, 9, TITLE, day(date(2026, 12, 24)))
    yield made
    made.w.store.close()


def id_of(rig: Rig) -> str:
    """The full ID: the seeded IDs hold an underscore, which a short handle cannot (real IDs are
    hex)."""
    (task,) = [
        o for o in ObligationService(rig.w.store).list_obligations(rig.w.ctx) if o.title == TITLE
    ]
    return task.obligation_id


def test_the_export_is_one_self_contained_page_with_the_task_and_its_trail(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, out = call(rig, monkeypatch, "task", "export", id_of(rig))
    target = rig.db.parent / f"john-task-{id_of(rig).partition('_')[2][:6]}.html"
    assert code == 0 and target.name in out
    page = target.read_text(encoding="utf-8")
    assert TITLE in page and "Full trail" in page and "Exported 2026-" in page
    assert "<script" not in page.lower()
    assert "http://" not in page and "https://" not in page
    assert "default-src 'none'" in page


def test_minimal_replies_hide_the_title_and_the_quotes(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PA_TELEGRAM_MINIMAL_REPLIES", "true")
    out = rig.db.parent / "minimal.html"
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(out))
    page = out.read_text(encoding="utf-8")
    assert code == 0 and TITLE not in page and "Synthetic source fixture" not in page
    assert "hidden (minimal replies)" in page


def test_an_unknown_handle_writes_nothing_and_fails(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, out = call(rig, monkeypatch, "task", "export", "ffffff")
    assert code == 1 and "No task matches" in out
    assert not list(rig.db.parent.glob("john-task-*.html"))


def test_an_existing_file_is_not_replaced_without_force(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = rig.db.parent / "proof.html"
    target.write_text("keep me", encoding="utf-8")
    code, out = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target))
    assert code == 1 and "already exists" in out
    assert target.read_text(encoding="utf-8") == "keep me"
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target), "--force")
    assert code == 0 and TITLE in target.read_text(encoding="utf-8")


def test_a_link_is_never_written_through_even_with_force(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = rig.db.parent / "elsewhere.txt"
    secret.write_text("keep me", encoding="utf-8")
    link = rig.db.parent / "proof.html"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("symlinks need a privilege here")
    for extra in ((), ("--force",)):
        code, out = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(link), *extra)
        assert code == 1 and "is a link" in out
    assert secret.read_text(encoding="utf-8") == "keep me"


def test_write_proof_refuses_a_link_where_symlinks_cannot_be_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "proof.html")
    with pytest.raises(PaError, match="is a link"):
        write_proof(tmp_path / "proof.html", "x", force=True)
    assert not (tmp_path / "proof.html").exists()


def test_a_git_working_tree_is_refused_unless_forced(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page holds quotes: the rule of `john memory export`, with `--force` as the way out."""
    tree = rig.db.parent / "repo"
    (tree / ".git").mkdir(parents=True)
    target = tree / "proof.html"
    code, out = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target))
    assert code == 1 and "outside the repository" in out and not target.exists()
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target), "--force")
    assert code == 0 and target.is_file()


def test_a_missing_folder_is_a_clear_error_and_leaves_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = rig.db.parent / "missing" / "proof.html"
    code, out = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target))
    assert code == 1 and "could not be written" in out
    assert not target.parent.exists()


def test_a_forced_write_leaves_no_temporary_file(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    target = rig.db.parent / "proof.html"
    target.write_text("old", encoding="utf-8")
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(target), "--force")
    assert code == 0 and TITLE in target.read_text(encoding="utf-8")
    assert not list(rig.db.parent.glob(".proof.html.*.tmp"))


def test_the_page_forbids_base_and_form_targets(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig))
    page = (rig.db.parent / f"john-task-{id_of(rig).partition('_')[2][:6]}.html").read_text(
        encoding="utf-8"
    )
    assert code == 0 and "base-uri 'none'; form-action 'none'" in page


def test_the_cli_shows_closes_when_once_the_trail_carries_awaiting(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Group a adds `awaiting` to `trail_to_json`; until it is merged this adds it by hand, so
    the same path is proved before and after the merge."""
    from pa.cli import program

    real = program.trail_to_json
    monkeypatch.setattr(
        program, "trail_to_json", lambda trail: real(trail) | {"awaiting": "payment_match"}
    )
    out = rig.db.parent / "awaiting.html"
    code, _ = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(out))
    page = out.read_text(encoding="utf-8")
    assert code == 0 and page.count("<dt>Closes when</dt><dd>a payment matches</dd>") == 1


def test_every_value_is_escaped() -> None:
    """A quote, a title and every other string carrying markup stays text."""
    trail = {
        "id": ATTACK,
        "state": ATTACK,
        "kind": ATTACK,
        "awaiting": ATTACK,
        "omitted": 0,
        "entries": [
            {"kind": "source", "at": ATTACK, "provider": ATTACK, "quote": ATTACK},
            {
                "kind": "action",
                "at": ATTACK,
                "action_id": ATTACK,
                "capability": ATTACK,
                "state": ATTACK,
                "payload_hash": "sha256:abcdef0123456789…",
            },
            {"kind": "dispatch", "action_id": ATTACK, "outcome": ATTACK},
            {"kind": ATTACK, "at": ATTACK, "label": ATTACK},
        ],
    }
    page = render_proof_html(title=ATTACK, trail=trail, exported_at=NOW, version=ATTACK)
    assert "<script" not in page.lower() and "<img" not in page
    assert "&lt;script&gt;" in page


def test_an_action_shows_six_hash_digits_its_outcome_and_the_closing_condition() -> None:
    trail = {
        "id": "obl_1",
        "state": "open",
        "kind": "travel",
        "awaiting": "booking_confirmation",
        "entries": [
            {
                "kind": "action",
                "at": "2026-12-01T10:00:00Z",
                "action_id": "act_1",
                "capability": "calendar_create_event",
                "state": "confirmed",
                "payload_hash": "sha256:abcdef0123456789…",
            },
            {"kind": "receipt", "action_id": "act_1", "phase": "verified"},
        ],
    }
    page = render_proof_html(title="T", trail=trail, exported_at=NOW, version="1.2.3")
    assert "<code>abcdef</code>" in page and "abcdef0" not in page
    assert "confirmed, receipt verified" in page
    assert "a booking confirmation arrives" in page
    assert "Exported 2026-12-06 09:30 UTC by John 1.2.3." in page


def test_a_trail_without_awaiting_still_renders() -> None:
    """Group a adds `awaiting`; until it is merged the key is simply absent."""
    page = render_proof_html(
        title="T", trail={"id": "obl_1", "entries": []}, exported_at=NOW, version="1"
    )
    assert "Closes when" in page and "No action was proposed." in page


def test_a_folder_given_as_out_gets_the_default_file_name_inside_it(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = rig.db.parent / "proofs"
    folder.mkdir()
    code, out = call(rig, monkeypatch, "task", "export", id_of(rig), "--out", str(folder))
    target = folder / f"john-task-{id_of(rig).partition('_')[2][:6]}.html"
    assert code == 0 and target.name in out
    assert TITLE in target.read_text(encoding="utf-8")
