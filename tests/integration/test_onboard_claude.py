"""D1.7c: `john onboard claude` shows what leaves the machine, asks yes or no and only then stores
the key, in the keyring only; the other sections read as done or not for the hosted provider.
Synthetic data only; the provider is never contacted."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from pa.core.results import PaError
from pa.ops import onboard
from pa.ops.config import HOSTED_KEY_NAME
from pa.ops.onboard import SectionStatus, SetupSummary, SummaryRow, onboarding_status
from pa.ops.secrets import SecretStore
from tests.integration.test_onboard import (
    ScriptedConsole,
    World,
    fresh_answers,
    make_world,
)

KEY = "sk-ant-synthetic-key-0123456789abcdef"
USERINFO = "owner:hunter2-synthetic"


@dataclass
class OrderedConsole(ScriptedConsole):
    """Remembers what had been said when each question was asked."""

    said_at_question: list[int] = field(default_factory=list)

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self.said_at_question.append(len(self.kinds))
        return super().confirm(prompt, default=default)


def world_with(tmp_path: Path, **console: Any) -> World:
    world = make_world(tmp_path)
    world.console = OrderedConsole(**console)
    return world


def collector(lines: list[str]):  # type: ignore[no-untyped-def]  # a tiny helper
    return lambda text, **_kind: lines.append(text)


def claude_status(world: World) -> SectionStatus:
    (found,) = onboarding_status(
        world.settings(world.env_path), secrets=world.secrets, sections=("claude",)
    )
    return found


def everything_on_disk(root: Path) -> str:
    return "\n".join(path.read_text(errors="ignore") for path in root.rglob("*") if path.is_file())


# --- 1. the section and its disclosure ------------------------------------------------------------


def test_the_claude_section_is_optional_advanced_only_and_listed() -> None:
    section = next(s for s in onboard._SECTIONS if s.name == "claude")
    assert section.required is False and not section.named_only
    assert "claude" in onboard.ADVANCED_ONLY and "claude" in onboard.section_names()


def test_the_disclosure_comes_before_the_question_and_says_what_leaves(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[False])
    assert world.run("claude") == 0, world.console.text
    console = world.console
    assert isinstance(console, OrderedConsole)
    disclosure = "\n".join(text for _, text in console.kinds[: console.said_at_question[0]])
    for needed in (
        "api.anthropic.com",
        "text from your chats, mail, calendar entries and notes",
        "text other people wrote",
        "john forget",
        "does not reach what Anthropic retains",
        "claude-haiku-5-5",
        "PA_CLAUDE_MODEL",
        "2000 calls a day",
        "PA_CLAUDE_CALLS_PER_DAY",
        "$100.00 a month",
        "Anthropic Console",
        "the limit that holds",
        "Admitted: Haiku 5.5, Opus 5, Sonnet 5 and the 4.x models",
        "Not admitted: Opus 5.5, Sonnet 5.5 and the Fable models",
    ):
        assert needed in disclosure, needed


def test_a_wait_is_not_a_loss_is_said_before_the_question(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[False])
    world.run("claude")
    console = world.console
    assert isinstance(console, OrderedConsole)
    said = " ".join(text for _, text in console.kinds[: console.said_at_question[0]])
    assert "incoming messages wait and are processed when calls resume" in said
    assert "A wait is not a loss." in said


# --- 2. the yes or no, and the key ---


def test_only_after_yes_is_the_key_asked_at_the_hidden_prompt_and_stored(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[True], secrets=[KEY])
    assert world.run("claude") == 0, world.console.text
    assert world.secrets.get(HOSTED_KEY_NAME) == KEY
    assert world.console.prompts == [onboard.CLAUDE_QUESTION, onboard.CLAUDE_KEY_PROMPT]
    assert KEY not in world.console.text
    assert KEY not in everything_on_disk(tmp_path)


def test_the_question_defaults_to_no(tmp_path: Path) -> None:
    seen: list[bool] = []

    @dataclass
    class Spy(OrderedConsole):
        def confirm(self, prompt: str, *, default: bool = True) -> bool:
            seen.append(default)
            return False

    world = make_world(tmp_path)
    world.console = Spy()
    assert world.run("claude") == 0
    assert seen == [False]


def test_declining_stores_nothing_and_never_asks_for_the_key(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[False], secrets=[])  # a hidden prompt would assert
    assert world.run("claude") == 0, world.console.text
    assert world.secrets.get(HOSTED_KEY_NAME) is None
    assert onboard.CLAUDE_KEY_PROMPT not in world.console.prompts


def test_an_empty_key_stores_nothing(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[True], secrets=["   "])
    assert world.run("claude") == 0, world.console.text
    assert world.secrets.get(HOSTED_KEY_NAME) is None


def test_without_a_terminal_nothing_is_asked_and_nothing_is_stored(tmp_path: Path) -> None:
    world = world_with(tmp_path, secrets=[])
    assert world.run("claude", non_interactive=True) == 1
    assert world.secrets.get(HOSTED_KEY_NAME) is None and world.console.prompts == []


def test_a_key_that_does_not_look_like_one_is_asked_again_and_three_failures_stop(
    tmp_path: Path,
) -> None:
    world = world_with(tmp_path, claude=[True], secrets=["short", "has a space in it", KEY])
    assert world.run("claude") == 0, world.console.text
    assert world.secrets.get(HOSTED_KEY_NAME) == KEY
    bad = ["x", "y z", "q" * 3]
    failing = world_with(tmp_path / "b", claude=[True], secrets=bad)
    assert failing.run("claude") == 1
    assert failing.secrets.get(HOSTED_KEY_NAME) is None


# --- 3. the line to set, removing a key ---


def test_it_ends_by_telling_the_owner_the_exact_line_to_set(tmp_path: Path) -> None:
    world = world_with(tmp_path, claude=[True], secrets=[KEY])
    assert world.run("claude") == 0
    commands = [text for kind, text in world.console.kinds if kind == "command"]
    assert "PA_MODEL_PROVIDER=anthropic" in commands
    assert "go back to the local model" in world.console.text
    assert not world.env_path.exists()  # no section writes this setting for the owner


def test_a_stored_key_can_be_removed_or_replaced_or_kept(tmp_path: Path) -> None:
    removed = world_with(tmp_path / "a", confirms=[True])
    removed.secrets.set(HOSTED_KEY_NAME, KEY)
    assert removed.run("claude") == 0, removed.console.text
    assert removed.secrets.get(HOSTED_KEY_NAME) is None
    kept = world_with(tmp_path / "b", confirms=[False, False])
    kept.secrets.set(HOSTED_KEY_NAME, KEY)
    assert kept.run("claude") == 0
    assert kept.secrets.get(HOSTED_KEY_NAME) == KEY
    other = "sk-ant-another-synthetic-key-0123456789"
    replaced = world_with(tmp_path / "c", confirms=[False, True], claude=[True], secrets=[other])
    replaced.secrets.set(HOSTED_KEY_NAME, KEY)
    assert replaced.run("claude") == 0, replaced.console.text
    assert replaced.secrets.get(HOSTED_KEY_NAME) == other


# --- 4. the four states ---


def test_the_section_status_has_four_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = world_with(tmp_path)
    first = claude_status(world)
    assert (first.done, first.next_action, first.required) == (
        False,
        "john onboard claude",
        False,
    )
    assert first.detail == "not set up (optional)"
    world.secrets.set(HOSTED_KEY_NAME, KEY)
    second = claude_status(world)
    assert second.done and "provider is still the local model" in second.detail
    assert "PA_MODEL_PROVIDER=anthropic" in second.detail
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    third = claude_status(world)
    assert third.done and third.detail == "on: claude-haiku-5-5 at api.anthropic.com"
    world.secrets.delete(HOSTED_KEY_NAME)
    fourth = claude_status(world)
    assert not fourth.done and fourth.next_action == "john onboard claude"
    assert fourth.required is True  # failing: nothing can answer without a key
    assert "no key is stored" in fourth.detail and KEY not in fourth.detail


# --- 14. the model section, summary and later steps for the hosted provider ---


def test_the_model_section_is_done_with_a_key_and_never_asks_about_ollama(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    world = world_with(tmp_path)
    world.ollama = "down"
    world.secrets.set(HOSTED_KEY_NAME, KEY)
    assert world.run("model") == 0, world.console.text
    assert world.console.prompts == []  # an unscripted prompt would assert; none was made
    assert "Ollama" not in world.console.text
    assert "claude-haiku-5-5 on the Claude API" in world.console.text
    assert world.console.states("model")[-1].value == "done"


def test_the_model_section_without_a_key_points_to_the_claude_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    world = world_with(tmp_path)
    world.ollama = "down"
    assert world.run("model") == 1
    assert "Next: john onboard claude" in world.console.text
    assert "Ollama" not in world.console.text and world.console.prompts == []


def test_the_local_provider_model_section_is_unchanged(tmp_path: Path) -> None:
    world = world_with(tmp_path, asks=["skip"])
    world.ollama = "down"
    assert world.run("model") == 1
    assert "Ollama is not reachable" in world.console.text


def test_the_checks_hint_and_the_summary_name_the_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    world = world_with(tmp_path)
    world.run("doctor")
    assert "Claude API setup is checked separately" in world.console.text
    assert "--load" not in world.console.text
    rows = (SummaryRow("model", "Model", False, False, "x", "y"),)
    for provider, expected in (
        ("anthropic", "The Claude API is still to do"),
        ("ollama", "The model is still to do"),
    ):
        lines: list[str] = []
        summary = SetupSummary(
            mode="personal",
            owner="o",
            env_path="e",
            data_dir="d",
            db_path="p",
            rows=rows,
            bot="b",
            model_pending=True,
            later=(),
            provider=onboard.ModelProvider(provider),
        )
        onboard.plain_summary(collector(lines), summary)
        assert expected in "\n".join(lines)


def test_the_list_of_later_steps_sends_a_hosted_owner_to_doctor_not_to_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    world = make_world(tmp_path, **fresh_answers())
    world.secrets.set(HOSTED_KEY_NAME, KEY)
    world.ollama = "down"  # the model step must not need it
    assert world.run() == 0, world.console.text
    text = world.console.text
    assert "Check the Claude API setup (sends nothing)" in text
    assert "doctor --load" not in text and "Check the local model" not in text
    assert "Ollama" not in text


def test_the_local_provider_still_sends_the_owner_to_doctor_load(tmp_path: Path) -> None:
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    assert "Check the local model" in world.console.text


def test_the_section_titles_and_labels_know_the_new_section() -> None:
    assert onboard._LABELS["claude"] and onboard._TITLES["claude"]


# --- 11. the web search disclosure ---


def web_text(tmp_path: Path) -> str:
    world = world_with(tmp_path, search=[False])
    ctx = onboard.OnboardContext(world.console, world.seams(), interactive=True)
    onboard._web_search_part(ctx)
    return world.console.text


def test_the_web_disclosure_promises_nothing_else_leaves_only_for_the_local_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "and nothing else leaves your computer." in web_text(tmp_path / "a")
    monkeypatch.setenv("PA_MODEL_PROVIDER", "anthropic")
    hosted = web_text(tmp_path / "b")
    assert "nothing else leaves your computer." not in hosted
    assert "api.anthropic.com" in hosted and "api.tavily.com" in hosted


# --- 12. the Ollama address in onboarding ---


def test_the_model_section_prints_the_ollama_address_without_userinfo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_OLLAMA_URL", "http://" + USERINFO + "@127.0.0.1:11434")
    world = world_with(tmp_path, asks=["skip"])
    world.ollama = "down"
    assert world.run("model") == 1
    status = onboarding_status(
        world.settings(world.env_path),
        secrets=world.secrets,
        sections=("model",),
        ollama_transport=world.ollama_transport(),
    )
    assert "hunter2" not in world.console.text and "hunter2" not in status[0].detail
    assert "http://127.0.0.1:11434" in status[0].detail


# --- 10. the key never appears ---


def test_the_key_is_in_no_output_log_or_exception_on_any_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    class Failing:
        def __init__(self) -> None:
            self.values: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, username: str) -> str | None:
            return self.values.get((service, username))

        def set_password(self, service: str, username: str, password: str) -> None:
            raise OSError(f"cannot store {password}")  # a backend that echoes what it was given

        def delete_password(self, service: str, username: str) -> None:
            self.values.pop((service, username), None)

    world = world_with(tmp_path, claude=[True], secrets=[KEY])
    world.secrets = SecretStore(Failing())
    assert world.run("claude") == 1
    assert KEY not in world.console.text
    with pytest.raises(PaError) as caught:
        world.secrets.set(HOSTED_KEY_NAME, KEY)
    assert KEY not in str(caught.value) and KEY not in repr(caught.value)
    # the bad-shape path, the stored path and the declined path
    shape = world_with(tmp_path / "s", claude=[True], secrets=[KEY + " x", KEY + " y", KEY + " z"])
    assert shape.run("claude") == 1
    ok = world_with(tmp_path / "ok", claude=[True], secrets=[KEY])
    assert ok.run("claude") == 0
    declined = world_with(tmp_path / "no", claude=[False])
    assert declined.run("claude") == 0
    for each in (world, shape, ok, declined):
        assert KEY not in each.console.text
        assert all(KEY not in step[2] for step in each.console.steps)
    assert KEY not in caplog.text
    assert KEY not in everything_on_disk(tmp_path)
