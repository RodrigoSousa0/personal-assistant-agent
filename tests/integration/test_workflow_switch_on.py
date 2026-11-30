"""D7 (AD-33 part 2): a tested workflow asks the owner once, with one tap, to switch it on.

A learned procedure whose checks passed is offered in one code-written notice with Switch on and
Not now buttons. The tap goes through the real Telegram tap handler; the registry, the stored
reports and the activation audit are the real ones. Synthetic data only; no model.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from pa.actions.notice_buttons import ButtonKind, NoticeButton
from pa.actions.proposals import SOURCE_REQUEST_TTL, ActionService
from pa.channel.skill_confirm import SkillUndos
from pa.channel.telegram import BUTTON_LABELS
from pa.channel.workflow_switch import (
    WF_NO_PREFIX,
    WF_ON_PREFIX,
    WorkflowOffer,
    WorkflowSwitchOns,
    offer_pending,
)
from pa.core.ids import ConnectionId
from pa.core.models import (
    CapabilityId,
    Connection,
    ConnectionState,
    SkillVersion,
    SkillVersionState,
)
from pa.db.store import open_store
from pa.ops.runtime import database_path
from pa.skills.listing import SkillListing
from pa.skills.registry import LearningMode, SkillRegistry
from pa.web.confirm import Binding
from tests.integration.chat_support import Script
from tests.integration.d6_support import OWNER
from tests.integration.skill_support import NOW, World, fixture_ctx
from tests.integration.tap_support import FIRST_MESSAGE_ID, USER_ID, TapRig, build_tap_rig
from tests.integration.telegram_support import user
from tests.integration.test_ask_john import (
    OWNER as E2E,
)
from tests.integration.test_ask_john import (
    Prepared,
    prepared,  # noqa: F401  (a fixture)
    running,
    say_and_wait,
    settle,
)
from tests.integration.test_chat_compose import chat_world
from tests.integration.test_chat_confirmations import keyboard

pytestmark = pytest.mark.anyio

NAME = "weekend-trip-prep"
STEPS = ("Read the dates and the airport", "Propose two flight options")
BODY = (
    "# Prepare a trip\n\nSteps:\n" + "".join(f"- {s}\n" for s in STEPS) + "\nStop when:\n- Done\n"
)
CHANGES = (CapabilityId.CALENDAR_CREATE_EVENT,)


@pytest.fixture
def taps(tmp_path: Path) -> Iterator[TapRig]:
    built = build_tap_rig(tmp_path, skills=True)
    yield built
    assert built.fake.violations == []
    built.close()


class Lab:
    """Versions of one procedure in the tap rig's own store."""

    def __init__(self, taps: TapRig) -> None:
        self.taps = taps
        self.sw = World(taps.w.store, taps.w.clock)
        taps.w.store.connections.register_connection(
            fixture_ctx(OWNER),
            Connection(
                connection_id=ConnectionId(f"conn_{OWNER}"),
                owner_id=OWNER,
                provider="synthetic",
                provider_principal="synthetic",
                state=ConnectionState.ACTIVE,
                generation=1,
            ),
            NOW,
        )
        self.sw.enable(OWNER)
        self.registry = SkillRegistry(taps.w.store, taps.w.clock)
        self.ctx = taps.ctx
        assert taps.skills is not None
        self.book: WorkflowSwitchOns = taps.skills.workflows

    def version(
        self,
        number: str = "1",
        *,
        passed: bool | None = True,
        capabilities: tuple[CapabilityId, ...] = CHANGES,
        body: str = BODY,
    ) -> SkillVersion:
        stored = self.sw.add_version(
            OWNER, name=NAME, version=number, body=body, capabilities=capabilities
        )
        if passed is not None:
            self.sw.validate(OWNER, stored, passed=passed)
        return stored

    def offer(self, book: WorkflowSwitchOns | None = None) -> int:
        return offer_pending(
            self.ctx,
            self.taps.w.store,
            self.taps.adapter,
            self.taps.w.clock,
            book if book is not None else self.book,
        )

    def active(self) -> str | None:
        return self.registry.active_version(self.ctx, NAME)


@pytest.fixture
def lab(taps: TapRig) -> Lab:
    return Lab(taps)


def on_and_no(taps: TapRig, index: int = 0) -> tuple[str, str]:
    found: list[NoticeButton] = taps.ordered_buttons(FIRST_MESSAGE_ID + index)
    shown = {b.kind: b.token_id for b in found}
    return shown[ButtonKind.WF_ON], shown[ButtonKind.WF_NO]


