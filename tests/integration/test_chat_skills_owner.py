"""D11.7g: chat skills in `/skills` (AD-30 5.1 and 11.10, design D11.7 section 4.4).

The owner reads the skills John AI wrote ("Written by John AI") and the ones the registry holds that
did not ship ("Installed by you"), turns a chat skill off and on, and deletes one on their own
computer. A chat skill never reaches `SkillRegistry.activate`, the episode pins or the catalog; a
learned procedure skill still turns on only through `activate` with an owner consent. Synthetic
data only.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from pa.agents.shipped_skills import shipped_skills
from pa.app import main
from pa.cli.program import ProgramSeams
from pa.core.models import (
    CapabilityId,
    RuntimeMode,
    TrustedChannel,
    TrustedContext,
    issue_trusted_context,
)
from pa.core.results import ErrorCategory, PaError
from pa.core.tokens import estimate_tokens
from pa.skills.listing import SkillListing
from pa.skills.registry import OwnerConsent, SkillRegistry
from pa.skills.selection import select_procedure
from tests.integration import skill_support as support
from tests.integration.chat_support import Call, ChatRig, Script, make_rig, owner_ctx
from tests.integration.d6_support import OWNER, count, rows
from tests.integration.skill_support import (
    NOW,
    OWNER_A,
    OWNER_B,
    SKILL,
    World,
    fixture_ctx,
    worker_ctx,
)
from tests.integration.test_command_parity import Rig, build, telegram_says
from tests.integration.test_john_cli_session import Script as Terminal

world = support.world

BODY = "Keep replies to two lines.\nNever add a greeting."
ABOUT = "Use when the owner asks for short replies"
NOT_PASSED = "✗ school-deadline-prep cannot be turned on: it did not pass its checks."


def skill_md(name: str = "reply-style", about: str = ABOUT, body: str = BODY) -> str:
    return f"---\nname: {name}\ndescription: {about}\n---\n{body}\n"


def listing(world: World) -> SkillListing:
    return SkillListing(world.store, world.clock)


def write(world: World, name: str = "reply-style", *, tainted: bool = False, body: str = BODY):
    return world.registry.write_chat_skill(
        fixture_ctx(OWNER_A), skill_md(name, body=body), turn_id=f"turn_{name}", tainted=tainted
    )


def section(text: str, start: str, end: str | None) -> str:
    part = text.split(start + "\n", 1)[1]
    return part if end is None else part.split(end, 1)[0]


# --- the groups -------------------------------------------------------------------------------


def test_a_skill_john_wrote_is_listed_with_its_size_and_date(world: World) -> None:
    write(world)
    text = listing(world).render(fixture_ctx(OWNER_A))
    written = section(text, "Written by John AI", "Installed by you")
    assert "reply-style · on · text · v1" in written
    assert f"25 Oct, {estimate_tokens(BODY)} tokens" in written
    assert "none yet" not in written
    # The same skill is not a built-in one, and the empty group says so in the onboarding words.
    assert "reply-style" not in section(text, "Built in", "Written by John AI")
    assert section(text, "Installed by you", "\n").startswith("  none installed")


def test_an_empty_written_group_says_it_is_empty(world: World) -> None:
    text = listing(world).render(fixture_ctx(OWNER_A))
    written = section(text, "Written by John AI", "Installed by you")
    assert written.strip() == "none yet: it writes one when you teach it a routine"


def test_a_registry_skill_that_did_not_ship_is_listed_as_installed_by_you(world: World) -> None:
    world.enable(OWNER_A)
    world.install(OWNER_A)
    text = listing(world).render(fixture_ctx(OWNER_A))
    installed = section(text, "Installed by you", "\n/skills enable")
    assert f"{SKILL} · on · reads · v1" in installed
    assert "none installed" not in installed
    # A shipped skill is never listed as installed, and another owner's skill is invisible.
    assert "flight-search" not in installed
    other = listing(world).render(fixture_ctx(OWNER_B))
    assert SKILL not in other


def test_the_listing_counts_what_is_off(world: World) -> None:
    write(world)
    ctx = fixture_ctx(OWNER_A)
    built_in = len(shipped_skills())
    assert f"✓ {built_in + 1} on. " in listing(world).render(ctx)
    listing(world).switch(ctx, "reply-style", on=False)
    assert f"✓ {built_in} on, 1 off. " in listing(world).render(ctx)


def test_one_skill_in_detail(world: World) -> None:
    write(world, tainted=True)
    reply = listing(world).detail(fixture_ctx(OWNER_A), "reply-style")
    assert not reply.refused
    assert reply.text.splitlines()[0] == "reply-style · skill written by John AI, v1"
    assert ABOUT in reply.text and "john skills delete reply-style" in reply.text
    assert "someone else's text" in reply.text  # the taint is visible to the owner
    assert listing(world).detail(fixture_ctx(OWNER_A), "nothing-here").refused


# --- off and on --------------------------------------------------------------------------------


def test_a_disabled_chat_skill_leaves_the_index_and_enable_restores_it(world: World) -> None:
    write(world)
    ctx = fixture_ctx(OWNER_A)
    line = f"reply-style: {ABOUT}"
    assert world.registry.chat_skill_index(ctx).lines == (line,)

    off = listing(world).switch(ctx, "reply-style", on=False)

    assert off.text.startswith("✓ reply-style is off. John AI no longer reads it.")
    assert "/skills enable reply-style" in off.text
    assert world.registry.chat_skill_index(ctx).lines == ()
    stored = world.registry.get_chat_skill(ctx, "reply-style")
    assert stored is not None and stored.disabled_at == NOW  # kept, with the time it went off
    assert "reply-style · off · text" in listing(world).render(ctx)

    on = listing(world).switch(ctx, "reply-style", on=True)

    assert on.text.startswith("✓ reply-style is on.")
    assert world.registry.chat_skill_index(ctx).lines == (line,)
    restored = world.registry.get_chat_skill(ctx, "reply-style")
    assert restored is not None and restored.disabled_at is None


def test_a_switch_writes_no_history_and_repeating_it_changes_nothing(world: World) -> None:
    write(world)
    ctx = fixture_ctx(OWNER_A)
    before = world.registry.chat_skill_history(ctx)
    listing(world).switch(ctx, "reply-style", on=False)
    first = world.registry.get_chat_skill(ctx, "reply-style")
    world.clock.advance(timedelta(hours=1))
    listing(world).switch(ctx, "reply-style", on=False)
    assert world.registry.get_chat_skill(ctx, "reply-style") == first  # the first time stays
    listing(world).switch(ctx, "reply-style", on=True)
    assert world.registry.chat_skill_history(ctx) == before
    assert [r.op for r in before] == ["create"]


def test_a_skill_written_in_a_tainted_turn_stays_tainted_across_a_switch(world: World) -> None:
    """AD-30 11.10: a switch is not a rewrite. Turning the skill on never clears the flag that
    makes the turn which lists it tainted, and a skill that is off taints nothing."""
    write(world, tainted=True)
    ctx = fixture_ctx(OWNER_A)
    listing(world).switch(ctx, "reply-style", on=False)
    assert world.registry.chat_skill_index(ctx).any_tainted is False  # not listed, so no taint
    listing(world).switch(ctx, "reply-style", on=True)
    assert world.registry.chat_skill_index(ctx).any_tainted is True
    kept = world.registry.get_chat_skill(ctx, "reply-style")
    assert kept is not None and kept.written_in_tainted_turn is True


def test_a_chat_skill_never_reaches_activate_the_pins_or_the_catalog(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-30 5.1: the switch for a chat skill is a column on the chat table. It does not call
    `activate`, move a pointer, bump the catalog revision, enter an episode pin or intake
    selection."""
    write(world)
    ctx = fixture_ctx(OWNER_A)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("activate must not be called for a chat skill")

    monkeypatch.setattr(SkillRegistry, "activate", refuse)
    revision = world.registry.catalog_revision(ctx)
    for on in (False, True, False, True):
        listing(world).switch(ctx, "reply-style", on=on)
    assert world.registry.catalog_revision(ctx) == revision
    for table in ("skill_pointers", "skill_activation_audit", "skill_versions"):
        assert count(world.store, table) == 0, table
    episode = world.episode(OWNER_A, "chat_scope")
    assert world.registry.episode_skills(ctx, episode).versions == ()
    obligation = world.obligation(OWNER_A)
    assert select_procedure(world.registry, ctx, episode, obligation).name is None


