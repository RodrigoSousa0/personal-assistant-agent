"""Deterministic month timelines with split-specific namespaces (D8.2, plan 15.1, 24.8).

`generate_timeline(split, family_id, seed)` returns one month of synthetic source history for a
family: fictional contacts, chats and background chatter, with times that carry the Europe/Brussels
zone and straddle the 25 Oct 2026 clock change (03:00 -> 02:00). Same input, same bytes: the
random stream is a hash counter, not `random`, so no Python version can change it.

Namespaces keep splits apart by construction rather than by review:

* **Identities** (handles, chat and message IDs, connection ID) carry the split's token as a
  delimited component, and generated person names use a letter inventory (onsets) that no other
  split uses, so two splits can never produce the same name.
* **Templates** are `TemplatePack` frames whose IDs carry the token. The repository ships one
  real pack, for the development split. A hidden split's pack is written by the custodian and
  lives in the custodian root; `placeholder_pack` only builds structure-free scaffolding from the
  split's own pseudo-words so the plumbing can be exercised without writing any case content.
* **Shared prefixes** (token, ID prefix, the first words of a message) are compared by
  `namespace_collisions`, which the custodian runs over every pair of splits before freezing.

Counterfactual variants (`variant=1, 2, ...`) of one family keep its identities and its
dependency group and change only the events, so they stay grouped inside the family.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zoneinfo
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import Field, ValidationError, model_validator

from pa.core.canonical import payload_hash
from pa.core.models import NonNegativeInt, Sha256, Text
from pa.core.results import ErrorCategory, PaError
from pa.evaluation.gold import find_repository_root
from pa.evaluation.manifest import (
    EvalModel,
    Identifier,
    Split,
    describe_validation_error,
    read_json_file,
)
from pa.evaluation.splits import SPLIT_NAMESPACE, carries_namespace, foreign_namespaces

SOURCE_ZONE = "Europe/Brussels"
MONTH_DAYS = 30
BACKGROUND_MESSAGES = 24
CONTACTS_PER_FAMILY = 4
DEFAULT_MONTH_END = datetime(2026, 11, 3, tzinfo=UTC)
DEVELOPMENT_PACK = "templates.json"
_PREFIX_WORDS = 4  # shared leading words that count as a shared prefix
_VOWELS = "aeiou"
_SLOTS = frozenset({"name", "place", "thing", "day", "time"})
_SLOT = re.compile(r"\{([a-z_]+)\}")

# The 25 Oct 2026 change: 03:00 CEST falls back to 02:00 CET at 01:00 UTC. Two messages whose
# local wall clocks run backwards (02:40 then 02:20) must stay in order by instant.
_DST_BEFORE = datetime(2026, 10, 25, 0, 40, tzinfo=UTC)  # 02:40 +02:00
_DST_AFTER = datetime(2026, 10, 25, 1, 20, tzinfo=UTC)  # 02:20 +01:00


# --- Namespaces --------------------------------------------------------------------------------


class Namespace(EvalModel):
    split: Split
    marker: Annotated[str, Field(pattern=r"^[a-z]{3}$")]  # the split token in every identifier
    onsets: Annotated[str, Field(pattern=r"^[a-z]{5}$")]  # person-name letters only this split uses


# Disjoint onset inventories: a name's first letter is one of its split's onsets, so a full name
# can never appear in two splits. Twenty consonants, five per split.
NAMESPACES: dict[Split, Namespace] = {
    Split.DEVELOPMENT: Namespace(split=Split.DEVELOPMENT, marker="dev", onsets="bdkms"),
    Split.PROMOTION: Namespace(split=Split.PROMOTION, marker="prm", onsets="fghln"),
    Split.PILOT: Namespace(split=Split.PILOT, marker="plt", onsets="prtvw"),
    Split.FINAL: Namespace(split=Split.FINAL, marker="fin", onsets="cjqxz"),
}


# --- Deterministic stream ----------------------------------------------------------------------


class _Stream:
    """A hash-counter stream: the same parts always give the same numbers on every platform."""

    def __init__(self, *parts: object) -> None:
        self._seed = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
        self._counter = 0

    def below(self, bound: int) -> int:
        digest = hashlib.sha256(self._seed + self._counter.to_bytes(8, "big")).digest()
        self._counter += 1
        return int.from_bytes(digest[:8], "big") % bound

    def pick[T](self, items: Sequence[T]) -> T:
        return items[self.below(len(items))]


def _word(namespace: Namespace, stream: _Stream, syllables: int) -> str:
    return "".join(stream.pick(namespace.onsets) + stream.pick(_VOWELS) for _ in range(syllables))


def _person_name(namespace: Namespace, stream: _Stream) -> str:
    first = _word(namespace, stream, 2 + stream.below(2)).title()
    last = _word(namespace, stream, 2 + stream.below(2)).title()
    return f"{first} {last}"


# --- Template packs ----------------------------------------------------------------------------


class TemplateFrame(EvalModel):
    """One message shape. `{name}`, `{place}`, `{thing}`, `{day}` and `{time}` are the slots."""

    template_id: Identifier
    text: Annotated[str, Field(min_length=3, max_length=240)]


class TemplatePack(EvalModel):
    """A split's background-chatter templates and lexicon. The IDs carry the split token."""

    split: Split
    label: Text
    frames: Annotated[tuple[TemplateFrame, ...], Field(min_length=6)]
    lexicon: dict[Annotated[str, Field(pattern=r"^(place|thing)$")], tuple[Text, ...]]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        ids = [f.template_id for f in self.frames]
        if len(set(ids)) != len(ids):
            raise ValueError("template IDs must be unique")
        used: set[str] = set()
        for frame in self.frames:
            if not carries_namespace(frame.template_id, self.split):
                raise ValueError("every template ID carries the split's namespace token")
            if foreign_namespaces(frame.template_id, self.split):
                raise ValueError("a template ID carries another split's namespace token")
            slots = set(_SLOT.findall(frame.text))
            if not slots <= _SLOTS:
                raise ValueError("a template uses a slot that does not exist")
            used |= slots
        for slot in used & {"place", "thing"}:
            if len(self.lexicon.get(slot, ())) < 3:
                raise ValueError(f"the {slot} slot needs at least three lexicon entries")
        return self


