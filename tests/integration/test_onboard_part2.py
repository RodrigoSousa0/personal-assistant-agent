"""D11.7d: guided setup part 2 (WhatsApp, web, skills, autostart), against fakes.

Acceptance from docs/slices/D11.7-setup-and-tools.md section 6: the QR code is drawn only on a live
Unicode console; every chat is read without a selection and the picker writes the exclude list;
the WhatsApp test counts from the bridge log without the chats left out; the web step registers
through `SitesService` and reads a bounded first time; the Tavily key never leaves the keyring;
the skills step asks nothing; autostart adds only what is missing. Neonize, the network and the
Task Scheduler are never touched: a fake pair function, a fake web and a fake `schtasks` stand in.
"""

from __future__ import annotations

import dataclasses
import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from pa.cli.console import RichConsole
from pa.cli.render import Ui
from pa.cli.theme import build_console
from pa.connectors.neonize_bridge import (
    BridgeLog,
    BridgeMode,
    IdHasher,
    LogKind,
    LogRow,
    Origin,
    TimeSource,
    log_path,
    short_ref,
    whatsapp_dir,
)
from pa.connectors.whatsapp import EXCLUSIONS_FILE_NAME, BridgeHistoryGone, ChatExclusions
from pa.core.clock import SystemClock
from pa.core.models import TrustedChannel, issue_trusted_context
from pa.db.store import open_store
from pa.ops import onboard, service
from pa.ops.config import Settings
from pa.ops.onboard import (
    SkillGroups,
    StepState,
)
from pa.ops.sources import chat_rows
from pa.web.registry import SiteRegistry
from tests.cli_support import make_profile
from tests.integration.test_john_cli import ScriptedRich
from tests.integration.test_onboard import (
    ScriptedConsole,
    World,
    fresh_answers,
    make_world,
)
from tests.integration.test_service_onboard import Recording, pretend_windows
from tests.unit.test_service import FakeSchtasks
from tests.web_support import FakeWeb, page

HASHER = IdHasher(b"synthetic-key-for-part-two-tests-01")
OWN = HASHER.sender("own-jid")
FRIEND = HASHER.sender("friend-jid")
BUSY = HASHER.chat("busy-chat")  # 5 recent messages and 1 old one
MIDDLE = HASHER.chat("middle-group")  # 3 recent
QUIET = HASHER.chat("quiet-chat")  # 2 recent
KEY = "tvly-synthetic-canary-key-0123456789"
DASH = "\N{EN DASH}"  # the glyph of a row that is not set up
HOST = "docs.example.org"
BASE = f"https://{HOST}"


# --- harness ----------------------------------------------------------------------------------


@dataclass
class QrConsole(ScriptedConsole):
    """A scripted console that can (or cannot) draw the pairing code, like `RichConsole` on a live
    Unicode terminal. It records the code it was asked to draw and the default of every yes/no."""

    can_draw: bool = True
    drawn: list[bytes] = field(default_factory=list)
    defaults: list[tuple[str, bool]] = field(default_factory=list)

    def can_draw_qr(self) -> bool:
        return self.can_draw

    def draw_qr(self, payload: bytes) -> None:
        self.drawn.append(payload)

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        self.defaults.append((prompt, default))
        return super().confirm(prompt, default=default)


@dataclass
class FakeBridge:
    """The pair function: it draws the code through the callback it is given, then leaves a bridge
    log like the one a linked phone produces (hashed references, no text)."""

    world: World
    code: int = 0
    calls: int = 0
    payload: bytes = b"synthetic-qr-payload"
    text: bool = True  # the history of a linked phone arrives with its message text

    def __call__(
        self,
        data_dir: Path,
        emit: Callable[[str], None],
        render_qr: Callable[[bytes], None],
        settings: Settings,
    ) -> int:
        self.calls += 1
        render_qr(self.payload)
        if self.code != 0:
            emit("the phone did not scan the code in time")
            return self.code
        whatsapp_dir(data_dir).mkdir(parents=True, exist_ok=True)
        # The real bridge records the linked account's identity when it connects.
        (whatsapp_dir(data_dir) / "own-identity.json").write_text(json.dumps({"senders": [OWN]}))
        log = BridgeLog(
            log_path(data_dir), self.world.clock, BridgeMode.TEXT if self.text else None
        )
        try:
            now = self.world.clock.now()
            for n, (chat, group, age_days) in enumerate(
                [(BUSY, False, 1)] * 5
                + [(BUSY, False, 45)]
                + [(MIDDLE, True, 2)] * 3
                + [(QUIET, False, 3)] * 2,
                start=1,
            ):
                log.append(
                    LogRow(
                        LogKind.MESSAGE,
                        Origin.HISTORY,
                        now,
                        chat_ref=chat,
                        sender_ref=FRIEND,
                        message_ref=HASHER.message(f"m{n}"),
                        from_me=False,
                        forwarded=False,
                        has_text=True,
                        is_group=group,
                        sent_at=now - timedelta(days=age_days, minutes=n),
                        time_source=TimeSource.PROVIDER,
                        text=f"synthetic secret text {n}" if self.text else None,
                    )
                )
            log.append(
                LogRow(
                    LogKind.MESSAGE,
                    Origin.LIVE,
                    now,
                    chat_ref=BUSY,
                    sender_ref=OWN,
                    message_ref=HASHER.message("own"),
                    from_me=True,
                    forwarded=False,
                    has_text=True,
                    is_group=False,
                    sent_at=now - timedelta(hours=1),
                    time_source=TimeSource.PROVIDER,
                )
            )
        finally:
            log.close()
        emit("paired")
        return 0