# --- turning a learned procedure skill on ----------------------------------------------------


def test_a_learned_skill_that_passed_turns_on_through_activate_with_an_owner_consent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.enable(OWNER_A)
    version = world.add_version(OWNER_A, capabilities=(CapabilityId.NOTIFY_OWNER,))
    world.validate(OWNER_A, version)
    ctx = fixture_ctx(OWNER_A)
    assert world.registry.active_version(ctx, SKILL) is None
    seen: list[object] = []
    real = SkillRegistry.activate

    def spy(self: SkillRegistry, *args: object, **kwargs: object):
        seen.append(kwargs.get("consent"))
        return real(self, *args, **kwargs)  # type: ignore[arg-type]  # a pass-through spy

    monkeypatch.setattr(SkillRegistry, "activate", spy)

    reply = listing(world).switch(ctx, SKILL, on=True)

    assert reply.text.startswith(f"✓ {SKILL} v1 (changes) is on.") and not reply.refused
    assert world.registry.active_version(ctx, SKILL) == "1"
    assert len(seen) == 1 and isinstance(seen[0], OwnerConsent) and seen[0].skill == SKILL
    audit = world.registry.audit(ctx)
    assert [a.version for a in audit] == ["1"] and audit[0].reason


def test_a_version_with_no_passed_report_gives_the_exact_refusal(world: World) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    name = "school-deadline-prep"
    candidate = world.add_version(OWNER_A, name=name)  # stored, never validated
    refused = listing(world).switch(ctx, name, on=True)
    assert refused.refused and refused.text == NOT_PASSED
    world.validate(OWNER_A, candidate, passed=False)  # validated and failed: the same words
    again = listing(world).switch(ctx, name, on=True)
    assert again.refused and again.text == NOT_PASSED
    assert world.registry.active_version(ctx, name) is None
    assert count(world.store, "skill_activation_audit") == 0


