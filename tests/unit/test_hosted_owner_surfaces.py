"""D1.7c: doctor, status, screens, voice and the documents tell the truth about where prompts go
(AD-34 section 6). Offline: the provider is never contacted, and a transport that fails when
called proves Ollama is not asked either where it need not be. Synthetic data only."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from tests.cli_support import healthy_inputs, make_ui

from pa.agents.hosted_usage import MonthSummary
from pa.cli import voice
from pa.cli.console import RichConsole
from pa.cli.main import run_doctor
from pa.cli.render import Marker
from pa.cli.views import (
    OllamaProbe,
    build_doctor_view,
    build_status_view,
    probe_ollama,
    search_degraded,
    status_probe,
    usage_line,
)
from pa.ops.config import HOSTED_KEY_NAME, ModelProvider, Settings
from pa.ops.doctor import (
    Check,
    Status,
    check_hosted_model,
    check_ollama_host,
    display_url,
    format_report,
    format_usd_nano,
    run_checks,
)
from pa.ops.onboard import Opening
from pa.ops.secrets import SecretStore

KEY = "sk-ant-synthetic-key-0123456789abcdef"
USERINFO = "owner:hunter2-synthetic"
ROOT = Path(__file__).resolve().parents[2]


class MemoryBackend:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.values.pop((service, username), None)


def store(*, with_key: bool = True) -> SecretStore:
    secrets = SecretStore(MemoryBackend())
    if with_key:
        secrets.set(HOSTED_KEY_NAME, KEY)
    return secrets


def settings_for(tmp_path: Path, **values: object) -> Settings:
    return Settings(_env_file=None, data_dir=tmp_path / "data", **values)  # pyright: ignore[reportCallIssue] - runtime-only argument


def hosted_settings(tmp_path: Path, **values: object) -> Settings:
    return settings_for(tmp_path, model_provider=ModelProvider.ANTHROPIC, **values)


def never_called() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a request was made: {request.method} {request.url.host}")

    return httpx.MockTransport(handler)


def by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


@pytest.fixture(autouse=True)
def reset_provider_words() -> None:
    voice.use_hosted_provider(False)


# --- 5. doctor, hosted provider -------------------------------------------------------------------


def test_hosted_doctor_names_provider_host_and_model_and_is_ok_with_a_key(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            hosted_settings(tmp_path),
            repo_root=tmp_path / "repo",
            transport=never_called(),
            secrets=store(),
        )
    )
    hosted = checks["hosted model"]
    assert hosted.status is Status.OK
    for word in ("anthropic", "api.anthropic.com", "claude-haiku-5-5"):
        assert word in hosted.detail
    assert KEY not in hosted.detail


def test_hosted_doctor_fails_without_a_key_and_gives_the_fix_line(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            hosted_settings(tmp_path),
            repo_root=tmp_path / "repo",
            transport=never_called(),
            secrets=store(with_key=False),
        )
    )
    hosted = checks["hosted model"]
    assert hosted.status is Status.FAIL and "no key is stored" in hosted.detail
    assert hosted.fix is not None and "`john onboard claude`" in hosted.fix


def test_hosted_doctor_makes_no_request_to_the_provider_or_to_ollama(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Items 5 and 13 for doctor: the transport the checks use fails when called, and building a
    client of the provider's SDK fails too. A lexical search needs no Ollama at all."""
    import anthropic

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the provider's client was built")

    monkeypatch.setattr(anthropic.AsyncAnthropic, "__init__", forbidden)
    monkeypatch.setattr(anthropic.Anthropic, "__init__", forbidden)
    checks = by_name(
        run_checks(
            hosted_settings(tmp_path),
            load=True,
            repo_root=tmp_path / "repo",
            transport=never_called(),
            secrets=store(),
        )
    )
    assert checks["hosted model"].status is Status.OK
    assert checks["ollama server"].status is Status.SKIP