def set_up(tmp_path: Path) -> World:
    tmp_path.mkdir(parents=True, exist_ok=True)
    world = make_world(tmp_path, **fresh_answers())
    assert world.run() == 0, world.console.text
    return world


def with_seams(world: World, monkeypatch: pytest.MonkeyPatch, **fields: Any) -> None:
    original = world.seams
    monkeypatch.setattr(world, "seams", lambda: replace(original(), **fields))


def whatsapp_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **console: Any
) -> tuple[World, FakeBridge, QrConsole]:
    world = set_up(tmp_path)
    bridge = FakeBridge(world)
    with_seams(world, monkeypatch, whatsapp_pair=bridge)
    scripted = QrConsole(**console)
    world.console = scripted
    return world, bridge, scripted


def connected(world: World) -> bool:
    from pa.ops.onboard import OnboardContext

    ctx = OnboardContext(world.console, world.seams(), interactive=False)
    return onboard._whatsapp_connected(ctx)


def excluded_refs(world: World) -> frozenset[str]:
    return ChatExclusions(whatsapp_dir(world.data_dir)).chats


# --- WhatsApp: the QR code ---------------------------------------------------------------------


def test_the_qr_code_is_drawn_through_the_console_that_can_draw_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True])

    assert world.run("whatsapp") == 0, console.text

    assert bridge.calls == 1 and console.drawn == [bridge.payload]  # the callback is the console's
    assert connected(world)


@pytest.mark.parametrize("hook", ["none", "cannot"])
def test_without_a_live_unicode_console_there_is_a_one_line_refusal_and_no_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hook: str
) -> None:
    world, bridge, _ = whatsapp_world(tmp_path, monkeypatch)
    # "none": a console with no QR hooks (the plain one); "cannot": a console whose profile is not
    # a live Unicode terminal (a pipe, TERM=dumb, the legacy Windows console).
    console = (
        ScriptedConsole(whatsapp=[True])
        if hook == "none"
        else QrConsole(whatsapp=[True], can_draw=False)
    )
    world.console = console

    assert world.run() == 0, console.text  # an optional step: the run goes on

    assert bridge.calls == 0 and not connected(world)
    assert "This terminal cannot draw the QR code. Run john whatsapp pair" in console.text
    assert console.states("sources")[-1] is StepState.TODO


def test_a_pairing_that_fails_registers_nothing_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True])
    bridge.code = 1

    assert world.run("whatsapp") == 1

    assert "WhatsApp did not link: the phone did not scan the code in time" in console.text
    assert not connected(world) and excluded_refs(world) == frozenset()


# --- WhatsApp: copy, default, picker -----------------------------------------------------------


def test_the_copy_states_the_retention_and_the_bridge_risk_and_the_default_is_no(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[False])

    assert world.run("whatsapp") == 1  # a named step that is declined stops with its command

    assert (onboard.WHATSAPP_QUESTION, False) in console.defaults
    assert "reads every chat on your account, groups included" in console.text
    assert "drops the message text 7 days after it has been read" in console.text
    assert "unofficial bridge: WhatsApp may restrict accounts that use one" in console.text
    assert "never sends a WhatsApp message" in console.text


def test_the_retention_in_the_copy_follows_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PA_CHAT_BODY_DAYS", "3")
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[False])

    world.run("whatsapp")

    assert "drops the message text 3 days after it has been read" in console.text


@pytest.mark.parametrize("answer", ["", "0"])
def test_every_chat_is_read_with_no_selection_and_enter_or_zero_leaves_none_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[answer])

    assert world.run("whatsapp") == 0, console.text

    assert connected(world)
    assert not (whatsapp_dir(world.data_dir) / EXCLUSIONS_FILE_NAME).exists()
    assert not any(row.excluded for row in chat_rows(world.data_dir))
    assert "John AI saw 3 chats and will read all of them" in console.text
    assert console.prompts.count(onboard.EXCLUDE_QUESTION) == 1  # no "which chats to read" question


