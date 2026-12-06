"""H5a part B1, acceptance items 18 and 19 and the shape of the typed records: the words of a forget
preview are code-written from closed vocabularies, fit a Telegram reply whatever the counts, and
never depend on a setting. No database: the records are built by hand. Every fixture is synthetic.
"""

from __future__ import annotations

import dataclasses
import json
import typing
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from pa.channel.inbound import MAX_REPLY_CHARS, clip_reply
from pa.core.results import ErrorCategory, PaError
from pa.db.erasure_reach import ErasureStore, KeptReason, ReadBack
from pa.ops import forget_preview as fp

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
BIG = 9_999_999


def full_preview(kind: fp.ScopeKind, manifest: fp.ManifestState) -> fp.ErasurePreview:
    return fp.ErasurePreview(
        kind=kind,
        counts={s: BIG for s in ErasureStore},
        kept={r: BIG for r in KeptReason},
        not_reached=tuple(fp.NotReached),
        manifest=manifest,
        computed_at=NOW,
        held_confirmations=BIG,
    )


def outcome(
    preview: fp.ErasurePreview,
    *,
    failure: ErrorCategory | None,
    left: dict[ErasureStore, int],
    stray: int = 0,
) -> fp.ForgetOutcome:
    back = ReadBack(left, {r: BIG for r in KeptReason}, stray, True)
    return fp.ForgetOutcome(preview, back, failure, NOW)


def worst_cases() -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    for kind in fp.ScopeKind:
        for state in fp.ManifestState:
            preview = full_preview(kind, state)
            texts.append((f"preview {kind} {state}", fp.render_preview(preview)))
            everything_left = {s: BIG for s in ErasureStore}
            texts.append(
                (
                    f"success {kind} {state}",
                    fp.render_outcome(outcome(preview, failure=None, left={})),
                )
            )
            texts.append(
                (
                    f"partial {kind} {state}",
                    fp.render_outcome(
                        outcome(
                            preview, failure=ErrorCategory.SOURCE_UNAVAILABLE, left=everything_left
                        )
                    ),
                )
            )
            texts.append(
                (
                    f"verifier {kind} {state}",
                    fp.render_outcome(
                        outcome(
                            preview,
                            failure=ErrorCategory.VERIFIER_FAILED,
                            left=everything_left,
                            stray=BIG,
                        )
                    ),
                )
            )
            texts.append(
                (
                    f"arrived {kind} {state}",
                    fp.render_outcome(outcome(preview, failure=None, left={}, stray=BIG)),
                )
            )
    return texts


def test_the_limit_is_under_what_the_inbound_loop_clips() -> None:
    """Item 18: `PREVIEW_LIMIT <= MAX_REPLY_CHARS`, so `clip_reply` is only a guard."""
    assert fp.PREVIEW_LIMIT <= MAX_REPLY_CHARS


@pytest.mark.parametrize(("name", "text"), worst_cases())
def test_the_worst_case_fits_and_clip_reply_returns_it_unchanged(name: str, text: str) -> None:
    """Item 18: every store, every kept reason and every not-reached item at 9,999,999, in the
    preview and in each after-report, is at most `PREVIEW_LIMIT`, without any cut."""
    assert len(text) <= fp.PREVIEW_LIMIT, (name, len(text))
    assert "more lines not shown" not in text, name
    assert clip_reply(text) == text, name


def test_a_tiny_limit_drops_whole_store_lines_least_consequential_first() -> None:
    """Item 18 and review 9: with a tiny injected limit the head, the kept and not-reached lines
    and the confirm line stay; whole store lines go, search entries and caches before tasks,
    unsent answers and sites; and the cut says how many."""
    preview = full_preview(fp.ScopeKind.CHAT, fp.ManifestState.NOW)
    plain = fp.render_preview(preview).split("\n")
    store_lines = [line for line in plain if line.startswith("·")]
    # the order the groups are written in, and how consequential each is (low goes first)
    ranks = [2, 1, 0, 3, 4, 5, 6, 7]  # messages, chat, search, memory, tasks, unsent, sites, record
    assert len(store_lines) == len(ranks)
    text = fp.render_preview(preview, limit=950)
    lines = text.split("\n")
    assert lines[0] == plain[0]  # the head
    assert lines[-1] == fp.CONFIRM_CHAT
    assert any(line.startswith("Not reached:") for line in lines)
    dropped = [i for i, line in enumerate(store_lines) if line not in lines]
    kept = [i for i, line in enumerate(store_lines) if line in lines]
    assert dropped and kept
    assert f"+{len(dropped)} more lines not shown" in lines
    assert len(text) <= 950
    assert max(ranks[i] for i in dropped) < min(ranks[i] for i in kept)
    assert ranks.index(0) in dropped  # the search line is the first to go