def test_hosted_doctor_reports_the_local_model_checks_as_not_applicable(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            hosted_settings(tmp_path),
            load=True,
            repo_root=tmp_path / "repo",
            transport=never_called(),
            secrets=store(),
        )
    )
    for name in ("agent model", "model num_ctx", "model capabilities", "loaded context"):
        assert checks[name].status is Status.SKIP and "not applicable" in checks[name].detail


def test_hosted_doctor_with_hybrid_search_keeps_the_ollama_server_check(tmp_path: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    checks = by_name(
        run_checks(
            hosted_settings(tmp_path, retrieval_profile="hybrid"),
            repo_root=tmp_path / "repo",
            transport=httpx.MockTransport(down),
            secrets=store(),
        )
    )
    assert checks["ollama server"].status is Status.FAIL
    assert checks["hosted model"].status is Status.OK


def test_hosted_doctor_fails_with_the_reason_for_a_model_the_class_does_not_admit(
    tmp_path: Path,
) -> None:
    check = check_hosted_model(hosted_settings(tmp_path, claude_model="claude-sonnet-5-5"), store())
    assert check.status is Status.FAIL
    assert "cannot be used" in check.detail and "thinking" in check.detail
    assert check.fix is not None and "PA_CLAUDE_MODEL" in check.fix and "Admitted" in check.fix


def test_hosted_doctor_fails_when_the_usage_file_is_damaged(tmp_path: Path) -> None:
    settings = hosted_settings(tmp_path)
    settings.data_dir.mkdir(parents=True)
    (settings.data_dir / "hosted-usage.json").write_text("{not json", encoding="utf-8")
    checks = by_name(
        run_checks(settings, repo_root=tmp_path / "repo", transport=never_called(), secrets=store())
    )
    assert checks["hosted usage"].status is Status.FAIL
    assert "hosted-usage.json" in (checks["hosted usage"].fix or "")


def test_a_key_that_cannot_be_read_is_a_failure_that_does_not_print_it(tmp_path: Path) -> None:
    class Broken(MemoryBackend):
        def get_password(self, service: str, username: str) -> str | None:
            raise OSError(f"boom {KEY}")

    check = check_hosted_model(hosted_settings(tmp_path), SecretStore(Broken()))
    assert check.status is Status.FAIL and KEY not in repr(check)


# --- 6. doctor, local provider ---


def test_the_local_provider_has_no_hosted_checks_and_loads_no_sdk(tmp_path: Path) -> None:
    checks = by_name(
        run_checks(
            settings_for(tmp_path),
            repo_root=tmp_path / "repo",
            transport=httpx.MockTransport(lambda r: httpx.Response(404)),
        )
    )
    assert not {"hosted model", "hosted usage"} & set(checks)
    code = (
        "import sys, httpx\n"
        "from pathlib import Path\n"
        "from pa.ops.config import Settings\n"
        "from pa.ops.doctor import run_checks\n"
        f"s = Settings(_env_file=None, data_dir=Path({str(tmp_path / 'sub')!r}))\n"
        "run_checks(s, repo_root=Path('x'), transport=httpx.MockTransport("
        "lambda r: httpx.Response(404)))\n"
        "assert 'anthropic' not in sys.modules and 'pa.agents.hosted_llm' not in sys.modules\n"
    )
    result = subprocess.run(  # noqa: S603  # fixed interpreter and a fixed script
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-400:]


# --- 7. wording that says inference stays here ---


def doctor_text(checks: list[Check], *, hosted: bool, load: bool = False) -> str:
    ui, buffer = make_ui()
    run_doctor(
        ui, checks, load=load, mode="personal", ollama_url="http://127.0.0.1:11434", hosted=hosted
    )
    return buffer.getvalue()


def test_this_computer_only_is_said_for_the_local_provider_and_not_for_the_hosted_one() -> None:
    ollama = [Check("ollama server", Status.OK, "version 0.40.6")]
    assert "this computer only" in doctor_text(ollama, hosted=False)
    text = doctor_text(ollama, hosted=True)
    assert "this computer only" not in text and "0.40.6" in text


def test_the_hosted_doctor_screen_has_no_local_model_title_and_no_load_hint(
    tmp_path: Path,
) -> None:
    checks = run_checks(
        hosted_settings(tmp_path), repo_root=tmp_path / "repo", transport=never_called(),
        secrets=store(),
    )  # fmt: skip
    text = doctor_text(checks, hosted=True)
    assert "Claude API" in text and "api.anthropic.com" in text
    assert "Local model" not in text and "not loaded" not in text
    assert "Local model" in doctor_text([Check("agent model", Status.OK, "m")], hosted=False)
    assert "not applicable" not in text  # the rows that do not apply are not drawn


def test_the_doctor_view_for_the_hosted_provider_never_says_not_checked_because_ollama() -> None:
    checks = [
        Check("ollama server", Status.FAIL, "not reachable"),
        Check("hosted model", Status.OK, "x"),
    ]
    view = build_doctor_view(checks, load=True, mode="personal", hosted=True)
    shown = [row.detail for _, rows in view.groups for row in rows]
    assert not any(detail.startswith("not checked") for detail in shown)


def test_the_format_report_lists_the_not_applicable_rows(tmp_path: Path) -> None:
    report = format_report(
        run_checks(
            hosted_settings(tmp_path),
            repo_root=tmp_path / "repo",
            transport=never_called(),
            secrets=store(),
        )
    )
    assert "not applicable: the Claude API runs the model" in report


# --- 8. status ----------------------------------------------------------------------------------


def hosted_inputs(**changes: object):  # type: ignore[no-untyped-def]  # a tiny helper
    usage = MonthSummary("2026-11", 1234, 4_000_000, 1_500_000, 456, 10_000, False)
    values: dict[str, object] = {
        "ollama": None,
        "hybrid_search": False,
        "hosted": True,
        "claude_model": "claude-haiku-5-5",
        "hosted_key": True,
        "usage": usage,
        **changes,
    }
    return replace(healthy_inputs(), **values)


def model_rows(inputs):  # type: ignore[no-untyped-def]  # a tiny helper
    view = build_status_view(inputs)
    return next(rows for title, rows in view.blocks if title == "Model")


def test_status_shows_provider_model_and_this_months_usage_as_an_estimate() -> None:
    rows = {row.label: row for row in model_rows(hosted_inputs())}
    assert set(rows) == {"Claude API", "Usage", "Search"}  # no Ollama row at all
    assert "claude-haiku-5-5" in rows["Claude API"].detail
    assert "api.anthropic.com" in rows["Claude API"].detail
    usage = rows["Usage"].detail
    assert "1,234 calls" in usage and "5,500,000 tokens" in usage
    assert "$4.56 of $100.00" in usage and "an estimate" in usage


def test_an_amount_under_one_cent_is_printed_to_four_decimals() -> None:
    assert format_usd_nano(420_000) == "$0.0005"
    assert format_usd_nano(0) == "$0.00"
    assert format_usd_nano(10_000_000) == "$0.01"
    assert format_usd_nano(123_450_000_000) == "$123.45"
    quiet = MonthSummary("2026-11", 1, 10, 5, 0, 10_000, False)
    assert "$0.00 of $100.00" in usage_line(quiet)


def test_status_without_a_key_is_a_failure_with_the_fix() -> None:
    rows = model_rows(hosted_inputs(hosted_key=False))
    main = rows[0]
    assert main.marker is Marker.FAILED and main.fix == ("`john onboard claude`",)


def test_status_marks_a_reached_budget_without_calling_it_a_problem() -> None:
    reached = MonthSummary("2026-11", 9, 1, 1, 10_000, 10_000, False)
    rows = model_rows(hosted_inputs(usage=reached))
    usage = next(row for row in rows if row.label == "Usage")
    assert usage.marker is Marker.ATTENTION and usage.nothing_to_do and not usage.is_problem


def test_status_names_a_damaged_usage_file() -> None:
    damaged = MonthSummary("2026-11", 0, 0, 0, 0, 10_000, True)
    usage = next(row for row in model_rows(hosted_inputs(usage=damaged)) if row.label == "Usage")
    assert usage.marker is Marker.FAILED and "hosted-usage.json" in usage.fix[0]


def test_status_refuses_to_call_a_model_the_class_does_not_admit_healthy() -> None:
    rows = model_rows(hosted_inputs(hosted_problem="thinking cannot be switched off"))
    assert rows[0].marker is Marker.FAILED and "thinking" in rows[0].detail


def test_status_with_the_local_provider_is_unchanged() -> None:
    labels = [row.label for row in model_rows(healthy_inputs())]
    assert "Claude API" not in labels and "Usage" not in labels


# --- 13. status makes no request to Ollama with the lexical profile ---


def test_status_asks_ollama_nothing_with_the_hosted_provider_and_the_lexical_profile(
    tmp_path: Path,
) -> None:
    assert status_probe(hosted_settings(tmp_path), probe=True, transport=never_called()) is None


def test_status_with_hybrid_search_asks_only_whether_ollama_answers(tmp_path: Path) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"version": "0.40.6"})

    settings = hosted_settings(tmp_path, retrieval_profile="hybrid")
    probe = status_probe(settings, probe=True, transport=httpx.MockTransport(handler))
    assert probe is not None and probe.reachable and paths == ["/api/version"]