def test_the_picker_lists_the_busiest_first_and_writes_the_exclusions_before_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=["1 3"])
    seen_at_connect: list[frozenset[str]] = []
    real = onboard.run_onboarding_command

    def spy(*args: Any, **kwargs: Any) -> int:
        seen_at_connect.append(excluded_refs(world))  # what was excluded when the account joined
        return real(*args, **kwargs)

    monkeypatch.setattr(onboard, "run_onboarding_command", spy)

    assert world.run("whatsapp") == 0, console.text

    # Busiest first: 7 messages (BUSY), 3 (MIDDLE, a group), 2 (QUIET).
    listed = [line for line in console.lines if short_ref(BUSY) in line or short_ref(QUIET) in line]
    assert short_ref(BUSY) in listed[0] and "7 messages" in listed[0]
    assert excluded_refs(world) == {BUSY, QUIET}  # numbers 1 and 3
    assert seen_at_connect == [frozenset({BUSY, QUIET})]  # written before the connection existed
    assert "2 chats. John AI never reads them." in console.text
    assert all(row.excluded == (row.ref in {BUSY, QUIET}) for row in chat_rows(world.data_dir))


def test_the_picker_explains_a_wrong_answer_and_shows_the_rest_on_m(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(
        tmp_path, monkeypatch, whatsapp=[True], exclude=["7", "m", "2"]
    )

    assert world.run("whatsapp") == 0, console.text

    assert "Type the numbers of the chats, for example 1 3, or press Enter. Try 1 of 3." in (
        console.text
    )
    assert excluded_refs(world) == {MIDDLE}


def test_three_wrong_answers_stop_before_the_account_is_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=["x", "9", "-1"])

    assert world.run("whatsapp") == 1

    assert not connected(world) and excluded_refs(world) == frozenset()
    again = world.new_console(whatsapp=[True], exclude=["2"])  # resumes at the picker
    assert isinstance(again, ScriptedConsole)
    assert world.run("whatsapp") == 0, again.text


def test_a_second_run_does_not_draw_a_second_code_when_the_phone_is_already_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, _ = whatsapp_world(
        tmp_path, monkeypatch, whatsapp=[True], exclude=["x", "x", "x"]
    )
    assert world.run("whatsapp") == 1
    assert bridge.calls == 1
    world.console = QrConsole(whatsapp=[True], exclude=[""])

    assert world.run("whatsapp") == 0, world.console.text

    assert bridge.calls == 1 and isinstance(world.console, QrConsole) and not world.console.drawn


# --- WhatsApp: the test row --------------------------------------------------------------------


def test_the_test_row_counts_the_last_30_days_from_the_bridge_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])

    assert world.run("whatsapp") == 0, console.text

    # 5 recent + 3 + 2 + the owner's own message; the 45-day-old one is outside the window.
    assert "11 messages from the last 30 days are ready for John AI when it runs" in console.text
    assert console.states("whatsapp: test") == [StepState.DONE]


def test_the_test_row_leaves_out_the_chats_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=["1"])

    assert world.run("whatsapp") == 0, console.text

    assert "5 messages from the last 30 days are ready for John AI when it runs" in console.text


def test_the_sources_step_offers_whatsapp_even_when_google_was_declined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(
        tmp_path, monkeypatch, sources=[False], whatsapp=[True], exclude=[""]
    )

    assert world.run() == 0, console.text

    assert connected(world)
    assert console.states("sources")[-1] is StepState.TODO  # Google is still to do
    assert console.prompts[:2] == [onboard.SOURCES_QUESTION, onboard.WHATSAPP_QUESTION]


# --- web: sites --------------------------------------------------------------------------------


def serve_docs(web: FakeWeb, extra: int = 0) -> None:
    links = [f"/docs/p{n}" for n in range(extra)]
    web.pages[f"{BASE}/docs"] = page("Guide", "Tea brewing guide start page.", "/docs/tea", *links)
    web.pages[f"{BASE}/docs/tea"] = page("Tea", "Green tea steeps at eighty degrees.")
    for n in range(extra):
        web.pages[f"{BASE}/docs/p{n}"] = page(f"P{n}", f"Synthetic page number {n}.")


def web_world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, web: FakeWeb, **console: Any
) -> World:
    world = set_up(tmp_path)
    with_seams(world, monkeypatch, web_fetcher=web, web_sleep=web.sleep)
    world.console = ScriptedConsole(**console)
    return world


def registered_hosts(world: World) -> list[str]:
    store = open_store(world.db)
    try:
        ctx = issue_trusted_context(onboard.OwnerId("owner_alice"), TrustedChannel.CLI, world.mode)
        return [stats.site.host for stats in SiteRegistry(store).stats(ctx)]
    finally:
        store.close()


