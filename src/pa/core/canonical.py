"""Canonical JSON and hashes. Contract v1, pending Andrei's review.

Approval binds an action to the hash of its exact payload (plan section 6), so the same
logical payload must always give the same bytes: sorted keys, UTF-8, UTC timestamps with
fixed microsecond precision, explicit nulls, and no value whose text form is ambiguous.
Floats, decimals and sets are rejected rather than formatted: money is integer minor units,
and a set has no declared order.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from enum import Enum

from pydantic import BaseModel

HASH_PREFIX = "sha256:"


def _normalise(value: object) -> object:
    # bool before int: bool is an int subclass but must stay a JSON boolean.
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, Enum):
        return _normalise(value.value)
    if isinstance(value, int):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise TypeError("naive datetime cannot be hashed")
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return _normalise(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"mapping keys must be strings, got {type(key).__name__}")
            out[key] = _normalise(item)
        return out
    if isinstance(value, list | tuple):
        return [_normalise(item) for item in value]
    raise TypeError(f"{type(value).__name__} has no canonical form; use int, str or a record")


def canonical_json(value: object) -> bytes:
    return json.dumps(
        _normalise(value),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def payload_hash(value: object) -> str:
    return HASH_PREFIX + hashlib.sha256(canonical_json(value)).hexdigest()


def content_hash(text: str) -> str:
    """Hash of source text exactly as received (no normalisation), for the change gate."""
    return HASH_PREFIX + hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_key(*parts: object) -> str:
    """Deterministic key for dedupe and creation keys, built from typed parts in order."""
    return payload_hash(list(parts))
