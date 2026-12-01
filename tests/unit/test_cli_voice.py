"""Words, ID resolution and line editing: the parts of the session that need no database.

The reworded replies are keyed on the text `OwnerCommandHandler` really returns today (design
spec 3.4); if the handler's wording changes, these tests say so.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from pa.channel.commands import NOT_FOUND_TEXT
from pa.cli import voice
from pa.cli.render import Marker
from pa.cli.session import LineEditing, history_allowed
from pa.cli.views import resolve_prefix

OBL = "obl_3f2a9c0123456789abcdef0123456789"  # pragma: allowlist secret
OBL2 = "obl_3f2b11" + "0" * 26  # pragma: allowlist secret
ACT = "act_5d19e0aaaaaaaaaaaaaaaaaaaaaaaaaa"  # pragma: allowlist secret


@pytest.mark.parametrize(
    ("command", "text", "marker", "expected", "fix"),
    [
        (
            "accept",
            f"\U0001f44d Accepted \u2014 it is now an open task\n{OBL}",
            Marker.DONE,
            f"Accepted {OBL}. It is now one of your tasks.",
            None,
        ),
        (
            "dismiss",
            f"\U0001f5d1\ufe0f Dismissed \u2014 it will not be tracked\n{OBL}",
            Marker.DONE,
            f"Dismissed {OBL}. John AI will not track it.",
            None,
        ),
        (
            "accept",
            f"\u26a0\ufe0f Not waiting for a decision \u2014 it is open. Nothing changed.\n{OBL}",
            Marker.SKIPPED,
            f"{OBL} is already one of your tasks. Nothing changed.",
            None,
        ),
        (
            "accept",
            f"\u26a0\ufe0f Not waiting for a decision \u2014 it is done. Nothing changed.\n{OBL}",
            Marker.SKIPPED,
            f"{OBL} is already finished. Nothing changed.",
            None,
        ),
        (
            "why",
            NOT_FOUND_TEXT,
            Marker.FAILED,
            "No task with that ID.",
            "`/tasks` lists yours.",
        ),
        (
            "correct",
            "Command recognised; not available yet.",
            Marker.ATTENTION,
            "/correct is not available in this session yet.",
            None,
        ),
        (
            "approve",
            f"\u2705 Approved \u2014 it is ready to send\n{ACT}",
            Marker.DONE,
            f"Approved {ACT}. It is ready to send.",
            None,
        ),
        (
            "deny",
            f"\u2716\ufe0f Denied \u2014 it will not be proposed again unchanged\n{ACT}",
            Marker.DONE,
            f"Refused {ACT}. John AI will not propose it again unchanged.",
            None,
        ),
    ],
)
def test_handler_replies_are_reworded(
    command: str, text: str, marker: Marker, expected: str, fix: str | None
) -> None:
    reply = voice.reword_reply(command, text)
    assert (reply.marker, reply.text, reply.fix) == (marker, expected, fix)


def test_connection_replies_use_the_friendly_source_name() -> None:
    paused = voice.reword_reply(
        "pause",
        "\u23f8\ufe0f Paused Gmail. Queued work for it was dropped.\ncon_gmail",
        source_label="Gmail",
    )
    assert paused.text == "Paused Gmail. John AI stops reading it and drops its queued work."
    assert paused.fix == "`/resume gmail` starts it again."
    assert voice.reword_reply(
        "resume", "\u25b6\ufe0f Resumed Gmail.\ncon_gmail", source_label="Gmail"
    ).text == ("Resumed Gmail. John AI reads it again.")
    already = voice.reword_reply(
        "pause",
        "\u26a0\ufe0f Gmail is already paused. Nothing changed.\ncon_gmail",
        source_label="Gmail",
    )
    assert (already.marker, already.text) == (
        Marker.SKIPPED,
        "Gmail is already paused. Nothing changed.",
    )


@pytest.mark.parametrize(
    ("command", "category", "text", "what", "fix"),
    [
        (
            "accept",
            "stale_revision",
            "the task changed in the meantime and nothing was changed; send /tasks to see it",
            "That task changed while you were deciding, so nothing was changed.",
            "`/tasks` shows it as it is now.",
        ),
        (
            "pause",
            "stale_revision",
            "the connection changed in the meantime and nothing was changed",
            "That source changed while you were deciding, so nothing was changed.",
            "`/status` shows it as it is now.",
        ),
        (
            "pause",
            "permission_denied",
            "connection is revoked",
            "Gmail was disconnected, so it cannot be paused or resumed.",
            "`john onboard google`",
        ),
        (
            "approve",
            "approval_expired",
            "the approval window has passed",
            "That approval ran out of time (10 minutes).",
            "`/inbox` lists your approvals.",
        ),
        (
            "pause",
            "invalid_input",
            "unknown connection",
            "John AI does not know that source.",
            "`/status` lists your sources.",
        ),
        (
            "correct",
            "source_unavailable",
            "the control connection is unavailable",
            "A correction is recorded through your Telegram channel, which is not set up yet.",
            "`john onboard telegram`",
        ),
        (
            "why",
            "ambiguous",
            "x",
            "More than one thing matches.",
            "Type more characters, or list them first.",
        ),
    ],
)
def test_typed_refusals_become_what_happened_and_what_to_do(
    command: str, category: str, text: str, what: str, fix: str
) -> None:
    reply = voice.reword_reply(command, text, category=category, source_label="Gmail")
    assert (reply.marker, reply.text, reply.fix, reply.category) == (
        Marker.FAILED,
        what,
        fix,
        category,
    )


def test_every_error_category_has_default_copy_and_no_internal_name() -> None:
    for category, (what, do) in voice.ERROR_COPY.items():
        assert what and do and category not in what + do
        for word in voice.FORBIDDEN_WORDS:
            assert word not in (what + do).lower()


def test_an_unknown_refusal_never_echoes_the_raw_message() -> None:
    reply = voice.reword_reply("approve", "RAW SECRET MESSAGE", category="not_a_category")
    assert "RAW SECRET MESSAGE" not in reply.text and reply.marker is Marker.FAILED


def test_did_you_mean_suggests_the_closest_command_or_nothing() -> None:
    assert voice.did_you_mean("taks") == "tasks"
    assert voice.did_you_mean("aprove") == "approve"
    assert voice.did_you_mean("zzzzz") is None


def test_the_command_table_is_consistent() -> None:
    names = [spec.name for spec in voice.COMMANDS]
    assert len(names) == len(set(names))
    assert {s.name for s in voice.COMMANDS if s.mutating} == {
        "accept",
        "dismiss",
        "done",
        "snooze",
        "due",
        "rename",
        "remind",
        "wait",
        "step",
        "approve",
        "deny",
        "reissue",
        "correct",
        "pause",
        "resume",
        "sites",
        "skills",
        "workflows",
        "memory",
        "sources",
        "new",
        "stop",
        "forget",
    }
    assert {s.group for s in voice.COMMANDS} == set(voice.GROUPS)


# --- ID resolution ------------------------------------------------------------------------

IDS = [OBL, OBL2, "obl_aaaaaa" + "1" * 26]  # pragma: allowlist secret


@pytest.mark.parametrize(
    ("typed", "full", "reason"),
    [
        (OBL, OBL, "ok"),
        ("obl_3f2a9c", OBL, "ok"),  # the short ID
        ("#3f2a9c", OBL, "ok"),  # the task handle (D11.10)
        ("#3f2a9c01", OBL, "ok"),
        ("3f2a9c", OBL, "ok"),  # without the type prefix
        ("obl_3f2a", None, "too_short"),  # six characters, as in Telegram
        ("#3f2a9", None, "too_short"),
        ("obl_3f2", None, "too_short"),
        ("obl_3f", None, "too_short"),
        ("obl_zzzzzz", None, "none"),
        ("act_3f2a9c", None, "none"),  # the type prefix must match
    ],
)
def test_unique_prefixes_resolve_and_the_rest_is_refused(
    typed: str, full: str | None, reason: str
) -> None:
    found = resolve_prefix(typed, IDS)
    assert (found.full, found.reason) == (full, reason)


def test_an_ambiguous_prefix_lists_the_candidates_and_picks_none() -> None:
    twin = OBL[:-1] + "z"
    both = resolve_prefix("obl_3f2a9c01", [OBL, twin])
    assert both.reason == "ambiguous" and both.full is None and set(both.candidates) == {OBL, twin}
    assert resolve_prefix("obl_3f2", [OBL, twin]).reason == "too_short"  # under four: refused


# --- history and completion ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("/status", True),
        ("/tasks", True),
        ("/why obl_3f2a9c", True),
        ("/accept obl_3f2a9c", True),
        ("/approve act_5d19e0", False),
        ("/approve act_x sha256:abc nonce1234", False),
        ("/correct my flight is on the 3rd", False),
        ("/reissue act_5d19e0", False),
        ("book me a flight", False),
        ("/pause gmail", True),
        ("/anything K7Q2M9", False),  # a line with a pairing code
        ("/frobnicate", False),  # not a command John AI knows: it may be anything pasted
        ("/tsks", False),
        ("/forget chat", True),
    ],
)
def test_history_keeps_only_safe_slash_commands(line: str, kept: bool) -> None:
    assert history_allowed(line) is kept


class FakeReadline:
    """The part of `readline` the session uses, recording what it is asked."""

    __doc__ = "GNU readline stand-in"

    def __init__(self, file_text: str = "") -> None:
        self.items: list[str] = []
        self.completer: Any = None
        self.delims = ""
        self.bound: list[str] = []
        self.buffer = ""
        self.file_text = file_text
        self.saved: Path | None = None

    def set_completer_delims(self, delims: str) -> None:
        self.delims = delims

    def set_completer(self, function: Any) -> None:
        self.completer = function

    def parse_and_bind(self, line: str) -> None:
        self.bound.append(line)

    def set_history_length(self, length: int) -> None:
        self.length = length

    def read_history_file(self, path: str) -> None:
        if not self.file_text:
            raise FileNotFoundError(path)
        self.items = self.file_text.splitlines()

    def write_history_file(self, path: str) -> None:
        self.saved = Path(path)
        self.mode_when_written = self.saved.stat().st_mode & 0o777  # before the first byte
        self.saved.write_text("\n".join(self.items), encoding="utf-8")

    def get_current_history_length(self) -> int:
        return len(self.items)

    def remove_history_item(self, index: int) -> None:
        del self.items[index]

    def get_line_buffer(self) -> str:
        return self.buffer


def test_unsafe_lines_are_taken_back_out_of_the_history_before_it_is_saved(tmp_path: Path) -> None:
    fake = FakeReadline()
    path = tmp_path / "cli_history"
    editing = LineEditing(fake, path, lambda buffer: [])
    editing.start()
    for line in ("/tasks", "/approve act_5d19e0", "free text", "/why obl_3f2a9c", "/correct oops"):
        fake.items.append(line)  # readline adds every line it reads
        editing.after_line(line)
    editing.stop()
    assert path.read_text(encoding="utf-8").splitlines() == ["/tasks", "/why obl_3f2a9c"]
    assert fake.delims == " " and fake.bound == ["tab: complete"]
    if os.name == "posix":  # Windows has no owner/group/other permission bits to check
        assert oct(path.stat().st_mode & 0o777) == "0o600"
        # Owner-only from the start: the file already had that mode when readline wrote into it.
        assert oct(fake.mode_when_written) == "0o600"


def test_libedit_binds_tab_differently_and_a_missing_history_file_is_fine(tmp_path: Path) -> None:
    class Libedit(FakeReadline):
        __doc__ = "libedit readline emulation"

    fake = Libedit()
    LineEditing(fake, tmp_path / "missing", lambda buffer: []).start()
    assert fake.bound == ["bind ^I rl_complete"]


def test_completion_offers_commands_then_ids_from_the_candidate_source() -> None:
    fake = FakeReadline()
    offered = {"": ["/tasks", "/status"], "/why ": ["obl_3f2a9c", "obl_81c0de"]}
    editing = LineEditing(
        fake, None, lambda buffer: offered.get(buffer.split(" ")[0] if False else buffer, [])
    )
    editing.start()
    fake.buffer = ""
    assert fake.completer("/t", 0) == "/tasks" and fake.completer("/t", 1) is None
    fake.buffer = "/why "
    assert fake.completer("obl_81", 0) == "obl_81c0de"


def test_without_readline_nothing_happens() -> None:
    editing = LineEditing(None, Path("x"), lambda buffer: [])
    editing.start()
    editing.after_line("/approve a")
    editing.stop()
    assert editing.available is False


def test_a_refusal_names_the_real_approval_in_its_fix() -> None:
    reply = voice.reword_reply("approve", "x", category="approval_expired", subject="act_5d19e0")
    assert reply.fix == "`/reissue act_5d19e0` gives a new code."
    assert "<" not in reply.fix  # no placeholder in any fix line


def test_demo_providers_are_never_called_fixture_and_duplicates_are_numbered() -> None:
    assert voice.source_name("chat_fixture") == "Demo chat"
    assert voice.source_name("calendar_fixture") == "Demo calendar"
    assert "fixture" not in voice.source_name("something_fixture").lower()
    assert voice.number_duplicates(["Gmail", "Demo chat", "Demo chat"]) == [
        "Gmail",
        "Demo chat 1",
        "Demo chat 2",
    ]


# --- H5a part C: the forget preview and report in the terminal ----------------------------

PREVIEW_LINES = [
    "This erases everything I stored from our chat. It reaches:",
    "· messages: 3",
    "· your turns: 3; replies: 2",
    "Not reached: backups made before now keep it until they rotate out.",
]
CONFIRM_LINE = "Send /forget chat confirm to do it."


@pytest.mark.parametrize("command", ["forget", "memory_forget"])
def test_the_voice_keeps_every_preview_line_and_drops_only_the_confirm_line(command: str) -> None:
    """Item 33: the terminal asks y/N itself, so the last line (the chat's exact confirm) goes
    and every other line, counts included, stays."""
    text = "\n".join([*PREVIEW_LINES, CONFIRM_LINE])
    reply = voice.reword_reply(command, text)
    assert reply.marker is Marker.ATTENTION
    assert reply.text.splitlines() == PREVIEW_LINES
    assert "confirm" not in reply.text


def test_a_preview_of_one_line_is_not_emptied() -> None:
    assert voice.reword_reply("forget", CONFIRM_LINE).text == CONFIRM_LINE


@pytest.mark.parametrize("command", ["forget_confirm", "memory", "forget"])
def test_a_failed_forget_shows_its_counts_not_the_categorys_fixed_sentence(command: str) -> None:
    """F3 in the terminal: the after-report of a half-way failure is the refusal's text."""
    report = "Not finished (source_unavailable): 1 of 3 messages erased; 2 still stored."
    reply = voice.reword_reply(command, report, category="source_unavailable")
    assert reply.marker is Marker.FAILED and reply.text == report
    assert reply.category == "source_unavailable"
    fixed = voice.error_copy("source_unavailable")[0]
    assert fixed not in reply.text


def test_the_report_prefixes_are_the_ones_the_renderer_writes() -> None:
    """The voice recognises a failed report by how `render_outcome` opens it; if the renderer's
    words change, this fails instead of the counts silently disappearing."""
    from datetime import UTC, datetime

    from pa.core.results import ErrorCategory
    from pa.db.erasure_reach import ErasureStore, ReadBack
    from pa.ops.forget_preview import (
        ErasurePreview,
        ForgetOutcome,
        ManifestState,
        ScopeKind,
        render_outcome,
    )

    now = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
    preview = ErasurePreview(
        ScopeKind.CHAT, {ErasureStore.MESSAGES: 3}, {}, (), ManifestState.AT_NEXT_START, now
    )
    unread = render_outcome(
        ForgetOutcome(preview, None, ErrorCategory.SOURCE_UNAVAILABLE, now), "again"
    )
    left = ReadBack({ErasureStore.MESSAGES: 2}, {}, 0, True)
    partial = render_outcome(
        ForgetOutcome(preview, left, ErrorCategory.SOURCE_UNAVAILABLE, now), "again"
    )
    for text in (unread, partial):
        assert text.startswith(voice.REPORT_PREFIXES)
        reply = voice.reword_reply("forget_confirm", text, category="source_unavailable")
        assert reply.text == text


# --- H5b: the offer line and the messages reports in the terminal ---------------------------

OFFER_LINE = (
    "It came from 2 of your messages, which stay stored. To see what erasing them too reaches, "
    "send /memory forget #3fa2c1d0 messages."
)
MESSAGES_CONFIRM = "Send /memory forget #3fa2c1d0 messages confirm to do it."


def test_the_offer_line_is_never_the_line_the_voice_drops() -> None:
    """The note preview ends with the offer line and then the confirm line; the voice drops only
    the confirm, so the terminal owner still reads how to see what erasing the messages reaches."""
    preview = "\n".join([*PREVIEW_LINES[:-1], PREVIEW_LINES[-1], OFFER_LINE, CONFIRM_LINE])
    reply = voice.reword_reply("memory_forget", preview)
    assert reply.text.splitlines()[-1] == OFFER_LINE
    assert CONFIRM_LINE not in reply.text


def test_the_messages_preview_drops_only_its_confirm_line_and_its_reports_stay_whole() -> None:
    preview = "\n".join(
        [
            "This forgets this note and erases the 2 messages of yours it came from. It reaches:",
            "· messages: messages: 2; texts: 2",
            "Also built on these messages, and erased with them: other notes 2 (1 pinned).",
            "Not reached: backups made before now keep it until they rotate out.",
            MESSAGES_CONFIRM,
        ]
    )
    reply = voice.reword_reply("memory_forget", preview)
    assert reply.text.splitlines() == preview.splitlines()[:-1]
    assert "Also built on these messages" in reply.text
    for report in (
        "Not finished (source_unavailable): the note is forgotten; 1 of 2 messages erased; "
        "1 still stored with what was built from them:\n· messages: messages: 1",
        "Not finished (source_unavailable): 1 note still stored; nothing else changed.",
    ):
        shown = voice.reword_reply("memory", report, category="source_unavailable")
        assert shown.marker is Marker.FAILED and shown.text == report
    refusal = "Not done: this note did not come from a message of yours; /memory forget #a confirm."
    assert voice.reword_reply("memory_forget", refusal, category="invalid_input").text == (
        refusal.removeprefix("Not done: ")
    )


def test_the_help_of_memory_names_the_messages_word() -> None:
    spec = next(c for c in voice.COMMANDS if c.name == "memory")
    assert "/memory forget <id> messages" in spec.detail