def test_the_web_step_registers_through_sites_service_and_reports_the_pages_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.web.commands import SitesService

    web = FakeWeb()
    serve_docs(web)
    world = web_world(tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""])
    proposals: list[str] = []
    real_add = SitesService.add

    def spy(self: SitesService, caller: Any, url: str, **kw: Any) -> Any:
        proposals.append(url)  # the same method `/sites add` calls
        return real_add(self, caller, url, **kw)

    monkeypatch.setattr(SitesService, "add", spy)

    assert world.run("web") == 0, world.console.text

    assert proposals == [f"{BASE}/docs"]
    assert registered_hosts(world) == [HOST]
    prompts = world.console.prompts
    assert prompts[0] == onboard.SITE_QUESTION and prompts[1] == (
        f"Let John AI read pages under {BASE}/docs?"
    )
    assert prompts[2].startswith("Add another web site?")
    assert f"{HOST}: read 2 pages" in world.console.text
    assert "John AI reads the rest when it runs." in world.console.text
    assert web.requests  # something was fetched, through the fake


def test_plain_http_is_refused_like_the_service_and_nothing_is_registered_or_fetched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = FakeWeb()
    serve_docs(web)
    world = web_world(tmp_path, monkeypatch, web, sites=["http://docs.example.org/docs", ""])

    assert world.run("web") == 0, world.console.text

    assert registered_hosts(world) == [] and web.requests == []
    refusal = [t for kind, t in world.console.kinds if kind == "warn"]
    assert refusal and "https" in refusal[0].lower()
    assert onboard.SITE_CONFIRM_QUESTION.split("{")[0] not in " ".join(world.console.prompts)


def test_declining_the_confirmation_registers_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = FakeWeb()
    serve_docs(web)
    world = web_world(tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""], site_yes=[False])

    assert world.run("web") == 0, world.console.text

    assert registered_hosts(world) == [] and web.requests == []


def test_the_first_read_is_bounded_to_twenty_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = FakeWeb()
    serve_docs(web, extra=40)
    world = web_world(tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""])

    assert world.run("web") == 0, world.console.text

    assert onboard.FIRST_READ_PAGES == 20 and onboard.FIRST_READ_SECONDS == 60.0
    assert f"{HOST}: read 20 pages" in world.console.text
    assert len(web.requests) <= 22  # 20 pages plus robots.txt and the occasional probe


def test_a_site_that_cannot_be_read_just_now_is_a_warning_not_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    web = FakeWeb()  # no pages: every request answers 404
    world = web_world(tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""])

    assert world.run("web") == 0, world.console.text

    assert registered_hosts(world) == [HOST]
    assert world.console.states("web: site")[-1] is StepState.WARNED


# --- web: the Tavily key (canary) --------------------------------------------------------------


def test_the_tavily_key_is_in_the_keyring_only_and_in_no_file_log_or_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    web = FakeWeb()
    serve_docs(web)
    world = web_world(
        tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""], search=[True], secrets=[KEY]
    )

    assert world.run("web") == 0, world.console.text

    assert world.secrets.get(onboard.KEY_NAME) == KEY  # it is stored, in the keyring
    assert KEY not in world.console.text
    assert KEY not in caplog.text
    assert not any(KEY in " ".join(map(str, step)) for step in world.console.steps)
    assert not any(KEY in prompt for prompt in world.console.prompts)
    needle = KEY.encode()
    for path in tmp_path.rglob("*"):  # .env, the database and its WAL, every other file
        if path.is_file():
            assert needle not in path.read_bytes(), path
    env = world.env_path
    assert "tvly" not in (env.read_text(encoding="utf-8") if env.exists() else "")


def test_declining_web_search_stores_no_key_and_says_how_to_turn_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = web_world(tmp_path, monkeypatch, FakeWeb(), sites=[""])

    assert world.run("web") == 0, world.console.text

    assert world.secrets.get(onboard.KEY_NAME) is None
    assert (onboard.SEARCH_QUESTION) in world.console.prompts
    assert "not turned on: john onboard web turns it on later" in world.console.text


# --- skills ------------------------------------------------------------------------------------


def flat(text: str) -> str:
    """The screen on one line with single spaces: the mock-up's rows, whatever the column width or
    the wrap of a long row (the label column is the console's, shared with every other step)."""
    return " ".join(text.split())


def rich_skills(
    world: World, monkeypatch: pytest.MonkeyPatch, groups: SkillGroups, profile: str = "plain80"
) -> ScriptedRich:
    with_seams(world, monkeypatch, skill_groups=lambda _ctx: groups)
    console = ScriptedRich(profile, answers=[], secrets=[])
    world.console = console  # type: ignore[assignment]  # duck-typed like test_john_cli
    return console


def test_the_skills_step_asks_nothing_and_lists_the_three_groups_like_the_mockup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = set_up(tmp_path)
    groups = SkillGroups(
        built_in=("agenda-lookup", "task-list", "flight-search", "web-search"),
        by_john=("packing-list",),
        by_you=("school-help",),
    )
    console = rich_skills(world, monkeypatch, groups)

    assert world.run("skills") == 0, console.text

    assert console.prompts == []  # no question
    text = flat(console.text)
    assert "✓ Built in agenda-lookup, task-list, flight-search, web-search (not set up)" in text
    assert "✓ By John AI packing-list" in text
    assert "✓ By you school-help" in text
    assert "Skills are short notes that tell John AI which tool to use and when" in text
    assert "never gives John AI a new tool" in text


