"""The banner of the John AI command line: three drawings of "JOHN AI" and the facts beside them.

The art is original to this project and is the one drawn in the v2 design
(`docs/delivery/john-cli-design-v2.md` section 1.1); no Hermes art is used. It appears only where a
person has just arrived (the session start, `john onboard`, the first-run card and `john --help` on
a terminal). It is decoration (P12): every fact it shows is also on the plain title line, and it is
never drawn in a pipe, in `--json` or in the screen-reader profile (`Profile.decor`).

Each drawing is a list of rows. A row is the letters of "JOHN" and the letters of "AI" (with the gap
before them), so the two halves can take different roles: the rows of "JOHN" run from `brand1` to
`brand4`, "AI" is `accent2` on every row. The width of the facts beside the art follows Hermes
`hermes_cli/banner.py` `build_welcome_banner` (art on the left, an info column on the right, wide
art only where it fits; NousResearch/hermes-agent@40804ce4074c561220c4a766e116e07b4873b1c3, MIT, see
docs/upstream-reuse.md); none of its art is used. This module and `theme.py` are the only places
that hold art characters.
"""

from __future__ import annotations

from dataclasses import dataclass

from rich.cells import cell_len
from rich.text import Text

from pa.cli.theme import Profile, Role

__all__ = ["SMALL_MIN", "WIDE_MIN", "BannerFacts", "banner", "info_room", "tier"]

WIDE_MIN = 72  # a unicode banner at this width or more is the wide one
SMALL_MIN = 56  # below this the facts go under the small letters
INFO_GAP = 3  # columns between the art and the facts beside it

# (the letters of JOHN, the gap and the letters of AI), one pair per row.
_WIDE: tuple[tuple[str, str], ...] = (
    ("     ██╗ ██████╗ ██╗  ██╗███╗   ██╗", "    █████╗ ██╗"),
    ("     ██║██╔═══██╗██║  ██║████╗  ██║", "   ██╔══██╗██║"),
    ("     ██║██║   ██║███████║██╔██╗ ██║", "   ███████║██║"),
    ("██   ██║██║   ██║██╔══██║██║╚██╗██║", "   ██╔══██║██║"),
    ("╚█████╔╝╚██████╔╝██║  ██║██║ ╚████║", "   ██║  ██║██║"),
    (" ╚════╝  ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝", "   ╚═╝  ╚═╝╚═╝"),
)
_SMALL: tuple[tuple[str, str], ...] = (
    ("  ╻ ┏━┓ ╻ ╻ ┏┓╻", "    ┏━┓ ╻"),
    ("  ┃ ┃ ┃ ┣━┫ ┃┗┫", "    ┣━┫ ┃"),
    ("┗━┛ ┗━┛ ╹ ╹ ╹ ╹", "    ╹ ╹ ╹"),
)
_ASCII: tuple[tuple[str, str], ...] = (
    ("     _    ___    _   _   _   _", "         _      ___"),
    ("    | |  / _ \\  | | | | | \\ | |", "       / \\    |_ _|"),
    (" _  | | | | | | | |_| | |  \\| |", "      / _ \\    | |"),
    ("| |_| | | |_| | |  _  | | |\\  |", "     / ___ \\   | |"),
    (" \\___/   \\___/  |_| |_| |_| \\_|", "    /_/   \\_\\ |___|"),
)

_WIDE_GRADIENT = (Role.BRAND1, Role.BRAND1, Role.BRAND2, Role.BRAND3, Role.BRAND4, Role.BRAND4)
_SMALL_GRADIENT = (Role.BRAND1, Role.BRAND2, Role.BRAND4)


@dataclass(frozen=True, slots=True)
class BannerFacts:
    """What the banner says besides the letters: facts only, never a joke, never a count that
    needs the network (v2 section 1.1). `title` is the product name and version (or `setup`);
    `tagline` shows beside the wide art only; `facts` are the rest, in order."""

    title: Text
    tagline: Text | None = None
    facts: tuple[Text, ...] = ()


