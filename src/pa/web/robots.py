"""`robots.txt` rules for the reference crawler (RFC 9309), in the standard library.

`urllib.robotparser` does not understand `*` and `$` inside a path, so a rule such as
`Disallow: /private/*` would not stop it. This parser implements the RFC: a group is chosen by the
most specific matching product token (`johnai`, else `*`), the longest matching pattern wins, and
`Allow` wins a tie. Anything the file cannot express (an oversized line, a pattern with too many
wildcards) is ignored rather than guessed at. An unreachable or erroring file is the caller's
decision (`ALLOW_ALL` for a 4xx, `DISALLOW_ALL` for a 5xx or a network failure, as the RFC says).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from string import ascii_letters, digits
from urllib.parse import quote

PRODUCT_NAME = "johnai"
MAX_LINE_CHARS = 1000
MAX_RULES = 1000
MAX_WILDCARDS = 8
MAX_PATTERN_CHARS = 512
_SAFE = "/*$?&=:@!,;+-._~'()%"
_UNRESERVED = frozenset(ascii_letters + digits + "-._~")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")


@dataclass(frozen=True, slots=True)
class _Rule:
    allow: bool
    length: int
    pattern: re.Pattern[str]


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
        for rule in self.rules:
            if rule.pattern.match(path_and_query) and (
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


def _compile(pattern: str) -> re.Pattern[str] | None:
    if len(pattern) > MAX_PATTERN_CHARS or pattern.count("*") > MAX_WILDCARDS:
        return None
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    normalised = _normal_form(body)
    regex = ".*".join(re.escape(part) for part in re.sub(r"\*+", "*", normalised).split("*"))
    return re.compile(regex + ("$" if anchored else ""), re.DOTALL)


def parse_robots(text: str) -> RobotsRules:
    """Parse a robots.txt body into the rules that apply to this crawler."""
    groups: list[tuple[set[str], list[tuple[bool, str]], float | None]] = []
    agents: set[str] = set()
    rules: list[tuple[bool, str]] = []
    delay: float | None = None
    in_rules = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or len(line) > MAX_LINE_CHARS or ":" not in line:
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
    specific = [g for g in groups if PRODUCT_NAME in g[0]]
    chosen = specific or [g for g in groups if "*" in g[0]]
    compiled: list[_Rule] = []
    crawl_delay: float | None = None
    for _, group_rules, group_delay in chosen:
        for allow, pattern in group_rules:
            regex = _compile(pattern)
            if regex is not None:
                compiled.append(_Rule(allow, len(pattern), regex))
        if group_delay is not None:
            crawl_delay = group_delay
    return RobotsRules(rules=tuple(compiled), crawl_delay_s=crawl_delay)