def test_the_empty_groups_read_as_dashes_with_the_mockup_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = set_up(tmp_path)
    groups = SkillGroups(built_in=("agenda-lookup", "task-list", "flight-search", "web-search"))
    console = rich_skills(world, monkeypatch, groups)
    world.secrets.set(onboard.KEY_NAME, KEY)  # a key is stored: web-search is set up

    assert world.run("skills") == 0, console.text

    text = flat(console.text)
    assert "✓ Built in agenda-lookup, task-list, flight-search, web-search" in text
    assert "(not set up)" not in text
    assert f"{DASH} By John AI none yet: it writes one when you teach it a routine" in text
    assert f"{DASH} By you none installed" in text
    assert KEY not in console.text


def test_the_calendar_row_follows_google_and_the_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = set_up(tmp_path)
    console = rich_skills(world, monkeypatch, SkillGroups(built_in=("agenda-lookup",)))

    assert world.run("skills") == 0, console.text

    assert f"{DASH} Calendar off: it needs Google Calendar first" in flat(console.text)
    assert "Nobody is invited or emailed." in flat(console.text)
    assert "/approve" not in console.text  # a calendar change asked for in chat runs directly

    states = {"google_calendar": "active"}
    monkeypatch.setattr(onboard, "_google_states", lambda _ctx: states)
    monkeypatch.setattr(onboard, "_calendar_changes_enabled", lambda _ctx: False)
    warned = rich_skills(world, monkeypatch, SkillGroups(built_in=("agenda-lookup",)))
    assert world.run("skills") == 0
    assert "! Calendar Google does not allow changes to events yet" in flat(warned.text)
    assert "john google consent" in warned.text
    monkeypatch.setattr(onboard, "_calendar_changes_enabled", lambda _ctx: True)
    allowed = rich_skills(world, monkeypatch, SkillGroups(built_in=("agenda-lookup",)))
    assert world.run("skills") == 0
    assert "✓ Calendar John AI can change your calendar when you ask" in flat(allowed.text)


def test_the_default_groups_read_the_shipped_skills_and_the_chat_skills_in_the_database(
    tmp_path: Path,
) -> None:
    world = set_up(tmp_path)
    ctx = onboard.OnboardContext(world.console, world.seams(), interactive=False)

    groups = onboard._skill_groups(ctx)

    assert groups.built_in == ("flight-search", "web-search")  # what ships with John AI
    assert groups.by_john == () and groups.by_you == ()


def test_the_default_groups_mark_a_chat_skill_the_owner_turned_off(tmp_path: Path) -> None:
    """D11.7g: the onboarding list matches `/skills`: a skill that is off says so."""
    from pa.core.ids import OwnerId
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context
    from pa.db.store import open_store
    from pa.skills.registry import SkillRegistry

    world = set_up(tmp_path)
    ctx = onboard.OnboardContext(world.console, world.seams(), interactive=False)
    owner = OwnerId(ctx.settings.run_owner or "")
    trusted = issue_trusted_context(owner, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
    with open_store(ctx.db) as store:
        registry = SkillRegistry(store, SystemClock())
        for name in ("reply-style", "packing-list"):
            text = f"---\nname: {name}\ndescription: Use when asked\n---\nKeep it short.\n"
            registry.write_chat_skill(trusted, text, turn_id="t1", tainted=False)
        registry.set_chat_skill_enabled(trusted, "reply-style", False)

    assert onboard._skill_groups(ctx).by_john == ("packing-list", "reply-style (off)")


# --- autostart ---------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def posix_folders_count_as_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_is_local", lambda _path: True)  # as in test_service_onboard


def windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeSchtasks) -> World:
    world = set_up(tmp_path)
    pretend_windows(world, fake, monkeypatch)
    return world


def test_autostart_installs_once_and_a_second_run_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows(tmp_path, monkeypatch, fake)
    world.console = Recording(confirms=[True])

    assert world.run("autostart") == 0, world.console.text
    assert list(fake.tasks) == ["John AI"] and len(fake.only("/Create")) == 1
    assert (onboard.AUTOSTART_QUESTION, False) in world.console.defaults

    again = world.new_console()  # nothing may be asked: the task is there
    assert world.run("autostart") == 0, again.text

    assert len(fake.only("/Create")) == 1 and again.prompts == []
    assert again.states("autostart: task") == [StepState.ALREADY]


