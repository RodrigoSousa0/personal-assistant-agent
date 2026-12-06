"""Main-content text and links from a fetched page (D5.7, AD-26), with the standard library only.

The result is *data*: text that will be indexed and shown to the model inside a fenced reference
block, never instructions. Extraction therefore drops what a person cannot see or does not read,
which is also where hidden prompt injection lives:

* hard skip (text and links): `script`, `style`, `template`, `noscript`, `svg`, `math`, `iframe`,
  `object`, `embed`, `canvas`, and any element marked hidden (`hidden`, `aria-hidden="true"`,
  `type="hidden"`, an inline style with `display:none`, `visibility:hidden`, `font-size:0` or
  `opacity:0`);
* soft skip (text only, links still followed): `nav`, `footer`, `aside`, `form`, `button`, `select`,
  `textarea`, `dialog`. A site's navigation is how its pages are found, but it is not content.

Comments are never text. The characters dropped from hidden elements and comments are counted
(`Extracted.hidden_chars`), so a page that hides a lot of text shows up in the crawl stats. A
skipped element that is never closed hides the rest of the page: the page loses text rather than
letting unclosed markup smuggle hidden text in. Headings become Markdown headings so the chunker
cuts at them. A page with `<main>` or `<article>` is read from those regions when they hold
enough text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser

TITLE_MAX_CHARS = 200
MAIN_MIN_CHARS = 200
MAX_LINKS = 400

_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param"}
    | {"source", "track", "wbr"}
)
_HARD = frozenset(
    {"script", "style", "template", "noscript", "svg", "math", "iframe", "object", "embed"}
    | {"canvas"}
)
_SOFT = frozenset({"nav", "footer", "aside", "form", "button", "select", "textarea", "dialog"})
_BLOCKS = frozenset(
    {"p", "div", "section", "article", "main", "header", "li", "ul", "ol", "tr", "table"}
    | {"blockquote", "pre", "br", "hr", "dl", "dt", "dd", "figure", "figcaption", "details"}
    | {"summary", "h1", "h2", "h3", "h4", "h5", "h6", "address", "fieldset", "body"}
)
_HEAD_TAGS = frozenset(
    {"title", "meta", "link", "base", "script", "style", "noscript", "template", "head"}
)
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden"
    r"|font-size\s*:\s*0(?:px|pt|em|rem|%)?(?:\s*!\s*important)?\s*(?:;|$)"
    r"|opacity\s*:\s*0(?:\.0+)?(?:\s*!\s*important)?\s*(?:;|$)",
    re.IGNORECASE,
)
_SPACE = re.compile(r"[ \t\r\f\v\xa0]+")


@dataclass(frozen=True, slots=True)
class Extracted:
    """`links` are raw `href` values in document order; the crawler resolves and filters them.
    `noindex` and `nofollow` come from the page's robots meta tag."""

    title: str | None
    text: str
    links: tuple[str, ...]
    noindex: bool = False
    nofollow: bool = False
    hidden_chars: int = 0


class _Skip:
    """Skips one subtree: remembers the tag that opened it and counts that tag's nesting."""

    def __init__(self) -> None:
        self.tag: str | None = None
        self.depth = 0
        self.counted = False  # text inside is counted as hidden text, not just dropped

    @property
    def active(self) -> bool:
        return self.tag is not None

    def start(self, tag: str, *, counted: bool = False) -> None:
        if self.tag is None:
            self.tag, self.depth, self.counted = tag, 1, counted
        elif tag == self.tag:
            self.depth += 1

    def end(self, tag: str) -> None:
        if self.tag == tag:
            self.depth -= 1
            if self.depth == 0:
                self.tag = None