def test_hosted_hybrid_search_without_ollama_marks_only_the_search_row(tmp_path: Path) -> None:
    settings = hosted_settings(tmp_path, retrieval_profile="hybrid")
    assert search_degraded(settings, (), OllamaProbe(reachable=False))
    assert not search_degraded(settings, (), OllamaProbe(reachable=True))
    assert not search_degraded(hosted_settings(tmp_path), (), None)  # lexical: never degraded
    rows = model_rows(hosted_inputs(search_degraded=True, hybrid_search=True))
    marked = [row for row in rows if row.marker is not Marker.DONE]
    assert [row.label for row in marked] == ["Search"]
    assert marked[0].fix == ("`ollama pull nomic-embed-text`",)
    assert not any("Ollama app" in line for row in rows for line in row.fix)


def test_the_lexical_search_row_reads_as_a_choice_not_as_degraded() -> None:
    row = next(row for row in model_rows(hosted_inputs()) if row.label == "Search")
    assert row.marker is Marker.DONE and row.fix == () and row.detail == "finds your words"


# --- 11. promises that stop being true ---


def test_known_not_sent_copy_follows_the_provider() -> None:
    local = voice.error_copy("known_not_sent")
    assert local == ("Not sent. Nothing left this computer.", "Fix the cause, then approve again.")
    voice.use_hosted_provider(True)
    what, _ = voice.error_copy("known_not_sent")
    assert "Nothing left this computer" not in what and "api.anthropic.com" in what
    assert voice.error_copy("invalid_input") == voice.ERROR_COPY["invalid_input"]
    reply = voice.reword_reply("approve", "x", category="known_not_sent")
    assert "api.anthropic.com" in reply.text


