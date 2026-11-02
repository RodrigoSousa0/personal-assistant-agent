"""What discovery sees and records: the registered site, the content-free trace, and the pure
structure analysis of a page (D5.6b; AD-25 item 3, AD-26 items 4 and 5).

Everything here is deterministic code with no browser and no model. Discovery hands this module
the serialised DOM of a page (`inner_html`), and gets back plain data: which repeated element is
the result row, a locator ladder for it, and the list of elements a record field could come from
(`ElementOffer`s, each with an ID that code made up). The labeller sees those offers and can only
pick among their IDs; the locator ladder behind an ID never leaves this module until code builds
the candidate. Page text reaches the labeller as a capped, link-stripped sample and nothing else.

The trace is content-free: operations, hosts, path templates over typed fields, locator kinds and
the hash of each ladder, structural fingerprints and counts. Locator values (a test ID, a class,
the name on a button) live in the candidate workflow that the owner approves, and no row text,
heading or notice ever enters either record.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from html.parser import HTMLParser
from typing import Annotated, Literal, Protocol, Self
from urllib.parse import parse_qsl, unquote, urlsplit

from pydantic import Field, TypeAdapter, ValidationError, model_validator

from pa.core.canonical import payload_hash
from pa.core.clock import UtcDatetime
from pa.core.models import NonNegativeInt, Record, Sha256
from pa.core.results import ErrorCategory, Failure, PaError
from pa.workflows.model import (
    ALLOWED_HOST_SUFFIXES,
    MAX_SEEN_HOSTS,
    MAX_STEPS,
    FieldName,
    Host,
    Identifier,
    Locator,
    LocatorKind,
    PathTemplate,
    SeenHost,
    placeholders,
)

MAX_MARKUP = 65_536  # characters of serialised DOM read from one page
MAX_NODES = 3_000
MAX_DEPTH = 40
MAX_OFFERS = 64
MIN_ROW_OFFERS = 8  # a result row carries more than a link or two; keeps navigation lists out
SAMPLE_CHARS = 48
# Typed values that may appear in a URL a site makes. Numbers (passengers, price and stop caps)
# are never inferred: `page=1` must not become `{passengers}`, and the site does not filter by
# them (code ranks the records afterwards).
IDENTITY_FIELDS = frozenset(
    {"departure_airport", "arrival_airport", "outbound_date", "return_date", "currency"}
)
FORM_FIELDS = ("departure_airport", "arrival_airport", "outbound_date", "return_date")

_ROW_TAGS = frozenset({"li", "tr", "article"})
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param"}
    | {"source", "track", "wbr"}
)
_SKIP_CONTENT = frozenset({"script", "style", "template", "noscript"})
_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,40}$")
_TESTID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,59}$")
# Same shape as the attribute names a FieldBinding accepts.
_ATTRIBUTE = re.compile(r"^(datetime|value|title|content|data-[a-z0-9]+(-[a-z0-9]+){0,3})$")
# What reads as a place a browser or a script could be sent, applied to text already folded by
# `fold_link_text`. Unicode-aware: `\w` takes letters of any script and the last label of a host
# must be letters only, so "zürich.ch" and "bücher.example" are hosts while "149.90",
# "2026-12-20" and "São Paulo (GRU)" are not. Also matched: schemes that run or open something,
# `localhost`, dotted-quad, hexadecimal and decimal IPv4 forms, and bracketed IPv6.
LINKISH = re.compile(
    r"(?:"
    r"[a-z0-9+.-]*://\S*"
    r"|\b(?:javascript|data|vbscript|file|mailto):\S*"
    r"|\blocalhost\b(?::\d+)?(?:/\S*)?"
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b(?::\d+)?(?:/\S*)?"
    r"|\b0x[0-9a-f]{6,8}\b"
    r"|\b\d{9,10}\b"
    r"|\[[0-9a-f:]+\](?::\d+)?(?:/\S*)?"
    r"|\b[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}\b"
    r")",
    re.IGNORECASE,
)
_URL_CHARS = re.compile(r"^[A-Za-z0-9._~-]*$")
_TEXT_INPUT_TYPES = frozenset({"", "text", "search", "date", "tel"})
_TEMPLATE_CHECK: TypeAdapter[str] = TypeAdapter(PathTemplate)


# --- The registered site and the labeller seam ------------------------------------------------


class DiscoveryTarget(Record):
    """One owner-registered site. Code builds every discovery URL from this and typed fields:
    the host, the entry path and the route templates are the only places a URL can come from."""

    site_key: Identifier
    host: Host
    entry_path: PathTemplate = "/"
    route_templates: Annotated[tuple[PathTemplate, ...], Field(max_length=4)] = ()
    task_family: Identifier = "flight_search"

    @model_validator(mode="after")
    def _registered(self) -> Self:
        if not self.host.endswith(ALLOWED_HOST_SUFFIXES):
            raise ValueError("a registered host is outside fixture mode")
        if placeholders(self.entry_path):
            raise ValueError("the entry path takes no typed fields")
        for template in self.route_templates:
            if not set(placeholders(template)) <= IDENTITY_FIELDS:
                raise ValueError("a route template may only use identity fields")
        return self


class LabelKind(StrEnum):
    FORM = "form"  # which input takes which typed search field
    RECORDS = "records"  # which element of a result row gives which record field
    CONTROL = "control"  # which element is the control a drifted step acts on (D5.6c)


@dataclass(frozen=True, slots=True)
class LabelUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class Labeller(Protocol):
    """The quarantined role, seen from discovery: slots and offers in, one offered ID per slot
    out. The implementation (`distill.LabelSession`) owns the model; nothing here names one."""

    @property
    def usage(self) -> LabelUsage: ...

    async def label(
        self, kind: LabelKind, slots: Sequence[str], offers: Sequence[ElementOffer]
    ) -> dict[str, str]: ...


# --- The trace --------------------------------------------------------------------------------


class TraceStep(Record):
    """One closed-list step candidate. No locator value and no text: a ladder is its kinds and a
    hash, and the fingerprint is the structural digest the interpreter will compare against."""

    index: NonNegativeInt
    op: Literal["goto", "fill", "click", "wait_for", "extract_list"]
    mode: Literal["probe", "entry", "interaction", "region", "promoted_route"]
    host: Host | None = None
    path_template: PathTemplate | None = None
    input_field: FieldName | None = None
    locator_kinds: tuple[LocatorKind, ...] = ()
    ladder_hash: Sha256 | None = None
    fingerprint: Sha256 | None = None


class DiscoveryTrace(Record):
    site_key: Identifier
    task_family: Identifier
    host: Host
    route_kind: Literal["route_template", "click_path"] | None = None
    steps: Annotated[tuple[TraceStep, ...], Field(max_length=MAX_STEPS)] = ()
    hosts_contacted: Annotated[tuple[SeenHost, ...], Field(max_length=MAX_SEEN_HOSTS)] = ()
    request_count: NonNegativeInt = 0
    non_get_requests: NonNegativeInt = 0
    rows_seen: NonNegativeInt = 0
    rows_valid: NonNegativeInt = 0
    rows_dropped: NonNegativeInt = 0
    # Elements and locator values refused because page text looked like a link or host.
    locators_flagged: NonNegativeInt = 0
    region_fingerprint: Sha256 | None = None

    @property
    def trace_hash(self) -> str:
        """Over structure only: two visits that differ in page text hash alike."""
        return payload_hash(self)


class DiscoveryRecord(Record):
    """The stored line for one discovery: the trace and what it cost. `candidate_*` name a row
    of `workflows` in state `candidate` (or later)."""

    trace_id: Annotated[str, Field(min_length=1, max_length=100)]
    trace: DiscoveryTrace
    failure: Failure | None = None
    labeller_calls: Annotated[int, Field(ge=0, le=3, strict=True)] = 0
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    elapsed_ms: NonNegativeInt = 0
    candidate_workflow_id: Identifier | None = None
    candidate_version: Annotated[int, Field(ge=1, strict=True)] | None = None
    candidate_hash: Sha256 | None = None
    started_at: UtcDatetime
    finished_at: UtcDatetime

    @model_validator(mode="after")
    def _outcome(self) -> Self:
        named = (self.candidate_workflow_id, self.candidate_version, self.candidate_hash)
        if self.failure is None and None in named:
            raise ValueError("a discovery that did not fail names its candidate")
        if self.failure is not None and any(item is not None for item in named):
            raise ValueError("a failed discovery names no candidate")
        return self

    @property
    def outcome(self) -> Literal["candidate", "failed"]:
        return "failed" if self.failure is not None else "candidate"


# --- A small DOM, built from serialised markup ------------------------------------------------


@dataclass(slots=True, eq=False)
class Node:
    tag: str
    attrs: dict[str, str]
    parent: Node | None
    children: list[Node] = field(default_factory=list)
    text: str = ""  # direct text, in source order

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {}, None)
        self._open: list[Node] = [self.root]
        self._count = 0
        self._skipping: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skipping is not None:
            return
        if tag in _SKIP_CONTENT:
            self._skipping = tag
            return
        self._count += 1
        if self._count > MAX_NODES:
            raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "page has too many elements")
        node = Node(tag, {name: value or "" for name, value in attrs}, self._open[-1])
        self._open[-1].children.append(node)
        if tag not in _VOID:
            self._open.append(node)
            if len(self._open) > MAX_DEPTH:
                raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "page is nested too deeply")

    def handle_endtag(self, tag: str) -> None:
        if self._skipping is not None:
            if tag == self._skipping:
                self._skipping = None
            return
        for index in range(len(self._open) - 1, 0, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data: str) -> None:
        if self._skipping is None:
            self._open[-1].text += data


def parse_markup(markup: str) -> Node:
    """The document tree of serialised markup. Scripts and styles are dropped, never run."""
    if len(markup) > MAX_MARKUP:
        raise PaError(ErrorCategory.BUDGET_EXHAUSTED, "page is larger than discovery reads")
    builder = _Builder()
    builder.feed(markup)
    builder.close()
    return builder.root


def _classes(node: Node) -> tuple[str, ...]:
    return tuple(token for token in node.attrs.get("class", "").split() if _TOKEN.match(token))


def fold_link_text(text: str) -> str:
    """Text as a link test must read it: compatibility-normalised, so a decomposed (NFD) or
    full-width spelling is not a way round it, with the ideographic full stops (U+3002, and
    U+FF61 which NFKC maps to it) folded to the dots a browser treats them as."""
    return unicodedata.normalize("NFKC", text).replace("\u3002", ".")


def is_linkish(text: str) -> bool:
    """Whether text is, or contains, a URL, a host name, an IP address or a scheme that opens
    or runs something."""
    return LINKISH.search(fold_link_text(text)) is not None


class _Flags:
    """What an analysis refused because page text looked like a link or host, counted once per
    element and kind. The count reaches the trace: a refusal is never silent."""

    def __init__(self) -> None:
        self._seen: set[tuple[int, str]] = set()

    def note(self, node: Node, kind: str) -> None:
        self._seen.add((id(node), kind))

    @property
    def count(self) -> int:
        return len(self._seen)


def _testid(node: Node, flags: _Flags) -> str | None:
    value = node.attrs.get("data-testid", "")
    if value and is_linkish(value):
        flags.note(node, "testid")
        return None
    return value if _TESTID.match(value) else None


def _linkish_attribute(node: Node, flags: _Flags) -> bool:
    """An element whose test id, id, name or class looks like a link or host is not offered."""
    raw = [node.attrs.get(name, "") for name in ("data-testid", "id", "name")]
    raw.extend(node.attrs.get("class", "").split())
    if any(item and is_linkish(item) for item in raw):
        flags.note(node, "attribute")
        return True
    return False


def _hidden(node: Node) -> bool:
    current: Node | None = node
    while current is not None:
        style = current.attrs.get("style", "").replace(" ", "").lower()
        if (
            "hidden" in current.attrs
            or current.attrs.get("aria-hidden", "").lower() == "true"
            or "display:none" in style
        ):
            return True
        current = current.parent
    return False


def _words(node: Node) -> str:
    """All text under a node, whitespace collapsed (a label's or button's visible name)."""
    return " ".join(" ".join(part.text for part in node.walk()).split())


def sanitize_sample(text: str) -> str:
    """What a page may say to the labeller: control and separator characters gone, links and
    host names replaced, capped. It is still page text, which is why the labeller is quarantined."""
    flat = "".join(" " if unicodedata.category(char)[0] == "C" else char for char in text)
    flat = " ".join(fold_link_text(flat).replace("|", "/").split())
    return LINKISH.sub("<link>", flat)[:SAMPLE_CHARS]


def _locator(
    kind: LocatorKind,
    value: str,
    name: str | None = None,
    *,
    flags: _Flags,
    node: Node,
) -> Locator | None:
    """A locator, or None when its value is not a plain locator value. A value that looks like a
    link or host is flagged, never stored: the owner approves what is stored."""
    # A css selector is `tag.class`, which reads like a host; its parts were checked as tokens.
    if kind is not LocatorKind.CSS and (
        is_linkish(value) or (name is not None and is_linkish(name))
    ):
        flags.note(node, f"locator_{kind.value}")
        return None
    if not value:
        return None  # nothing to locate by: not a refusal
    try:
        return Locator(kind=kind, value=value, name=name)
    except ValidationError:
        # Not a plain locator value (zero-width or bidi characters, not NFC, over the length
        # cap): the page offered it, so the refusal is counted, not silent.
        flags.note(node, f"locator_invalid_{kind.value}")
        return None


# --- Descendant selectors over that DOM -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Compound:
    tag: str
    cls: str | None = None

    def matches(self, node: Node) -> bool:
        return node.tag == self.tag and (
            self.cls is None or self.cls in node.attrs.get("class", "").split()
        )

    def css(self) -> str:
        return self.tag if self.cls is None else f"{self.tag}.{self.cls}"


def _css(chain: Sequence[_Compound]) -> str:
    return " ".join(part.css() for part in chain)


def _select(scope: Node, chain: Sequence[_Compound]) -> list[Node]:
    """Descendants of `scope` a descendant selector would match. Like `querySelectorAll`, the
    ancestors that satisfy the earlier compounds may lie above the scope."""
    hits: list[Node] = []
    for node in scope.walk():
        if node is scope or not chain[-1].matches(node):
            continue
        wanted = len(chain) - 2
        cursor = node.parent
        while wanted >= 0 and cursor is not None:
            if chain[wanted].matches(cursor):
                wanted -= 1
            cursor = cursor.parent
        if wanted < 0:
            hits.append(node)
    return hits


# --- The results region -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ElementOffer:
    """One element a field could come from. `element_id` is made up by code (`o3`, `i1`); the
    ladder is how the interpreter will find the element and never reaches the labeller."""

    element_id: str
    tag: str
    classes: tuple[str, ...]
    testid: str | None
    parent: str | None
    source: Literal["text", "attribute"]
    attribute: str | None
    sample: str
    ladder: tuple[Locator, ...]

    def describe(self) -> str:
        """One prompt line. Every part is a name code chose or a sanitised sample."""
        shape = self.tag + "".join(f".{name}" for name in self.classes[:2])
        parts = [self.element_id, shape]
        if self.testid is not None and not is_linkish(self.testid):
            parts.append(f"testid={self.testid}")
        if self.parent is not None and not is_linkish(self.parent):
            parts.append(f"in {self.parent}")
        parts.append("text" if self.attribute is None else f"attribute {self.attribute}")
        parts.append(self.sample)
        return " | ".join(parts)


@dataclass(frozen=True, slots=True)
class ResultsAnalysis:
    row_ladder: tuple[Locator, ...]
    row_count: int
    offers: tuple[ElementOffer, ...]
    flagged: int = 0  # elements and locator values refused because they looked like a link


def _leaf_sources(row: Node, flags: _Flags) -> list[tuple[Node, str | None, str]]:
    """(element, attribute or None for text, raw value), in document order. An element whose
    attributes look like a link or host is skipped."""
    found: list[tuple[Node, str | None, str]] = []
    for node in row.walk():
        if node is not row and _linkish_attribute(node, flags):
            continue
        for name, value in node.attrs.items():
            if name != "data-testid" and _ATTRIBUTE.fullmatch(name):
                stripped = value.strip()
                if stripped and len(stripped) <= 200:
                    found.append((node, name, stripped))
        if node is not row and not node.children:
            text = " ".join(node.text.split())
            if text:
                found.append((node, None, text))
    return found


def _leaf_ladder(row: Node, node: Node, flags: _Flags) -> tuple[Locator, ...]:
    """Ways to find `node` among the descendants of its row, each matching it alone."""
    if node is row:
        return ()
    rungs: list[Locator] = []
    testid = _testid(node, flags)
    if (
        testid is not None
        and sum(1 for n in row.walk() if n is not row and _testid(n, flags) == testid) == 1
    ):
        found = _locator(LocatorKind.TEST_ID, testid, flags=flags, node=node)
        if found is not None:
            rungs.append(found)
    chains: list[list[_Compound]] = [[_Compound(node.tag, cls)] for cls in _classes(node)]
    chains.append([_Compound(node.tag)])
    parent = node.parent
    if parent is not None and parent is not row and parent.tag != "#document":
        chains.extend([_Compound(parent.tag, cls), _Compound(node.tag)] for cls in _classes(parent))
    for chain in chains:
        hits = _select(row, chain)
        if len(hits) == 1 and hits[0] is node:
            found = _locator(LocatorKind.CSS, _css(chain), flags=flags, node=node)
            if found is not None:
                rungs.append(found)
                break  # a ladder holds each kind once: the first selector that finds it alone
    return tuple(rungs)


def _row_offers(row: Node, *, with_ladders: bool, flags: _Flags) -> list[ElementOffer]:
    offers: list[ElementOffer] = []
    for node, attribute, value in _leaf_sources(row, flags):
        ladder = _leaf_ladder(row, node, flags) if with_ladders else ()
        if with_ladders and node is not row and not ladder:
            continue  # nothing stable to find it by: not offered
        parent = node.parent
        parent_hint = None
        if parent is not None and parent is not row and parent.tag != "#document":
            parent_classes = _classes(parent)
            parent_hint = parent.tag + (f".{parent_classes[0]}" if parent_classes else "")
        offers.append(
            ElementOffer(
                element_id=f"o{len(offers) + 1}",
                tag=node.tag,
                classes=_classes(node),
                testid=_testid(node, flags),
                parent=parent_hint,
                source="text" if attribute is None else "attribute",
                attribute=attribute,
                sample=sanitize_sample(value),
                ladder=ladder,
            )
        )
        if len(offers) == MAX_OFFERS:
            break
    return offers


def _header_row(node: Node) -> bool:
    return node.tag == "tr" and bool(node.children) and all(c.tag == "th" for c in node.children)


def _row_groups(root: Node) -> list[list[Node]]:
    groups: list[list[Node]] = []
    for parent in root.walk():
        if _hidden(parent):
            continue
        buckets: dict[tuple[str, str], list[Node]] = {}
        for child in parent.children:
            if child.tag in _ROW_TAGS and not _hidden(child) and not _header_row(child):
                key = (child.tag, " ".join(sorted(_classes(child))))
                buckets.setdefault(key, []).append(child)
        groups.extend(buckets.values())
    return groups


def _row_ladder(root: Node, rows: list[Node], flags: _Flags) -> tuple[Locator, ...]:
    wanted = {id(row) for row in rows}
    first = rows[0]
    rungs: list[Locator] = []
    testid = _testid(first, flags)
    if testid is not None:
        hits = [node for node in root.walk() if _testid(node, _Flags()) == testid]
        found = _locator(LocatorKind.TEST_ID, testid, flags=flags, node=first)
        if found is not None and {id(node) for node in hits} == wanted:
            rungs.append(found)
    chains: list[list[_Compound]] = [[_Compound(first.tag, cls)] for cls in _classes(first)]
    between: list[_Compound] = []
    cursor = first.parent
    while cursor is not None and cursor.tag != "#document":
        classes = _classes(cursor)
        if classes:
            chains.append(
                [_Compound(cursor.tag, classes[0]), *reversed(between), _Compound(first.tag)]
            )
            break
        between.append(_Compound(cursor.tag))
        cursor = cursor.parent
    for chain in chains:
        if {id(node) for node in _select(root, chain)} == wanted:
            found = _locator(LocatorKind.CSS, _css(chain), flags=flags, node=first)
            if found is not None:
                rungs.append(found)
                break  # likewise: one css rung, the first selector that finds exactly the rows
    return tuple(rungs)


def analyse_results(root: Node) -> ResultsAnalysis | None:
    """The result rows of a page, or None when it has none. Two equally good regions are
    `ambiguous`: discovery does not guess which one the owner meant."""
    best: list[tuple[tuple[int, int], list[Node]]] = []
    for rows in _row_groups(root):
        size = len(_row_offers(rows[0], with_ladders=False, flags=_Flags()))
        if size >= MIN_ROW_OFFERS:
            best.append(((size, len(rows)), rows))
    if not best:
        return None
    best.sort(key=lambda item: item[0], reverse=True)
    if len(best) > 1 and best[0][0] == best[1][0]:
        raise PaError(ErrorCategory.AMBIGUOUS, "the page has two equally likely result regions")
    rows = best[0][1]
    flags = _Flags()
    ladder = _row_ladder(root, rows, flags)
    if not ladder:
        raise PaError(
            ErrorCategory.AMBIGUOUS,
            f"the result rows have no stable locator ({flags.count} refused as links)",
        )
    offers = tuple(_row_offers(rows[0], with_ladders=True, flags=flags))
    return ResultsAnalysis(
        row_ladder=ladder, row_count=len(rows), offers=offers, flagged=flags.count
    )


# --- The search form --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FormAnalysis:
    method: str  # lower-case; discovery refuses anything but "get"
    inputs: tuple[ElementOffer, ...]
    submit_ladder: tuple[Locator, ...]
    # Names of the controls whose values the form itself puts in a GET URL: the text inputs it
    # takes and its selects. Hidden inputs are not among them.
    control_names: tuple[str, ...] = ()
    flagged: int = 0


# A control that would send the search somewhere or some way the form does not say.
_REDIRECTING = ("formmethod", "formaction", "formtarget", "target")


def _text_inputs(form: Node) -> list[Node]:
    return [
        node
        for node in form.walk()
        if node.tag == "input"
        and node.attrs.get("type", "").lower() in _TEXT_INPUT_TYPES
        and "disabled" not in node.attrs
        and not _hidden(node)
    ]


def _input_label(root: Node, node: Node) -> str:
    identifier = node.attrs.get("id")
    if identifier:
        for label in root.walk():
            if label.tag == "label" and label.attrs.get("for") == identifier:
                return _words(label)
    cursor = node.parent
    while cursor is not None:
        if cursor.tag == "label":
            return _words(cursor)
        cursor = cursor.parent
    return node.attrs.get("aria-label", "") or node.attrs.get("placeholder", "")


def _is_submit(node: Node) -> bool:
    kind = node.attrs.get("type", "").lower()
    return (node.tag == "button" and (kind or "submit") == "submit") or (
        node.tag == "input" and kind in {"submit", "image"}
    )


def _refuse_redirecting_submission(root: Node, form: Node) -> None:
    """A GET search form is submitted by the form as written. A form or button that overrides
    the method, the action or the target, or a submit button tied to a form by `form=`, is how a
    page makes a submission the owner did not see; discovery refuses all of them."""
    for node in (form, *(n for n in root.walk() if _is_submit(n))):
        if any(name in node.attrs for name in _REDIRECTING):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "the search form overrides how it is submitted"
            )
    for node in root.walk():
        if _is_submit(node) and "form" in node.attrs:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED, "a submit button is tied to a form by attribute"
            )


def analyse_form(root: Node) -> FormAnalysis | None:
    """The one search form on a page: its text inputs as offers and its single submit button."""
    forms = [f for f in root.walk() if f.tag == "form" and not _hidden(f) and _text_inputs(f)]
    if not forms:
        return None
    if len(forms) > 1:
        raise PaError(ErrorCategory.AMBIGUOUS, "the page has more than one search form")
    form = forms[0]
    _refuse_redirecting_submission(root, form)
    flags = _Flags()
    offers: list[ElementOffer] = []
    for node in _text_inputs(form):
        if _linkish_attribute(node, flags):
            continue
        label = _input_label(root, node)
        rungs = [
            found
            for found in (
                _locator(LocatorKind.LABEL, label, flags=flags, node=node) if label else None,
                _locator(LocatorKind.TEST_ID, _testid(node, flags) or "", flags=flags, node=node),
                _locator(
                    LocatorKind.CSS, f"input#{node.attrs.get('id', '')}", flags=flags, node=node
                )
                if _TOKEN.match(node.attrs.get("id", ""))
                else None,
            )
            if found is not None
        ]
        if not rungs:
            continue
        offers.append(
            ElementOffer(
                element_id=f"i{len(offers) + 1}",
                tag="input",
                classes=(),
                testid=_testid(node, flags),
                parent=None,
                source="text",
                attribute=None,
                sample=sanitize_sample(label),
                ladder=tuple(rungs),
            )
        )
    submits = [node for node in form.walk() if _is_submit(node)]
    if len(submits) != 1:
        raise PaError(ErrorCategory.AMBIGUOUS, "the search form needs exactly one submit button")
    button = submits[0]
    name = _words(button) if button.tag == "button" else button.attrs.get("value", "")
    classes = _classes(button)
    submit_rungs = [
        found
        for found in (
            _locator(LocatorKind.ROLE, "button", name, flags=flags, node=button) if name else None,
            _locator(LocatorKind.TEST_ID, _testid(button, flags) or "", flags=flags, node=button),
            _locator(LocatorKind.CSS, f"{button.tag}.{classes[0]}", flags=flags, node=button)
            if classes
            else None,
        )
        if found is not None
    ]
    if not offers or not submit_rungs:
        raise PaError(
            ErrorCategory.AMBIGUOUS,
            f"the search form has no stable locators ({flags.count} refused as links)",
        )
    controls = [
        node.attrs.get("name", "")
        for node in form.walk()
        if (node in _text_inputs(form) or node.tag == "select") and not _hidden(node)
    ]
    return FormAnalysis(
        method=form.attrs.get("method", "get").strip().lower() or "get",
        inputs=tuple(offers),
        submit_ladder=tuple(submit_rungs),
        control_names=tuple(name for name in controls if _URL_CHARS.match(name) and name),
        flagged=flags.count,
    )


# --- Routes -----------------------------------------------------------------------------------


def infer_route_template(
    location: str,
    values: Mapping[str, str],
    required: frozenset[str],
    control_names: frozenset[str],
) -> str | None:
    """A path template over typed fields for a location that encodes them, or None.

    `location` is the path and query of the page a form led to. A segment or query value equal to
    exactly one typed identity value becomes that field's placeholder; a value that equals two
    (the same airport twice) makes the whole inference ambiguous and gives None, as does a
    literal that is not plain URL text, or a route that leaves a field the form took out of the
    URL (it would not reproduce the click path). A typed value may become a placeholder only in a
    query parameter the form's own controls name (`control_names`): a value that merely equals a
    typed one in another parameter or in the path (`?ref=2026-12-20`, `/BRU/`) is not something the
    form sent, so there is no inference and the click path stays. Code decides; no model.
    """
    parts = urlsplit(location)
    by_value: dict[str, list[str]] = {}
    for name, value in values.items():
        if name in IDENTITY_FIELDS:
            by_value.setdefault(value, []).append(name)

    def piece(text: str, *, typed_allowed: bool) -> str | None:
        names = by_value.get(text, [])
        if len(names) > 1 or (names and not typed_allowed):
            return None
        if names:
            return "{" + names[0] + "}"
        return text if _URL_CHARS.match(text) else None

    path_pieces: list[str] = []
    for segment in (unquote(part) for part in parts.path.split("/")):
        item = piece(segment, typed_allowed=False) if segment else ""
        if item is None:
            return None
        path_pieces.append(item)
    try:
        pairs = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
    except ValueError:
        return None
    query_pieces: list[str] = []
    for key, value in pairs:
        item = piece(value, typed_allowed=key in control_names)
        if not key or not _URL_CHARS.match(key) or item is None:
            return None
        query_pieces.append(item)
    template = "/".join(path_pieces)
    if pairs:
        template += "?" + "&".join(
            f"{key}={value}" for (key, _), value in zip(pairs, query_pieces, strict=True)
        )
    used = set(placeholders(template))
    if not used or not required <= used:
        return None
    try:
        return _TEMPLATE_CHECK.validate_python(template)
    except ValidationError:
        return None
