"""D8.2: the month-timeline generator is deterministic, carries zones through the 25 Oct 2026
clock change and keeps every split in its own namespace (plan 15.1, 24.8).

Everything here is synthetic. The hidden splits only ever appear as placeholder scaffolding built
from their own pseudo-words; no case content for them exists in this repository.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import zoneinfo
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pa.connectors.fixture_chat import load_fixture
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.manifest import Split
from pa.evaluation.splits import SPLIT_NAMESPACE
from pa.evaluation.timelines import (
    BACKGROUND_MESSAGES,
    DEFAULT_MONTH_END,
    MONTH_DAYS,
    NAMESPACES,
    TemplateFrame,
    TemplatePack,
    Timeline,
    default_pack,
    generate_timeline,
    namespace_collisions,
    pack_collisions,
    placeholder_pack,
)

BRUSSELS = zoneinfo.ZoneInfo("Europe/Brussels")
SEED = 7
FAMILY = {
    Split.DEVELOPMENT: "fam-dev-01",
    Split.PROMOTION: "fam-prm-01",
    Split.PILOT: "fam-plt-01",
    Split.FINAL: "fam-fin-01",
}
# Pinned so a change to the generator (or to the platform's zone data) is a visible decision:
# the same input must give the same bytes on every machine, not merely within one run.
PINNED_HASH = "sha256:bad1f6457127daf2629aa4d89a3e5f999419f36ba0a24dc43e9d1ffc2e4681bb"


def make(
    split: Split,
    seed: int = SEED,
    *,
    variant: int = 0,
    month_end: datetime = DEFAULT_MONTH_END,
) -> Timeline:
    return generate_timeline(split, FAMILY[split], seed, variant=variant, month_end=month_end)


# --- determinism -------------------------------------------------------------------------------


def test_the_same_input_gives_the_same_bytes() -> None:
    first = make(Split.DEVELOPMENT)
    second = make(Split.DEVELOPMENT)
    assert first.canonical_bytes() == second.canonical_bytes()
    assert first.content_hash() == second.content_hash()


def test_a_different_seed_or_variant_changes_the_bytes() -> None:
    base = make(Split.DEVELOPMENT)
    assert make(Split.DEVELOPMENT, SEED + 1).canonical_bytes() != base.canonical_bytes()
    assert make(Split.DEVELOPMENT, variant=1).canonical_bytes() != base.canonical_bytes()


def test_the_bytes_do_not_depend_on_the_interpreter_hash_seed() -> None:
    """`random` and `hash()` would break this; the generator uses a hash counter instead."""
    code = (
        "from pa.evaluation.timelines import generate_timeline\n"
        "from pa.evaluation.manifest import Split\n"
        f"print(generate_timeline(Split.DEVELOPMENT, 'fam-dev-01', {SEED}).content_hash())\n"
    )
    outputs = set()
    for hash_seed in ("1", "2"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        done = subprocess.run(  # noqa: S603  # fixed interpreter and code, no user input
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        outputs.add(done.stdout.strip())
    assert outputs == {make(Split.DEVELOPMENT).content_hash()}


def test_a_pinned_timeline_hash_catches_an_unrecorded_generator_change() -> None:
    assert make(Split.DEVELOPMENT).content_hash() == PINNED_HASH


# --- the month and its zones -------------------------------------------------------------------


def test_a_timeline_is_one_month_of_messages_before_its_end() -> None:
    end = datetime(2026, 11, 9, tzinfo=UTC)
    timeline = make(Split.DEVELOPMENT, month_end=end)
    assert timeline.window_end == end
    assert timeline.window_end - timeline.window_start <= timedelta(days=MONTH_DAYS + 1)
    assert len(timeline.messages) >= BACKGROUND_MESSAGES
    instants = [m.instant for m in timeline.messages]
    assert instants == sorted(instants)
    assert all(timeline.window_start <= i < end for i in instants)  # nothing from the future


def test_every_time_carries_its_zone_and_the_right_offset() -> None:
    timeline = make(Split.DEVELOPMENT)
    for message in timeline.messages:
        stamp = datetime.fromisoformat(message.sent_at)
        assert stamp.utcoffset() is not None
        assert message.sender_zone == "Europe/Brussels"
        assert stamp.utcoffset() == stamp.astimezone(BRUSSELS).utcoffset()


def test_the_window_straddles_the_25_october_clock_change_and_keeps_it_in_order() -> None:
    timeline = make(Split.DEVELOPMENT, month_end=datetime(2026, 11, 3, tzinfo=UTC))
    offsets = {m.sent_at[-6:] for m in timeline.messages}
    assert {"+02:00", "+01:00"} <= offsets  # both sides of the change are present
    change_day = [m for m in timeline.messages if m.sent_at.startswith("2026-10-25T02:")]
    before, after = change_day[0], change_day[-1]
    assert (before.sent_at[-6:], after.sent_at[-6:]) == ("+02:00", "+01:00")
    # The wall clock runs backwards (02:40 then 02:20) but the instants stay ordered.
    assert after.sent_at[11:16] < before.sent_at[11:16]
    assert after.instant - before.instant == timedelta(minutes=40)


def test_a_window_that_misses_the_change_does_not_invent_the_change_day_messages() -> None:
    timeline = make(Split.DEVELOPMENT, month_end=datetime(2026, 10, 10, tzinfo=UTC))
    assert not any(m.sent_at.startswith("2026-10-25T02:") for m in timeline.messages)


# --- variants ----------------------------------------------------------------------------------


def test_counterfactual_variants_stay_in_one_family_and_one_group() -> None:
    zero, one, two = (make(Split.DEVELOPMENT, variant=v) for v in range(3))
    assert {t.family_id for t in (zero, one, two)} == {"fam-dev-01"}
    assert {t.dependency_group_id for t in (zero, one, two)} == {"grp-dev-01"}
    assert zero.contacts == one.contacts == two.contacts  # one world, several branches
    assert zero.owner_handle == one.owner_handle
    ids = [m.provider_message_id for t in (zero, one, two) for m in t.messages]
    assert len(ids) == len(set(ids))  # a branch never reuses another branch's message ID
    assert [m.text for m in zero.messages] != [m.text for m in one.messages]


# --- namespaces --------------------------------------------------------------------------------


def test_namespace_tokens_and_name_letters_are_disjoint_by_construction() -> None:
    tokens = [SPLIT_NAMESPACE[s] for s in Split]
    assert [NAMESPACES[s].marker for s in Split] == tokens
    for first, second in itertools.permutations(tokens, 2):
        assert not first.startswith(second)
    onsets = [set(NAMESPACES[s].onsets) for s in Split]
    for first, second in itertools.combinations(onsets, 2):
        assert first.isdisjoint(second)


@pytest.mark.parametrize(("first", "second"), list(itertools.combinations(list(Split), 2)))
def test_two_splits_with_the_same_seed_share_no_identity_template_or_prefix(
    first: Split, second: Split
) -> None:
    a, b = make(first), make(second)  # same seed, each split's own default pack
    assert a.seed == b.seed
    assert namespace_collisions(a, b) == ()
    assert pack_collisions(default_pack(first), default_pack(second)) == ()
    # The strongest form: not one string anywhere in one timeline occurs in the other.
    strings_a = {m.provider_message_id for m in a.messages} | {c.handle for c in a.contacts}
    strings_b = {m.provider_message_id for m in b.messages} | {c.handle for c in b.contacts}
    assert strings_a.isdisjoint(strings_b)
    assert {c.name for c in a.contacts}.isdisjoint({c.name for c in b.contacts})


def test_the_collision_check_is_not_vacuous() -> None:
    """Copy one split's material into another and the check must say what was shared."""
    dev = make(Split.DEVELOPMENT)
    pack = default_pack(Split.DEVELOPMENT)
    cloned = TemplatePack(
        split=Split.PROMOTION,
        label="a pack that copies the development texts",
        frames=tuple(
            TemplateFrame(template_id=f"prm-{i:02d}", text=f.text)
            for i, f in enumerate(pack.frames)
        ),
        lexicon=pack.lexicon,
    )
    assert pack_collisions(pack, cloned) != ()
    leaky = generate_timeline(Split.PROMOTION, "fam-prm-01", SEED, pack=cloned)
    problems = " ".join(namespace_collisions(dev, leaky))
    assert "shared template texts" in problems
    assert "shared place lexicon entries" in problems

    same_identities = leaky.model_copy(
        update={
            "contacts": dev.contacts,
            "owner_handle": dev.owner_handle,
            "marker": dev.marker,
            "chat_ids": dev.chat_ids,
        }
    )
    problems = " ".join(namespace_collisions(dev, same_identities))
    assert "namespace tokens are equal" in problems
    assert "shared handle values" in problems
    assert "shared chat ID values" in problems
    assert "shared person name values" in problems