def test_a_missing_task_is_added_and_a_present_one_is_left_alone_in_a_full_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeSchtasks()
    world = windows(tmp_path, monkeypatch, fake)
    world.console = Recording(confirms=[True])
    assert world.run() == 0, world.console.text
    assert len(fake.only("/Create")) == 1

    again = world.new_console()
    assert world.run() == 0, again.text

    assert len(fake.only("/Create")) == 1
    assert onboard.AUTOSTART_QUESTION not in again.prompts  # already done: not asked again


def test_off_windows_a_full_run_prints_the_one_line_skip(tmp_path: Path) -> None:
    world = set_up(tmp_path)  # no service seam: the default, non-Windows host
    console = world.new_console()

    assert world.run() == 0, console.text

    assert console.text.count(onboard.AUTOSTART_SKIP) == 1
    assert onboard.AUTOSTART_SKIP == (
        "Start with Windows: only on Windows. Start John AI with john run."
    )
    assert onboard.AUTOSTART_QUESTION not in console.prompts and console.states("autostart") == []
    only_one = world.new_console()
    assert world.run("skills") == 0
    assert onboard.AUTOSTART_SKIP not in only_one.text  # a named step does not print it


# --- the pinned questions and Ctrl-C -----------------------------------------------------------


def test_the_pinned_questions_of_this_slice_are_the_strings_of_section_3_8() -> None:
    assert onboard.WHATSAPP_QUESTION == "Connect WhatsApp now?"
    assert onboard.EXCLUDE_QUESTION == "Chats to leave out, for example 1 3"
    assert onboard.SITE_QUESTION == (
        "Add a web site John AI may read? Paste its address, or press Enter to skip"
    )
    assert onboard.SITE_CONFIRM_QUESTION.format(address="{address}") == (
        "Let John AI read pages under {address}?"
    )
    assert onboard.SEARCH_QUESTION == "Turn on web search? It needs a Tavily API key."
    assert onboard.AUTOSTART_QUESTION == "Start John AI when you sign in to Windows?"
    # P11: turning on something that sends data to another program, or starts one, is a no first.
    for name in ("WHATSAPP_QUESTION", "SEARCH_QUESTION", "AUTOSTART_QUESTION"):
        assert isinstance(getattr(onboard, name), str)


@dataclass
class Interrupting(QrConsole):
    """Raises Ctrl-C at one chosen question."""

    at: str = ""

    def ask(self, prompt: str, *, default: str | None = None) -> str:
        if prompt.startswith(self.at):
            raise KeyboardInterrupt
        return super().ask(prompt, default=default)

    def ask_secret(self, prompt: str) -> str:
        if prompt.startswith(self.at):
            raise KeyboardInterrupt
        return super().ask_secret(prompt)

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        if prompt.startswith(self.at):
            raise KeyboardInterrupt
        return super().confirm(prompt, default=default)


CTRL_C_PROMPTS = [
    ("whatsapp", onboard.WHATSAPP_QUESTION),
    ("whatsapp", onboard.EXCLUDE_QUESTION),
    ("web", onboard.SITE_QUESTION),
    ("web", "Let John AI read pages under"),
    ("web", onboard.SEARCH_QUESTION),
    ("web", "Tavily API key"),
    ("autostart", onboard.AUTOSTART_QUESTION),
]


@pytest.mark.parametrize(("section", "prompt"), CTRL_C_PROMPTS)
def test_ctrl_c_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, section: str, prompt: str
) -> None:
    """Every prompt this slice adds ends in a clean stop: exit 130 and the resume line, with
    nothing registered, stored or half-written by the question that was interrupted."""
    web = FakeWeb()
    serve_docs(web)
    fake = FakeSchtasks()
    world = set_up(tmp_path)
    pretend_windows(world, fake, monkeypatch)
    with_seams(
        world, monkeypatch, whatsapp_pair=FakeBridge(world), web_fetcher=web, web_sleep=web.sleep
    )
    console = Interrupting(
        at=prompt,
        whatsapp=[True],
        sites=[f"{BASE}/docs", ""],
        search=[True],
        secrets=[KEY],
        confirms=[True],
        exclude=["1"],
    )
    world.console = console

    assert world.run(section) == 130

    assert "Stopped. Nothing is half-written" in console.text and "Traceback" not in console.text
    assert KEY not in console.text
    if section == "autostart":
        assert fake.tasks == {}
    if prompt == onboard.WHATSAPP_QUESTION:
        assert not connected(world)
    if prompt == "Tavily API key":
        assert world.secrets.get(onboard.KEY_NAME) is None


# --- the rich console: QR gate, warning row ------------------------------------------------------


