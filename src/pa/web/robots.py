"""`robots.txt` rules for the reference crawler (RFC 9309), in the standard library.

`urllib.robotparser` does not understand `*` and `$` inside a path, so a rule such as
`Disallow: /private/*` would not stop it. This parser implements the RFC: a group is chosen by the
most specific matching product token (`johnai-reference`, else `johnai`, else `*`), the longest
matching pattern wins, and `Allow` wins a tie. Anything the file cannot express is not guessed
at: an over-long or over-wildcarded `Allow` is ignored, while a `Disallow` of that kind is kept as
a plain prefix up to its first `*` (see `_compile`), so the crawler errs on the side of not
fetching.

Matching is a linear glob walk, never a regular expression: a rule such as `/a*a*a*a*b` is a
backtracking bomb as a regex (minutes of CPU on a 200-character path, with the event loop
frozen), but as a left-to-right `str.find` over its literal pieces it costs at most the pattern
times the path. The path is also capped. An unreachable or erroring file is the caller's
decision (`ALLOW_ALL` for a 4xx, `DISALLOW_ALL` for a 5xx or a network failure, as the RFC says).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from string import ascii_letters, digits
from urllib.parse import quote

# The crawler sends `JohnAI-reference/1.0`, whose product token is `JohnAI-reference`; a site may
# also address the product as a whole (`JohnAI`). The longer token is the more specific one.
PRODUCT_TOKENS = ("johnai-reference", "johnai")
MAX_LINE_CHARS = 1000
MAX_RULES = 1000
MAX_WILDCARDS = 8
MAX_PATTERN_CHARS = 512
MAX_MATCH_PATH_CHARS = 2048
_SAFE = "/*$?&=:@!,;+-._~'()%"
_UNRESERVED = frozenset(ascii_letters + digits + "-._~")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")


@dataclass(frozen=True, slots=True)
class _Rule:
    """A pattern cut at its `*`: `pieces` are the literal parts in order. `anchored` is a
    trailing `$` (the path must end where the pattern does)."""

    allow: bool
    length: int
    pieces: tuple[str, ...]
    anchored: bool

    def matches(self, path: str) -> bool:
        first, rest = self.pieces[0], self.pieces[1:]
        if not rest:
            return path == first if self.anchored else path.startswith(first)
        if not path.startswith(first):
            return False
        position = len(first)
        for piece in rest[:-1]:
            found = path.find(piece, position)
            if found < 0:
                return False
            position = found + len(piece)
        last = rest[-1]
        if self.anchored:
            return path.endswith(last) and len(path) - len(last) >= position
        return path.find(last, position) >= 0


@dataclass(frozen=True, slots=True)
class RobotsRules:
    rules: tuple[_Rule, ...] = ()
    disallow_all: bool = False
    crawl_delay_s: float | None = None

    def allowed(self, path_and_query: str) -> bool:
        """Whether a fetch of this path (with its query) is permitted."""
        if self.disallow_all:
            return False
        best: _Rule | None = None
        path_and_query = path_and_query[:MAX_MATCH_PATH_CHARS]
        for rule in self.rules:
            if rule.matches(path_and_query) and (
                best is None
                or rule.length > best.length
                or (rule.length == best.length and rule.allow and not best.allow)
            ):
                best = rule
        return best is None or best.allow


ALLOW_ALL = RobotsRules()
DISALLOW_ALL = RobotsRules(disallow_all=True)


def _normal_form(pattern: str) -> str:
    """Decode only unreserved characters, upper-case the other escapes and encode non-ASCII, so
    `%2f` stays a slash-in-a-segment and `/caf\u00e9` meets `/caf%C3%A9`."""

    def unescape(match: re.Match[str]) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    return quote(_ESCAPE.sub(unescape, pattern), safe=_SAFE)


def _compile(pattern: str, allow: bool) -> _Rule | None:
    """A rule the matcher can run, or None.

    A pattern that is too long or has too many wildcards (counted after `**` collapses to `*`) is
    not guessed at, but the two kinds differ in what ignoring them means. An ignored `Allow` only
    makes the crawler more careful. An ignored `Disallow` would let it fetch what the site asked
    it not to, so it is kept as a plain prefix up to its first `*`: broader than the site wrote,
    never narrower."""
    anchored = pattern.endswith("$")
    body = re.sub(r"\*+", "*", _normal_form(pattern[:-1] if anchored else pattern))
    if len(pattern) > MAX_PATTERN_CHARS or body.count("*") > MAX_WILDCARDS:
        if allow:
            return None
        prefix = body.split("*", 1)[0][:MAX_PATTERN_CHARS]
        return _Rule(allow, len(prefix), (prefix,), False)
    return _Rule(allow, len(pattern), tuple(body.split("*")), anchored)


def parse_robots(text: str) -> RobotsRules:
    """Parse a robots.txt body into the rules that apply to this crawler."""
    groups: list[tuple[set[str], list[tuple[bool, str]], float | None]] = []
    agents: set[str] = set()
    rules: list[tuple[bool, str]] = []
    delay: float | None = None
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        line = line[:MAX_LINE_CHARS]  # an over-long Disallow is cut, never dropped
        if not line or ":" not in line:
            continue
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if in_rules:
                groups.append((agents, rules, delay))
                agents, rules, delay, in_rules = set(), [], None, False
            agents.add(value.lower())
        elif field in ("allow", "disallow") and agents:
            in_rules = True
            if value and len(rules) < MAX_RULES:
                rules.append((field == "allow", value))
        elif field == "crawl-delay" and agents:
            in_rules = True
            try:
                parsed = float(value)
            except ValueError:
                continue
            if 0 <= parsed < 86_400:
                delay = parsed
    if agents:
        groups.append((agents, rules, delay))
    chosen: list[tuple[set[str], list[tuple[bool, str]], float | None]] = []
    for token in (*PRODUCT_TOKENS, "*"):
        chosen = [g for g in groups if token in g[0]]
        if chosen:
            break
    compiled: list[_Rule] = []
    crawl_delay: float | None = None
    for _, group_rules, group_delay in chosen:
        for allow, pattern in group_rules:
            rule = _compile(pattern, allow)
            if rule is not None:
                compiled.append(rule)
        if group_delay is not None:
            crawl_delay = group_delay
    return RobotsRules(rules=tuple(compiled), crawl_delay_s=crawl_delay)