def welcome(*, hosted: bool) -> str:
    ui, buffer = make_ui()
    console = RichConsole(ui, sections=("settings",), read=input, read_secret=input)
    console.opening(Opening(mode=None, owner=None, done=0, total=4, full=True, hosted=hosted))
    return buffer.getvalue()


def test_the_welcome_line_promises_nothing_leaves_only_for_the_local_provider() -> None:
    assert "Nothing leaves this computer except calls to Telegram." in welcome(hosted=False)
    hosted = welcome(hosted=True)
    assert "Nothing leaves" not in hosted and "api.anthropic.com" in hosted


def test_the_model_step_spinner_does_not_name_ollama_for_the_hosted_provider() -> None:
    assert voice.SPINNER_TEXT["model"] == "Asking Ollama"
    assert "Ollama" not in voice.SPINNER_TEXT_HOSTED["model"]
    assert voice.SPINNER_TEXT_HOSTED["doctor"] == voice.SPINNER_TEXT["doctor"]


def test_the_documents_say_what_changes_when_the_owner_opts_in() -> None:
    setup = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "No hosted model is used." not in setup
    assert "Optional: use the Claude API instead of the local model" in setup
    for needed in (
        "john probe claude",
        "PA_MODEL_PROVIDER=anthropic",
        "john forget",
        "Console",
        "PA_CLAUDE_CALLS_PER_DAY",
        "PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS",
        "lexical",
    ):
        assert needed in setup, needed
    assert "api.anthropic.com" in readme.split("## ")[0]
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in (
        "PA_MODEL_PROVIDER",
        "PA_CLAUDE_MODEL",
        "PA_CLAUDE_CALLS_PER_DAY",
        "PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS",
    ):
        assert f"# {name}=" in env, name


