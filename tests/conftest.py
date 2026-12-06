from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic_ai import models

# No test may reach a real model by accident. The local_model suite opts back in.
models.ALLOW_MODEL_REQUESTS = False
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if not isinstance(host, str):
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _offline_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests may reach loopback only (fake servers, local Ollama), never a real provider.

    ALLOW_MODEL_REQUESTS does not stop provider HTTP calls, so name resolution and socket
    connects are guarded as well, and proxy variables are dropped (a proxy on loopback would
    otherwise carry requests out). This is a test guard, not a sandbox: code that connects to
    a literal IP through the Windows proactor event loop can bypass it.
    """
    for name in list(os.environ):
        if name.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            monkeypatch.delenv(name)
    # The John AI app opens a real loopback port inside `john run`. No test may do that by
    # default (a supervisor rig would bind 8765); the app server tests turn it on explicitly, on
    # an ephemeral port.
    monkeypatch.setenv("PA_APP_ENABLED", "false")
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect

    def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _is_loopback(host):
            raise RuntimeError(f"network blocked in tests: {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    def guarded_connect(self: socket.socket, address: Any) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6) and not _is_loopback(address[0]):
            raise RuntimeError(f"network blocked in tests: {address[0]!r}")
        real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _isolated_env(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, tmp_path_factory: Any
) -> None:
    """Keep a developer's PA_* variables out of unit tests (the local suite uses them).

    The data directory also points at an empty per-test folder: settings read
    `<data_dir>/.env`, and without this a test would read the owner's real one."""
    if request.node.get_closest_marker("local_model"):
        return
    for name in list(os.environ):
        if name.startswith("PA_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PA_DATA_DIR", str(tmp_path_factory.mktemp("pa-data")))


@pytest.fixture(autouse=True)
def _no_host_language(monkeypatch: pytest.MonkeyPatch) -> None:
    """The terminal answers in the language of the computer's locale (`cli_language`), so a
    developer's Windows in Portuguese changed the fixed lines that CLI tests compare with the
    English ones: six tests were red on the owner's laptop and green on the English runners.

    Every test starts from a host that names no language, which gives the default. A locale
    variable that names one keeps its encoding (the emoji check reads it) and loses the language.
    A test of the detection itself sets the locale it wants on top of this."""
    import locale

    from pa.channel import transport_language

    monkeypatch.setattr(locale, "getlocale", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(transport_language, "_windows_locale", lambda: None)
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name, "")
        if transport_language.primary_language(value.split(".", 1)[0].split("@", 1)[0]):
            monkeypatch.setenv(name, "C.UTF-8" if "utf" in value.lower() else "C")


@pytest.fixture(autouse=True)
def _never_the_real_task_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every unseamed autostart call (`john doctor`, `john onboard --flow advanced`) off the
    machine's real Task Scheduler: on a Windows runner the default host would otherwise run
    `schtasks.exe`. A test that wants Windows behaviour passes a `ServiceHost` with a fake runner
    (D11.3c)."""
    from pa.ops import service

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a test reached the real schtasks wrapper; pass a fake runner")

    monkeypatch.setattr(service, "current_platform", lambda: "linux")
    # Belt and braces: even a test that pretends to be Windows cannot run `schtasks.exe` by leaving
    # the runner out. The two tests of the real wrapper call a reference captured at import.
    monkeypatch.setattr(service, "run_schtasks", refuse)


@pytest.fixture(autouse=True)
def _isolated_token_calibration(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The token estimator's calibration is process-wide and persisted under the data folder.

    Every test starts from the defaults and ends by restoring them, so one test raising a factor
    cannot move another's estimate. Building the model must not read or write the developer's
    real data folder either; the one test of that binding opts back in with the real function."""
    from pa.agents import llm, tokens

    tokens.calibration.reset()
    monkeypatch.setattr(llm, "bind_calibration", lambda settings: None)
    yield
    tokens.calibration.reset()


@pytest.fixture
def fixture_relation_predicates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finite synthetic relation declarations, opted into only by legacy builder tests.

    Production remains strict. The original builder fixtures intentionally use generic
    identity names to isolate graph quotas and dedup, rather than new domain semantics.
    """
    from pa.core.models import EntityReference
    from pa.memory import predicates

    specs = dict(predicates.PRODUCTION_REGISTRY.specs)
    for name in ("related", "self", "employer", *(f"relation_{i}" for i in range(5))):
        specs[name] = predicates.PredicateSpec((EntityReference,), traversable=True)
    specs["city"] = predicates.PredicateSpec((str,))
    specs["deadline"] = predicates.PredicateSpec((str,))
    monkeypatch.setattr(predicates, "DEFAULT_REGISTRY", predicates.PredicateRegistry(specs))


@pytest.fixture
def fixture_projection_predicates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three explicit synthetic slots exercise support fanout, not arbitrary namespaces."""
    from pa.memory import predicates

    specs = dict(predicates.PRODUCTION_REGISTRY.specs)
    specs.update({f"slot{index}": predicates.PredicateSpec((str,)) for index in range(3)})
    monkeypatch.setattr(predicates, "DEFAULT_REGISTRY", predicates.PredicateRegistry(specs))


