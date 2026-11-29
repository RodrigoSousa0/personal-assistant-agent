"""H1b-B: the typed preview parts of an approval or confirmation card (AD-38 S6, N2)."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

import pytest

from pa.actions.policy import CAPABILITIES
from pa.channel import card_parts as cp
from pa.channel.card_parts import Origin, Part, ValueSource
from pa.channel.edit_confirm import EditKind, HeldEdit
from pa.core.models import CapabilityId
from pa.core.results import ErrorCategory, PaError

CALENDAR = (
    CapabilityId.CALENDAR_MOVE_EVENT,
    CapabilityId.CALENDAR_CREATE_EVENT,
    CapabilityId.CALENDAR_DELETE_EVENT,
)
ARGS: dict[CapabilityId, dict[str, Any]] = {
    CapabilityId.CALENDAR_MOVE_EVENT: {
        "calendar_id": "cal-1",
        "event_id": "ev-1",
        "etag": "etag-1",
        "title": "Team sync",
        "start": "2026-11-24T13:00:00Z",
        "end": "2026-11-24T14:00:00Z",
    },
    CapabilityId.CALENDAR_CREATE_EVENT: {
        "calendar_id": "cal-1",
        "event_key": "key-one",
        "title": "Team sync",
        "start": "2026-11-24T13:00:00Z",
        "end": "2026-11-24T14:00:00Z",
    },
    CapabilityId.CALENDAR_DELETE_EVENT: {
        "calendar_id": "cal-1",
        "event_key": "ev-1",
        "etag": "etag-1",
        "title": "Team sync",
        "start": "2026-11-24T13:00:00Z",
    },
}
CHANGES = {
    "title": "Other title",
    "start": "2026-11-25T09:00:00Z",
    "end": "2026-11-25T10:30:00Z",
}


def _text(parts: list[Part]) -> str:
    return "".join(p.text for p in parts)


def _calendar(
    cap: CapabilityId, args: dict[str, Any], origin: Origin = Origin.THIRD_PARTY
) -> list[Part]:
    return cp.action_parts(cap, args, title_origin=origin)


# --- B1 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cap", CALENDAR)
def test_b1_every_provider_field_is_shown_or_fixed_by_code(cap: CapabilityId) -> None:
    spec = CAPABILITIES[cap]
    fixed = set(cp.FIXED_BY_CODE[cap])
    assert spec.arguments | spec.optional_arguments == set(cp.SHOWN_FIELDS[cap]) | fixed
    assert not set(cp.SHOWN_FIELDS[cap]) & fixed
    assert all(reason for reason in cp.FIXED_BY_CODE[cap].values())


@pytest.mark.parametrize("cap", CALENDAR)
def test_b1_each_shown_field_really_changes_the_rendering(cap: CapabilityId) -> None:
    base = _text(_calendar(cap, ARGS[cap]))
    for field in cp.SHOWN_FIELDS[cap]:
        assert _text(_calendar(cap, {**ARGS[cap], field: CHANGES[field]})) != base, field


@pytest.mark.parametrize("cap", CALENDAR)
def test_b1_fixed_fields_never_appear_in_the_text(cap: CapabilityId) -> None:
    text = _text(_calendar(cap, ARGS[cap]))
    for field in cp.FIXED_BY_CODE[cap]:
        assert str(ARGS[cap][field]) not in text


def test_b1_notify_owner_has_no_card() -> None:
    with pytest.raises(PaError) as err:
        cp.action_parts(CapabilityId.NOTIFY_OWNER, {"template": "x", "text": "y"})
    assert err.value.category is ErrorCategory.INVALID_INPUT
    assert CapabilityId.NOTIFY_OWNER not in cp.FIXED_BY_CODE


def test_b1_missing_or_extra_argument_raises() -> None:
    cap = CapabilityId.CALENDAR_CREATE_EVENT
    short = {k: v for k, v in ARGS[cap].items() if k != "end"}
    with pytest.raises(PaError):
        _calendar(cap, short)
    with pytest.raises(PaError):
        _calendar(cap, {**ARGS[cap], "attendees": "x@y.z"})


def test_b1_action_labels_cover_every_card_capability_in_both_languages() -> None:
    for language in ("en", "pt"):
        for cap in CALENDAR:
            assert cp.action_label(cap, language)
    delete = CapabilityId.CALENDAR_DELETE_EVENT
    assert cp.action_label(delete, "xx") == cp.action_label(delete, "en")
    with pytest.raises(PaError):
        cp.action_label(CapabilityId.NOTIFY_OWNER, "en")


def test_times_are_formatted_by_code_in_the_owner_zone() -> None:
    cap = CapabilityId.CALENDAR_CREATE_EVENT
    text = _text(_calendar(cap, ARGS[cap]))
    assert "2026-11-24 14:00" in text and "2026-11-24 15:00" in text


# --- B2 ------------------------------------------------------------------------------------------

SUBJECT = cp.Quoted("Buy tickets", Origin.MODEL)


def _edit(kind: EditKind) -> HeldEdit:
    return HeldEdit(
        kind=kind,
        target="t1",
        revision="1",
        text="new text",
        when="2026-12-01T09:00:00Z",
        step_id="s1",
    )


@pytest.mark.parametrize("kind", list(EditKind))
def test_b2_every_edit_kind_renders(kind: EditKind) -> None:
    parts = cp.edit_parts(_edit(kind), subject=SUBJECT)
    assert parts and all(isinstance(p, Part) for p in parts)
    assert any(p.t == "fixed" and p.text.strip() for p in parts)


def test_b2_the_renderer_table_is_exactly_the_edit_kinds() -> None:
    assert frozenset(EditKind) == cp.EDIT_KINDS_RENDERED


def test_b2_edit_needing_a_subject_without_one_raises() -> None:
    with pytest.raises(PaError):
        cp.edit_parts(_edit(EditKind.TASK_DONE))


def test_b2_unknown_edit_kind_raises() -> None:
    class Fake:
        kind = "task_teleport"
        text = ""
        when = ""

    with pytest.raises(PaError):
        cp.edit_parts(Fake(), subject=SUBJECT)  # type: ignore[arg-type]  # deliberately wrong


def test_b2_site_renders_every_field() -> None:
    parts = cp.site_parts(
        host="docs.example.org",
        host_source=ValueSource.CHAT_SITE_HOST,
        scheme="https",
        start_path="/guide",
        prefixes=("/guide", "/ref"),
        refresh_hours=24,
    )
    text = _text(parts)
    for needle in ("docs.example.org", "https", "/guide", "/ref", "24"):
        assert needle in text


def test_b2_other_kinds_render() -> None:
    assert "Mail account" in _text(cp.source_disconnect_parts("Mail account"))
    workflow = cp.workflow_on_parts(
        name="Weekly review", version=3, goal="Plan the week", steps=("Collect", "Plan")
    )
    text = _text(workflow)
    for needle in ("Weekly review", "3", "Plan the week", "Collect", "Plan"):
        assert needle in text
    assert "undo-me" in _text(cp.skill_undo_parts("undo-me"))


def test_b2_no_command_renderer_here() -> None:
    assert not hasattr(cp, "command_parts")


# --- B3 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "origin"),
    [
        (ValueSource.INVITE_TITLE, Origin.THIRD_PARTY),
        (ValueSource.SOURCE_TASK_TITLE, Origin.THIRD_PARTY),
        (ValueSource.PAGE_TEXT, Origin.THIRD_PARTY),
        (ValueSource.CHAT_TOOL_TITLE, Origin.MODEL),
        (ValueSource.NOTE_TEXT, Origin.MODEL),
        (ValueSource.CHAT_SITE_HOST, Origin.MODEL),
        (ValueSource.LEARNED_SKILL, Origin.MODEL),
        (ValueSource.LEARNED_WORKFLOW, Origin.MODEL),
        (ValueSource.COMMAND_ARGUMENT, Origin.OWNER),
        (ValueSource.UNKNOWN, Origin.THIRD_PARTY),
    ],
)
def test_b3_origin_of_each_source(source: ValueSource, origin: Origin) -> None:
    assert cp.origin_of(source) is origin
    assert set(ValueSource) == set(cp.ORIGIN_OF_SOURCE)


def test_b3_least_trusted_wins() -> None:
    assert cp.least_trusted(Origin.OWNER, Origin.MODEL) is Origin.MODEL
    assert cp.least_trusted(Origin.MODEL, Origin.THIRD_PARTY, Origin.OWNER) is Origin.THIRD_PARTY
    assert cp.least_trusted(Origin.OWNER) is Origin.OWNER
    with pytest.raises(ValueError):
        cp.least_trusted()


def _origins(parts: list[Part]) -> set[str | None]:
    return {p.origin for p in parts if p.t == "quoted"}


def test_b3_origins_reach_the_parts() -> None:
    cap = CapabilityId.CALENDAR_CREATE_EVENT
    invite = cp.action_parts(cap, ARGS[cap], title_origin=cp.origin_of(ValueSource.INVITE_TITLE))
    assert [p.origin for p in invite if p.t == "quoted"] == ["third_party"]
    kwargs: dict[str, Any] = {
        "host": "a.example.org",
        "scheme": "https",
        "start_path": "/",
        "prefixes": ("/",),
        "refresh_hours": 12,
    }
    chat = cp.site_parts(host_source=ValueSource.CHAT_SITE_HOST, **kwargs)
    assert _origins(chat) == {"model"}
    typed = cp.site_parts(host_source=ValueSource.COMMAND_ARGUMENT, **kwargs)
    assert _origins(typed) == {"owner"}
    note_origin = cp.origin_of(ValueSource.NOTE_TEXT)
    note = cp.edit_parts(
        _edit(EditKind.NOTE_UPDATE),
        subject=cp.Quoted("old note", note_origin),
        text_origin=note_origin,
    )
    assert _origins(note) == {"model"}
    source_task = cp.Quoted("Pay invoice", cp.origin_of(ValueSource.SOURCE_TASK_TITLE))
    done = cp.edit_parts(_edit(EditKind.TASK_DONE), subject=source_task)
    assert _origins(done) == {"third_party"}


def test_b3_fixed_parts_carry_no_origin_and_are_never_altered() -> None:
    for cap in CALENDAR:
        for part in _calendar(cap, ARGS[cap]):
            if part.t == "fixed":
                assert part.origin is None and part.altered is False
            else:
                assert part.origin is not None


def test_b3_malformed_parts_are_refused() -> None:
    with pytest.raises(ValueError):
        Part(t="quoted", origin=None, text="x", altered=False)
    with pytest.raises(ValueError):
        Part(t="fixed", origin=Origin.MODEL.value, text="x", altered=False)


# --- B4 ------------------------------------------------------------------------------------------


def test_b4_long_workflow_step_and_max_title_appear_whole() -> None:
    step = " ".join(["w" * 189] * 10)  # 1,899 characters
    parts = cp.workflow_on_parts(name="n", version=1, goal="g", steps=(step,))
    assert step in [p.text for p in parts]
    assert not any(p.altered for p in parts)
    title = "t" * 120
    cap = CapabilityId.CALENDAR_CREATE_EVENT
    shown = _calendar(cap, {**ARGS[cap], "title": title})
    assert title in [p.text for p in shown]
    assert not any(p.altered for p in shown)


def test_b4_bidi_control_is_marked_altered_on_that_part_only() -> None:
    stored = "Pay ‮evil‬ now"
    cap = CapabilityId.CALENDAR_CREATE_EVENT
    parts = _calendar(cap, {**ARGS[cap], "title": stored})
    altered = [p for p in parts if p.altered]
    assert len(altered) == 1 and altered[0].t == "quoted"
    assert "‮" not in altered[0].text and altered[0].text != stored
    assert all(not p.altered for p in parts if p is not altered[0])


def test_b4_clean_value_is_not_altered_and_equals_stored() -> None:
    part = cp.quoted_part("Team sync", Origin.OWNER)
    assert part.text == "Team sync" and part.altered is False


def test_b4_cleaning_that_empties_a_value_is_marked() -> None:
    assert cp.quoted_part("‮​", Origin.MODEL).altered is True


def test_b4_to_dict_is_the_contract_shape() -> None:
    part = cp.quoted_part("x", Origin.THIRD_PARTY)
    assert part.to_dict() == {"t": "quoted", "origin": "third_party", "text": "x", "altered": False}
    assert cp.fixed_part("y").to_dict() == {
        "t": "fixed",
        "origin": None,
        "text": "y",
        "altered": False,
    }


# --- B5 ------------------------------------------------------------------------------------------


def test_b5_model_prose_never_reaches_a_part() -> None:
    marker = "MARKER-MODEL-PROSE-42"
    edit = HeldEdit(
        kind=EditKind.TASK_SNOOZE,
        target="t1",
        revision="1",
        when="2026-12-01T09:00:00Z",
        preview=f"Snooze it. {marker}",
        message_id=marker,
        turn_id=marker,
    )
    parts = cp.edit_parts(edit, subject=SUBJECT)
    assert all(marker not in p.text for p in parts)


def test_b5_renderers_take_no_reply_argument() -> None:
    fns: list[Callable[..., list[Part]]] = [
        cp.action_parts,
        cp.edit_parts,
        cp.site_parts,
        cp.source_disconnect_parts,
        cp.workflow_on_parts,
        cp.skill_undo_parts,
    ]
    for fn in fns:
        names = set(inspect.signature(fn).parameters)
        assert not names & {"reply", "reply_text", "preview", "prose", "model_text"}


def test_window_json_for_a_due_time_renders_typed_values() -> None:
    when = (
        '{"start":"2026-12-01T09:00:00Z","end":null,"start_day":null,"end_day":null,'
        '"zone":null,"label":null,"uncertain":false}'
    )
    parts = cp.edit_parts(
        HeldEdit(kind=EditKind.TASK_RESCHEDULE, target="t", revision="1", when=when),
        subject=SUBJECT,
    )
    assert "2026-12-01 10:00" in _text(parts)


def test_window_label_is_quoted_third_party() -> None:
    when = (
        '{"start":null,"end":null,"start_day":null,"end_day":null,'
        '"zone":null,"label":"Natal","uncertain":true}'
    )
    parts = cp.edit_parts(
        HeldEdit(kind=EditKind.TASK_RESCHEDULE, target="t", revision="1", when=when),
        subject=SUBJECT,
    )
    assert any(p.t == "quoted" and p.text == "Natal" and p.origin == "third_party" for p in parts)