# --- 12. outbound clients and addresses ---


class Seen:
    def __init__(self) -> None:
        self.trust_env: list[object] = []


def record_clients(monkeypatch: pytest.MonkeyPatch) -> Seen:
    seen = Seen()
    original = httpx.Client

    class Recording(original):  # type: ignore[valid-type, misc]  # a spy over the real class
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.trust_env.append(kwargs.get("trust_env", "default"))
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]  # forwarded as given

    monkeypatch.setattr(httpx, "Client", Recording)
    return seen


def test_the_ollama_clients_of_doctor_and_status_ignore_the_proxy_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    seen = record_clients(monkeypatch)
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json={"version": "0.40.6"}))
    settings = settings_for(tmp_path)
    run_checks(settings, repo_root=tmp_path / "repo", transport=ok)
    probe_ollama(settings, transport=ok)
    assert seen.trust_env == [False, False]


def test_a_proxy_variable_does_not_reach_the_ollama_client_it_would_have_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without `trust_env=False` httpx mounts the proxy for a client with no explicit transport;
    with it, the client has no mounts, so a loopback request stays loopback."""
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=True) as trusting:
        assert trusting._mounts  # pyright: ignore[reportPrivateUsage] - the proof needs the mounts
    with httpx.Client(base_url="http://127.0.0.1:11434", trust_env=False) as ignoring:
        assert not ignoring._mounts  # pyright: ignore[reportPrivateUsage]


def test_an_address_is_printed_without_the_userinfo_it_may_carry(tmp_path: Path) -> None:
    with_userinfo = "http://" + USERINFO + "@127.0.0.1:11434"
    assert display_url(with_userinfo) == "http://127.0.0.1:11434"
    assert display_url("http://[::1]:11434") == "http://[::1]:11434"
    settings = settings_for(tmp_path, ollama_url=with_userinfo)
    assert "hunter2" not in check_ollama_host(settings).detail

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed to reach {with_userinfo}/api/version")

    checks = run_checks(settings, repo_root=tmp_path / "repo", transport=httpx.MockTransport(down))
    assert "hunter2" not in json.dumps([c.detail for c in checks])
    far = settings_for(tmp_path, ollama_url="http://" + USERINFO + "@example.test:11434")
    assert "hunter2" not in check_ollama_host(far).detail
    assert check_ollama_host(far).status is Status.FAIL


@pytest.mark.parametrize(
    ("profile", "address", "expected"),
    [
        ("lexical", "http://127.0.0.1:11434", "lexical"),
        ("lexical", "http://192.0.2.10:11434", "lexical"),
        ("hybrid", "http://192.0.2.10:11434", "not on this computer"),
    ],
)
def test_hosted_doctor_says_why_ollama_was_not_asked(
    tmp_path: Path, profile: str, address: str, expected: str
) -> None:
    """Review: with hybrid search and an address that is refused, the row said search was
    lexical. The row names the real reason, and no request is made in any of the three cases."""

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Ollama must not be asked")

    checks = by_name(
        run_checks(
            hosted_settings(tmp_path, retrieval_profile=profile, ollama_url=address),
            repo_root=tmp_path / "repo",
            transport=httpx.MockTransport(never),
            secrets=store(),
        )
    )
    row = checks["ollama server"]
    assert row.status is Status.SKIP
    assert expected in row.detail
    assert ("lexical" in row.detail) == (profile == "lexical")