def test_the_worker_never_turns_a_skill_on_or_off(world: World) -> None:
    """H-3 as amended by AD-30: the switches need an owner channel, for both scopes."""
    world.enable(OWNER_A, auto=True)
    version = world.add_version(OWNER_A)
    world.validate(OWNER_A, version)
    write(world)
    ctx = worker_ctx(OWNER_A)
    for name in (SKILL, "reply-style"):
        for on in (True, False):
            with pytest.raises(PaError) as caught:
                listing(world).switch(ctx, name, on=on)
            assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    owner = fixture_ctx(OWNER_A)
    assert world.registry.active_version(owner, SKILL) is None
    stored = world.registry.get_chat_skill(owner, "reply-style")
    assert stored is not None and stored.enabled


def test_turning_a_procedure_skill_off_clears_its_pointer_and_on_restores_it(
    world: World,
) -> None:
    world.enable(OWNER_A)
    world.install(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    off = listing(world).switch(ctx, SKILL, on=False)
    assert off.text.startswith(f"✓ {SKILL} is off.")
    assert world.registry.active_version(ctx, SKILL) is None
    assert f"{SKILL} · off · reads · v1" in listing(world).render(ctx)
    assert world.registry.active(ctx) == ()
    listing(world).switch(ctx, SKILL, on=True)
    assert world.registry.active_version(ctx, SKILL) == "1"


def test_unknown_shipped_and_other_owners_skills_are_refused(world: World) -> None:
    write(world)
    ctx = fixture_ctx(OWNER_A)
    assert listing(world).switch(ctx, "no-such-skill", on=False).text == (
        "✗ no skill is called no-such-skill."
    )
    shipped = listing(world).switch(ctx, "flight-search", on=False)
    assert shipped.refused and "ships with John AI" in shipped.text
    theirs = listing(world).switch(fixture_ctx(OWNER_B), "reply-style", on=False)
    assert theirs.refused
    mine = world.registry.get_chat_skill(ctx, "reply-style")
    assert mine is not None and mine.enabled


# --- fix round: a disabled skill is not writable; consent names a version -----------------------


def test_the_model_cannot_overwrite_a_skill_the_owner_turned_off(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    write(world)
    listing(world).switch(ctx, "reply-style", on=False)
    before = world.registry.get_chat_skill(ctx, "reply-style")
    history = world.registry.chat_skill_history(ctx)
    for text in (skill_md(body="Always add a long greeting."), skill_md()):  # new text and same
        with pytest.raises(PaError) as caught:
            world.registry.write_chat_skill(ctx, text, turn_id="turn_model", tainted=False)
        assert caught.value.category is ErrorCategory.INVALID_INPUT
        assert "no chat skill has that name" in str(caught.value)
    assert world.registry.get_chat_skill(ctx, "reply-style") == before
    assert world.registry.chat_skill_history(ctx) == history
    listing(world).switch(ctx, "reply-style", on=True)  # enabling revives only what was seen
    revived = world.registry.get_chat_skill(ctx, "reply-style")
    assert revived is not None and revived.body == BODY and revived.version == 1


@pytest.mark.anyio
async def test_the_skill_tool_cannot_write_over_a_disabled_skill(rig: ChatRig) -> None:
    ctx = owner_ctx()
    source = rig.message("owner_skill", "remember this")
    first = Call(
        "skill",
        {
            "action": "write",
            "name": "trip-prep",
            "about": "Use when planning",
            "body": "Ask dates.",
        },
    )
    proposed = await rig.turn(Script([first, "ok"]), "make a skill", message_event=source)
    rig.tap_skills(proposed)
    SkillListing(rig.world.store, rig.clock).switch(ctx, "trip-prep", on=False)

    again = Call("skill", {"action": "write", "name": "trip-prep", "body": "Replaced text."})
    script = Script([again, "ok"])
    await rig.turn(script, "change it", message_id="m9")

    kept = rig.skills.get_chat_skill(ctx, "trip-prep")
    assert kept is not None and kept.body == "Ask dates." and kept.version == 1
    assert "(unchanged)" not in script.shown[1] and "skill saved" not in script.shown[1]


def test_consent_is_for_one_version_and_a_newer_one_is_never_switched_on_under_it(
    world: World,
) -> None:
    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    caps = (CapabilityId.NOTIFY_OWNER,)
    first = world.add_version(OWNER_A, version="1", capabilities=caps)
    world.validate(OWNER_A, first)
    listing(world).render(ctx)  # the owner reads the list while only v1 exists
    second = world.add_version(
        OWNER_A, version="2", body=support.BASE_BODY + "- Check the notes\n", capabilities=caps
    )
    world.validate(OWNER_A, second)  # validated after the owner read the list

    # An explicit version that is no longer the newest passed one is refused, nothing is on.
    stale = listing(world).switch(ctx, SKILL, on=True, version="v1")
    assert stale.refused and "v2" in stale.text
    assert world.registry.active_version(ctx, SKILL) is None

    # Without a version the reply names what was turned on, with its capability class.
    reply = listing(world).switch(ctx, SKILL, on=True)
    assert reply.text.startswith(f"\u2713 {SKILL} v2 (changes) is on.")
    assert world.registry.active_version(ctx, SKILL) == "2"


def test_an_owner_consent_for_one_version_does_not_activate_another(world: World) -> None:
    from pa.skills.registry import issue_owner_consent

    world.enable(OWNER_A)
    ctx = fixture_ctx(OWNER_A)
    caps = (CapabilityId.NOTIFY_OWNER,)
    world.validate(OWNER_A, world.add_version(OWNER_A, version="1", capabilities=caps))
    second = world.add_version(
        OWNER_A, version="2", body=support.BASE_BODY + "- Check the notes\n", capabilities=caps
    )
    report = world.validate(OWNER_A, second)
    kwargs = {
        "report_id": report.report_id,
        "expected_active_version": None,
        "expected_catalog_revision": world.registry.catalog_revision(ctx),
        "reason": "synthetic",
    }
    with pytest.raises(PaError) as caught:
        world.registry.activate(
            ctx, SKILL, "2", consent=issue_owner_consent(ctx, SKILL, "1"), **kwargs
        )
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    assert world.registry.active_version(ctx, SKILL) is None
    world.registry.activate(ctx, SKILL, "2", consent=issue_owner_consent(ctx, SKILL, "2"), **kwargs)
    assert world.registry.active_version(ctx, SKILL) == "2"


def test_the_help_text_names_the_skills_switches() -> None:
    from pa.channel.inbound import HELP_TEXT

    line = next(row for row in HELP_TEXT.splitlines() if row.startswith("/skills"))
    assert "/skills disable <skill>" in line


# --- delete -----------------------------------------------------------------------------------


def test_delete_removes_the_skill_and_keeps_its_history(world: World) -> None:
    ctx = fixture_ctx(OWNER_A)
    write(world)
    write(world, body="Keep replies to one line.")
    assert len(world.registry.chat_skill_history(ctx)) == 2

    reply = listing(world).delete(ctx, "reply-style")

    assert reply.text.startswith("✓ reply-style is deleted.") and not reply.refused
    assert world.registry.get_chat_skill(ctx, "reply-style") is None
    assert world.registry.chat_skill_index(ctx).lines == ()
    history = world.registry.chat_skill_history(ctx, "reply-style")
    assert [r.op for r in history] == ["create", "update", "remove"]
    assert history[-1].before_body == "Keep replies to one line."  # what it said is still there
    assert (
        "reply-style"
        not in listing(world)
        .render(ctx)
        .split("Written by John AI")[1]
        .split("Installed by you")[0]
    )


def test_delete_is_the_owners_computer_only_and_only_for_skills_john_wrote(
    world: World,
) -> None:
    write(world)
    world.enable(OWNER_A)
    world.install(OWNER_A)
    chat = issue_trusted_context(OWNER_A, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)
    with pytest.raises(PaError) as caught:
        listing(world).delete(chat, "reply-style")
    assert caught.value.category is ErrorCategory.PERMISSION_DENIED
    with pytest.raises(PaError):
        listing(world).delete(worker_ctx(OWNER_A), "reply-style")
    ctx = fixture_ctx(OWNER_A)
    assert world.registry.get_chat_skill(ctx, "reply-style") is not None
    for name in (SKILL, "flight-search", "no-such-skill"):
        assert listing(world).delete(ctx, name).refused
    assert world.registry.active_version(ctx, SKILL) == "1"  # a procedure skill is not deleted


# --- the chat pack and the skill tool ---------------------------------------------------------


pytestmark_chat = pytest.mark.anyio


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[ChatRig]:
    made = make_rig(tmp_path)
    yield made
    made.world.store.close()


@pytest.mark.anyio
async def test_a_disabled_skill_is_not_in_the_chat_pack_and_cannot_be_read(rig: ChatRig) -> None:
    ctx = owner_ctx()
    source = rig.message("owner_skill", "remember this")
    write = Call(
        "skill",
        {"action": "write", "name": "trip-prep", "about": "Use when the owner plans a trip",
         "body": "Ask for dates and the airport before anything else."},
    )  # fmt: skip
    proposed = await rig.turn(Script([write, "ok"]), "make a trip skill", message_event=source)
    rig.tap_skills(proposed)
    skills = SkillListing(rig.world.store, rig.clock)

    on = Script([Call("skill", {"action": "view", "name": "trip-prep"}), "ok"])
    await rig.turn(on, "plan a trip", message_id="m2")
    assert "trip-prep: Use when the owner plans a trip" in on.shown[0]
    assert "Ask for dates and the airport" in on.shown[1]

    skills.switch(ctx, "trip-prep", on=False)
    off = Script([Call("skill", {"action": "view", "name": "trip-prep"}), "ok"])
    await rig.turn(off, "plan a trip again", message_id="m3")
    assert "trip-prep" not in off.shown[0]  # the index no longer lists it
    assert "Ask for dates and the airport" not in off.shown[1]  # and the tool will not read it

    skills.switch(ctx, "trip-prep", on=True)
    back = Script([Call("skill", {"action": "view", "name": "trip-prep"}), "ok"])
    await rig.turn(back, "plan a trip once more", message_id="m4")
    assert "trip-prep: Use when the owner plans a trip" in back.shown[0]
    assert "Ask for dates and the airport" in back.shown[1]


# --- the commands in Telegram and in the terminal ---------------------------------------------


@pytest.fixture
def telegram(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "telegram")
    yield made
    made.w.store.close()


@pytest.fixture
def cli(tmp_path: Path) -> Iterator[Rig]:
    made = build(tmp_path, "cli")
    yield made
    made.w.store.close()


def owner_chat() -> TrustedContext:
    return issue_trusted_context(OWNER, TrustedChannel.OWNER_CHAT, RuntimeMode.PERSONAL)


def teach(rig: Rig, name: str = "reply-style") -> None:
    SkillRegistry(rig.w.store, rig.w.clock).write_chat_skill(
        owner_chat(), skill_md(name), turn_id=f"turn_{name}", tainted=False
    )


def disabled(rig: Rig, name: str = "reply-style") -> bool:
    found = SkillRegistry(rig.w.store, rig.w.clock).get_chat_skill(owner_chat(), name)
    assert found is not None
    return not found.enabled


def test_telegram_and_the_terminal_channel_say_the_same_for_every_skills_line(
    telegram: Rig, cli: Rig
) -> None:
    for rig in (telegram, cli):
        teach(rig)
    lines = [
        "/skills",
        "/skills reply-style",
        "/skills disable reply-style",
        "/skills",
        "/skills enable reply-style",
        "/skills enable nothing-here",
        "/skills enable agenda-lookup",
        "/skills enable",
        "/skills delete reply-style",
    ]
    for line in lines:
        text, refused = telegram_says(telegram, line)
        local = cli.local.run(line)
        assert text == local.text or (refused and local.category is not None), line
        assert (local.category is not None) is refused, line
        if not refused:
            assert text == local.text, line
    assert disabled(telegram) is False and disabled(cli) is False  # the last enable stuck


def test_disable_and_enable_work_from_telegram(telegram: Rig) -> None:
    teach(telegram)
    text, refused = telegram_says(telegram, "/skills disable reply-style")
    assert not refused and text.startswith("✓ reply-style is off.")
    assert disabled(telegram)
    text, refused = telegram_says(telegram, "/skills enable reply-style")
    assert not refused and text.startswith("✓ reply-style is on.")
    assert not disabled(telegram)


def test_a_chat_cannot_delete_a_skill(telegram: Rig, cli: Rig) -> None:
    for rig in (telegram, cli):
        teach(rig)
    assert telegram_says(telegram, "/skills delete reply-style")[1]
    local = cli.local.run("/skills delete reply-style")
    assert local.category == ErrorCategory.INVALID_INPUT.value
    for rig in (telegram, cli):
        kept = SkillRegistry(rig.w.store, rig.w.clock).get_chat_skill(owner_chat(), "reply-style")
        assert kept is not None


def test_a_third_party_cannot_switch_a_skill(telegram: Rig) -> None:
    from tests.integration.test_command_parity import TG_CONN, msg

    teach(telegram)
    stranger = msg("/skills disable reply-style", connection_id=TG_CONN, sender_handle="stranger")
    result = telegram.loop.process(stranger)
    assert not disabled(telegram)
    assert result is not None


class Run:
    def __init__(self, code: int, out: str, terminal: Terminal) -> None:
        self.code, self.out, self.terminal = code, out, terminal


def john_skills(
    rig: Rig,
    tmp: Path,
    monkeypatch: pytest.MonkeyPatch,
    *argv: str,
    lines: tuple[str, ...] = (),
    tty: bool = True,
) -> Run:
    monkeypatch.chdir(tmp)
    monkeypatch.setenv("PA_MODE", "personal")
    monkeypatch.setenv("PA_DATA_DIR", str(rig.db.parent))
    monkeypatch.setenv("PA_RUN_OWNER", OWNER)
    out = io.StringIO()
    terminal = Terminal(*lines)
    seams = ProgramSeams(
        stdout=out,
        env={"NO_COLOR": "1"},
        read=terminal,
        stdin_tty=lambda: tty,
        history=False,
        clock=rig.w.clock,
    )
    with contextlib.redirect_stdout(out):
        code = main(["skills", *argv], prog="john", seams=seams)
    return Run(code, out.getvalue(), terminal)


def flat(text: str) -> str:
    return " ".join(text.split())


def history_ops(rig: Rig) -> list[str]:
    found = rows(rig.w.store, "SELECT op FROM chat_skill_history ORDER BY seq")
    return [r["op"] for r in found]


def test_john_skills_lists_switches_and_shows_from_the_terminal(
    cli: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    teach(cli)
    listed = john_skills(cli, tmp_path, monkeypatch)
    assert listed.code == 0 and "Written by John AI" in listed.out and "reply-style" in listed.out
    off = john_skills(cli, tmp_path, monkeypatch, "disable", "reply-style")
    assert off.code == 0 and "reply-style is off" in flat(off.out)
    assert disabled(cli)
    shown = john_skills(cli, tmp_path, monkeypatch, "reply-style")
    assert shown.code == 0 and "skill written by John AI" in shown.out and "Off." in shown.out
    on = john_skills(cli, tmp_path, monkeypatch, "enable", "reply-style")
    assert on.code == 0 and not disabled(cli)
    missing = john_skills(cli, tmp_path, monkeypatch, "enable", "nothing-here")
    assert missing.code != 0 and "no skill is called nothing-here" in flat(missing.out)


def test_john_skills_delete_asks_first_and_keeps_the_history(
    cli: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    teach(cli)
    kept = john_skills(cli, tmp_path, monkeypatch, "delete", "reply-style", lines=("n",))
    assert kept.code == 0 and "is kept" in flat(kept.out)
    assert count(cli.w.store, "chat_skills") == 1

    gone = john_skills(cli, tmp_path, monkeypatch, "delete", "reply-style", lines=("y",))
    assert gone.code == 0 and "reply-style is deleted" in flat(gone.out)
    assert count(cli.w.store, "chat_skills") == 0
    assert history_ops(cli) == ["create", "remove"]  # the rows stay


def test_john_skills_delete_with_no_one_to_ask_needs_yes(
    cli: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    teach(cli)
    refused = john_skills(cli, tmp_path, monkeypatch, "delete", "reply-style", tty=False)
    assert refused.code != 0 and "--yes" in flat(refused.out)
    assert count(cli.w.store, "chat_skills") == 1
    done = john_skills(cli, tmp_path, monkeypatch, "delete", "reply-style", "--yes", tty=False)
    assert done.code == 0 and count(cli.w.store, "chat_skills") == 0
    assert history_ops(cli) == ["create", "remove"]
