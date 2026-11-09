"""D6.9: the briefer template, its role card and the pure parts of the briefing text (AD-32)."""

from __future__ import annotations

from datetime import date

from pa.agents.agent_template import load_template
from pa.agents.roles import BRIEFER, ROLE_CARDS, RoleName
from pa.channel.briefing import (
    BRIEFER_TEMPLATE_FILE,
    MAX_MESSAGE_CHARS,
    BriefingDigest,
    BriefingKind,
    EventLine,
    PendingLine,
    ProblemLine,
    TaskLine,
    clean_message,
    digest_prompt,
    render_digest,
)


def test_the_briefer_card_names_the_templates_content_hash() -> None:
    """Pinned: edit `briefer.agent.md` and this fails until the card carries the new version."""
    template = load_template(BRIEFER_TEMPLATE_FILE)
    assert template.prompt_version == BRIEFER.prompt_version
    assert ROLE_CARDS[RoleName.BRIEFER] is BRIEFER


def test_the_briefer_is_tool_free_thinking_off_and_one_call() -> None:
    template = load_template(BRIEFER_TEMPLATE_FILE)
    assert (template.name, template.role, template.tools) == ("briefer", "briefer", ())
    assert BRIEFER.tool_calls_limit == 0 and BRIEFER.request_limit == 1
    assert BRIEFER.thinking is False
    assert BRIEFER.settings(timeout_s=30).get("thinking") is False


def _digest(**changes: object) -> BriefingDigest:
    base: dict[str, object] = {
        "kind": BriefingKind.DAILY,
        "day": date(2026, 10, 26),
        "events": (EventLine("09:00-10:00", "Synthetic standup"),),
        "due": (TaskLine("obl_1", "bill", "Pay the synthetic invoice", "2026-10-26"),),
        "overdue": (TaskLine("obl_2", "other", "Old task", "2026-10-20"),),
        "pending": (PendingLine("proposal", "obl_3", "Maybe a trip", 1),),
        "problems": (ProblemLine("gmail", "sync failing (rate_limited x3)"),),
    }
    base.update(changes)
    return BriefingDigest(**base)  # pyright: ignore[reportArgumentType] - built from the dict above


def test_the_prompt_and_the_code_list_hold_every_section_in_order() -> None:
    text = render_digest(_digest()).text
    order = [text.index(h) for h in ("Calendar", "Due today", "Overdue", "Waiting for you")]
    assert order == sorted(order)
    assert text.index("Sources") > order[-1]
    assert "09:00\u201310:00 Synthetic standup" in text
    assert "\U0001f9fe Pay the synthetic invoice \u00b7 2026-10-26 \u00b7 #1" in text
    assert "\U0001f449 Maybe a trip \u00b7 #3" in text
    assert "gmail: sync failing (rate_limited x3)" in text
    # The model still reads the plain sections; only the owner's fallback is styled.
    assert "Due today:" in digest_prompt(_digest())


def test_a_digest_with_nothing_in_it_is_empty_and_a_full_one_is_not() -> None:
    assert BriefingDigest(BriefingKind.DAILY, date(2026, 10, 26)).is_empty
    assert not _digest().is_empty
    assert not BriefingDigest(
        BriefingKind.DAILY, date(2026, 10, 26), problems=(ProblemLine("x", "paused"),)
    ).is_empty


def test_the_weekly_headings_say_this_week() -> None:
    text = digest_prompt(_digest(kind=BriefingKind.WEEKLY))
    assert "Due this week:" in text and "Due today:" not in text


def test_the_code_list_is_capped_not_dropped() -> None:
    many = tuple(TaskLine(f"obl_{n}", "other", "T" * 80, "2026-10-26") for n in range(12))
    text = render_digest(_digest(due=many, overdue=many))
    assert len(text.text) <= MAX_MESSAGE_CHARS
    assert text.text.startswith("\U0001f4c5 Daily briefing \u00b7 2026-10-26")
    assert all(span.end <= len(text.text) for span in text.spans)


def test_model_text_keeps_newlines_and_loses_hidden_characters() -> None:
    assert clean_message("Good morning‮\n\n- one​\r\n- two  ") == "Good morning\n\n- one\n- two"


def test_an_idle_briefing_step_sleeps_to_the_next_window_not_a_minute() -> None:
    from datetime import UTC, datetime, time

    from pa.channel.briefing import seconds_until_window
    from pa.channel.quiet_hours import QuietHours

    quiet = QuietHours(time(22, 0), time(8, 0))
    # 12:00 Brussels (11:00 UTC) on a Monday: the next daily window is 20 hours away -> the cap.
    noon = datetime(2026, 10, 26, 11, 0, tzinfo=UTC)
    assert seconds_until_window(noon, quiet=quiet, daily=True, weekly=False, cap_s=900) == 900
    # Five minutes before 08:00 Brussels: it wakes exactly at the window start.
    near = datetime(2026, 10, 26, 6, 55, tzinfo=UTC)
    assert seconds_until_window(near, quiet=quiet, daily=True, weekly=False, cap_s=900) == 300
    # Sunday 17:50 Brussels: the weekly review at 18:00 is next.
    sunday = datetime(2026, 11, 1, 16, 50, tzinfo=UTC)
    assert seconds_until_window(sunday, quiet=None, daily=False, weekly=True, cap_s=900) == 600


# --- D11.10: the model is given handles and its message is grounded on them --------------------

LONG_ONE = "obl_859af54122b84437ae1ba0872ae7dbbd"
LONG_TWO = "obl_0123456789abcdef0123456789abcdef"
ACTION = "act_5d19e0aaaaaaaaaaaaaaaaaaaaaaaaaa"


def _long_digest() -> BriefingDigest:
    return BriefingDigest(
        kind=BriefingKind.DAILY,
        day=date(2026, 10, 26),
        due=(TaskLine(LONG_ONE, "bill", "Pay the synthetic invoice", "2026-10-26"),),
        pending=(
            PendingLine("proposal", LONG_TWO, "Maybe a trip", 1),
            PendingLine("approval", ACTION, "Move the dinner", None),
        ),
    )


def test_the_model_is_given_handles_for_tasks_and_whole_action_ids_for_approvals() -> None:
    prompt = digest_prompt(_long_digest())

    assert "#859af5 [bill]" in prompt and "proposal #012345:" in prompt
    assert f"approval {ACTION}:" in prompt  # an approval binds to the whole ID
    assert LONG_ONE not in prompt and LONG_TWO not in prompt


def test_a_message_that_repeats_the_handles_is_grounded_and_an_invented_one_is_not() -> None:
    from pa.channel.briefing import _grounded, foreign_content  # pyright: ignore[reportPrivateUsage]

    digest = _long_digest()
    prompt = digest_prompt(digest)
    good = f"Pay it today (#859af5). Maybe a trip (#012345). Move the dinner: {ACTION}."

    assert _grounded(good, digest) and not foreign_content(good, prompt)
    # a handle the digest does not hold is foreign, and so is a full task ID
    assert foreign_content(good + " Also #deadbe.", prompt)
    assert foreign_content(good + f" {LONG_ONE}", prompt)
    # leaving a task's handle out is not grounded
    assert not _grounded(f"Maybe a trip (#012345). {ACTION}", digest)