def test_a_shared_leading_phrase_counts_as_a_shared_prefix() -> None:
    dev = make(Split.DEVELOPMENT)
    other = make(Split.PROMOTION)
    first_words = " ".join(dev.messages[0].text.split()[:4])
    echoed = other.messages[0].model_copy(update={"text": first_words + " and then more words"})
    leaky = other.model_copy(update={"messages": (echoed, *other.messages[1:])})
    assert any("shared message prefixes" in p for p in namespace_collisions(dev, leaky))


def test_a_family_must_carry_its_own_splits_token() -> None:
    with pytest.raises(PaError) as caught:
        generate_timeline(Split.PROMOTION, "fam-dev-01", SEED)
    assert caught.value.category is ErrorCategory.INVALID_INPUT
    with pytest.raises(PaError):
        generate_timeline(Split.PROMOTION, "fam-prm-dev-01", SEED)  # carries two tokens


def test_a_pack_for_another_split_is_refused() -> None:
    with pytest.raises(PaError, match="another split"):
        generate_timeline(Split.PROMOTION, "fam-prm-01", SEED, pack=default_pack(Split.PILOT))


def test_every_generated_identifier_carries_only_its_own_token() -> None:
    for split in Split:
        timeline = make(split)
        token = SPLIT_NAMESPACE[split]
        others = {SPLIT_NAMESPACE[s] for s in Split if s is not split}
        identifiers = [
            timeline.connection_id,
            timeline.owner_handle,
            timeline.control_chat_id,
            *timeline.chat_ids,
            *(c.handle for c in timeline.contacts),
            *(m.provider_message_id for m in timeline.messages),
        ]
        for identifier in identifiers:
            parts = set(identifier.replace("-", "_").split("_"))
            assert token in parts
            assert not parts & others