def rich(profile_changes: dict[str, Any], qr: list[bytes] | None = None) -> tuple[RichConsole, Any]:
    buffer = io.StringIO()
    profile = dataclasses.replace(make_profile("plain80"), **profile_changes)
    ui = Ui(build_console(profile, buffer), profile)
    writes = qr if qr is not None else []
    console = RichConsole(
        ui, qr_writer=lambda payload, out: (writes.append(payload), out.write("[qr]\n"))[0]
    )
    return console, buffer


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"live": True}, True),
        ({"live": False}, False),  # a pipe
        ({"live": True, "unicode": False}, False),  # TERM=dumb or a code page without blocks
        ({"live": True, "legacy": True}, False),  # the Windows console without VT
    ],
)
def test_the_rich_console_draws_the_qr_only_on_a_live_unicode_profile(
    changes: dict[str, Any], expected: bool
) -> None:
    console, _ = rich(changes)

    assert console.can_draw_qr() is expected


def test_the_rich_console_writes_the_code_to_its_own_stream() -> None:
    drawn: list[bytes] = []
    console, buffer = rich({"live": True}, drawn)

    console.draw_qr(b"payload")

    assert drawn == [b"payload"] and "[qr]" in buffer.getvalue()


def test_a_warned_row_has_the_attention_marker() -> None:
    console, buffer = rich({})

    console.step("skills", StepState.START)
    console.step("skills: calendar", StepState.WARNED, "Google does not allow changes yet")

    assert "! Calendar Google does not allow changes yet" in flat(buffer.getvalue())


# --- fail closed: an abandoned picker leaves no text behind ---------------------------------------


def text_rows(world: World) -> int:
    import sqlite3

    conn = sqlite3.connect(log_path(world.data_dir))
    try:
        return int(
            conn.execute("SELECT COUNT(*) FROM bridge_log WHERE text IS NOT NULL").fetchone()[0]
        )
    finally:
        conn.close()


def test_the_seeded_history_holds_text_until_the_step_is_abandoned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])

    assert world.run("whatsapp") == 0, console.text

    assert text_rows(world) > 0  # the control: the fake really logs text


def test_ctrl_c_at_the_picker_clears_the_history_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = whatsapp_world(tmp_path, monkeypatch)
    console = Interrupting(at=onboard.EXCLUDE_QUESTION, whatsapp=[True])
    world.console = console

    assert world.run("whatsapp") == 130

    assert text_rows(world) == 0 and not connected(world)
    assert "history from linking was cleared" in console.text


def test_three_bad_answers_clear_the_history_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=["x", "x", "x"])

    assert world.run("whatsapp") == 1

    assert text_rows(world) == 0 and not connected(world)


def test_a_failed_exclusion_write_clears_the_history_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, _ = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=["1"])

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(onboard, "set_chat_excluded", broken)

    assert world.run("whatsapp") == 1

    assert text_rows(world) == 0 and not connected(world)


def test_a_pairing_that_fails_clears_the_history_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, _ = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True])
    real = bridge.__call__

    def half_then_fail(*args: Any) -> int:
        real(*args)  # the history arrived ...
        return 1  # ... and then the link failed

    monkeypatch.setattr(onboard, "_pair_whatsapp", half_then_fail)
    with_seams(world, monkeypatch, whatsapp_pair=half_then_fail)

    assert world.run("whatsapp") == 1

    assert text_rows(world) == 0


# --- the test row and the first read never crash the step -------------------------------


def test_a_pruned_bridge_log_is_a_warning_on_the_test_row_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])

    pruned = {"now": False}
    real_connect = onboard.run_onboarding_command
    real_read = BridgeLog.read

    def connect(*args: Any, **kwargs: Any) -> int:
        code = real_connect(*args, **kwargs)
        pruned["now"] = True  # the log is pruned after the account joined, before the count
        return code

    def gone(self: BridgeLog, after: int | None, limit: int) -> Any:
        if pruned["now"]:
            raise BridgeHistoryGone("pruned")
        return real_read(self, after, limit)

    monkeypatch.setattr(onboard, "run_onboarding_command", connect)
    monkeypatch.setattr(BridgeLog, "read", gone)

    assert world.run("whatsapp") == 0, console.text

    assert console.states("whatsapp: test") == [StepState.WARNED]
    assert connected(world)


def test_an_os_error_in_the_first_read_is_the_could_not_read_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.web.reference import ReferenceIndex

    async def broken(self: ReferenceIndex, ctx: Any, host: str) -> Any:
        raise OSError("disk full")

    monkeypatch.setattr(ReferenceIndex, "refresh_site", broken)
    web = FakeWeb()
    serve_docs(web)
    world = web_world(tmp_path, monkeypatch, web, sites=[f"{BASE}/docs", ""])

    assert world.run("web") == 0, world.console.text

    assert world.console.states("web: site") == [StepState.WARNED]
    assert "could not read it just now" in world.console.text


# --- --non-interactive --json ------------------------------------------------------------------