def tier(profile: Profile, *, small: bool = False) -> str:
    """Which drawing this profile gets: `ascii`, `wide`, `small` or `small_under` (small letters
    with the facts under them). `small` asks for the small letters where the wide would fit (the
    first-run card)."""
    if not profile.unicode:
        return "ascii"
    if profile.width >= WIDE_MIN and not small:
        return "wide"
    return "small" if profile.width >= SMALL_MIN else "small_under"


def _art_width(rows: tuple[tuple[str, str], ...]) -> int:
    return max(cell_len(john + ai) for john, ai in rows)


def info_room(profile: Profile, *, small: bool = False) -> int:
    """Columns a fact may take: what is left beside the art, or the whole width under it."""
    match tier(profile, small=small):
        case "wide":
            return profile.width - _art_width(_WIDE) - INFO_GAP
        case "small":
            return profile.width - _art_width(_SMALL) - INFO_GAP
        case _:
            return profile.width


def _letters(rows: tuple[tuple[str, str], ...], johns: tuple[Role, ...], ai: Role) -> list[Text]:
    lines: list[Text] = []
    for (john_part, ai_part), role in zip(rows, johns, strict=True):
        line = Text(no_wrap=True, overflow="ignore")
        line.append(john_part, style=role.value)
        line.append(ai_part, style=ai.value)
        lines.append(line)
    return lines


def _beside(letters: list[Text], info: dict[int, Text], gap: int) -> list[Text]:
    width = max(cell_len(line.plain) for line in letters)
    out: list[Text] = []
    for index, line in enumerate(letters):
        row = line.copy()
        text = info.get(index)
        if text is not None and text.plain:
            row.append(" " * (width - cell_len(row.plain) + gap))
            row.append_text(text)
        out.append(row)
    return out


def _clip(text: Text, room: int, ellipsis: str) -> Text:
    """Cut a fact at the end so it is at most `room` cells, keeping its styles."""
    if cell_len(text.plain) <= room:
        return text
    keep = max(room - cell_len(ellipsis), 0)
    cut = text.copy()
    while cut.plain and cell_len(cut.plain) > keep:
        cut.right_crop(1)
    cut.append(ellipsis if keep else ellipsis[:room])
    return cut


def banner(
    profile: Profile,
    facts: BannerFacts,
    *,
    ellipsis: str,
    sep: str,
    small: bool = False,
) -> list[Text]:
    """The banner as lines of styled text, never wider than the profile; empty when the profile
    cannot hold the drawing (the ASCII letters below 50 columns). `ellipsis` and `sep` are the glyph
    set's; the caller passes them so this module does not depend on a `Ui`."""
    kind = tier(profile, small=small)
    room = info_room(profile, small=small)
    title = _clip(facts.title, room, ellipsis)
    rest = tuple(_clip(fact, room, ellipsis) for fact in facts.facts)
    if kind == "wide":
        letters = _letters(_WIDE, _WIDE_GRADIENT, Role.ACCENT2)
        info: dict[int, Text] = {1: title}
        if facts.tagline is not None:
            info[2] = _clip(facts.tagline, room, ellipsis)
        for offset, fact in enumerate(rest[:2]):
            info[4 + offset] = fact
        return [*_beside(letters, info, INFO_GAP), *rest[2:]]
    if kind == "small":
        letters = _letters(_SMALL, _SMALL_GRADIENT, Role.ACCENT2)
        info = {0: title, **{1 + i: fact for i, fact in enumerate(rest[:2])}}
        return [*_beside(letters, info, INFO_GAP), *rest[2:]]
    if kind == "small_under":
        return [*_letters(_SMALL, _SMALL_GRADIENT, Role.ACCENT2), title, *rest]
    if profile.width < _art_width(_ASCII):
        return []  # the ASCII letters do not fit: the caller prints the plain title line
    letters = _letters(_ASCII, (Role.ACCENT,) * len(_ASCII), Role.BOLD)
    joined = Text(no_wrap=True, overflow="ignore")
    joined.append_text(facts.title)
    for fact in facts.facts:
        joined.append(f" {sep} ")
        joined.append_text(fact)
    if cell_len(joined.plain) <= profile.width:
        return [*letters, joined]
    return [*letters, title, *rest]
