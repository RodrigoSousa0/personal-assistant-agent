# SPDX-License-Identifier: MIT
# Portions adapted from Hermes Agent, Copyright (c) 2025 Nous Research.
"""Metadata-first skill context with owner/episode-local content-digest deduplication.

Adapted from Hermes bf0203a794a07aac3ff764972ab9087baa4e4f4e:
agent/skill_utils.py:839-856 and tools/skills_tool_dedup.py:28-57.
See licenses/Hermes-MIT.txt and docs/upstream-reuse.md.

Trusted application code supplies immutable registry pins; this class neither validates
candidate quality nor activates skills. It never scans files, installs dependencies,
adds tools or runs a model. One instance belongs to one owner/episode. After ANY context
rebuild or tool-result prune, reset_context must precede another body load; no global cache
may assert that a body remains visible. The future planner must wire that lifecycle explicitly.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import uuid4

from pa.core.ids import OwnerId

MAX_CATALOG_ITEMS = 32
MAX_BODY_BYTES = 32_768
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_DESCRIPTION_LIMIT = 60


def _compact_description(description: str) -> str:
    # Hermes's compact index convention, with controls flattened for a single-line summary.
    normalized = " ".join(description.strip().strip("'\"").split())
    return (
        normalized[: _DESCRIPTION_LIMIT - 3] + "..."
        if len(normalized) > _DESCRIPTION_LIMIT
        else normalized
    )


@dataclass(frozen=True, slots=True)
class PinnedSkill:
    """Content snapshot supplied by an owner-checked registry, not a model authorization."""

    owner_id: OwnerId
    name: str
    version: str
    description: str
    body: str
    sha256: str


@dataclass(frozen=True, slots=True)
class SkillSummary:
    name: str
    version: str
    description: str
    sha256: str


@dataclass(frozen=True, slots=True)
class SkillView:
    name: str
    version: str
    sha256: str
    content: str | None
    unchanged: bool
    context_id: str
    context_generation: int


class SkillContext:
    """A bounded snapshot; no permission, registry or persistent state can be changed here."""

    def __init__(self, owner_id: OwnerId, episode_id: str, assets: Sequence[PinnedSkill]) -> None:
        if not isinstance(owner_id, str) or not owner_id:
            raise ValueError("owner is required")
        if not isinstance(episode_id, str) or not episode_id or len(episode_id) > 128:
            raise ValueError("episode identifier is required and bounded")
        if len(assets) > MAX_CATALOG_ITEMS:
            raise ValueError("skill catalog exceeds item budget")
        self._assets: dict[str, PinnedSkill] = {}
        self._seen: dict[tuple[str, str], str] = {}
        self._context_id = uuid4().hex
        self._context_generation = 0
        for asset in assets:
            if asset.owner_id != owner_id:
                raise ValueError("skill owner does not match context owner")
            if (
                not isinstance(asset.name, str)
                or len(asset.name) > 64
                or not _NAME.fullmatch(asset.name)
                or not isinstance(asset.version, str)
                or not _VERSION.fullmatch(asset.version)
                or not isinstance(asset.sha256, str)
                or not _SHA256.fullmatch(asset.sha256)
            ):
                raise ValueError("invalid skill pin")
            if asset.name in self._assets:
                raise ValueError("duplicate skill identifier")
            if not isinstance(asset.body, str) or not isinstance(asset.description, str):
                raise ValueError("skill body and description must be text")
            encoded = asset.body.encode("utf-8")
            if not encoded or len(encoded) > MAX_BODY_BYTES:
                raise ValueError("skill body exceeds byte budget or is empty")
            if len(asset.description.encode("utf-8")) > 1024:
                raise ValueError("skill description exceeds byte budget")
            digest = hashlib.sha256(encoded).hexdigest()
            if not hmac.compare_digest(digest, asset.sha256):
                raise ValueError("skill digest does not match pinned content")
            self._assets[asset.name] = asset

    def index(self) -> tuple[SkillSummary, ...]:
        return tuple(
            SkillSummary(
                asset.name, asset.version, _compact_description(asset.description), asset.sha256
            )
            for asset in sorted(self._assets.values(), key=lambda item: item.name)
        )

    def load(self, name: str) -> SkillView:
        """Read without claiming admission: an over-budget body may never reach the prompt."""
        asset = self._assets[name]
        key = (asset.name, asset.version)
        unchanged = self._seen.get(key) == asset.sha256
        return SkillView(
            asset.name,
            asset.version,
            asset.sha256,
            None if unchanged else asset.body,
            unchanged,
            self._context_id,
            self._context_generation,
        )

    def mark_admitted(self, view: SkillView) -> None:
        """Trusted context builder calls this only after admitting the full body to its prompt."""
        asset = self._assets.get(view.name)
        if (
            asset is None
            or view.context_id != self._context_id
            or view.context_generation != self._context_generation
            or view.version != asset.version
            or view.sha256 != asset.sha256
            or view.content != asset.body
            or view.unchanged
        ):
            raise ValueError("skill admission must match the pinned full body")
        self._seen[(asset.name, asset.version)] = asset.sha256

    def reset_context(self) -> None:
        """The old body may no longer be visible after compaction/pruning or a new context."""
        self._seen.clear()
        self._context_generation += 1