def test_a_fixed_part_that_cannot_fit_is_a_programming_error() -> None:
    """Review 9: `_fit` never returns more than the limit; a head and tail that do not fit raise."""
    preview = full_preview(fp.ScopeKind.CHAT, fp.ManifestState.NOW)
    with pytest.raises(ValueError, match="do not fit"):
        fp.render_preview(preview, limit=100)


def test_every_confirm_and_again_string_fits_in_the_worst_case() -> None:
    """Review 9: the confirm and again strings the code passes, and the longest a transport might
    build for a note, fit beside the worst-case preview and after-report of every scope."""
    strings = [
        fp.CONFIRM_CHAT,
        fp.AGAIN_CHAT,
        "Send /memory forget abcdef12 confirm to do it.",
        "Send /memory forget abcdef12 confirm again to finish.",
        "Send john sources exclude <chat> --forget --yes to do it.",
    ]
    for kind in fp.ScopeKind:
        for state in fp.ManifestState:
            preview = full_preview(kind, state)
            for text in strings:
                assert len(fp.render_preview(preview, text)) <= fp.PREVIEW_LIMIT
                worst = outcome(
                    preview,
                    failure=ErrorCategory.VERIFIER_FAILED,
                    left={s: BIG for s in ErasureStore},
                    stray=BIG,
                )
                assert len(fp.render_outcome(worst, text)) <= fp.PREVIEW_LIMIT


def test_a_report_without_a_read_back_prints_no_number_and_a_note_report_no_message_count() -> None:
    """Review 1: an outcome whose read-back did not run says it could not check; a note outcome
    speaks of one note, in the past tense, and never of messages."""
    preview = full_preview(fp.ScopeKind.CHAT, fp.ManifestState.NOW)
    unchecked = fp.ForgetOutcome(preview, None, None, NOW)
    text = fp.render_outcome(unchecked)
    assert text.startswith("Could not check afterwards,")
    assert unchecked.erased_messages is None and not unchecked.complete
    assert "9999999" not in text.split("Not reached:")[0]
    note = fp.ErasurePreview(
        fp.ScopeKind.NOTE,
        {ErasureStore.NOTES: 1, ErasureStore.HISTORY_ROWS: 25},
        {},
        (fp.NotReached.BACKUPS,),
        fp.ManifestState.AT_CONFIRM,
        NOW,
    )
    done = fp.render_outcome(outcome(note, failure=None, left={}))
    assert done.startswith("Forgot 1 note on 2026-11-28:") and "messages" not in done
    failed = fp.render_outcome(
        outcome(note, failure=ErrorCategory.STALE_REVISION, left={ErasureStore.NOTES: 1})
    )
    assert failed.startswith("Not finished (stale_revision): 1 note still stored")
    assert "messages" not in failed.split("Not reached:")[0]


