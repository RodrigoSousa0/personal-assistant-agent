"""The read gate: which tools of a third-party server may ever be turned on (AD-29 5.2.4, G1-G5).

The gate is deny-only. A hint such as `readOnlyHint: true` can never allow a tool; it can only be
one more reason to refuse. Everything it looks at is structure: token lists matched against the
tool's name and its property names, the JSON-Schema shape of the input, and sizes. It does not
read the description (that is free text from a third party and is only ever shown to the owner,
sanitised) and never reads or routes the owner's words.

The same code runs before a tool is turned on and, in phase 1b, again before every call, on the
descriptor that was pinned.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "ACTION_TOKENS",
    "ADDRESS_TOKENS",
    "GateResult",
    "descriptor_hash",
    "descriptor_json",
    "fill_in_lines",
    "gate_all",
    "gate_descriptor",
    "normalise_descriptor",
    "sanitise",
    "tool_key",
]

MAX_DESCRIPTOR_BYTES = 8 * 1024
MAX_PROPERTIES = 6
MAX_ENUM_VALUES = 20
NAME_RULE = re.compile(r"[A-Za-z0-9_.-]{1,64}")

ADDRESS_TOKENS = frozenset(
    [
        "url",
        "uri",
        "link",
        "href",
        "endpoint",
        "host",
        "hostname",
        "domain",
        "ip",
        "path",
        "file",
        "filename",
        "filepath",
        "dir",
        "directory",
        "folder",
        "cmd",
        "command",
        "exec",
        "script",
        "shell",
        "code",
        "sql",
        "to",
        "cc",
        "bcc",
        "recipient",
        "recipients",
        "email",
        "phone",
        "webhook",
        "callback",
    ]
)
ACTION_TOKENS = frozenset(
    [
        "send",
        "post",
        "put",
        "patch",
        "create",
        "add",
        "insert",
        "write",
        "edit",
        "update",
        "upsert",
        "delete",
        "remove",
        "rm",
        "drop",
        "clear",
        "purge",
        "move",
        "rename",
        "copy",
        "upload",
        "publish",
        "share",
        "invite",
        "pay",
        "buy",
        "order",
        "book",
        "reserve",
        "transfer",
        "submit",
        "approve",
        "execute",
        "exec",
        "run",
        "eval",
        "install",
        "uninstall",
        "kill",
        "start",
        "stop",
        "restart",
        "set",
        "enable",
        "disable",
        "schedule",
        "reply",
        "forward",
        "archive",
        "label",
        "mark",
        "sync",
    ]
)
ADDRESS_FORMATS = frozenset(
    [
        "uri",
        "url",
        "email",
        "hostname",
        "ip",
        "ipv4",
        "ipv6",
        "idn-email",
        "idn-hostname",
        "uri-reference",
        "iri",
        "iri-reference",
        "uri-template",
    ]
)
_SCALARS = frozenset({"string", "integer", "number", "boolean"})
# Keywords that make a schema more than plain words and numbers, wherever they appear.
_COMPLEX_KEYS = frozenset(
    {
        "$ref",
        "$defs",
        "definitions",
        "anyOf",
        "oneOf",
        "allOf",
        "not",
        "if",
        "then",
        "else",
        "patternProperties",
        "items",
        "prefixItems",
    }
)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^A-Za-z0-9]+")


@dataclass(frozen=True, slots=True)
class GateResult:
    """`refusal` is None when the tool may be turned on, else one of `bad_name`,
    `changes_by_name`, `changes_by_hint`, `takes_address`, `complex_input`, `too_large`,
    `duplicate_name`. `token` is the word of the gate's own lists (or the schema `format`) that
    caused it, never a third party's text. `hint_missing`: the program does not say it only reads
    (the card says so; it is not a reason to refuse)."""

    refusal: str | None
    token: str | None = None
    hint_missing: bool = False

    @property
    def allowed(self) -> bool:
        return self.refusal is None

    @property
    def looks_like(self) -> str:
        return "changes" if self.refusal in {"changes_by_name", "changes_by_hint"} else "reads"


# Security review additions: words the first lists missed. A token also matches without trailing
# digits and without a plural `s` (`urls`, `url2`), and an action word of 4+ letters also matches
# as the start of a token (`sendmail`, `deleteitem`).
ADDRESS_TOKENS = ADDRESS_TOKENS | frozenset(
    [
        "address",
        "addr",
        "target",
        "website",
        "site",
        "source",
        "destination",
        "dest",
        "sender",
        "receiver",
        "mailbox",
    ]
)
ACTION_TOKENS = ACTION_TOKENS | frozenset(
    [
        "download",
        "notify",
        "cancel",
        "save",
        "push",
        "deploy",
        "grant",
        "revoke",
        "toggle",
        "apply",
        "commit",
        "trigger",
        "invoke",
        "store",
        "import",
        "replace",
        "reset",
        "modify",
        "change",
    ]
)
_ACTION_PREFIXES = tuple(sorted(w for w in ACTION_TOKENS if len(w) >= 4))
_ACRONYM = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")


def _forms(token: str) -> list[str]:
    base = token.rstrip("0123456789") or token
    forms = [token, base]
    if base.endswith("es") and len(base) > 4:
        forms.append(base[:-2])
    if base.endswith("s") and len(base) > 3:
        forms.append(base[:-1])
    return forms


def _match(token: str, words: frozenset[str]) -> str | None:
    return next((f for f in _forms(token) if f in words), None)


def _action_word(token: str) -> str | None:
    found = _match(token, ACTION_TOKENS)
    if found is not None:
        return found
    return next((a for a in _ACTION_PREFIXES if token.startswith(a)), None)


def tool_key(descriptor: Mapping[str, Any]) -> str:
    """The name a tool is stored and shown under: its own when it is plain, else a code-built
    `invalid-<hash8>`, so a raw third-party name (control or bidi characters) is never stored."""
    name = descriptor.get("name")
    if isinstance(name, str) and NAME_RULE.fullmatch(name) is not None:
        return name
    digest = hashlib.sha256(repr(name).encode("utf-8", errors="surrogatepass")).hexdigest()
    return f"invalid-{digest[:8]}"


def tokens(name: str) -> list[str]:
    """`setLocation`, `set_location` and `set-location` give `set` and `location`."""
    spaced = _ACRONYM.sub("_", _CAMEL.sub("_", name))
    return [t.lower() for t in _SPLIT.split(spaced) if t]


def normalise_descriptor(tool: Mapping[str, Any]) -> dict[str, Any]:
    """The five fields that are pinned, with explicit nulls for the ones a server left out."""
    return {
        "name": tool.get("name"),
        "description": tool.get("description"),
        "inputSchema": tool.get("inputSchema"),
        "outputSchema": tool.get("outputSchema"),
        "annotations": tool.get("annotations"),
    }


def descriptor_json(descriptor: Mapping[str, Any]) -> str:
    return json.dumps(
        normalise_descriptor(descriptor), sort_keys=True, ensure_ascii=True, separators=(",", ":")
    )


def descriptor_hash(descriptor: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON of name, description, inputSchema, outputSchema and
    annotations: a change to any of them is a changed tool."""
    return "sha256:" + hashlib.sha256(descriptor_json(descriptor).encode("utf-8")).hexdigest()