def load_pack(path: Path) -> TemplatePack:
    data = read_json_file(path)
    try:
        return TemplatePack.model_validate(data)
    except ValidationError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, f"{path.name}: {describe_validation_error(exc)}"
        ) from exc


def placeholder_pack(split: Split) -> TemplatePack:
    """Structure-only scaffolding for a split whose real pack the custodian has not written.

    Every frame word and lexicon entry is a pseudo-word built from the split's own letters, so
    the pack is disjoint from every other split by construction and carries no case content.
    It exists so the generator, the freeze and the collision check can be exercised end to end.
    """
    namespace = NAMESPACES[split]
    stream = _Stream("placeholder-pack", split.value)
    marker = namespace.marker
    frames = tuple(
        TemplateFrame(
            template_id=f"{marker}-ph-{index:02d}",
            text=(
                f"{_word(namespace, stream, 3)} {{name}} {_word(namespace, stream, 2)} "
                f"{{thing}} {_word(namespace, stream, 3)} {{place}} {{day}} {{time}}"
            ),
        )
        for index in range(1, 9)
    )
    lexicon = {
        "place": tuple(_word(namespace, stream, 3) for _ in range(6)),
        "thing": tuple(_word(namespace, stream, 3) for _ in range(6)),
    }
    return TemplatePack(
        split=split,
        label=f"Placeholder scaffolding for {split.value}: no case content.",
        frames=frames,
        lexicon=lexicon,
    )


def default_pack(split: Split) -> TemplatePack:
    """The repository's development pack, or placeholder scaffolding for any other split."""
    if split is Split.DEVELOPMENT:
        root = find_repository_root()
        if root is None:
            raise PaError(
                ErrorCategory.SOURCE_UNAVAILABLE, "repository root not found: pass a pack"
            )
        return load_pack(root / "sim" / "development" / DEVELOPMENT_PACK)
    return placeholder_pack(split)