def _is_hidden(attrs: dict[str, str | None]) -> bool:
    if "hidden" in attrs:
        return True
    if (attrs.get("aria-hidden") or "").strip().lower() == "true":
        return True
    if (attrs.get("type") or "").strip().lower() == "hidden":
        return True
    return bool(_HIDDEN_STYLE.search(attrs.get("style") or ""))


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hard = _Skip()
        self.soft = _Skip()
        self.in_head = True
        self.in_title = False
        self.pre = 0
        self.main = 0
        self.title_parts: list[str] = []
        self.h1: str | None = None
        self.buffer: list[str] = []
        self.prefix = ""
        self.heading: int | None = None
        self.all_lines: list[tuple[str, bool]] = []
        self.main_lines: list[tuple[str, bool]] = []
        self.links: list[str] = []
        self.noindex = False
        self.nofollow = False
        self.hidden_chars = 0

    # --- output ---

    def flush(self) -> None:
        text = _SPACE.sub(" ", "".join(self.buffer)).strip()
        self.buffer = []
        prefix, self.prefix = self.prefix, ""
        if not text:
            return
        if self.heading is not None and self.h1 is None and self.heading == 1:
            self.h1 = text
        line = (prefix + text, prefix == "- ")
        self.all_lines.append(line)
        if self.main:
            self.main_lines.append(line)

    # --- events ---

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        values = {name.lower(): value for name, value in attrs}
        if self.in_head and tag not in _HEAD_TAGS:
            self.in_head = False
        if tag == "body":
            self.in_head = False
        if self.hard.active:
            self.hard.start(tag)
            return
        if tag in _VOID:
            self._void(tag, values)
            return
        if tag in _HARD or _is_hidden(values):
            self.flush()
            self.hard.start(tag, counted=tag not in _HARD)
            return
        if tag == "title":
            self.in_title = True
            return
        if self.soft.active:
            self.soft.start(tag)
        elif tag in _SOFT:
            self.flush()
            self.soft.start(tag)
        if tag == "a":
            self._link(values)
        if tag in ("main", "article"):
            self.flush()
            self.main += 1
        if tag in _BLOCKS:
            self.flush()
            if tag == "pre":
                self.pre += 1
            if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456":
                self.heading = int(tag[1])
                self.prefix = "#" * self.heading + " "
            elif tag == "li":
                self.prefix = "- "

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Browsers ignore the slash on a non-void element, so `<div hidden/>X</div>` still hides
        # X and `<script/>X</script>` still runs to its end tag. Void elements carry no text.
        values = {name.lower(): value for name, value in attrs}
        tag = tag.lower()
        if tag in _VOID:
            self._void(tag, values)
        else:
            self.handle_starttag(tag, attrs)

    def _void(self, tag: str, values: dict[str, str | None]) -> None:
        if tag == "meta" and not self.hard.active:
            name = (values.get("name") or "").strip().lower()
            if name in {"robots", "googlebot", "johnai"}:
                tokens = {t.strip() for t in (values.get("content") or "").lower().split(",")}
                self.noindex = self.noindex or bool(tokens & {"noindex", "none"})
                self.nofollow = self.nofollow or bool(tokens & {"nofollow", "none"})
        elif tag in ("br", "hr") and not self.hard.active and not self.soft.active:
            self.flush()

    def _link(self, values: dict[str, str | None]) -> None:
        href = values.get("href")
        rel = (values.get("rel") or "").lower().split()
        if href and "nofollow" not in rel and len(self.links) < MAX_LINKS:
            self.links.append(href.strip())

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.hard.active:
            self.hard.end(tag)
            return
        if tag == "title":
            self.in_title = False
            return
        if self.soft.active:
            self.soft.end(tag)
        if tag in ("main", "article") and self.main:
            self.flush()
            self.main -= 1
        if tag in _BLOCKS:
            self.flush()
            if tag == "pre" and self.pre:
                self.pre -= 1
            if tag.startswith("h") and len(tag) == 2:
                self.heading = None

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
            return
        if self.hard.active:
            if self.hard.counted:
                self.hidden_chars += len(data.strip())
            return
        if self.in_head or self.soft.active:
            return
        if self.pre:
            lines = data.split("\n")
            for index, part in enumerate(lines):
                self.buffer.append(part)
                if index < len(lines) - 1:
                    self.flush()
            return
        self.buffer.append(data)

    def handle_comment(self, data: str) -> None:
        self.hidden_chars += len(data.strip())

    def close(self) -> None:
        super().close()
        self.flush()


def _join(lines: list[tuple[str, bool]]) -> str:
    out: list[str] = []
    previous_item = False
    for text, is_item in lines:
        if out:
            out.append("\n" if is_item and previous_item else "\n\n")
        out.append(text)
        previous_item = is_item
    return "".join(out)


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = text[:limit]
    boundary = head.rfind("\n")
    return (head[:boundary] if boundary > limit // 2 else head).rstrip()


def extract_html(markup: str, *, max_chars: int) -> Extracted:
    """Text, title and links of an HTML document. Never raises on malformed markup."""
    reader = _Reader()
    try:
        reader.feed(markup.replace("\x00", ""))
        reader.close()
    except Exception:  # html.parser can raise on pathological input; keep what was read
        reader.flush()
    body = _join(reader.main_lines)
    if len(body) < MAIN_MIN_CHARS:
        body = _join(reader.all_lines)
    title = _SPACE.sub(" ", " ".join("".join(reader.title_parts).split())).strip()
    title = title or reader.h1 or ""
    return Extracted(
        title=title[:TITLE_MAX_CHARS] or None,
        text=_cut(body, max_chars),
        links=tuple(reader.links),
        noindex=reader.noindex,
        nofollow=reader.nofollow,
        hidden_chars=reader.hidden_chars,
    )


def extract_plain(text: str, *, max_chars: int) -> Extracted:
    """Plain text or Markdown: kept as written (NUL removed); the first `# ` line is the title."""
    cleaned = text.replace("\x00", "").strip()
    title = next(
        (line[2:].strip() for line in cleaned.splitlines()[:20] if line.startswith("# ")), None
    )
    return Extracted(
        title=title[:TITLE_MAX_CHARS] if title else None, text=_cut(cleaned, max_chars), links=()
    )