def sanitise(text: str | None, limit: int = 200) -> str:
    """Third-party text for the owner's eyes: no control or format (bidi) characters, one line of
    single spaces, clipped. It is shown as data and never interpreted."""
    kept = "".join(
        " " if ch in "\r\n\t" else ch
        for ch in (text or "")
        if unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Co", "Cn"} or ch in "\r\n\t"
    )
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[: limit - 1].rstrip() + "…"


def _hint_refusal(annotations: object) -> tuple[bool, bool]:
    """(refuse, hint_missing) from the annotations. Only a hint that says the tool writes or
    destroys refuses; a missing or favourable hint decides nothing."""
    if not isinstance(annotations, Mapping):
        return False, True
    for key in ("readOnlyHint", "destructiveHint"):
        if key in annotations and not isinstance(annotations[key], bool):
            return True, False  # a hint that is not a boolean is not trusted either way
    if annotations.get("readOnlyHint") is False or annotations.get("destructiveHint") is True:
        return True, False
    return False, annotations.get("readOnlyHint") is not True


def _has_complex_key(node: object) -> bool:
    if isinstance(node, Mapping):
        return any(k in _COMPLEX_KEYS or _has_complex_key(v) for k, v in node.items())
    if isinstance(node, list):
        return any(_has_complex_key(v) for v in node)
    return False


