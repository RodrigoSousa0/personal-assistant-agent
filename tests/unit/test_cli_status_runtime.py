"""D3.20a (S3, B3): `john status` shows what the supervisor reports, not only what the database
holds. A failing component, a source that was not built, a stale poll and any failing owner
channel line each draw an ATTENTION row with a `john` command. Inputs are built by hand."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from tests.cli_support import NOW, USER, healthy_inputs, problem_inputs

from pa.channel.telegram import TelegramFiles
from pa.cli.render import Marker, fmt_when
from pa.cli.views import (
    SourceInfo,
    StatusInputs,
    TelegramInfo,
    VRow,
    build_status_view,
    gather_telegram_info,
    status_to_json,
)
from pa.ops.run_status import RuntimeView
from pa.ops.setup_steps import RETRIES_ON_ITS_OWN

RUNNING = RuntimeView(True, "running", NOW - timedelta(seconds=12), ())


def with_lines(*lines: str, base: StatusInputs | None = None) -> StatusInputs:
    inputs = base or healthy_inputs()
    return replace(inputs, runtime=replace(RUNNING, lines=lines))


def rows_of(inputs: StatusInputs) -> list[VRow]:
    return [row for _, group in build_status_view(inputs).blocks for row in group]


def problems_of(inputs: StatusInputs) -> list[VRow]:
    return [row for row in rows_of(inputs) if row.is_problem]


# --- S3: runtime lines ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "label", "fix"),
    [
        ("triage: failing (model unavailable x3, last ok 4 min ago)", "Reading new messages", None),
        ("ask: failing (RuntimeError x2, never ok)", "Answering questions", None),
        ("outbox: failing (reminder delivery failed x1, never ok)", "Sending reminders", None),
        ("backup: failing (OSError x1, never ok)", "Backups", None),
        ("prune: failing (OperationalError x1, never ok)", "Clean-up", None),
        ("sync: failing (OperationalError x1, never ok)", "Finding sources", None),
        ("sync:gmail:1: failing (permission_denied x2, never ok)", "Gmail", None),
    ],
)
def test_a_failing_component_is_an_attention_row_with_a_command(
    line: str, label: str, fix: str | None
) -> None:
    found = [r for r in problems_of(with_lines(line)) if r.label == label]
    assert len(found) == 1, line
    row = found[0]
    assert row.marker is Marker.ATTENTION and row.fix and row.fix[0].startswith("`john ")
    assert "failing" in row.detail
    detail = line.split("(", 1)[1].split(" x", 1)[0]
    assert detail in row.detail  # what the supervisor said, still content-free
    assert build_status_view(with_lines(line)).verdict == "attention"


def test_a_source_the_supervisor_could_not_build_is_an_attention_row() -> None:
    line = "sync:gmail:1: not ready: no adapter for gmail yet (consent, chats, bridge)"
    (row,) = [r for r in problems_of(with_lines(line)) if r.label == "Gmail"]
    assert row.marker is Marker.ATTENTION and "not set up" in row.detail
    assert row.fix == ("`john onboard google`",)
    whatsapp = "sync:whatsapp:1: not ready: no adapter for whatsapp yet (consent, chats, bridge)"
    (other,) = [r for r in problems_of(with_lines(whatsapp)) if r.label == "WhatsApp"]
    assert other.fix and other.fix[0].startswith("`john ")


def test_two_demo_chats_the_supervisor_could_not_build_are_numbered_apart() -> None:
    """Two chat sources read `Demo chat 1` and `Demo chat 2` in Runtime, as in Sources, so the
    owner can tell which one a row means (fresh-install finding: two rows read `Demo chat`)."""
    lines = (
        "sync:chat_fixture:1: not ready: no adapter for chat_fixture yet (consent, chats, bridge)",
        "sync:chat_fixture:2: not ready: no adapter for chat_fixture yet (consent, chats, bridge)",
        "sync:gmail:3: not ready: no adapter for gmail yet (consent, chats, bridge)",
    )
    labels = [r.label for r in problems_of(with_lines(*lines)) if r.area == "runtime"]
    assert "Demo chat 1" in labels and "Demo chat 2" in labels and "Gmail" in labels
    assert "Demo chat" not in labels


def test_a_credential_that_is_another_account_is_a_not_ready_row() -> None:
    line = "sync:gmail:1: not ready: the stored credential is not this connection's account"
    (row,) = [r for r in problems_of(with_lines(line)) if r.label == "Gmail"]
    assert "another account" in row.detail and row.fix == ("`john onboard google`",)


def test_quiet_and_unrelated_lines_draw_no_row() -> None:
    quiet = with_lines(
        "triage: not configured",
        "owner_alias: owner alias not confirmed",
        "index_missing_personal: degraded, lexical only: no embedding model; 3 chunks lack vectors",
        "calendar: changes are off; run john google consent",
        "prepare: waiting for the owner channel",
        "notices: paused: the instance is in recovery",
    )
    assert problems_of(quiet) == []
    assert build_status_view(quiet).verdict != "attention"


def test_a_failing_sync_line_does_not_repeat_a_source_row_that_already_says_so() -> None:
    failing = SourceInfo(
        "con_gmail",
        "gmail",
        "active",
        NOW - timedelta(minutes=2),
        sync_failures=3,
        last_failure="permission_denied",
    )
    base = replace(healthy_inputs(), sources=(failing,))
    inputs = with_lines("sync:gmail:1: failing (permission_denied x3, never ok)", base=base)
    gmail = [r for r in rows_of(inputs) if "Gmail" in r.label]
    assert len(gmail) == 1  # the Sources row only


def test_runtime_lines_of_a_stopped_supervisor_are_not_shown() -> None:
    """The reader empties `lines` unless the lock is held, so a stale file adds no rows."""
    inputs = replace(
        healthy_inputs(), runtime=RuntimeView(False, "stopped", NOW - timedelta(hours=1), ())
    )
    assert [r.label for r in problems_of(inputs)] == ["John AI"]


def test_status_json_lists_the_new_rows_by_area_and_code() -> None:
    data = status_to_json(
        build_status_view(with_lines("triage: failing (model unavailable x2, never ok)"))
    )
    codes = {(p["area"], p["code"]) for p in data["problems"]}  # type: ignore[index, union-attr]
    assert ("runtime", "component_failing") in codes


# --- S3: a source that stopped publishing ---------------------------------------------------------


def source(minutes_ago: float, interval_s: int | None = 300, **kw: object) -> SourceInfo:
    return SourceInfo(
        "con_gmail",
        "gmail",
        "active",
        NOW - timedelta(minutes=minutes_ago),
        interval_s=interval_s,
        **kw,  # type: ignore[arg-type]
    )


def gmail_row(inputs: StatusInputs) -> VRow:
    return next(r for r in rows_of(inputs) if r.label == "Gmail")


def test_a_source_older_than_three_intervals_is_attention_while_john_run_is_up() -> None:
    stale = replace(healthy_inputs(), sources=(source(20),))  # 5 min interval: 15 min allowed
    row = gmail_row(stale)
    assert row.marker is Marker.ATTENTION and "last read 20 min ago" in row.detail
    assert row.fix and row.fix[0].startswith("`john ")
    assert row.code == "stale"


def test_a_source_inside_three_intervals_stays_green() -> None:
    fresh = replace(healthy_inputs(), sources=(source(14),))
    assert gmail_row(fresh).marker is Marker.DONE


def test_staleness_needs_a_running_supervisor_and_a_known_interval() -> None:
    stopped = replace(
        healthy_inputs(),
        runtime=RuntimeView(False, "stopped", NOW, ()),
        sources=(source(120),),
    )
    assert gmail_row(stopped).marker is Marker.DONE  # the Runtime row already says it
    unknown = replace(healthy_inputs(), sources=(source(120, interval_s=None),))
    assert gmail_row(unknown).marker is Marker.DONE


def test_a_failure_row_wins_over_the_stale_row() -> None:
    both = replace(
        healthy_inputs(),
        sources=(source(120, sync_failures=2, last_failure="source_unavailable"),),
    )
    assert gmail_row(both).code == "source_unavailable"


# --- B3: the Telegram row -------------------------------------------------------------------------


def telegram_row(inputs: StatusInputs) -> VRow:
    return next(r for _, g in build_status_view(inputs).blocks for r in g if r.area == "telegram")


def test_a_stale_last_poll_is_attention_while_john_run_is_up() -> None:
    info = TelegramInfo(True, "john_example_bot", USER, last_poll_at=NOW - timedelta(minutes=4))
    row = telegram_row(replace(healthy_inputs(), telegram=info))
    assert row.marker is Marker.ATTENTION and row.code == "poll_stale"
    assert "last poll 4 min ago" in row.detail
    assert row.fix == ("`john telegram status`",)


def test_a_recent_poll_and_a_stopped_supervisor_keep_the_row_green() -> None:
    recent = TelegramInfo(True, "john_example_bot", USER, last_poll_at=NOW - timedelta(minutes=2))
    assert telegram_row(replace(healthy_inputs(), telegram=recent)).marker is Marker.DONE
    old = TelegramInfo(True, "john_example_bot", USER, last_poll_at=NOW - timedelta(minutes=14))
    assert telegram_row(problem_inputs()).marker is Marker.DONE
    assert telegram_row(replace(healthy_inputs(), telegram=old)).marker is Marker.ATTENTION


def test_a_never_polled_bot_under_a_running_supervisor_is_attention() -> None:
    info = TelegramInfo(True, "john_example_bot", USER, last_poll_at=None)
    row = telegram_row(replace(healthy_inputs(), telegram=info))
    assert row.marker is Marker.ATTENTION and "has not polled" in row.detail


def test_any_failing_owner_channel_line_is_shown_with_its_detail() -> None:
    info = TelegramInfo(
        True,
        "john_example_bot",
        USER,
        last_poll_at=NOW - timedelta(seconds=3),
        channel_problem="permission_denied",
    )
    row = telegram_row(replace(healthy_inputs(), telegram=info))
    assert row.marker is Marker.ATTENTION and row.code == "channel_failing"
    assert "permission_denied" in row.detail
    assert row.fix == ("`john telegram status`",)


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("owner_channel: failing (permission_denied x1, never ok)", "permission_denied"),
        (
            "owner_channel: failing (source_unavailable: telegram getUpdates request failed"
            " (ConnectTimeout) x3, last ok 2 min ago)",
            "source_unavailable: telegram getUpdates request failed (ConnectTimeout)",
        ),
        ("owner_channel: failing (RuntimeError x2, never ok)", "RuntimeError"),
    ],
)
def test_the_reader_keeps_the_detail_of_every_failing_channel_line(
    tmp_path: Path, line: str, problem: str
) -> None:
    info = gather_telegram_info(tmp_path, None, (line,))
    assert info.channel_problem == problem
    assert not info.token_rejected and not info.conflict


def test_the_reader_still_tells_a_rejected_token_and_a_conflict_apart(tmp_path: Path) -> None:
    rejected = gather_telegram_info(
        tmp_path,
        None,
        (
            "owner_channel: failing (stopped: permission_denied: telegram rejected the bot token"
            " (getUpdates) x1, never ok)",
        ),
    )
    assert rejected.token_rejected and rejected.channel_problem is None
    conflict = gather_telegram_info(
        tmp_path,
        None,
        ("owner_channel: failing (409 conflict: a webhook or another poller x2, never ok)",),
    )
    assert conflict.conflict and conflict.channel_problem is None


def test_a_healthy_or_noted_channel_line_is_no_problem(tmp_path: Path) -> None:
    for line in ("owner_channel: not configured", "owner_channel: not paired"):
        assert gather_telegram_info(tmp_path, None, (line,)).channel_problem is None


def test_the_last_poll_time_comes_from_the_file(tmp_path: Path) -> None:
    TelegramFiles(tmp_path).write_last_poll(NOW - timedelta(minutes=5))
    assert gather_telegram_info(tmp_path, None, ()).last_poll_at == NOW - timedelta(minutes=5)


def test_gathered_sources_carry_the_interval_the_supervisor_reads_them_at(tmp_path: Path) -> None:
    from pa.cli.views import gather_status_inputs
    from pa.core.ids import ConnectionId, OwnerId
    from pa.core.models import (
        Connection,
        ConnectionState,
        RuntimeMode,
        TrustedChannel,
        issue_trusted_context,
    )
    from pa.db.store import open_store
    from pa.ops.config import Settings

    owner = OwnerId("owner_demo")
    ctx = issue_trusted_context(owner, TrustedChannel.CLI, RuntimeMode.FIXTURE)
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue] - a runtime-only pydantic-settings argument
        data_dir=tmp_path,
        mode=RuntimeMode.FIXTURE,
        run_gmail_interval_s=120,
    )
    with open_store(tmp_path / "pa.db") as store:
        for connection_id, provider in (("con_g", "gmail"), ("con_c", "google_calendar")):
            store.connections.register_connection(
                ctx,
                Connection(
                    connection_id=ConnectionId(connection_id),
                    owner_id=owner,
                    provider=provider,
                    provider_principal="principal_synthetic",
                    state=ConnectionState.ACTIVE,
                    generation=1,
                ),
                NOW,
            )
        inputs = gather_status_inputs(
            settings,
            store,
            ctx,
            NOW,
            tmp_path / "pa.db",
            RUNNING,
            ollama=None,
            telegram=None,
        )
    by_provider = {s.provider: s.interval_s for s in inputs.sources}
    assert by_provider == {"gmail": 120, "google_calendar": settings.run_calendar_interval_s}


# --- D3.3: a rate limit is not a sign-in problem --------------------------------------------------


@pytest.mark.parametrize("category", ["rate_limited", "source_unavailable"])
def test_a_rate_limited_runtime_line_says_it_retries_and_names_no_command(category: str) -> None:
    line = f"sync:gmail:1: failing ({category} x6, never ok)"
    inputs = with_lines(line)
    (row,) = [r for r in rows_of(inputs) if r.label == "Gmail" and r.area == "runtime"]
    assert row.fix == (RETRIES_ON_ITS_OWN,)
    assert "onboard" not in " ".join(row.fix)
    assert not row.is_problem  # nothing for the owner to do, so it is not a problem to fix


def test_a_permission_denied_runtime_line_still_shows_the_consent_command() -> None:
    inputs = with_lines("sync:gmail:1: failing (permission_denied x3, never ok)")
    (row,) = [r for r in problems_of(inputs) if r.label == "Gmail"]
    assert row.fix == ("`john onboard google`",)


def test_the_sources_row_for_a_rate_limit_shows_the_next_try_and_no_command() -> None:
    due = NOW + timedelta(minutes=12)
    limited = replace(
        healthy_inputs(),
        sources=(source(5, sync_failures=6, last_failure="rate_limited", next_due_at=due),),
    )
    row = gmail_row(limited)
    assert row.code == "rate_limited"
    assert row.fix[0].startswith(RETRIES_ON_ITS_OWN.removesuffix("."))
    assert fmt_when(due, NOW) in row.fix[0]
    assert "onboard" not in " ".join(row.fix)
    # No time is invented when none is stored or it has passed.
    for nothing in (None, NOW - timedelta(minutes=1)):
        plain = replace(
            healthy_inputs(),
            sources=(source(5, sync_failures=6, last_failure="rate_limited", next_due_at=nothing),),
        )
        assert gmail_row(plain).fix == (RETRIES_ON_ITS_OWN,)


def test_the_sources_row_for_permission_denied_still_shows_the_command() -> None:
    denied = replace(
        healthy_inputs(), sources=(source(5, sync_failures=2, last_failure="permission_denied"),)
    )
    assert gmail_row(denied).fix == ("`john onboard google`",)


# --- D3.3 diagnostics: the real rendering, every path -------------------------------------------

LIMITED_LINE = (
    "sync:gmail:1: failing (rate_limited: gmail rate limited on messages.get (HTTP 403, "
    "reason userRateLimitExceeded, no Retry-After) x7, never ok)"
)


@pytest.mark.parametrize("profile", ["plain80", "plain60"])
def test_the_rendered_status_never_sends_a_rate_limit_to_onboarding(profile: str) -> None:
    from tests.cli_support import make_ui

    from pa.cli.render import mask_id
    from pa.cli.screens import draw_status

    inputs = with_lines(LIMITED_LINE)
    ui, buffer = make_ui(profile)
    view = build_status_view(
        inputs, compact=ui.profile.compact, mask=lambda uid: mask_id(uid, ui.glyphs)
    )
    draw_status(ui, view)
    text = buffer.getvalue()
    assert "onboard" not in text and "Start with: john onboard" not in text
    assert "retries" in text  # the runtime row says so
    assert view.first_fix is None or "onboard" not in view.first_fix
    assert view.attention == 0 and view.verdict != "attention"


def test_the_json_status_has_no_command_for_a_rate_limited_runtime_row() -> None:
    import json

    data = status_to_json(build_status_view(with_lines(LIMITED_LINE)))
    assert data["attention"] == 0 and data["problems"] == []  # nothing for the owner to do
    assert "onboard" not in json.dumps(data)


def test_the_telegram_status_lines_carry_no_command() -> None:
    from pa.channel.commands import _runtime_lines  # pyright: ignore[reportPrivateUsage]

    lines = _runtime_lines(replace(RUNNING, lines=(LIMITED_LINE,)))
    assert any("rate limited on messages.get" in x for x in lines)
    assert not any("onboard" in x for x in lines)


# --- D3.x: the one-time tidy of tasks made from old messages ---------------------------------


def test_the_tidy_note_is_an_info_row_with_the_count_and_no_problem() -> None:
    inputs = with_lines("tidied: Tidied 2 outdated tasks from old messages")
    (row,) = [r for r in rows_of(inputs) if r.code == "tidied"]
    assert row.kind == "info" and row.marker is Marker.DONE
    assert row.detail == "Tidied 2 outdated tasks from old messages"
    assert problems_of(inputs) == problems_of(with_lines())


def test_the_telegram_status_shows_the_tidy_note_as_a_runtime_line() -> None:
    from pa.channel.commands import _runtime_lines  # pyright: ignore[reportPrivateUsage]

    lines = _runtime_lines(
        replace(RUNNING, lines=("tidied: Tidied 2 outdated tasks from old messages",))
    )
    assert lines[0] == "Runtime: running"
    assert "Tidied 2 outdated tasks from old messages" in lines[1]


def test_the_closed_suggestions_note_is_an_info_row_catalogued_in_both_languages() -> None:
    from pa.channel.status import closed_text

    inputs = with_lines("closed: " + closed_text(4))
    (row,) = [r for r in rows_of(inputs) if r.code == "closed"]
    assert row.kind == "info" and row.detail == "Closed 4 unanswered suggestions"
    assert closed_text(4, "pt") == "Fechei 4 sugestões sem resposta"
    assert problems_of(inputs) == problems_of(with_lines())


def test_the_chat_status_names_parts_in_the_owners_words() -> None:
    """The app's Chat showed `owner_channel: not configured` and `prepare: waiting for the owner
    channel` (personal-mode run without Telegram). The chat's `/status` names them as
    `john status` does, and a source by its provider's name."""
    from pa.channel.commands import _runtime_lines  # pyright: ignore[reportPrivateUsage]

    notes = ("owner_channel: not configured", "prepare: waiting for the owner channel")
    failing = ("sync:gmail:1: failing (permission_denied x2, never ok)",)
    text = "\n".join(
        _runtime_lines(replace(RUNNING, lines=notes))
        + _runtime_lines(replace(RUNNING, lines=failing))
    )
    assert "Telegram: not set up" in text and "Preparing next steps: waits for Telegram" in text
    assert "Gmail: failing (permission_denied x2, never ok)" in text
    assert "owner_channel" not in text and "sync:gmail" not in text and "owner channel" not in text
