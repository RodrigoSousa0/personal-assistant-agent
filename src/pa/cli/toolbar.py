"""The session's bottom toolbar: what it says and how it fits the width (v2 section 2.6).

One line that answers "who, is it running, can it think, what can it see, will it disturb me". It
is built from values the session already holds: the owner of the trusted channel, the run-status
file (running, and the model state `john run` last recorded), the source rows of `/status` and the
quiet-hours window. Nothing here calls Ollama, the network or Telegram, and nothing here imports
prompt_toolkit: the segments are plain data that `pa.cli.prompt` styles, so the tiers can be tested
and snapshotted without a terminal.

Width tiers: wide (76 columns or more) shows every segment, compact (52 to 75) drops the owner and
shortens the source to its name, minimal (under 52) keeps only running, the sources and a hint.
When a tier still does not fit, the owner goes first, then quiet hours, then the model; running and
the sources always stay (the source text is cut with an ellipsis as the last resort).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pa.channel.quiet_hours import QuietHours
from pa.cli.render import Marker
from pa.cli.theme import Glyphs, Role
from pa.cli.views import StatusInputs, build_status_view

__all__ = [
    "COMPACT_FROM",
    "WIDE_FROM",
    "ModelState",
    "QuietNote",
    "Segment",
    "SourceNote",
    "ToolbarFacts",
    "build_toolbar",
    "plain",
    "toolbar_facts",
]

WIDE_FROM = 76
COMPACT_FROM = 52

# Short words for a source problem, by the row code of `/status` (`views._source_row`). Screen
# copy is English (D11.7); a code with no entry says where to look instead of guessing.
_PHRASE = {
    "disconnected": "not connected",
    "none": "not connected",
    "sign_in_rejected": "sign-in",
    "rate_limited": "limited",
    "source_unavailable": "unreachable",
    "sync_failing": "not reading",
    "delete_not_applied": "delete pending",
    "unreadable_items": "unreadable items",
    "stale": "stale",
    "paused": "paused",
}
_FALLBACK_PHRASE = "see /status"


class ModelState(StrEnum):
    READY = "ready"  # the last model step answered
    LOADING = "loading"  # a question is on its way and the model was not resident
    UNREACHABLE = "unreachable"  # the last model step could not reach Ollama
    UNKNOWN = "unknown"  # nothing recorded, or `john run` is not running


@dataclass(frozen=True, slots=True)
class SourceNote:
    marker: Marker
    name: str
    phrase: str


@dataclass(frozen=True, slots=True)
class QuietNote:
    inside: bool  # now is inside the window
    boundary: str  # HH:MM: the end when inside, the start when outside


@dataclass(frozen=True, slots=True)
class ToolbarFacts:
    owner: str
    running: bool
    model: ModelState
    sources_ok: int
    problems: tuple[SourceNote, ...]
    quiet: QuietNote | None


@dataclass(frozen=True, slots=True)
class Segment:
    """A piece of the bar: its text and the role that colours it (None: the bar's own style).
    `key` marks the owner, which has its own class."""

    text: str
    role: Role | None = None
    key: bool = False


def _model_state(inputs: StatusInputs) -> ModelState:
    # A record left by a `john run` that is gone says nothing about now: unknown, not stale news.
    runtime = inputs.runtime
    if not runtime.running or runtime.model is None:
        return ModelState.UNKNOWN
    return {
        "resident": ModelState.READY,
        "loading": ModelState.LOADING,
        "unavailable": ModelState.UNREACHABLE,
    }.get(runtime.model, ModelState.UNKNOWN)


def toolbar_facts(
    inputs: StatusInputs, *, owner: str, quiet: QuietHours | None, now: datetime
) -> ToolbarFacts:
    """The toolbar's values from one `StatusInputs` (built without asking Ollama). `owner` is the
    trusted channel's owner: it is passed in, never read from anything typed."""
    view = build_status_view(inputs, compact=True)
    rows = next((group for name, group in view.blocks if name == "Sources"), ())
    problems: list[SourceNote] = []
    healthy = 0
    for row in rows:
        # The web-search row describes a tool, not a source John AI reads.
        if not (row.area.startswith("source:") or row.code == "none"):
            continue
        if row.marker is Marker.DONE or row.code == "waiting":
            healthy += 1
            continue
        # A source that is simply not connected is a choice, not a fault: the quiet marker.
        marker = Marker.TODO_OPTIONAL if row.code in {"disconnected", "none"} else row.marker
        problems.append(SourceNote(marker, row.label, _PHRASE.get(row.code, _FALLBACK_PHRASE)))
    note: QuietNote | None = None
    if quiet is not None:
        inside = quiet.contains(now)
        note = QuietNote(inside, (quiet.end if inside else quiet.start).strftime("%H:%M"))
    return ToolbarFacts(
        owner=owner,
        running=inputs.runtime.running,
        model=_model_state(inputs),
        sources_ok=healthy,
        problems=tuple(problems),
        quiet=note,
    )


# --- segments ------------------------------------------------------------------------------------


def _marker(marker: Marker, glyphs: Glyphs) -> tuple[str, Role]:
    match marker:
        case Marker.FAILED:
            return glyphs.failed, Role.ERROR
        case Marker.ATTENTION:
            return glyphs.attention, Role.WARN
        case Marker.SKIPPED:
            return glyphs.skipped, Role.MUTED
        case _:
            return glyphs.todo, Role.MUTED


def _running(facts: ToolbarFacts, glyphs: Glyphs) -> list[Segment]:
    if facts.running:
        return [Segment(glyphs.dot, Role.OK), Segment(" running")]
    return [Segment(glyphs.todo, Role.WARN), Segment(" not running")]


def _model(facts: ToolbarFacts, glyphs: Glyphs) -> list[Segment]:
    mark, role = {
        ModelState.READY: (glyphs.done, Role.OK),
        ModelState.LOADING: (glyphs.ellipsis, Role.MUTED),
        ModelState.UNREACHABLE: (glyphs.failed, Role.ERROR),
        ModelState.UNKNOWN: (glyphs.skipped, Role.MUTED),
    }[facts.model]
    return [Segment("model "), Segment(mark, role)]


def _sources(facts: ToolbarFacts, glyphs: Glyphs, *, short: bool) -> list[Segment]:
    if not facts.problems:
        count = facts.sources_ok
        word = "source" if count == 1 else "sources"
        return [Segment(f"{count} {word} "), Segment(glyphs.done, Role.OK)]
    first = facts.problems[0]
    mark, role = _marker(first.marker, glyphs)
    text = f" {first.name}" if short else f" {first.name} {first.phrase}"
    out = [Segment(mark, role), Segment(text)]
    if len(facts.problems) > 1:
        out.append(Segment(f" +{len(facts.problems) - 1}", Role.MUTED))
    return out


def _quiet(facts: ToolbarFacts) -> list[Segment] | None:
    note = facts.quiet
    if note is None:
        return None
    if note.inside:
        return [Segment(f"quiet until {note.boundary}", Role.ACCENT)]
    return [Segment(f"quiet from {note.boundary}")]


def _length(segments: list[Segment]) -> int:
    return sum(len(s.text) for s in segments)


def _join(parts: list[list[Segment]], glyphs: Glyphs, sep: str | None = None) -> list[Segment]:
    out: list[Segment] = [Segment(" ")]
    divider = f" {glyphs.bar_sep} " if sep is None else sep
    for index, part in enumerate(parts):
        if index:
            out.append(Segment(divider, Role.MUTED))
        out.extend(part)
    out.append(Segment(" "))
    return out


def _cut(segments: list[Segment], room: int, ellipsis: str) -> list[Segment]:
    """Cut the bar to `room` cells with an ellipsis, from the right, whole segments first."""
    if _length(segments) <= room:
        return segments
    out: list[Segment] = []
    used = 0
    for segment in segments:
        if used + len(segment.text) <= room - len(ellipsis):
            out.append(segment)
            used += len(segment.text)
            continue
        left = room - len(ellipsis) - used
        if left > 0:
            out.append(Segment(segment.text[:left], segment.role, segment.key))
        out.append(Segment(ellipsis, Role.MUTED))
        return out
    return out


def _minimal_sources(facts: ToolbarFacts, glyphs: Glyphs) -> list[Segment]:
    if not facts.problems:
        return _sources(facts, glyphs, short=True)
    mark, role = _marker(facts.problems[0].marker, glyphs)
    everything = all(note.phrase == _PHRASE["none"] for note in facts.problems)
    word = "not connected" if everything else "to check"
    return [Segment(mark, role), Segment(f" {len(facts.problems)} {word}")]


def build_toolbar(facts: ToolbarFacts, width: int, glyphs: Glyphs) -> list[Segment]:
    """The bar for a terminal `width` columns wide: its segments, never wider than `width`."""
    if width < COMPACT_FROM:
        minimal = _join(
            [
                _running(facts, glyphs),
                _minimal_sources(facts, glyphs),
                [Segment("/help", Role.MUTED)],
            ],
            glyphs,
            sep=f" {glyphs.sep} ",
        )
        return _cut(minimal, width, glyphs.ellipsis)
    wide = width >= WIDE_FROM
    parts: dict[str, list[Segment]] = {
        "running": _running(facts, glyphs),
        "model": _model(facts, glyphs),
        "sources": _sources(facts, glyphs, short=not wide),
    }
    if wide:
        parts["owner"] = [Segment(facts.owner, key=True)]
    quiet = _quiet(facts)
    if quiet is not None:
        parts["quiet"] = quiet
    order = [n for n in ("owner", "running", "model", "sources", "quiet") if n in parts]
    droppable = [n for n in ("owner", "quiet", "model") if n in parts]
    while True:
        bar = _join([parts[name] for name in order], glyphs)
        if _length(bar) <= width or not droppable:
            return _cut(bar, width, glyphs.ellipsis)
        order.remove(droppable.pop(0))


def plain(bar: list[Segment]) -> str:
    return "".join(segment.text for segment in bar)