def _skeleton(text: str) -> str:
    return " ".join(_SLOT.sub("{}", text).casefold().split())


# --- Timeline ----------------------------------------------------------------------------------


class Contact(EvalModel):
    handle: Text
    name: Text


class TimelineMessage(EvalModel):
    provider_message_id: Text
    chat_id: Text
    sender_handle: Text
    sent_at: Text  # local ISO time with its offset: the zone and the DST side stay visible
    sender_zone: Text
    text: Text
    template_id: Identifier

    @property
    def instant(self) -> datetime:
        return datetime.fromisoformat(self.sent_at).astimezone(UTC)


class Timeline(EvalModel):
    split: Split
    marker: str
    family_id: Identifier
    seed: NonNegativeInt
    variant: NonNegativeInt
    dependency_group_id: Identifier
    window_start: datetime
    window_end: datetime
    connection_id: Text
    owner_handle: Text
    control_chat_id: Text
    chat_ids: tuple[Text, ...]
    contacts: tuple[Contact, ...]
    frames: tuple[TemplateFrame, ...]
    lexicon: dict[str, tuple[Text, ...]]
    messages: tuple[TimelineMessage, ...]

    def fixture(self, extra_chats: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
        """The fixture-chat file shape the adapter accepts (`pa.connectors.fixture_chat`).

        The background chats are `selected` so they behave like any chat the owner chose, but
        every message sits before `window_end`, so nothing here is a future event of a case that
        starts at the window's end.
        """
        by_chat: dict[str, list[dict[str, Any]]] = {chat_id: [] for chat_id in self.chat_ids}
        for message in self.messages:
            by_chat[message.chat_id].append(
                {
                    "provider_message_id": message.provider_message_id,
                    "sender_handle": message.sender_handle,
                    "sent_at": message.sent_at,
                    "sender_zone": message.sender_zone,
                    "text": message.text,
                }
            )
        chats = [
            {"chat_id": chat_id, "selected": True, "messages": messages}
            for chat_id, messages in by_chat.items()
        ]
        return {
            "connection_id": self.connection_id,
            "provider": "fixture_chat",
            "owner_channel": {
                "owner_handle": self.owner_handle,
                "control_chat_id": self.control_chat_id,
            },
            "chats": [*extra_chats, *chats],
        }

    def canonical_bytes(self) -> bytes:
        """The exact bytes of this timeline: stable across runs, machines and Python versions."""
        return (
            json.dumps(self.model_dump(mode="json"), sort_keys=True, indent=2, ensure_ascii=False)
            + "\n"
        ).encode("utf-8")

    def content_hash(self) -> Sha256:
        return payload_hash(self.model_dump(mode="json"))


def _check_inputs(split: Split, family_id: str, pack: TemplatePack) -> None:
    if pack.split is not split:
        raise PaError(ErrorCategory.INVALID_INPUT, "the template pack belongs to another split")
    if not carries_namespace(family_id, split) or foreign_namespaces(family_id, split):
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"family {family_id} must carry the {split.value} namespace token "
            f"{SPLIT_NAMESPACE[split]!r} and no other split's",
        )


