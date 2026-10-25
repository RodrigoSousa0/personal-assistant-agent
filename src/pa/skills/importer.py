"""Import one explicit SKILL.md as an inactive blueprint (D7.1; plan 3.4, 14 "Skills").

Import takes the bytes of one file the caller already chose: it never scans a directory, never
fetches a resource and never runs or follows anything in the file. The result is an `imported`
candidate without personalization, so by construction it can be validated and kept but never
activated; the owner's own tailored versions are what run (AD-20).
"""

from __future__ import annotations

import hashlib
from datetime import datetime

from pa.core.clock import ensure_utc
from pa.core.models import (
    PreconditionField,
    SkillManifest,
    SkillOrigin,
    SkillPrecondition,
    SkillProvenance,
    SkillVersion,
    TrustedContext,
)
from pa.core.results import ErrorCategory, PaError
from pa.memory.evidence import require_owner_channel
from pa.skills.registry import SkillRegistry
from pa.skills.skillmd import ParsedSkill, SkillFormatError, parse_skill_md


def import_skill(
    registry: SkillRegistry,
    ctx: TrustedContext,
    data: bytes,
    *,
    source_url: str,
    source_commit: str,
    license: str,
    now: datetime,
) -> SkillVersion:
    """Parse strictly and store as `imported` + `candidate`.

    The same bytes again return the stored version; the same name and version with different
    content is refused (plan 14). Only an owner channel imports: a worker or source never does.
    """
    require_owner_channel(ctx)
    try:
        parsed = parse_skill_md(data)
    except SkillFormatError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, f"skill import refused: {exc}") from exc
    manifest = _manifest(ctx, parsed, source_url, source_commit, license)
    return registry.store_version(
        ctx, manifest, parsed.body, support_event_ids=(), created_at=ensure_utc(now)
    )


def _manifest(
    ctx: TrustedContext, parsed: ParsedSkill, source_url: str, source_commit: str, license: str
) -> SkillManifest:
    try:
        return SkillManifest(
            owner_id=ctx.owner_id,
            name=parsed.name,
            version=parsed.version,
            family=parsed.family,
            description=parsed.description,
            preconditions=tuple(
                SkillPrecondition(field=PreconditionField(field), allowed=allowed)
                for field, allowed in parsed.preconditions
            ),
            stop_conditions=parsed.stop_conditions,
            required_capabilities=(),
            parameters=(),
            body_sha256=hashlib.sha256(parsed.body.encode("utf-8")).hexdigest(),
            personalization=None,
            provenance=SkillProvenance(
                origin=SkillOrigin.IMPORTED,
                source_url=source_url,
                source_commit=source_commit,
                license=license,
            ),
        )
    except ValueError as exc:  # pydantic's ValidationError and an unknown precondition field
        raise PaError(
            ErrorCategory.INVALID_INPUT, "skill import refused: manifest fields are invalid"
        ) from exc