@pytest.fixture
def fixture_support_quota_predicates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four declared fixture slots isolate the preparation support-work cap."""
    from pa.memory import predicates

    specs = dict(predicates.PRODUCTION_REGISTRY.specs)
    specs.update({f"predicate_{index}": predicates.PredicateSpec((str,)) for index in range(4)})
    monkeypatch.setattr(predicates, "DEFAULT_REGISTRY", predicates.PredicateRegistry(specs))


# GitHub sets CI=true. Hosted Windows runners are slower than a developer laptop, and the real-Edge
# fixture tests occasionally overran the 1 s per-step page limit and stopped as "layout changed"
# (26 Oct). Those tests check boundary logic, not speed, so CI gives each page step more time.
# Production limits are unchanged; tests that monkeypatch a limit themselves still win.
_CI_BROWSER_STEP_MS = 5000
_CI_BROWSER_SETTLE_MS = 5000
# A cold Edge start on a hosted Windows runner overran the 10 s launch bound (27 Oct).
_CI_BROWSER_LAUNCH_MS = 60000
# Two replay-contract failures on 28 Oct (runs 40657829223 and 40665948895) were host stalls, not
# logic races: in both junit files every test on the runner was slower (browser-free tests that
# take 0.3 s elsewhere took 4.5 s, the file took 144 s and 172 s against 85 to 113 s on green
# runs), and the failing tests ran 15 s and 38 s against 5 to 10 s. The first run of a fresh
# Edge failed at its first `goto` (13.5 s elapsed = about 3 s start + the 10 s first-navigation
# bound; the other left fewer step outcomes than steps). Stalls this long exceed production
# bounds that are right for a laptop, so CI widens the first-navigation bound and the active
# cap, keeping `first <= cap - 5` and `later < first`. Production values are unchanged.
#
# Run 40672039364 (same day) showed the stall is not one slow request: the first discovery
# probe and the entry page of a cold browser both timed out at 10 s (navigation_failures=
# ('timeout', 'timeout'), elapsed 29,982 ms, no page ever served), and the first flights read
# of a cold browser failed its fixed 5 s goto ("The named synthetic page did not load."; that
# test took 21 s against 6 s for the next browser test in its file). Later tests in the same
# jobs were normal, so the cold browser recovers within tens of seconds. The bounds below
# therefore cover a stall of about 40 s on the first navigation, on both navigation paths.
_CI_FIRST_GOTO_MS = 45000
_CI_READ_GOTO_MS = 30000
_CI_ACTIVE_TIMEOUT_SECONDS = 90


# Wall-clock bounds in tests are for a developer machine. A hosted Windows runner took 5.4 s for a
# warm 50,000-chunk hybrid query that this Linux container answers in 2.4 s (28 Oct, run
# 40730682927), so CI multiplies a test's own time bound by this factor. No production limit
# uses it.
_CI_TIME_FACTOR = 3.0


@pytest.fixture
def time_factor() -> float:
    """Multiply a wall-clock assertion bound by this: 1 locally, `_CI_TIME_FACTOR` on CI."""
    return _CI_TIME_FACTOR if os.environ.get("CI", "").lower() == "true" else 1.0


@pytest.fixture(autouse=True)
def _browser_limits_for_slow_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    # Always, not only on CI (AUDIT-REL T1, 6 Dec 2026): a loaded developer machine overran the
    # 1 s click bound too, and a discovery test failed about one run in three locally. These
    # tests check boundary logic and ordering, not speed; a test that asserts a bound sets or
    # patches its own value, which wins over this fixture.
    from pa.browser import driver
    from pa.workflows import interpreter

    monkeypatch.setattr(driver, "_STEP_TIMEOUT_MS", _CI_BROWSER_STEP_MS)
    monkeypatch.setattr(driver, "_SETTLE_TIMEOUT_MS", _CI_BROWSER_SETTLE_MS)
    monkeypatch.setattr(driver, "_LAUNCH_TIMEOUT_MS", _CI_BROWSER_LAUNCH_MS)
    monkeypatch.setattr(driver, "_ACTIVE_TIMEOUT_SECONDS", _CI_ACTIVE_TIMEOUT_SECONDS)
    monkeypatch.setattr(driver, "_READ_GOTO_TIMEOUT_MS", _CI_READ_GOTO_MS)
    monkeypatch.setattr(interpreter, "_FIRST_GOTO_TIMEOUT_MS", _CI_FIRST_GOTO_MS)