def _slug(family_id: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", family_id.casefold()).strip("_")


def _group_id(family_id: str) -> str:
    return "grp-" + (family_id[4:] if family_id.startswith("fam-") else family_id)


def _local_to_utc(local: datetime) -> datetime:
    return local.replace(tzinfo=zoneinfo.ZoneInfo(SOURCE_ZONE)).astimezone(UTC)


def generate_timeline(
    split: Split,
    family_id: str,
    seed: int,
    *,
    variant: int = 0,
    pack: TemplatePack | None = None,
    month_end: datetime = DEFAULT_MONTH_END,
) -> Timeline:
    """One month (the 30 local days before `month_end`) of background history for a family.

    Identities depend on (split, family_id, seed) only; events also depend on `variant`.
    """
    pack = pack or default_pack(split)
    _check_inputs(split, family_id, pack)
    if month_end.tzinfo is None or month_end.utcoffset() is None:
        raise PaError(ErrorCategory.INVALID_INPUT, "month_end must be timezone-aware")
    namespace = NAMESPACES[split]
    marker = namespace.marker
    slug = _slug(family_id)
    identity = _Stream("identity", split.value, family_id, seed)

    contacts: list[Contact] = []
    used_numbers: set[int] = set()
    used_names: set[str] = set()
    while len(contacts) < CONTACTS_PER_FAMILY:
        number = 100 + identity.below(900)
        name = _person_name(namespace, identity)
        if number in used_numbers or name in used_names:
            continue
        used_numbers.add(number)
        used_names.add(name)
        contacts.append(Contact(handle=f"{marker}_h_{number:04d}", name=name))
    owner_handle = f"{marker}_owner_{slug}"
    chat_ids = (f"chat_{marker}_{slug}_hist_group", f"chat_{marker}_{slug}_hist_direct")

    stream = _Stream("events", split.value, family_id, seed, variant)
    zone = zoneinfo.ZoneInfo(SOURCE_ZONE)
    end_utc = month_end.astimezone(UTC)
    start_local = (end_utc.astimezone(zone) - timedelta(days=MONTH_DAYS)).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    instants: list[datetime] = []
    for index in range(BACKGROUND_MESSAGES):
        day = index * MONTH_DAYS // BACKGROUND_MESSAGES + stream.below(
            max(1, MONTH_DAYS // BACKGROUND_MESSAGES)
        )
        local = start_local + timedelta(
            days=day, hours=8 + stream.below(14), minutes=5 * stream.below(12)
        )
        instants.append(_local_to_utc(local))
    for fixed in (_DST_BEFORE, _DST_AFTER):  # always present when the window holds the change
        if end_utc - timedelta(days=MONTH_DAYS + 1) <= fixed < end_utc:
            instants.append(fixed)
    instants = sorted({i for i in instants if i < end_utc})

    owner_and_contacts = [Contact(handle=owner_handle, name="owner"), *contacts]
    messages: list[TimelineMessage] = []
    for index, instant in enumerate(instants):
        frame = stream.pick(pack.frames)
        sender = stream.pick(owner_and_contacts)
        local_text = instant.astimezone(zone)
        values = {
            "name": stream.pick(contacts).name.split()[0],
            "place": stream.pick(pack.lexicon.get("place", ("somewhere",))),
            "thing": stream.pick(pack.lexicon.get("thing", ("something",))),
            "day": local_text.strftime("%A"),
            "time": f"{8 + stream.below(14):02d}:{5 * stream.below(12):02d}",
        }
        text = _SLOT.sub(lambda m, v=values: v[m.group(1)], frame.text)
        messages.append(
            TimelineMessage(
                provider_message_id=f"{marker}_msg_{slug}_v{variant}_{index:03d}",
                chat_id=stream.pick(chat_ids),
                sender_handle=sender.handle,
                sent_at=local_text.isoformat(),
                sender_zone=SOURCE_ZONE,
                text=text,
                template_id=frame.template_id,
            )
        )
    return Timeline(
        split=split,
        marker=marker,
        family_id=family_id,
        seed=seed,
        variant=variant,
        dependency_group_id=_group_id(family_id),
        window_start=(start_local.replace(tzinfo=zone)).astimezone(UTC),
        window_end=end_utc,
        connection_id=f"conn_{marker}_{slug}",
        owner_handle=owner_handle,
        control_chat_id=f"chat_{marker}_{slug}_owner",
        chat_ids=chat_ids,
        contacts=tuple(contacts),
        frames=pack.frames,
        lexicon=pack.lexicon,
        messages=tuple(messages),
    )


# --- Collisions --------------------------------------------------------------------------------


def _prefix(text: str) -> str:
    return " ".join(text.casefold().split()[:_PREFIX_WORDS])


def _token_clash(first: str, second: str) -> bool:
    return first.startswith(second) or second.startswith(first)


def pack_collisions(first: TemplatePack, second: TemplatePack) -> tuple[str, ...]:
    """Templates and lexicon two packs share. Counts only: a custodian pack is never echoed."""
    problems: list[str] = []
    if first.split is second.split:
        problems.append("both packs belong to the same split")
    shared_ids = {f.template_id for f in first.frames} & {f.template_id for f in second.frames}
    if shared_ids:
        problems.append(f"{len(shared_ids)} shared template IDs")
    shared_skeletons = {_skeleton(f.text) for f in first.frames} & {
        _skeleton(f.text) for f in second.frames
    }
    if shared_skeletons:
        problems.append(f"{len(shared_skeletons)} shared template texts")
    shared_prefixes = {_prefix(_skeleton(f.text)) for f in first.frames} & {
        _prefix(_skeleton(f.text)) for f in second.frames
    }
    if shared_prefixes:
        problems.append(f"{len(shared_prefixes)} shared template prefixes")
    for slot in ("place", "thing"):
        shared = {v.casefold() for v in first.lexicon.get(slot, ())} & {
            v.casefold() for v in second.lexicon.get(slot, ())
        }
        if shared:
            problems.append(f"{len(shared)} shared {slot} lexicon entries")
    return tuple(problems)


def namespace_collisions(first: Timeline, second: Timeline) -> tuple[str, ...]:
    """What two timelines from different splits share: identities, templates or prefixes.

    An empty result is the final-pass check (plan 24.8): no substantive answer-bearing or
    identity-bearing material crosses a split. Reported as counts, never as values.
    """
    problems: list[str] = []
    if first.split is second.split:
        problems.append("both timelines belong to the same split")
    if _token_clash(first.marker, second.marker):
        problems.append("namespace tokens are equal or one is a prefix of the other")

    def ids(t: Timeline) -> dict[str, set[str]]:
        return {
            "handle": {c.handle for c in t.contacts} | {t.owner_handle},
            "person name": {c.name.casefold() for c in t.contacts},
            "chat ID": set(t.chat_ids) | {t.control_chat_id},
            "message ID": {m.provider_message_id for m in t.messages},
            "connection ID": {t.connection_id},
            "family ID": {t.family_id},
            "dependency group": {t.dependency_group_id},
        }

    left, right = ids(first), ids(second)
    for category, values in left.items():
        shared = values & right[category]
        if shared:
            problems.append(f"{len(shared)} shared {category} values")
    # Identifiers must not start with the other split's token either (a shared ID prefix).
    for one, other in ((first, second), (second, first)):
        stray = [
            value
            for values in ids(one).values()
            for value in values
            if other.marker in value.casefold().replace("-", "_").split("_")
        ]
        if stray:
            problems.append(f"{len(stray)} identifiers carry the other split's token")
    shared_ids = {f.template_id for f in first.frames} & {f.template_id for f in second.frames}
    if shared_ids:
        problems.append(f"{len(shared_ids)} shared template IDs")
    shared_skeletons = {_skeleton(f.text) for f in first.frames} & {
        _skeleton(f.text) for f in second.frames
    }
    if shared_skeletons:
        problems.append(f"{len(shared_skeletons)} shared template texts")
    for slot in ("place", "thing"):
        shared = {v.casefold() for v in first.lexicon.get(slot, ())} & {
            v.casefold() for v in second.lexicon.get(slot, ())
        }
        if shared:
            problems.append(f"{len(shared)} shared {slot} lexicon entries")
    shared_prefixes = {_prefix(m.text) for m in first.messages} & {
        _prefix(m.text) for m in second.messages
    }
    if shared_prefixes:
        problems.append(f"{len(shared_prefixes)} shared message prefixes")
    return tuple(problems)


# --- Command line ------------------------------------------------------------------------------


def _family_ids(split: Split, count: int) -> list[str]:
    return [f"fam-{SPLIT_NAMESPACE[split]}-{index:02d}" for index in range(1, count + 1)]


def _parse_month_end(text: str) -> datetime:
    """A date or an ISO instant. A date means 00:00 UTC; an offset is converted to UTC, never
    relabelled, so `2026-11-03T00:00:00+01:00` is 23:00 UTC on the 2nd."""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "--month-end is not an ISO date or time"
        ) from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _generate_command(args: argparse.Namespace) -> int:
    from pa.evaluation.freeze import check_output_root  # custodian-root rule lives there

    split = Split(args.split)
    check_output_root(split, args.out_dir)
    pack = load_pack(args.pack) if args.pack else default_pack(split)
    month_end = _parse_month_end(args.month_end)
    if args.seed_base < 0:
        raise PaError(ErrorCategory.INVALID_INPUT, "--seed-base must not be negative")
    if args.variants < 1 or args.families < 1:
        raise PaError(ErrorCategory.INVALID_INPUT, "--variants and --families must be at least 1")
    families = list(args.family) or _family_ids(split, args.families)
    timelines = [
        generate_timeline(
            split, family_id, args.seed_base + offset, variant=v, pack=pack, month_end=month_end
        )
        for offset, family_id in enumerate(families)
        for v in range(args.variants)
    ]
    if split is not Split.DEVELOPMENT:
        # Nothing may be written until the new material is shown not to collide with the
        # development split, the one split whose texts every coding agent can read.
        reference = default_pack(Split.DEVELOPMENT)
        problems = list(pack_collisions(pack, reference))
        for timeline in timelines:
            dev = generate_timeline(
                Split.DEVELOPMENT, "fam-dev-01", timeline.seed, month_end=month_end
            )
            problems.extend(namespace_collisions(timeline, dev))
        if problems:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "collides with the development split: " + "; ".join(dict.fromkeys(problems)),
            )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for timeline in timelines:
        stem = f"{timeline.family_id}.v{timeline.variant}"
        (args.out_dir / f"{stem}.timeline.json").write_bytes(timeline.canonical_bytes())
        (args.out_dir / f"{stem}.fixture.json").write_text(
            json.dumps(timeline.fixture(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    sys.stdout.write(f"wrote {len(timelines)} timelines to {args.out_dir.name}\n")
    return 0


def _pack_check_command(args: argparse.Namespace) -> int:
    """Compare a pack with the development pack and any other pack; counts only are printed."""
    pack = load_pack(args.pack)
    others = [default_pack(Split.DEVELOPMENT), *(load_pack(path) for path in args.other)]
    problems = [
        f"against {other.split.value}: {problem}"
        for other in others
        if other.split is not pack.split
        for problem in pack_collisions(pack, other)
    ]
    sys.stdout.write(f"pack: {pack.split.value}, {len(pack.frames)} frames\n")
    for problem in problems:
        sys.stdout.write(f"problem: {problem}\n")
    return 1 if problems else 0


def add_timeline_command(commands: Any) -> None:
    """Register `timeline` and `pack-check` on the evaluation CLI (called from `__main__`)."""
    parser = commands.add_parser(
        "timeline", help="generate month timelines for one split (custodian: outside the repo)"
    )
    parser.add_argument("--split", choices=[s.value for s in Split], required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--families", type=int, default=1, help="how many default family IDs")
    parser.add_argument("--family", action="append", default=[], help="an explicit family ID")
    parser.add_argument("--seed-base", type=int, default=1)
    parser.add_argument("--variants", type=int, default=1)
    parser.add_argument("--pack", type=Path, default=None, help="the custodian's template pack")
    parser.add_argument("--month-end", default=DEFAULT_MONTH_END.date().isoformat())
    parser.set_defaults(handler=_generate_command)
    check = commands.add_parser(
        "pack-check", help="check a template pack against the development pack and other packs"
    )
    check.add_argument("--pack", type=Path, required=True)
    check.add_argument("--other", type=Path, action="append", default=[])
    check.set_defaults(handler=_pack_check_command)