def texts(taps: TapRig) -> list[str]:
    return [str(m["text"]) for m in taps.fake.sent]


# --- the notice ---------------------------------------------------------------------------------


def test_a_workflow_that_passed_its_checks_is_offered_once_with_its_steps(
    taps: TapRig, lab: Lab
) -> None:
    lab.version()
    assert lab.offer() == 1
    (text,) = texts(taps)
    assert text.startswith(f"⚙️ I learned a procedure: {NAME} v1 (changes) — ")
    assert all(step in text for step in STEPS)
    on, no = on_and_no(taps)
    assert on.startswith(WF_ON_PREFIX) and no.startswith(WF_NO_PREFIX)
    keys = taps.fake.sent[0]["reply_markup"]["inline_keyboard"][0]
    assert [k["text"] for k in keys] == [
        BUTTON_LABELS[ButtonKind.WF_ON],
        BUTTON_LABELS[ButtonKind.WF_NO],
    ]
    assert lab.active() is None  # telling the owner switches nothing on
    assert lab.offer() == 0 and len(texts(taps)) == 1  # a second look sends nothing


def test_a_read_only_workflow_says_reads(taps: TapRig, lab: Lab) -> None:
    lab.version(capabilities=())
    assert lab.offer() == 1
    assert "v1 (reads)" in texts(taps)[0]


def test_steps_that_fit_get_a_button_and_steps_over_the_cap_get_none(
    taps: TapRig, lab: Lab
) -> None:
    from pa.channel.workflow_switch import MAX_NOTICE_CHARS, compose_notice

    def body(lines: int) -> str:
        return "# Goal\n\nSteps:\n" + "".join(
            f"- step {i} " + "x" * 80 + "\n" for i in range(lines)
        )

    probe = lab.version("9", passed=None)  # a candidate: stored, never offered, only rendered
    fits = 1  # the largest body whose every step is shown, found by rendering, not guessed
    while compose_notice(probe.model_copy(update={"body": body(fits + 1)}))[1]:
        fits += 1
    shown, complete = compose_notice(probe.model_copy(update={"body": body(fits)}))
    assert complete and len(shown.text) <= MAX_NOTICE_CHARS
    lab.version("1", body=body(fits))
    assert lab.offer() == 1
    assert taps.fake.sent[-1].get("reply_markup")  # at the cap: a button
    lab.version("2", body=body(fits + 1))
    assert lab.offer() == 1
    last = taps.fake.sent[-1]
    assert not last.get("reply_markup")  # over the cap: no button
    assert f"/skills {NAME}" in str(last["text"]) and "Too long" in str(last["text"])


