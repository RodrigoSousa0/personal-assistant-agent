"""D11.2 part 2: `john onboard` through the entry, and the Google section.

The onboarding world is D3.18's own (fake Bot API, in-memory keyring, virtual clock, scripted
console). Google is faked at the two edges that need a person or a network: the browser consent
(`run_google_command`) and the account the provider names. Everything is synthetic.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from pa import app
from pa.cli.program import ProgramSeams
from pa.connectors.google_auth import (
    CLIENT_ID_KEY,
    CLIENT_SECRET_KEY,
    GRANTED_SCOPES_KEY,
    REFRESH_TOKEN_KEY,
)
from pa.core.models import RuntimeMode
from pa.ops import onboard
from pa.ops.onboard import StepState, onboarding_status, run_onboard
from pa.ops.secrets import SecretStore
from tests.integration.test_john_cli import ScriptedRich
from tests.integration.test_john_entry import Script
from tests.integration.test_onboard import ScriptedConsole, World, make_world
from tests.integration.test_onboarding import MAILBOX, FakePrincipals

CLIENT_SECRET_VALUE = "SYNTHETIC-client-secret-value"  # pragma: allowlist secret


def entry(
    world: World, *argv: str, tty: bool = False, lines: tuple[str, ...] = ()
) -> tuple[int, str]:
    out = io.StringIO()
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=Script(*lines),
        stdin_tty=lambda: tty,
        onboard=world.seams(),
        secrets=world.secrets,
    )
    with contextlib.redirect_stdout(out):
        code = app.main(list(argv), prog="john", seams=seams)
    return code, out.getvalue()


def test_non_interactive_lists_what_is_missing_with_one_action_each(tmp_path: Path) -> None:
    """Acceptance 2: on a fresh directory, exactly which sections are missing and the next
    action for each; nothing is prompted and nothing is written."""
    world = make_world(tmp_path)
    code, out = entry(world, "onboard", "--non-interactive")
    assert code == 1
    assert out.startswith("John AI setup · what is left\n") or out.startswith("John AI setup")
    for section, action in (
        ("Settings", "john onboard settings"),
        ("Your data", "john onboard instance"),
        ("Telegram", "john onboard telegram"),
    ):
        assert section in out and action in out
    assert "Flow: quickstart." in out  # D11.7c: the guided quickstart, and it says so
    assert "Sources" in out.split("Flow:")[0]  # the optional accounts step is listed
    assert not world.env_path.exists() and not world.data_dir.exists()  # nothing was written
    assert world.fake.calls == []  # and Telegram was not asked


def test_the_json_form_names_every_section_and_exits_one_while_a_required_one_is_missing(
    tmp_path: Path,
) -> None:
    world = make_world(tmp_path)
    code, out = entry(world, "onboard", "--non-interactive", "--json")
    document = json.loads(out)
    assert code == 1 and document["schema"] == 1
    names = [row["name"] for row in document["sections"]]
    assert names[:4] == ["settings", "doctor", "instance", "telegram"]
    assert "sources" in names and "model" in names and "skills" in names  # D11.7c
    assert "google" not in names and "travel" not in names  # google is inside sources
    code, out = entry(world, "onboard", "--non-interactive", "--json", "--flow", "advanced")
    names = [row["name"] for row in json.loads(out)["sections"]]
    assert "travel" in names and "model" in names


def test_without_a_terminal_onboard_does_not_prompt(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    code, out = entry(world, "onboard")  # no flag, no terminal
    assert code == 1 and "what is left" in out and not world.env_path.exists()
    assert out.count("No terminal, so nothing was asked.") == 1  # said once, and only here


def test_a_finished_setup_lists_everything_done_and_exits_zero(tmp_path: Path) -> None:
    world = make_world(tmp_path)
    world.console = ScriptedRich(answers=["owner_alice"], secrets=[world_token()])  # type: ignore[assignment]
    assert world.run() == 0
    code, out = entry(world, "onboard", "--non-interactive")
    assert code == 0 and "Everything is set up. Start John AI: john run" in out


def world_token() -> str:
    from tests.integration.telegram_support import TOKEN

    return TOKEN


# --- the Google section -------------------------------------------------------------------------


def client_file(folder: Path) -> Path:
    path = folder / "client_secret_synthetic.json"
    path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "1234567890-abcdefghijklmnop.apps.googleusercontent.com",
                    "client_secret": CLIENT_SECRET_VALUE,
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def fake_consent(calls: list[str]) -> Callable[..., int]:
    """What the browser consent leaves behind: a refresh token and the granted scopes."""

    def consent(
        args: argparse.Namespace,
        emit: Callable[[str], None],
        *,
        secret_store: SecretStore,
        **_: object,
    ) -> int:
        calls.append(args.google_command)
        secret_store.set(REFRESH_TOKEN_KEY, "synthetic-refresh")
        secret_store.set(GRANTED_SCOPES_KEY, "synthetic-scopes")
        emit("granted scopes: synthetic")
        return 0

    return consent


def google_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: RuntimeMode
) -> tuple[World, list[str]]:
    world = make_world(tmp_path, mode=mode)
    calls: list[str] = []
    monkeypatch.setattr(onboard, "run_google_command", fake_consent(calls))
    return world, calls


def run_advanced(world: World, console: ScriptedRich, section: str | None, flow: str | None) -> int:
    world.console = console  # type: ignore[assignment]  # the world reads the pairing code from it
    seams = world.seams()
    seams.google_principals = FakePrincipals()
    seams.synthetic = True
    return run_onboard(
        section,
        non_interactive=False,
        console=console,
        seams=seams,
        flow=flow,
    )


def test_a_full_quickstart_run_leaves_google_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    console = ScriptedRich(answers=["owner_alice"], secrets=[world_token()])
    assert run_advanced(world, console, None, "quickstart") == 0, console.text
    assert console.states("google") == [] and calls == []


def test_the_advanced_flow_imports_the_client_consents_and_connects_both_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 2, interactive half for the new section: scripted answers, fakes at the edges."""
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    path = client_file(tmp_path)
    console = ScriptedRich(
        answers=["owner_alice", "personal", "", "y", str(path)], secrets=[world_token()]
    )
    assert run_advanced(world, console, None, "advanced") == 0, console.text
    assert calls == ["consent"]
    assert world.secrets.get(CLIENT_ID_KEY) is not None
    assert world.secrets.get(CLIENT_SECRET_KEY) == CLIENT_SECRET_VALUE
    assert CLIENT_SECRET_VALUE not in console.text and str(path) not in console.text
    assert console.states("google: client") == [StepState.DONE]
    assert console.states("google: consent") == [StepState.START, StepState.DONE]
    assert console.states("google: gmail") == [StepState.DONE]
    assert console.states("google: google_calendar") == [StepState.DONE]
    statuses = {
        s.name: s
        for s in onboarding_status(
            world.settings(world.env_path),
            env_path=world.env_path,
            secrets=world.secrets,
            guard=world.seams().guard,
            ollama_transport=world.ollama_transport(),
            advanced=True,
        )
    }
    # Google is connected; WhatsApp (optional, declined) keeps the umbrella step open.
    assert not statuses["sources"].done and not statuses["sources"].required
    assert statuses["sources"].detail.startswith("Gmail and Google Calendar connected")