def _finite_bound(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _property_problem(name: object, schema: object) -> tuple[str, str | None] | None:
    """(refusal, token) for one property, or None when it is a plain scalar or short enum."""
    if not isinstance(name, str) or NAME_RULE.fullmatch(name) is None:
        return "complex_input", None
    for token in tokens(name):
        found = _match(token, ADDRESS_TOKENS)
        if found is not None:
            return "takes_address", found
    if not isinstance(schema, Mapping):
        return "complex_input", None
    fmt = schema.get("format")
    if isinstance(fmt, str) and fmt.lower() in ADDRESS_FORMATS:
        return "takes_address", fmt.lower()
    kind = schema.get("type")
    values = schema.get("enum")
    if values is not None:
        ok = (
            isinstance(values, list)
            and 1 <= len(values) <= MAX_ENUM_VALUES
            and all(isinstance(v, str) for v in values)
            and kind in {None, "string"}
        )
        return None if ok else ("complex_input", None)
    if not (isinstance(kind, str) and kind in _SCALARS):
        return "complex_input", None
    if kind in {"integer", "number"}:
        for bound in ("minimum", "maximum"):
            if bound in schema and not _finite_bound(schema[bound]):
                return "complex_input", None
    return None


def _input_problem(schema: object) -> tuple[str, str | None] | None:
    if not isinstance(schema, Mapping):
        return "complex_input", None
    if schema.get("type") not in {"object", None} or _has_complex_key(
        {k: v for k, v in schema.items() if k != "properties"}
    ):
        return "complex_input", None
    extra = schema.get("additionalProperties")
    if extra is not None and not isinstance(extra, bool):
        return "complex_input", None
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping) or len(properties) > MAX_PROPERTIES:
        return "complex_input", None
    problems = [_property_problem(n, s) for n, s in properties.items()]
    for found in problems:  # an address is the more specific answer: say it first
        if found is not None and found[0] == "takes_address":
            return found
    for found in problems:
        if found is not None:
            return found
    if any(_has_complex_key(s) for s in properties.values()):
        return "complex_input", None
    return None


def gate_descriptor(descriptor: Mapping[str, Any]) -> GateResult:
    """G1 to G5 for one tool (G5's collision rule needs the whole list: `gate_all`)."""
    desc = normalise_descriptor(descriptor)
    name = desc["name"]
    refuse_hint, hint_missing = _hint_refusal(desc["annotations"])
    if not isinstance(name, str) or NAME_RULE.fullmatch(name) is None:
        return GateResult("bad_name", None, hint_missing)
    if len(descriptor_json(desc).encode("utf-8")) > MAX_DESCRIPTOR_BYTES:
        return GateResult("too_large", None, hint_missing)
    for token in tokens(name):
        action = _action_word(token)
        if action is not None:
            return GateResult("changes_by_name", action, hint_missing)
    if refuse_hint:
        return GateResult("changes_by_hint", None, hint_missing)
    problem = _input_problem(desc["inputSchema"])
    if problem is not None:
        return GateResult(problem[0], problem[1], hint_missing)
    return GateResult(None, None, hint_missing)


def gate_all(descriptors: Iterable[Mapping[str, Any]]) -> dict[str, GateResult]:
    """Gate a server's whole list, keyed by tool name. Two names that fold to the same text (or
    one name listed twice) are all refused as `duplicate_name`: a server must not be able to
    shadow a tool the owner turned on."""
    listed = list(descriptors)
    folds: dict[str, int] = {}
    for d in listed:
        key = tool_key(d).casefold()
        folds[key] = folds.get(key, 0) + 1
    out: dict[str, GateResult] = {}
    for d in listed:
        name = tool_key(d)
        if folds[name.casefold()] > 1:
            out[name] = GateResult("duplicate_name", None, False)
        else:
            out[name] = gate_descriptor(d)
    return out


def fill_in_lines(descriptor: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(property, what John AI would fill in) for the card, from the schema alone."""
    schema = normalise_descriptor(descriptor)["inputSchema"]
    properties = schema.get("properties", {}) if isinstance(schema, Mapping) else {}
    lines: list[tuple[str, str]] = []
    for name, prop in properties.items():
        if not isinstance(prop, Mapping):
            continue
        lines.append((sanitise(str(name), 40), _what(prop)))
    return lines


def _what(prop: Mapping[str, Any]) -> str:
    values = prop.get("enum")
    if isinstance(values, Sequence) and not isinstance(values, str):
        return "one of: " + ", ".join(sanitise(str(v), 24) for v in values[:MAX_ENUM_VALUES])
    kind = prop.get("type")
    if kind == "boolean":
        return "yes or no"
    if kind in {"integer", "number"}:
        low, high = prop.get("minimum"), prop.get("maximum")
        word = "a whole number" if kind == "integer" else "a number"
        if _finite_bound(low) and _finite_bound(high):
            return f"{word}, {low} to {high}"
        return word
    return "text"