def test_the_placeholder_pack_is_scaffolding_not_content() -> None:
    for split in Split:
        pack = placeholder_pack(split)
        assert all(f.template_id.startswith(SPLIT_NAMESPACE[split] + "-") for f in pack.frames)
        letters = set(NAMESPACES[split].onsets) | set("aeiou")
        words = [w for f in pack.frames for w in f.text.replace("{", " ").replace("}", " ").split()]
        pseudo = [w for w in words if w not in {"name", "thing", "place", "day", "time"}]
        assert pseudo and all(set(w) <= letters for w in pseudo)


def test_a_pack_with_a_bad_id_slot_or_lexicon_is_refused() -> None:
    good = placeholder_pack(Split.PILOT)
    bad_id = [TemplateFrame(template_id="dev-ph-99", text=good.frames[0].text), *good.frames[1:]]
    with pytest.raises(ValueError, match="namespace token"):
        TemplatePack(split=Split.PILOT, label="x", frames=tuple(bad_id), lexicon=good.lexicon)
    bad_slot = [TemplateFrame(template_id="plt-ph-99", text="hello {secret}"), *good.frames[1:]]
    with pytest.raises(ValueError, match="slot that does not exist"):
        TemplatePack(split=Split.PILOT, label="x", frames=tuple(bad_slot), lexicon=good.lexicon)
    with pytest.raises(ValueError, match="lexicon"):
        TemplatePack(split=Split.PILOT, label="x", frames=good.frames, lexicon={"place": ("a",)})


# --- the fixture adapter accepts what the generator writes --------------------------------------


def test_the_fixture_file_loads_through_the_chat_adapter(tmp_path: Path) -> None:
    import json

    timeline = make(Split.DEVELOPMENT)
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(timeline.fixture()), encoding="utf-8")
    chat = load_fixture(path)
    messages = list(chat.messages())
    assert len(messages) == len(timeline.messages)
    assert chat.owner_handle == timeline.owner_handle
    assert chat.control_chat_id == timeline.control_chat_id
    assert chat.selected_chat_ids == set(timeline.chat_ids)
    assert [m.sent_at for m in messages] == [m.instant for m in timeline.messages]
    assert any(m.from_me for m in messages)  # the owner speaks in the history too