def test_running_the_google_section_again_does_nothing_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    first = ScriptedRich(
        answers=["owner_alice", "personal", "", "y", str(client_file(tmp_path))],
        secrets=[world_token()],
    )
    assert run_advanced(world, first, None, "advanced") == 0
    again = ScriptedRich(answers=[], secrets=[])
    assert run_advanced(world, again, None, "advanced") == 0, again.text
    assert calls == ["consent"]  # once only
    assert "already done" in again.text and again.states("google: client") == []


def test_google_resumes_after_a_consent_that_did_not_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    setup = ScriptedRich(answers=["owner_alice"], secrets=[world_token()])
    assert run_advanced(world, setup, None, "quickstart") == 0, setup.text
    console = ScriptedRich(answers=[str(client_file(tmp_path))], secrets=[])
    monkeypatch.setattr(onboard, "run_google_command", lambda *a, **k: 1)  # the browser step fails
    assert run_advanced(world, console, "google", None) == 1
    assert "Google did not finish the sign-in" in console.text
    assert "john onboard google" in console.text
    monkeypatch.setattr(onboard, "run_google_command", fake_consent(calls))
    again = ScriptedRich(answers=[], secrets=[])
    assert run_advanced(world, again, "google", None) == 0, again.text
    assert again.states("google: client") == []  # the client was already stored
    assert calls == ["consent"]


def test_in_a_full_advanced_run_a_google_failure_is_a_to_do_and_the_run_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google is optional: it fails without ending the run, and the summary lists it as to do."""
    world, _ = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    console = ScriptedRich(
        answers=["owner_alice", "personal", "", "y", str(tmp_path / "nope.json")],
        secrets=[world_token()],
    )
    assert run_advanced(world, console, None, "advanced") == 0, console.text
    assert console.states("sources")[-1] is StepState.TODO
    assert "lient file is missing or not valid JSON" in console.text
    assert "john onboard google" in console.text


def test_demo_mode_never_connects_a_real_google_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    console = ScriptedRich(answers=["owner_alice", "fixture"], secrets=[world_token()])
    assert run_advanced(world, console, None, "advanced") == 0, console.text
    seams = world.seams()  # not synthetic: this is what a missed PA_MODE=personal looks like
    plain = ScriptedConsole()
    code = run_onboard("google", non_interactive=False, console=plain, seams=seams)
    assert code == 1 and "demo mode never connects a real Google account" in plain.text
    assert calls == [] and world.secrets.get(CLIENT_ID_KEY) is None


def test_a_missing_or_wrong_client_file_stops_with_the_one_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, calls = google_world(tmp_path, monkeypatch, RuntimeMode.PERSONAL)
    setup = ScriptedRich(answers=["owner_alice"], secrets=[world_token()])
    assert run_advanced(world, setup, None, "quickstart") == 0, setup.text
    console = ScriptedRich(answers=[str(tmp_path / "nope.json")], secrets=[])
    assert run_advanced(world, console, "google", None) == 1
    assert "lient file is missing or not valid JSON" in console.text
    assert "john onboard google" in console.text and calls == []
    assert MAILBOX not in console.text
