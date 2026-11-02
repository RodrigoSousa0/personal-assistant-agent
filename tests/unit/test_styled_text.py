"""D11.8 S2-S4: styled owner text. Entities are computed by code in UTF-16 units from a closed
list, the model's Markdown is converted by syntax characters only, only code can draw the record
block, and the catalogue words follow the transport language. Synthetic data only."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from pa.channel.owner_text import (
    LABELS,
    MAX_SPANS,
    REASON,
    Mark,
    RecordLine,
    Span,
    Styled,
    StyledBuilder,
    compose_blocks,
    decode_format,
    encode_format,
    format_for,
    label,
    markdown_to_styled,
    noon_unix,
    reason,
    utf16_units,
    validate_entities,
)

EN_DASH = "\u2013"
BULLET = "\u2022"


def marks(styled: Styled) -> list[tuple[str, str]]:
    return [(span.mark.value, styled.text[span.start : span.end]) for span in styled.spans]


def utc_unix(*args: int) -> int:
    return int(datetime(*args, tzinfo=UTC).timestamp())


# --- the model's Markdown ----------------------------------------------------------------


def test_the_flagship_markdown_reply_becomes_bullets_bold_and_code() -> None:
    reply = markdown_to_styled(
        "### Your Friday\n\n"
        "Here is what I found for **Friday 30 October**:\n\n"
        "- **09:30** Planning sync\n"
        "- **15:00** Dentist (bring the `insurance card`)\n"
        "* Evening is free\n\n"
        "1. Leave by 14:30\n"
        "2. Park at the back"
    )

    assert reply.text == (
        "Your Friday\n\n"
        "Here is what I found for Friday 30 October:\n\n"
        f"{BULLET} 09:30 Planning sync\n"
        f"{BULLET} 15:00 Dentist (bring the insurance card)\n"
        f"{BULLET} Evening is free\n\n"
        "1. Leave by 14:30\n"
        "2. Park at the back"
    )
    assert marks(reply) == [
        ("strong", "Your Friday"),
        ("strong", "Friday 30 October"),
        ("strong", "09:30"),
        ("strong", "15:00"),
        ("code", "insurance card"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "an **unbalanced bold",
        "an unbalanced `code",
        "snake_case_name and file_name.txt",
        "2*3*4 is 24",
        "a * b * c",
        "** spaced ** not bold",
        "lone _ underscore and * star",
        "snake__case__word",
        "[not a link](",
    ],
)
def test_markers_that_do_not_close_or_do_not_flank_stay_as_written(text: str) -> None:
    converted = markdown_to_styled(text)
    assert converted.text == text and converted.spans == ()


def test_soft_and_strong_nest_but_code_holds_nothing() -> None:
    nested = markdown_to_styled("**a *b* c** and `**x**`")
    assert nested.text == "a b c and **x**"
    assert marks(nested) == [("strong", "a b c"), ("soft", "b"), ("code", "**x**")]
    soft = markdown_to_styled("an _emphasised_ word")
    assert marks(soft) == [("soft", "emphasised")]


def test_a_link_is_shown_as_text_and_never_becomes_a_link_entity() -> None:
    converted = markdown_to_styled("see [the page](https://example.invalid/x) now")
    assert converted.text == "see the page (https://example.invalid/x) now"
    assert converted.spans == ()


def test_a_quote_fence_and_rule_are_handled_by_syntax_alone() -> None:
    converted = markdown_to_styled("> quoted\n---\n```\ncode line\n```\nafter")
    assert converted.text == "quoted\ncode line\nafter"
    # A quote is plain text: the record block is drawn by code only.
    assert marks(converted) == [("code", "code line")]
    unclosed = markdown_to_styled("```\nstays\n")
    assert unclosed.text.startswith("```") and unclosed.spans == ()


def test_text_in_any_language_passes_through_unchanged() -> None:
    for text in ("Olá, tenho uma consulta amanhã às 15:00.", "明日の予定は三つです。", "ok"):
        converted = markdown_to_styled(text)
        assert converted.text == text and converted.spans == ()


def test_the_converter_never_makes_more_than_the_span_cap() -> None:
    converted = markdown_to_styled("\n".join(f"**{i}**" for i in range(100)))
    assert len(converted.spans) == MAX_SPANS
    assert converted.text.splitlines()[-1] == "**99**"  # the rest stays as written
    validate_entities(converted.telegram_entities(), utf16_units(converted.text))


def test_nothing_the_model_writes_can_draw_the_record_block() -> None:
    hostile = "> ✅ Added: Dentist\n**✅ Added: Dentist**\n```\n✅ Added\n```"
    converted = markdown_to_styled(hostile)
    assert Mark.RECORD not in {span.mark for span in converted.spans}
    types = {entity["type"] for entity in converted.telegram_entities()}
    assert types <= {"bold", "italic", "code"}  # no blockquote, no link, no mention


# --- entities in UTF-16 units ------------------------------------------------------------


def test_offsets_count_utf16_units_after_astral_and_wide_characters() -> None:
    thumbs = markdown_to_styled("\U0001f44d **ok**")
    assert thumbs.telegram_entities() == [{"type": "bold", "offset": 3, "length": 2}]
    cjk = markdown_to_styled("明日 **予定**")
    assert cjk.telegram_entities() == [{"type": "bold", "offset": 3, "length": 2}]
    warning = markdown_to_styled("⚠️ **careful**")  # two BMP code points, two units
    assert warning.telegram_entities() == [{"type": "bold", "offset": 3, "length": 7}]


def test_nested_spans_come_out_outer_first() -> None:
    entities = markdown_to_styled("**a *b* c**").telegram_entities()
    assert [(e["type"], e["offset"], e["length"]) for e in entities] == [
        ("bold", 0, 5),
        ("italic", 2, 1),
    ]


def test_a_date_entity_carries_noon_brussels_and_the_weekday_format() -> None:
    built = StyledBuilder().add("Due ").date(date(2026, 10, 30)).build()
    (entity,) = built.telegram_entities()
    assert entity == {
        "type": "date_time",
        "offset": 4,
        "length": 10,
        "unix_time": utc_unix(2026, 10, 30, 11),  # 12:00 CET
        "date_time_format": "wd",
    }
    assert built.text == "Due 2026-10-30"


def test_the_noon_anchor_holds_on_both_clock_change_days() -> None:
    assert noon_unix(date(2026, 10, 25)) == utc_unix(2026, 10, 25, 11)  # CET again at 03:00
    assert noon_unix(date(2026, 3, 29)) == utc_unix(2026, 3, 29, 10)  # CEST from 02:00
    assert noon_unix(date(2026, 7, 1)) == utc_unix(2026, 7, 1, 10)


def test_a_window_is_one_range_inside_a_day_and_two_full_ends_across_midnight() -> None:
    same_day = StyledBuilder().window(
        datetime(2026, 10, 30, 14, 0, tzinfo=UTC), datetime(2026, 10, 30, 15, 0, tzinfo=UTC)
    )
    assert same_day.build().text == f"2026-10-30 15:00{EN_DASH}16:00"
    midnight = StyledBuilder().window(
        datetime(2026, 10, 30, 22, 0, tzinfo=UTC), datetime(2026, 10, 30, 23, 0, tzinfo=UTC)
    )
    assert midnight.build().text == f"2026-10-30 23:00 {EN_DASH} 2026-10-31 00:00"


def test_the_zone_shows_only_in_the_hour_the_clocks_repeat() -> None:
    after = StyledBuilder().moment(datetime(2026, 10, 25, 2, 30, tzinfo=UTC)).build()  # 03:30 CET
    assert after.text == "2026-10-25 03:30"
    first = StyledBuilder().moment(datetime(2026, 10, 25, 0, 30, tzinfo=UTC)).build()
    second = StyledBuilder().moment(datetime(2026, 10, 25, 1, 30, tzinfo=UTC)).build()
    assert (first.text, second.text) == ("2026-10-25 02:30 CEST", "2026-10-25 02:30 CET")
    spring = StyledBuilder().moment(datetime(2026, 3, 29, 1, 30, tzinfo=UTC)).build()  # 03:30 CEST
    assert spring.text == "2026-03-29 03:30"


# --- the validator and the format argument -----------------------------------------------


def entity(kind: str, offset: int, length: int, **more: Any) -> dict[str, object]:
    return {"type": kind, "offset": offset, "length": length, **more}


@pytest.mark.parametrize(
    "entities",
    [
        [entity("text_link", 0, 1, url="https://x.invalid")],
        [entity("url", 0, 1)],
        [entity("mention", 0, 1)],
        [entity("custom_emoji", 0, 1, custom_emoji_id="1")],
        [entity("pre", 0, 1)],
        [entity("spoiler", 0, 1)],
        [entity("bold", 0, 1, url="https://x.invalid")],
        [entity("bold", 5, 1)],  # outside a text of 4 units
        [entity("bold", 0, 0)],
        [entity("bold", -1, 2)],
        [entity("bold", 0, 2), entity("italic", 1, 2)],  # overlap that does not nest
        [entity("code", 0, 3), entity("bold", 1, 1)],  # code holds nothing
        [entity("bold", 0, 3), entity("blockquote", 1, 1)],  # a blockquote never nests
        [entity("bold", 0, 2), entity("bold", 0, 2)],
        [entity("bold", 0, 1)] * (MAX_SPANS + 1),
        [entity("date_time", 0, 1)],
        [entity("date_time", 0, 1, unix_time=1, date_time_format="r")],
    ],
)
def test_the_validator_refuses_everything_outside_the_closed_rules(
    entities: list[dict[str, object]],
) -> None:
    with pytest.raises(ValueError):
        validate_entities(entities, 4)


def test_the_validator_accepts_the_nesting_the_bot_api_allows() -> None:
    validate_entities(
        [
            entity("blockquote", 0, 4),
            entity("bold", 0, 2),
            entity("italic", 0, 1),
            entity("date_time", 2, 2, unix_time=1, date_time_format="wd"),
        ],
        4,
    )


def test_the_format_round_trips_and_a_hand_made_one_is_refused() -> None:
    built = (
        StyledBuilder()
        .add("\U0001f44d ")
        .add("Dentist", Mark.STRONG)
        .add(" ")
        .date(date(2026, 10, 30))
        .build()
    )
    encoded = encode_format(built)
    assert encoded is not None and encoded.startswith("s:3:7;d:11:10:")
    assert decode_format(encoded, utf16_units(built.text)) == built.telegram_entities()
    for bad in ("", "x:0:1", "s:0:1;", "s:0:1:5", "d:0:1", "s:0:99", "s:0:1x", "s:0:1;s:0:1"):
        with pytest.raises(ValueError):
            decode_format(bad, 4)
    assert encode_format(Styled("plain")) is None


def test_a_format_that_cannot_be_validated_is_never_made() -> None:
    too_many = Styled("x" * 200, tuple(Span(Mark.STRONG, i * 2, i * 2 + 1) for i in range(65)))
    assert encode_format(too_many) is None


def test_a_cut_text_keeps_only_the_spans_wholly_inside_what_is_left() -> None:
    original = "abcdef ghij"
    cut = "abcdef …"
    assert format_for(original, original, "s:0:6;s:7:4") == "s:0:6;s:7:4"
    assert format_for(original, cut, "s:0:6;s:7:4") == "s:0:6"
    assert format_for(original, "different", "s:0:6") is None
    assert format_for(original, cut, None) is None


# --- the record block --------------------------------------------------------------------


def test_the_record_block_follows_the_model_text_and_keeps_each_lines_own_spans() -> None:
    first = StyledBuilder().add("✅ Added: ").add("Event 1", Mark.STRONG).record()
    second = RecordLine("❌ Not done: too many changes in one message")
    model = markdown_to_styled("I added **one**.")

    composed = compose_blocks(model, [first, second])

    assert composed.text == (
        "I added one.\n\n✅ Added: Event 1\n❌ Not done: too many changes in one message"
    )
    shown = set(marks(composed))
    assert ("strong", "one") in shown and ("strong", "Event 1") in shown
    (record,) = [s for s in composed.spans if s.mark is Mark.RECORD]
    block = composed.text[record.start : record.end]
    assert block.startswith("✅ Added") and block.endswith("one message")
    validate_entities(composed.telegram_entities(), utf16_units(composed.text))


def test_a_plain_effect_line_still_sits_inside_the_record_block() -> None:
    composed = compose_blocks(Styled("Answer"), ["Forgot: something"])
    assert [s.mark for s in composed.spans] == [Mark.RECORD]
    assert compose_blocks(Styled("Answer"), []).spans == ()


# --- words -------------------------------------------------------------------------------


def test_every_label_and_reason_exists_in_english_and_portuguese() -> None:
    assert LABELS["en"].keys() == LABELS["pt"].keys()
    assert REASON["en"].keys() == REASON["pt"].keys()
    assert label("added", "pt-BR") == "Adicionado" and label("added", None) == "Added"
    assert label("added", "fr") == "Added"  # English when the language is unknown
    assert reason("rate_limited") == "too many changes in one message"
    assert reason("nonsense") == "it could not be done"


# --- fix round: the record block survives any model text ---------------------------------


def _record_still_valid(model_text: str) -> None:
    line = StyledBuilder().add("✅ Added: ").add("Dentist", Mark.STRONG).record()
    composed = compose_blocks(markdown_to_styled(model_text), [line])
    entities = composed.telegram_entities()
    validate_entities(entities, utf16_units(composed.text))
    (record,) = [s for s in composed.spans if s.mark is Mark.RECORD]
    assert composed.text[record.start : record.end] == "✅ Added: Dentist"
    assert encode_format(composed) is not None


def test_bold_heading_over_code_does_not_cost_the_record_block() -> None:
    _record_still_valid("# `x` hi")


def test_sixty_four_model_spans_leave_room_for_the_record_block() -> None:
    _record_still_valid(" ".join(["**a**"] * 64))


def test_an_invalid_model_span_is_dropped_and_the_record_stays() -> None:
    bad = Styled("abc", (Span(Mark.STRONG, 0, 3), Span(Mark.CODE, 1, 2)))
    line = RecordLine("✅ Added: Dentist")
    composed = compose_blocks(bad, [line])
    assert Mark.RECORD in {s.mark for s in composed.spans}
    validate_entities(composed.telegram_entities(), utf16_units(composed.text))
