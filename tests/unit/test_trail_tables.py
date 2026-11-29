"""H4a: the closed code tables of the follow-through trail, pinned to their owners.

Where importing an owner's constant would pull model code into the read path, `pa.obligations.trail`
holds a copy. Each copy is pinned here, so a change in the owner fails a test instead of silently
mislabelling a run, a reminder or a notice. The tables read only code-written values; nothing here
touches a person's words.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime

import pytest

from pa.agents import handoff, planner
from pa.agents.roles import RoleName
from pa.channel import notifications, prepared_notices
from pa.channel.briefing import BRIEFING_TEMPLATE
from pa.channel.commands import TRAIL_REPLY_BUDGET, clean_line
from pa.channel.inbound import MAX_REPLY_CHARS
from pa.channel.new_task_notices import NEW_TASK_TEMPLATE, OVERFLOW_TEMPLATE
from pa.channel.owner_text import LABELS, label
from pa.cli import screens
from pa.core.models import (
    ActionState,
    CapabilityId,
    ClosurePredicate,
    LinkOutcome,
    Obligation,
    ObligationKind,
    ObligationState,
    OwnerInterface,
    ReceiptPhase,
    RunStatus,
    StepOrigin,
    StepState,
    TrustedChannel,
)
from pa.ingest import retraction, triage_prompt
from pa.obligations import reminders, trail
from pa.obligations.service import OWNER_DONE_RECEIPT_PREFIX, SYSTEM_CLOSE_REASONS
from pa.ops import prepare

T0 = datetime(2026, 10, 24, 17, 5, tzinfo=UTC)


def sample_obligation(obligation_id: str, revision: int) -> Obligation:
    from pa.core.models import EvidenceRef

    return Obligation(
        obligation_id=obligation_id,  # pyright: ignore[reportArgumentType] - a string stands in for the ID type
        owner_id="owner_a",  # pyright: ignore[reportArgumentType] - as above
        creation_key="sha256:" + "0" * 64,
        kind=ObligationKind.TRAVEL,
        title="Synthetic task",
        state=ObligationState.ACTIVE,
        due={"uncertain": True, "label": "x"},  # pyright: ignore[reportArgumentType] - validated
        tentative=False,
        evidence=(
            EvidenceRef(
                source_event_id="evt_1",  # pyright: ignore[reportArgumentType] - an ID string
                revision="1",
                provider_id="msg_1",
                span_start=0,
                span_end=5,
                observed_at=T0,
            ),
        ),
        revision=revision,
        closure=ClosurePredicate.OWNER_VERIFIED,
        created_at=T0,
        updated_at=T0,
    )


# --- copies equal their owners ------------------------------------------------------------------


def test_the_copied_run_labels_and_attempt_bounds_equal_their_owners() -> None:
    assert trail.PREPARE_LABEL == prepare.PREPARE_PROMPT_VERSION
    assert trail.PLAN_LABEL == planner.PLAN_PROMPT_VERSION
    assert trail.MAX_PREPARE_ATTEMPTS == prepare.MAX_PREPARE_ATTEMPTS
    assert trail._RETRY_STAGE == prepare._RETRY_STAGE  # pyright: ignore[reportPrivateUsage]
    assert trail._RESEARCH_STAGE == prepare._RESEARCH_STAGE  # pyright: ignore[reportPrivateUsage]
    assert triage_prompt.PROMPT_VERSION.startswith(trail.TRIAGE_LABEL_PREFIX)


@pytest.mark.parametrize("revision", [1, 9, 10, 11, 250])
@pytest.mark.parametrize("attempt", [1, 2, 3, 4])
def test_the_request_key_and_plan_stage_equal_the_owners_spelling(
    revision: int, attempt: int
) -> None:
    obligation = sample_obligation("obl_" + "a1" * 16, revision)
    assert trail.request_key(obligation.obligation_id, revision, attempt) == handoff.request_key(
        obligation, attempt
    )
    assert trail.plan_stage(obligation.obligation_id, revision) == planner.plan_stage(
        obligation.obligation_id, revision
    )


def test_a_long_obligation_id_never_truncates_the_attempt_suffix() -> None:
    long = "obl_" + "z" * 120
    obligation = sample_obligation(long, 7)
    mine = trail.request_key(long, 7, 3)
    assert mine == handoff.request_key(obligation, 3) and mine.endswith("-a3")


def test_the_reminder_prefixes_are_the_owners_and_anything_else_is_derived() -> None:
    assert (
        trail.reminder_kind(f"{reminders.SNOOZE_KEY_PREFIX}obl_x:r1") is trail.ReminderKind.SNOOZE
    )
    assert (
        trail.reminder_kind(f"{reminders.REMIND_KEY_PREFIX}obl_x:r1") is trail.ReminderKind.REMIND
    )
    assert (
        trail.reminder_kind(f"{reminders.FOLLOW_UP_KEY_PREFIX}obl_x:r1")
        is trail.ReminderKind.FOLLOW_UP
    )
    assert trail.reminder_kind("sha256:" + "ab" * 32) is trail.ReminderKind.DERIVED
    assert trail.reminder_kind("remind obl_x") is trail.ReminderKind.DERIVED  # no prefix, no kind


def test_the_gap_roles_are_roles_with_no_run_record_and_run_roles_are_roles() -> None:
    names = {role.value for role in RoleName}
    assert set(trail.GAP_ROLES) <= names
    assert set(trail.RUN_LABEL_ROLES.values()) | {trail.TRIAGE_ROLE} <= names
    assert not set(trail.GAP_ROLES) & (set(trail.RUN_LABEL_ROLES.values()) | {trail.TRIAGE_ROLE})


def test_the_notice_kinds_are_keyed_on_the_templates_their_owners_write() -> None:
    owners = {
        notifications.REMINDER_DIGEST_TEMPLATE: "reminder_digest",
        notifications.FOLLOW_UP_TEMPLATE: "follow_up",
        BRIEFING_TEMPLATE: "briefing",
        prepared_notices.PREPARED_TEMPLATE: "prepared",
        prepared_notices.APPROVAL_TEMPLATE: "approval_request",
        NEW_TASK_TEMPLATE: "new_task",
        OVERFLOW_TEMPLATE: "new_task",
    }
    for template, kind in owners.items():
        assert trail.NOTICE_KINDS[template] == kind
    assert "owner_answer" not in trail.NOTICE_KINDS  # an answer is not a task notice
    assert trail.NOTICE_KINDS.get("custom") is None


def test_the_owner_prefix_and_system_reasons_the_trail_reads_are_the_services() -> None:
    assert OWNER_DONE_RECEIPT_PREFIX == "owner_done:"
    assert trail.RETRACTION_REASON == retraction.RETRACTION_REASON
    assert trail.SYSTEM_CLOSE_REASONS is SYSTEM_CLOSE_REASONS


def test_the_reply_budget_is_the_adapters_and_the_clean_quote_is_the_commands() -> None:
    assert TRAIL_REPLY_BUDGET == MAX_REPLY_CHARS
    samples = [
        "plain words",
        "one\ntwo\r\nthree\tfour",
        "esc\x1b[31m red ‮evil‬ zero​width",
        "  many   spaces  ",
        "x" * 500,
        "café \U0001f600 emoji",
    ]
    for sample in samples:
        assert trail.clean_quote(sample, 200) == clean_line(sample, 200)
        assert trail.clean_quote(sample, 20) == clean_line(sample, 20)


# --- the rules the tables encode ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "window", "expected"),
    [
        ("owner_dismissed", None, trail.Actor.OWNER),
        ("owner_completed", None, trail.Actor.OWNER),
        ("owner_renamed", None, trail.Actor.OWNER),
        ("expired_unanswered", None, trail.Actor.SWEEP),
        ("stale_on_arrival", None, trail.Actor.SWEEP),
        ("receipt_verified", None, trail.Actor.RECEIPT),
        ("created", "win_1", trail.Actor.SOURCE),
        ("source_retracted", None, trail.Actor.SOURCE),
        ("something_new", None, trail.Actor.UNKNOWN),
        ("ownerless", None, trail.Actor.UNKNOWN),  # `owner_` is a prefix with an underscore
    ],
)
def test_the_actor_of_a_revision_comes_from_code_values_only(
    reason: str, window: str | None, expected: trail.Actor
) -> None:
    assert trail.actor_of(reason, window) is expected


@pytest.mark.parametrize(
    ("reason", "window", "expected"),
    [
        ("owner_dismissed", None, trail.ClosureHow.OWNER),
        ("expired_unanswered", None, trail.ClosureHow.SWEEP),
        ("cancelled", "win_2", trail.ClosureHow.SOURCE),
        ("source_retracted", None, trail.ClosureHow.SOURCE),
        ("mystery", None, trail.ClosureHow.UNREADABLE),
    ],
)
def test_a_cancel_is_never_the_owners_unless_the_owners_reason_says_so(
    reason: str, window: str | None, expected: trail.ClosureHow
) -> None:
    assert trail.cancel_how(reason, window) is expected


def test_labels_map_to_roles_and_an_unknown_label_has_none() -> None:
    assert trail.role_of_label("triage-v1.3") == "triage"
    assert trail.role_of_label("triage-v0.1") == "triage"
    assert trail.role_of_label("prepare-v1") == "specialist"
    assert trail.role_of_label("plan-v1") == "planner"
    assert trail.role_of_label("digest-v1") is None
    assert trail.role_of_label("mystery-v1") is None
    assert trail.role_of_label("triage") is None  # the family prefix has a dash


def test_a_hash_is_never_shown_whole() -> None:
    full = "sha256:" + "ab12" * 16
    shown = trail.abbreviate_hash(full)
    assert shown == "sha256:ab12ab12ab12…" and full not in shown
    assert trail.abbreviate_hash("short") == "short…"


def test_only_a_sane_aware_time_is_displayable() -> None:
    assert trail.displayable(T0) and trail.displayable(date(2026, 10, 25))
    assert not trail.displayable(datetime(9999, 12, 31, tzinfo=UTC))
    assert not trail.displayable(datetime(1900, 1, 1, tzinfo=UTC))
    assert not trail.displayable(datetime(2026, 1, 1))  # noqa: DTZ001 - naive on purpose
    assert not trail.displayable(None)


# --- every code value has words in every form ---------------------------------------------------


# A closed task ends on a receipt, by the owner, or unreadably; a cancelled one by the owner, by
# John's sweep, by a message, or unreadably. Together they are every `ClosureHow`.
CLOSED_HOW = {"receipt", "owner", "unreadable"}
CANCELLED_HOW = {"owner", "sweep", "source", "unreadable"}


def label_keys(prefix: str) -> set[str]:
    return {key for key in LABELS["en"] if key.startswith(prefix)}


def test_every_trail_label_exists_in_english_and_portuguese() -> None:
    en, pt = label_keys("tr_"), {k for k in LABELS["pt"] if k.startswith("tr_")}
    assert en == pt and len(en) > 80
    for key in en:
        assert LABELS["en"][key].strip() and LABELS["pt"][key].strip()
    # placeholders agree between the two languages
    for key in en:
        assert set(re.findall(r"\{(\w+)\}", LABELS["en"][key])) == set(
            re.findall(r"\{(\w+)\}", LABELS["pt"][key])
        ), key


@pytest.mark.parametrize("language", ["en", "pt"])
def test_every_enum_the_telegram_form_renders_has_a_label(language: str) -> None:
    needs: list[str] = []
    needs += [f"tr_as_{s.value}" for s in ActionState if s is not ActionState.UNKNOWN]
    needs += [f"tr_d_{h.value}" for h in trail.DecisionHow]
    needs += [f"tr_close_{how}" for how in CLOSED_HOW]
    needs += [f"tr_cancel_{how}" for how in CANCELLED_HOW]
    needs += [f"tr_rs_{s.value}" for s in RunStatus]
    needs += [f"tr_so_{o.value}" for o in StepOrigin]
    needs += [f"s_step_{s.value}" for s in StepState]
    needs += [f"tr_rem_{k.value}" for k in trail.ReminderKind]
    needs += [f"tr_rem_{k.value}" for k in trail.ReminderState]
    needs += [f"tr_act_{c.value}" for c in CapabilityId]
    needs += [f"tr_nk_{k}" for k in set(trail.NOTICE_KINDS.values())]
    needs += [f"tr_link_{o.value}" for o in LinkOutcome]
    needs += [f"tr_ch_{c.value}" for c in TrustedChannel]
    needs += [f"tr_if_{i.value}" for i in OwnerInterface]
    needs += [f"tr_ph_{p.value}" for p in ReceiptPhase]
    needs += [f"tr_gap_{role}" for role in trail.GAP_ROLES]
    needs += [f"tr_by_{a.value}" for a in trail.Actor]
    needs += [f"tr_role_{r}" for r in (*trail.RUN_LABEL_ROLES.values(), trail.TRIAGE_ROLE)]
    needs += ["tr_prep_ready", "tr_prep_invalidated", "tr_unknown", "tr_disp_in_flight"]
    for key in needs:
        assert label(key, language), key


def test_the_unknown_outcome_never_uses_a_word_for_sent_in_either_language() -> None:
    for language, pattern in (("en", r"\bsent\b"), ("pt", r"enviad|envio")):
        assert not re.search(pattern, label("tr_unknown", language), re.IGNORECASE)
        assert not re.search(pattern, label("tr_disp_in_flight", language), re.IGNORECASE) or (
            language == "pt"  # "a enviar" names the act in progress, not a completed send
        )
    assert "not retried" in label("tr_unknown", "en")


def test_the_terminal_tables_cover_every_code_value_they_are_indexed_by() -> None:
    t = screens  # the private tables are the unit under test
    assert {s.value for s in ActionState} == set(t._TRAIL_ACTION_STATES)  # pyright: ignore[reportPrivateUsage]
    assert {s.value for s in RunStatus} == set(t._TRAIL_STATUS)  # pyright: ignore[reportPrivateUsage]
    assert {o.value for o in LinkOutcome} == set(t._TRAIL_LINKS)  # pyright: ignore[reportPrivateUsage]
    assert {a.value for a in trail.Actor} == set(t._TRAIL_ACTORS)  # pyright: ignore[reportPrivateUsage]
    assert {c.value for c in CapabilityId} == set(t._TRAIL_CAPABILITIES)  # pyright: ignore[reportPrivateUsage]
    assert set(trail.NOTICE_KINDS.values()) == set(t._TRAIL_NOTICES)  # pyright: ignore[reportPrivateUsage]
    assert {h.value for h in trail.DecisionHow} == set(t._TRAIL_DECISIONS)  # pyright: ignore[reportPrivateUsage]
    assert {c.value for c in TrustedChannel} == set(t._TRAIL_CHANNELS)  # pyright: ignore[reportPrivateUsage]
    assert {i.value for i in OwnerInterface} == set(t._TRAIL_INTERFACES)  # pyright: ignore[reportPrivateUsage]
    assert {p.value for p in ReceiptPhase} == set(t._TRAIL_PHASES)  # pyright: ignore[reportPrivateUsage]
    assert set(trail.GAP_ROLES) == set(t._TRAIL_GAPS)  # pyright: ignore[reportPrivateUsage]
    assert set(trail.NOT_RECORDED) == set(t._TRAIL_NOT_RECORDED)  # pyright: ignore[reportPrivateUsage]
    assert set(t._TRAIL_CLOSED) == CLOSED_HOW  # pyright: ignore[reportPrivateUsage]
    assert set(t._TRAIL_CANCELLED) == CANCELLED_HOW  # pyright: ignore[reportPrivateUsage]
    assert {h.value for h in trail.ClosureHow} == CLOSED_HOW | CANCELLED_HOW