def test_the_json_list_has_sees_and_the_per_step_fields(tmp_path: Path) -> None:
    import json

    from pa.cli.main import run_sections
    from tests.cli_support import make_ui

    world = set_up(tmp_path)
    settings = world.settings(world.env_path)
    ui, _ = make_ui()
    out: list[str] = []

    code = run_sections(
        ui,
        world.status(advanced=True),
        as_json=True,
        out=out.append,
        numbered=onboard.numbered_sections(advanced=True, autostart=False),
        sees=onboard.onboarding_sees(settings),
    )

    doc = json.loads("".join(out))
    assert code == 0 and doc["schema"] == 1
    assert doc["sees"] == {
        "gmail": False,
        "google_calendar": False,
        "whatsapp": False,
        "web_sites": 0,
    }
    rows = {row["name"]: row for row in doc["sections"]}
    sources = rows["sources"]
    assert (sources["step"], sources["of"]) == (7, 10)  # advanced, no autostart off Windows
    assert sources["consequence"] == "John AI cannot see your mail, calendar or chats"
    assert sources["needs_keyboard"] is True
    assert rows["settings"]["consequence"] is None and rows["settings"]["needs_keyboard"] is False
    assert rows["web"]["step"] == 8 and rows["skills"]["step"] == 9


# --- D3.x: chat names in the picker, and a log linked before the own identity was recorded -----


NAME_BUSY = "Family group"
NAME_QUIET = "Mark"


def test_the_picker_shows_chat_names_and_a_placeholder_for_an_unknown_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.connectors.whatsapp import ChatNames

    world, bridge, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])

    def pair_and_name(data_dir: Path, emit: Any, render_qr: Any, settings: Settings) -> int:
        code = bridge(data_dir, emit, render_qr, settings)
        names = ChatNames(whatsapp_dir(data_dir))
        now = SystemClock().now()  # the picker reads names with the real clock
        names.record(BUSY, NAME_BUSY, now)
        names.record(QUIET, NAME_QUIET, now)
        names.flush(now, force=True)
        return code

    with_seams(world, monkeypatch, whatsapp_pair=pair_and_name)

    assert world.run("whatsapp") == 0, console.text

    lines = {
        ref: next(line for line in console.lines if short_ref(ref) in line)
        for ref in (BUSY, MIDDLE, QUIET)
    }
    assert NAME_BUSY in lines[BUSY] and "7 messages" in lines[BUSY]
    assert NAME_QUIET in lines[QUIET]
    assert "(no name yet)" in lines[MIDDLE]


def test_a_chat_name_is_not_stored_anywhere_but_the_names_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pa.connectors.whatsapp import ChatNames

    world, bridge, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])

    def pair_and_name(data_dir: Path, emit: Any, render_qr: Any, settings: Settings) -> int:
        code = bridge(data_dir, emit, render_qr, settings)
        names = ChatNames(whatsapp_dir(data_dir))
        names.record(BUSY, NAME_BUSY, SystemClock().now())
        names.flush(SystemClock().now(), force=True)
        return code

    with_seams(world, monkeypatch, whatsapp_pair=pair_and_name)
    assert world.run("whatsapp") == 0, console.text

    for path in world.data_dir.rglob("*"):
        if path.is_file() and path.name != "chat-names.json":
            assert NAME_BUSY.encode() not in path.read_bytes(), path.name


def test_a_log_linked_before_the_identity_was_recorded_reconnects_once_without_a_qr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])
    bridge(
        world.data_dir, lambda _line: None, lambda _payload: None, world.settings(world.env_path)
    )
    (whatsapp_dir(world.data_dir) / "own-identity.json").unlink()  # linked by an older version
    assert bridge.calls == 1
    reconnects: list[Path] = []

    def reconnect(data_dir: Path, emit: Any, settings: Settings) -> int:
        reconnects.append(data_dir)
        (whatsapp_dir(data_dir) / "own-identity.json").write_text(json.dumps({"senders": [OWN]}))
        return 0

    with_seams(world, monkeypatch, whatsapp_reconnect=reconnect)

    assert world.run("whatsapp") == 0, console.text

    assert reconnects == [world.data_dir] and bridge.calls == 1  # no pair, so no QR code
    assert not console.drawn
    assert "shows no QR code" in console.text and "John run must not be running" in console.text


def test_the_reconnect_is_refused_while_john_run_holds_the_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, bridge, _console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])
    bridge(
        world.data_dir, lambda _line: None, lambda _payload: None, world.settings(world.env_path)
    )
    (whatsapp_dir(world.data_dir) / "own-identity.json").unlink()
    called: list[int] = []
    with_seams(world, monkeypatch, whatsapp_reconnect=lambda *a: called.append(1) or 0)
    monkeypatch.setattr(onboard, "lock_is_held", lambda _db: True)

    assert world.run("whatsapp") != 0
    assert called == []


def test_the_picker_says_the_short_reference_is_the_ground_truth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, _, console = whatsapp_world(tmp_path, monkeypatch, whatsapp=[True], exclude=[""])
    assert world.run("whatsapp") == 0, console.text
    assert "can imitate each other" in console.text