def test_the_preview_is_the_same_text_whatever_the_minimal_replies_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 19: the renderer reads no setting; counts carry no personal text, so the confirm is
    never made unseen."""
    preview = full_preview(fp.ScopeKind.CHAT, fp.ManifestState.NOW)
    plain = fp.render_preview(preview)
    for value in ("1", "true", "minimal"):
        monkeypatch.setenv("PA_MINIMAL_REPLIES", value)
        assert fp.render_preview(preview) == plain
    assert fp.CONFIRM_CHAT in plain


def test_only_stores_above_zero_are_named_and_an_empty_preview_says_so() -> None:
    preview = fp.ErasurePreview(
        fp.ScopeKind.CHAT,
        {ErasureStore.MESSAGES: 2, ErasureStore.NOTES: 0},
        {},
        (fp.NotReached.BACKUPS,),
        fp.ManifestState.AT_NEXT_START,
        NOW,
    )
    text = fp.render_preview(preview)
    assert "messages: 2" in text and "notes" not in text
    assert "listed at the next start" in text
    empty = fp.ErasurePreview(fp.ScopeKind.CHAT, {}, {}, (), fp.ManifestState.AT_NEXT_START, NOW)
    assert empty.empty
    assert fp.render_outcome(
        fp.ForgetOutcome(empty, ReadBack({}, {}, 0, None), None, NOW)
    ).startswith("Nothing was stored")


def test_the_app_models_are_closed_names_and_integers() -> None:
    preview = full_preview(fp.ScopeKind.NOTE, fp.ManifestState.AT_CONFIRM)
    model = fp.preview_to_json(preview)
    assert json.loads(json.dumps(model)) == model
    assert set(model["counts"]) == {s.value for s in ErasureStore}  # type: ignore[arg-type]
    assert model["manifest"] == "at_confirm"
    parts = fp.preview_parts(preview, confirm="Send /memory forget abc123 confirm to do it.")
    assert parts[-1]["text"] == "Send /memory forget abc123 confirm to do it."
    assert all(p["t"] == "fixed" and p["origin"] is None and p["altered"] is False for p in parts)


def test_every_counted_store_is_named_by_some_group() -> None:
    """A store the reach counts but no group names would be erased silently: the preview would not
    show it and a survivor would give `verifier_failed` with no line saying what is left."""
    named = {store for _, members in fp._GROUPS for store, _ in members}  # pyright: ignore[reportPrivateUsage]
    assert named == set(ErasureStore) - {ErasureStore.MANIFEST_LINES}


def test_a_surviving_skill_version_is_named_in_the_report() -> None:
    preview = fp.ErasurePreview(
        fp.ScopeKind.CHAT,
        {ErasureStore.MESSAGES: 2, ErasureStore.SKILL_VERSIONS: 3},
        {},
        (fp.NotReached.BACKUPS,),
        fp.ManifestState.NOW,
        NOW,
    )
    assert "skill versions: 3" in fp.render_preview(preview)
    left = {ErasureStore.SKILL_VERSIONS: 1}
    text = fp.render_outcome(outcome(preview, failure=ErrorCategory.VERIFIER_FAILED, left=left))
    assert "skill versions: 1" in text and text.startswith("Not finished (verifier_failed)")


def test_contact_names_are_named_as_not_reached_in_the_chat_scopes() -> None:
    """`entities.display_name` stays after an erasure; the owner is told."""
    for kind in (fp.ScopeKind.CHAT, fp.ScopeKind.CHAT_OF_SOURCE, fp.ScopeKind.CONNECTION):
        assert fp.NotReached.CONTACT_NAMES in fp._NOT_REACHED_BY_SCOPE[kind]  # pyright: ignore[reportPrivateUsage]
        assert "names you confirmed" in fp.render_preview(full_preview(kind, fp.ManifestState.NOW))
    assert fp.NotReached.CONTACT_NAMES not in fp._NOT_REACHED_BY_SCOPE[fp.ScopeKind.NOTE]  # pyright: ignore[reportPrivateUsage]


def test_an_empty_preview_never_prints_zero_of_zero_and_never_claims_an_erasure() -> None:
    empty = fp.ErasurePreview(
        fp.ScopeKind.CHAT, {}, {}, (fp.NotReached.BACKUPS,), fp.ManifestState.NOW, NOW
    )
    failed = fp.render_outcome(
        fp.ForgetOutcome(empty, ReadBack({}, {}, 0, None), ErrorCategory.SOURCE_UNAVAILABLE, NOW)
    )
    assert "0 of 0" not in failed and failed.startswith(
        "Not finished (source_unavailable): the erasure"
    )
    arrived = fp.render_outcome(fp.ForgetOutcome(empty, ReadBack({}, {}, 2, None), None, NOW))
    assert "Erased on" not in arrived and arrived.startswith("After the erasure (2026-11-28):")
    assert "2 messages arrived meanwhile" in arrived


def test_a_too_long_line_is_refused_before_anything_runs() -> None:
    """Review 4: the check the runners make first."""
    fp.check_report_strings(fp.ScopeKind.CHAT, fp.CONFIRM_CHAT, fp.AGAIN_CHAT)
    with pytest.raises(PaError) as caught:
        fp.check_report_strings(fp.ScopeKind.CHAT, again="x" * 2000)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        fp.check_report_strings(fp.ScopeKind.NOTE, confirm="y" * 2000)


# --- H5b: a note and the owner's own messages it came from ------------------------------------

SOURCES_CONFIRM = "Send /memory forget #3fa2c1d0 messages confirm to do it."
SOURCES_AGAIN = "Send /memory forget #3fa2c1d0 messages confirm again to finish."
OFFER = (
    "It came from 2 of your messages, which stay stored. To see what erasing them too reaches, "
    "send /memory forget #3fa2c1d0 messages."
)


def combined(
    *,
    present: bool = True,
    offered: int = 2,
    counts: dict[ErasureStore, int] | None = None,
    also: dict[ErasureStore, int] | None = None,
    pinned: int = 1,
    state: fp.ManifestState = fp.ManifestState.NOW,
) -> fp.ErasurePreview:
    return fp.ErasurePreview(
        kind=fp.ScopeKind.NOTE_SOURCES,
        counts=counts
        or {
            ErasureStore.MESSAGES: 2,
            ErasureStore.MESSAGE_TEXTS: 2,
            ErasureStore.TURNS: 2,
            ErasureStore.NOTES: 3,
            ErasureStore.HISTORY_ROWS: 6,
            ErasureStore.MANIFEST_LINES: 3,
        },
        kept={},
        not_reached=(
            fp.NotReached.BACKUPS,
            fp.NotReached.TELEGRAM_COPY,
            fp.NotReached.EXPORTS,
            fp.NotReached.HELD_CONFIRMATIONS,
            fp.NotReached.REBUILT_CACHES,
        ),
        manifest=state,
        computed_at=NOW,
        sources_offered=offered,
        note_present=present,
        also=also
        if also is not None
        else {ErasureStore.NOTES: 2, ErasureStore.FACTS: 1, ErasureStore.CHAT_SKILLS: 1},
        also_pinned={ErasureStore.NOTES: pinned} if pinned else {},
    )


def test_the_combined_preview_reads_as_the_brief_shows_it() -> None:
    lines = fp.render_preview(combined(), SOURCES_CONFIRM).split("\n")
    assert lines[0] == (
        "This forgets this note and erases the 2 messages of yours it came from. It reaches:"
    )
    assert lines[-1] == SOURCES_CONFIRM
    assert (
        "Also built on these messages, and erased with them: other notes 2 (1 pinned); "
        "facts 1; skills I wrote 1."
    ) in lines
    assert "· deletion record: at least 3 entries listed now" in lines
    assert any(line.startswith("Not reached:") for line in lines[:-1])


def test_a_forgotten_notes_preview_has_no_note_head_and_one_message_is_singular() -> None:
    text = fp.render_preview(combined(present=False, offered=1), SOURCES_CONFIRM)
    assert text.startswith(
        "This erases the 1 message of yours that a forgotten note came from. It reaches:"
    )


def test_the_also_line_is_absent_when_nothing_else_rests_on_the_messages() -> None:
    text = fp.render_preview(combined(also={}, pinned=0), SOURCES_CONFIRM)
    assert "Also built" not in text


def test_the_combined_outcomes_say_what_ran() -> None:
    preview = combined()
    done = fp.render_outcome(outcome(preview, failure=None, left={}), SOURCES_AGAIN)
    assert done.startswith("Forgot 1 note and erased 2 messages on 2026-11-28:")
    assert "Also built on these messages, and erased with them: other notes 2 (1 pinned)" in done
    gone = fp.render_outcome(outcome(combined(present=False), failure=None, left={}), SOURCES_AGAIN)
    assert gone.startswith("Erased 2 messages on 2026-11-28:")
    half = fp.render_outcome(
        outcome(
            preview,
            failure=ErrorCategory.SOURCE_UNAVAILABLE,
            left={ErasureStore.MESSAGES: 1, ErasureStore.MESSAGE_TEXTS: 1, ErasureStore.TURNS: 1},
        ),
        SOURCES_AGAIN,
    )
    assert half.split("\n")[0] == (
        "Not finished (source_unavailable): the note is forgotten; 1 of 2 messages erased; "
        "1 still stored with what was built from them:"
    )
    assert half.endswith(SOURCES_AGAIN)


def test_a_failure_at_the_note_step_prints_no_body_and_a_stranded_run_no_again_line() -> None:
    preview = combined()
    back = ReadBack(dict(preview.counts), {}, 0, True)
    stopped = fp.ForgetOutcome(
        preview, back, ErrorCategory.SOURCE_UNAVAILABLE, NOW, halted_at_note=True, note_stored=True
    )
    text = fp.render_outcome(stopped, SOURCES_AGAIN)
    assert text.split("\n")[0] == (
        "Not finished (source_unavailable): 1 note still stored; nothing else changed."
    )
    assert not any(line.startswith("· ") for line in text.split("\n"))
    assert "Also built" not in text and "Prepared work" not in text
    gone = fp.ForgetOutcome(
        preview, back, ErrorCategory.INVALID_INPUT, NOW, halted_at_note=True, note_stored=False
    )
    assert "the note is already gone; nothing else changed." in fp.render_outcome(gone)
    stranded = fp.ForgetOutcome(
        preview,
        ReadBack({ErasureStore.MESSAGES: 1}, {}, 0, True),
        ErrorCategory.SOURCE_UNAVAILABLE,
        NOW,
        stranded=True,
    )
    text = fp.render_outcome(stranded, SOURCES_AGAIN)
    assert fp.STRANDED_LINE in text and SOURCES_AGAIN not in text


def test_the_worst_combined_reports_fit_the_limit_and_clip_reply_keeps_them() -> None:
    """Item 22: every store, the also line and its pinned count at 9,999,999 and every not-reached
    member, in the preview and in each after-report, with the real confirm and again lines."""
    for state in fp.ManifestState:
        worst = fp._worst_preview(fp.ScopeKind.NOTE_SOURCES, state)  # pyright: ignore[reportPrivateUsage]
        everything = {s: BIG for s in ErasureStore}
        stray = ReadBack(everything, {r: BIG for r in KeptReason}, BIG, True)
        texts = [
            fp.render_preview(worst, SOURCES_CONFIRM),
            fp.render_preview(replace(worst, note_present=False), SOURCES_CONFIRM),
            fp.render_outcome(outcome(worst, failure=None, left={}), SOURCES_AGAIN),
            fp.render_outcome(
                outcome(worst, failure=ErrorCategory.VERIFIER_FAILED, left=everything, stray=BIG),
                SOURCES_AGAIN,
            ),
            fp.render_outcome(
                fp.ForgetOutcome(
                    worst,
                    stray,
                    ErrorCategory.SOURCE_UNAVAILABLE,
                    NOW,
                    halted_at_note=True,
                    note_stored=True,
                ),
                SOURCES_AGAIN,
            ),
            fp.render_outcome(
                fp.ForgetOutcome(
                    worst, stray, ErrorCategory.SOURCE_UNAVAILABLE, NOW, stranded=True
                ),
                SOURCES_AGAIN,
            ),
            fp.render_outcome(
                fp.ForgetOutcome(worst, None, ErrorCategory.SOURCE_UNAVAILABLE, NOW), SOURCES_AGAIN
            ),
        ]
        for text in texts:
            assert len(text) <= fp.PREVIEW_LIMIT, (state, len(text))
            assert clip_reply(text) == text
    fp.check_report_strings(fp.ScopeKind.NOTE_SOURCES, SOURCES_CONFIRM, SOURCES_AGAIN)


def test_the_note_scope_with_the_offer_line_fits_too() -> None:
    """Item 22: the note preview and after-report carry the caller's offer line above the confirm
    line, at the worst counts, and the check accepts it."""
    note_confirm = "Send /memory forget #3fa2c1d0 confirm to do it."
    note_again = "Send /memory forget #3fa2c1d0 confirm again to finish."
    big_offer = OFFER.replace("2 of", "9999999 of")
    fp.check_report_strings(fp.ScopeKind.NOTE, note_confirm, note_again, offer=big_offer)
    for state in fp.ManifestState:
        worst = full_preview(fp.ScopeKind.NOTE, state)
        text = fp.render_preview(worst, note_confirm, offer=big_offer)
        assert len(text) <= fp.PREVIEW_LIMIT and clip_reply(text) == text
        lines = text.split("\n")
        assert lines[-1] == note_confirm and lines[-2] == big_offer
        report = fp.render_outcome(
            outcome(
                worst,
                failure=ErrorCategory.VERIFIER_FAILED,
                left={s: BIG for s in ErasureStore},
                stray=BIG,
            ),
            note_again,
            offer=big_offer,
        )
        assert len(report) <= fp.PREVIEW_LIMIT and big_offer in report
    with pytest.raises(PaError):
        fp.check_report_strings(fp.ScopeKind.NOTE, note_confirm, offer="x" * 2000)


def test_with_a_tiny_limit_the_fixed_lines_stay_and_store_lines_go_from_the_bottom() -> None:
    preview = fp._worst_preview(fp.ScopeKind.NOTE_SOURCES, fp.ManifestState.NOW)  # pyright: ignore[reportPrivateUsage]
    plain = fp.render_preview(preview, SOURCES_CONFIRM, offer=OFFER, limit=100_000).split("\n")
    fixed = [line for line in plain if not line.startswith("· ")]
    limit = len("\n".join(fixed)) + 60
    text = fp.render_preview(preview, SOURCES_CONFIRM, limit=limit, offer=OFFER)
    lines = text.split("\n")
    assert lines[0] == plain[0] and lines[-1] == SOURCES_CONFIRM and OFFER in lines
    assert any(line.startswith("Also built on these messages") for line in lines)
    assert any(line.startswith("Not reached:") for line in lines)
    dropped = len([line for line in plain if line.startswith("· ")]) - len(
        [line for line in lines if line.startswith("· ")]
    )
    assert dropped > 0 and f"+{dropped} more lines not shown" in lines
    assert len(text) <= limit


def test_no_preview_or_outcome_field_holds_text_from_the_database() -> None:
    """Item 23: the records carry enums, counts and flags. A field typed `str` would be a way for
    stored text to reach a report."""
    for cls in (fp.ErasurePreview, fp.ForgetOutcome):
        hints = typing.get_type_hints(cls)
        for f in dataclasses.fields(cls):
            assert "str" not in str(hints[f.name]).replace("StrEnum", ""), (cls.__name__, f.name)


def test_the_after_report_uses_the_brussels_date() -> None:
    """Item 25: 24 Oct 2026 22:30 UTC is 00:30 on 25 Oct in Brussels, the night the clocks go
    back."""
    finished = datetime(2026, 10, 24, 22, 30, tzinfo=UTC)
    done = fp.ForgetOutcome(combined(), ReadBack({}, {}, 0, True), None, finished)
    assert fp.render_outcome(done, SOURCES_AGAIN).startswith(
        "Forgot 1 note and erased 2 messages on 2026-10-25:"
    )


@pytest.mark.parametrize(
    ("kind", "store"),
    [
        (fp.ScopeKind.CHAT, ErasureStore.MESSAGES),
        (fp.ScopeKind.NOTE, ErasureStore.NOTES),
        (fp.ScopeKind.CONNECTION, ErasureStore.MESSAGES),
    ],
)
def test_a_finished_forget_says_the_deletion_record_keeps_it_erased_after_a_restore(
    kind: fp.ScopeKind, store: ErasureStore
) -> None:
    """SF-c idea 6: chat, note and connection forgets all end with the line, after what was
    removed; a forget that did not read back clean, or changed nothing, does not claim it."""
    preview = fp.ErasurePreview(
        kind, {store: 4}, {}, (fp.NotReached.BACKUPS,), fp.ManifestState.NOW, NOW
    )
    done = fp.render_outcome(outcome(preview, failure=None, left={}))
    assert fp.MANIFEST_KEEPS_LINE in done
    assert done.index(fp.MANIFEST_KEEPS_LINE) < done.index("Not reached:")
    left = fp.render_outcome(outcome(preview, failure=None, left={store: 1}))
    assert fp.MANIFEST_KEEPS_LINE not in left
    failed = fp.render_outcome(
        outcome(preview, failure=ErrorCategory.VERIFIER_FAILED, left={store: 1})
    )
    assert fp.MANIFEST_KEEPS_LINE not in failed
    nothing = fp.ErasurePreview(kind, {}, {}, (), fp.ManifestState.NOW, NOW)
    assert fp.MANIFEST_KEEPS_LINE not in fp.render_outcome(outcome(nothing, failure=None, left={}))