def test_a_notice_that_cannot_be_rendered_does_not_block_the_next_offer(
    taps: TapRig, lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pa.channel.workflow_switch as module

    lab.version("1")
    real = module.compose_notice
    calls = {"n": 0}

    def flaky(version: SkillVersion, language: str | None = None):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if version.manifest.version == "1":
            raise ValueError("synthetic")
        return real(version, language)

    monkeypatch.setattr(module, "compose_notice", flaky)
    assert lab.offer() == 0
    lab.version("2")
    assert lab.offer() == 1  # the failure of one version did not stop the next


def test_a_drafted_line_is_a_code_span(taps: TapRig, lab: Lab) -> None:
    lab.version(body="# Goal\n\nSteps:\n- Visit example.com and ping @someone\n")
    assert lab.offer() == 1
    entities = taps.fake.sent[0].get("entities") or []
    assert any(e["type"] == "code" for e in entities)


def test_a_long_workflow_is_cut_to_fit_one_notice(taps: TapRig, lab: Lab) -> None:
    long_body = "# Goal\n\nSteps:\n" + "".join(f"- step {i} " + "x" * 80 + "\n" for i in range(60))
    lab.version(body=long_body)
    assert lab.offer() == 1
    text = texts(taps)[0]
    assert len(text) <= 1900 and "step 0" in text and "step 59" not in text


def test_a_failed_report_a_missing_report_or_a_suspended_version_gets_no_notice(
    taps: TapRig, lab: Lab
) -> None:
    lab.version("1", passed=False)
    lab.version("2", passed=None)
    assert lab.offer() == 0
    lab.version("3")
    with taps.w.store.writer.transaction() as conn:
        conn.execute(
            "UPDATE skill_versions SET state = ? WHERE version = ?",
            (SkillVersionState.SUSPENDED.value, "3"),
        )
    assert lab.offer() == 0 and texts(taps) == []


def test_a_workflow_that_is_already_on_is_not_offered(taps: TapRig, lab: Lab) -> None:
    lab.version()
    SkillListing(taps.w.store, taps.w.clock).switch(lab.ctx, NAME, on=True)
    assert lab.active() == "1"
    assert lab.offer() == 0 and texts(taps) == []


def test_learning_paused_means_no_offer(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.sw.enable(OWNER, LearningMode.PAUSED)
    assert lab.offer() == 0 and texts(taps) == []


# --- Switch on ----------------------------------------------------------------------------------


def test_switch_on_activates_exactly_that_version_with_the_owners_consent(
    taps: TapRig, lab: Lab
) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    taps.tap(on)
    taps.poll()
    assert lab.active() == "1"
    # An effect-bearing version activates only with the sealed consent, so this proves it.
    (receipt,) = lab.registry.audit(lab.ctx)
    assert (receipt.name, receipt.version, receipt.previous_version) == (NAME, "1", None)
    assert any(f"{NAME} v1" in t and t.startswith("✅") for t in texts(taps)[1:])


def test_the_notice_holds_no_code_once_it_ends(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, no = on_and_no(taps)
    code = on[len(WF_ON_PREFIX) :]
    assert code == no[len(WF_NO_PREFIX) :]
    taps.tap(on)
    taps.poll()
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?", (f"%{code}%",)
        ).fetchall()
    assert left == []


def test_an_unanswered_notice_is_redacted_when_the_codes_expire(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    taps.w.clock.advance(SOURCE_REQUEST_TTL + timedelta(minutes=1))
    ActionService(taps.w.store).redact_ended_confirmation_notices(taps.ctx, taps.w.clock.now())
    with taps.w.store.db.reader() as conn:
        left = conn.execute(
            "SELECT 1 FROM actions WHERE payload_json LIKE ?",
            (f"%{on[len(WF_ON_PREFIX) :]}%",),
        ).fetchall()
    assert left == []


def test_a_replayed_tap_does_nothing(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    taps.tap(on)
    taps.poll()
    before = len(texts(taps))
    lab.registry.disable(
        lab.ctx,
        NAME,
        expected_catalog_revision=lab.registry.catalog_revision(lab.ctx),
        reason="the owner turned this skill off",
    )
    taps.tap(on)
    taps.poll()
    assert lab.active() is None and len(texts(taps)) == before


def test_an_expired_tap_does_nothing(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    taps.w.clock.advance(timedelta(minutes=11))
    taps.tap(on)
    taps.poll()
    assert lab.active() is None


def test_a_tap_from_another_person_or_chat_does_nothing(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    taps.tap(on, sender=user(777))
    taps.tap(on, chat_id=777)
    taps.poll()
    assert lab.active() is None
    taps.tap(on)  # the owner's own tap still works: the foreign ones spent nothing
    taps.poll()
    assert lab.active() == "1"


def test_another_chat_owner_or_channel_cannot_redeem_the_code(taps: TapRig, lab: Lab) -> None:
    lab.version()
    lab.offer()
    on, _ = on_and_no(taps)
    code = on[len(WF_ON_PREFIX) :]
    for binding in (
        Binding(str(OWNER), "telegram", "999"),
        Binding("owner_b", "telegram", str(USER_ID)),
        Binding(str(OWNER), "whatsapp", str(USER_ID)),
    ):
        assert not lab.book.switch_on(lab.ctx, taps.w.store, binding, code).switched
    assert lab.active() is None


def test_a_newer_version_validated_after_the_notice_is_not_switched_on_under_it(
    taps: TapRig, lab: Lab
) -> None:
    lab.version("1")
    lab.offer()
    on, _ = on_and_no(taps)
    lab.version("2")
    taps.tap(on)
    taps.poll()
    assert lab.active() is None
    assert not any(t.startswith("✅") for t in texts(taps)[1:])


def test_a_hash_that_is_not_the_stored_one_is_refused(taps: TapRig, lab: Lab) -> None:
    lab.version("1")
    binding = Binding(str(OWNER), "telegram", str(USER_ID))
    code = lab.book.offer(binding, WorkflowOffer(NAME, "1", "0" * 64))
    assert not lab.book.switch_on(lab.ctx, taps.w.store, binding, code).switched
    assert lab.active() is None


def test_a_version_that_lost_its_passed_report_is_refused(taps: TapRig, lab: Lab) -> None:
    stored = lab.version("1")
    binding = Binding(str(OWNER), "telegram", str(USER_ID))
    code = lab.book.offer(binding, WorkflowOffer(NAME, "1", stored.content_hash))
    with taps.w.store.writer.transaction() as conn:
        conn.execute("UPDATE skill_validation_reports SET passed = 0")
    assert not lab.book.switch_on(lab.ctx, taps.w.store, binding, code).switched
    assert lab.active() is None


def test_a_worker_context_cannot_switch_a_workflow_on(taps: TapRig, lab: Lab) -> None:
    from pa.core.models import RuntimeMode, TrustedChannel, issue_trusted_context

    stored = lab.version("1")
    binding = Binding(str(OWNER), "telegram", str(USER_ID))
    code = lab.book.offer(binding, WorkflowOffer(NAME, "1", stored.content_hash))
    worker = issue_trusted_context(OWNER, TrustedChannel.WORKER, RuntimeMode.FIXTURE)
    assert not lab.book.switch_on(worker, taps.w.store, binding, code).switched
    assert lab.active() is None


# --- Not now ------------------------------------------------------------------------------------


def test_not_now_switches_nothing_on_and_the_version_is_not_offered_again(
    taps: TapRig, lab: Lab
) -> None:
    lab.version()
    lab.offer()
    _, no = on_and_no(taps)
    taps.tap(no)
    taps.poll()
    assert lab.active() is None and lab.registry.audit(lab.ctx) == ()
    assert lab.offer() == 0
    # Not even after a restart (a new book): the stored notice is what remembers.
    assert lab.offer(WorkflowSwitchOns(taps.w.clock)) == 0
    assert len([t for t in texts(taps) if "I learned a procedure" in t]) == 1


def test_not_now_does_not_stop_a_later_version_being_offered(taps: TapRig, lab: Lab) -> None:
    lab.version("1")
    lab.offer()
    _, no = on_and_no(taps)
    taps.tap(no)
    taps.poll()
    lab.version("2")
    assert lab.offer() == 1
    assert f"{NAME} v2" in texts(taps)[-1]


# --- the whole supervisor -----------------------------------------------------------------------


async def test_the_supervisor_offers_a_tested_workflow_in_idle_time_once_and_switches_nothing_on(
    prepared: Prepared,  # noqa: F811
) -> None:
    mixed = Script(("Noted.",))
    world = chat_world(prepared, mixed)  # type: ignore[arg-type]  # duck-typed: has `.model`
    ask = world.parts.ask
    assert ask is not None

    def with_offers(store):  # type: ignore[no-untyped-def]
        deps = ask(store)
        return None if deps is None else replace(deps, skill_undos=SkillUndos(world.vt.clock))

    world.parts.ask = with_offers
    with open_store(database_path(world.settings)) as seed:
        sw = World(seed, world.vt.clock)
        sw.add_owner(E2E)
        sw.enable(E2E)
        stored = sw.add_version(E2E, name=NAME, body=BODY, capabilities=CHANGES)
        sw.validate(E2E, stored)
    async with running(world.supervisor):
        await say_and_wait(world, "hello")
        await settle(world, lambda: any("I learned a procedure" in r for r in world.replies()))
        await settle(world, lambda: False, seconds=1200)  # more looks: still one notice
    notices = [r for r in world.replies() if "I learned a procedure" in r]
    assert len(notices) == 1 and f"{NAME} v1 (changes)" in notices[0]
    index = next(
        i for i, m in enumerate(world.fake.sent) if "I learned a procedure" in str(m["text"])
    )
    assert [b["text"] for b in keyboard(world, index)] == [
        BUTTON_LABELS[ButtonKind.WF_ON],
        BUTTON_LABELS[ButtonKind.WF_NO],
    ]
    assert world.query("SELECT 1 FROM skill_pointers WHERE active_version IS NOT NULL") == []
    await world.close()


async def test_without_the_switch_the_supervisor_offers_nothing(
    prepared: Prepared,  # noqa: F811
) -> None:
    world = chat_world(prepared, Script(("Noted.",)))  # type: ignore[arg-type]
    with open_store(database_path(world.settings)) as seed:
        sw = World(seed, world.vt.clock)
        sw.add_owner(E2E)
        sw.enable(E2E)
        sw.validate(E2E, sw.add_version(E2E, name=NAME, body=BODY))
    async with running(world.supervisor):
        await settle(world, lambda: False, seconds=1200)
    assert not any("I learned a procedure" in r for r in world.replies())
    await world.close()
