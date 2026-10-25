"""Owner-scoped skill versions, the catalog head and episode pinning (D7.1, D7.4; AD-12, AD-21).

Versions are immutable once stored. The active pointer for a skill name changes only through
`activate`, `disable` and `rollback`, each of which compare-and-swaps the owner's catalog head,
moves the pointer and writes the audit row in one writer transaction, so a failure leaves nothing
partial. A skill is data: nothing here grants a capability, runs a body or lets a model change
the catalog (H-3). Callers are trusted runtime code; there is no model-facing entry point.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import ValidationError

from pa.actions.policy import is_effect_bearing
from pa.core.canonical import payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ActionId, OwnerId
from pa.core.models import (
    ActivationReceipt,
    RuntimeMode,
    SkillManifest,
    SkillOrigin,
    SkillVersion,
    SkillVersionState,
    TrustedChannel,
    TrustedContext,
    ValidationReport,
)
from pa.core.results import ErrorCategory, PaError
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.skills.context import MAX_BODY_BYTES, MAX_CATALOG_ITEMS, PinnedSkill, SkillContext

MAX_MANIFEST_BYTES = 16_384
MAX_REPORT_BYTES = 65_536
MAX_REASON_CHARS = 200

_TRUSTED_CHANNELS = frozenset(
    {TrustedChannel.WORKER, TrustedChannel.OWNER_CHAT, TrustedChannel.CLI, TrustedChannel.FIXTURE}
)


def require_trusted(ctx: TrustedContext) -> None:
    """Trusted runtime code only. A fixture channel is never a personal-mode credential."""
    if not isinstance(ctx, TrustedContext) or ctx.channel not in _TRUSTED_CHANNELS:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "a trusted context is required")
    if ctx.channel is TrustedChannel.FIXTURE and ctx.mode is not RuntimeMode.FIXTURE:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the fixture channel needs fixture mode")


class LearningMode(StrEnum):
    DEVELOPMENT = "development"
    FROZEN = "frozen"
    PAUSED = "paused"


@dataclass(frozen=True, slots=True)
class LearningPolicy:
    mode: LearningMode
    auto_activate_non_effect: bool


def learning_policy_in(conn: sqlite3.Connection, owner_id: OwnerId) -> LearningPolicy | None:
    """No row means learning is off (fail closed, plan 3.6)."""
    row = conn.execute(
        "SELECT mode, auto_activate_non_effect FROM skill_learning_policy WHERE owner_id = ?",
        (owner_id,),
    ).fetchone()
    if row is None:
        return None
    return LearningPolicy(LearningMode(row["mode"]), bool(row["auto_activate_non_effect"]))


def version_from_row(row: sqlite3.Row) -> SkillVersion:
    try:
        return SkillVersion(
            manifest=SkillManifest.model_validate_json(row["manifest_json"]),
            body=row["body"],
            state=SkillVersionState(row["state"]),
            content_hash=row["content_hash"],
            created_at=from_text(row["created_at"]),
        )
    except (ValidationError, ValueError) as exc:
        raise PaError(ErrorCategory.VERIFIER_FAILED, "stored skill version is invalid") from exc


def store_version_in(
    conn: sqlite3.Connection,
    ctx: TrustedContext,
    manifest: SkillManifest,
    body: str,
    *,
    support_event_ids: tuple[str, ...],
    created_at: datetime,
) -> SkillVersion:
    """Insert one immutable candidate inside the caller's writer transaction.

    The same bytes again return the stored version; the same name and version with different
    content is refused. Support rows are what erasure follows, so every trace event the
    personalization cites must be one of this owner's retained events and must be listed.
    """
    require_trusted(ctx)
    if manifest.owner_id != ctx.owner_id:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "manifest belongs to another owner")
    try:
        # A frozen record can be copied without validation; re-check the whole manifest.
        manifest = SkillManifest.model_validate(manifest.model_dump())
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid skill manifest") from exc
    encoded = body.encode("utf-8")
    if not encoded or len(encoded) > MAX_BODY_BYTES:
        raise PaError(ErrorCategory.INVALID_INPUT, "skill body is empty or exceeds its byte limit")
    if hashlib.sha256(encoded).hexdigest() != manifest.body_sha256:
        raise PaError(ErrorCategory.INVALID_INPUT, "skill body does not match its manifest digest")
    manifest_json = manifest.model_dump_json()
    if len(manifest_json.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise PaError(ErrorCategory.INVALID_INPUT, "skill manifest exceeds its byte limit")
    digest = payload_hash(manifest)
    existing = conn.execute(
        "SELECT * FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
        (ctx.owner_id, manifest.name, manifest.version),
    ).fetchone()
    if existing is not None:
        if existing["content_hash"] != digest:
            raise PaError(
                ErrorCategory.INVALID_INPUT,
                "this skill name and version already exist with different content",
            )
        if existing["state"] == SkillVersionState.ERASED.value:
            raise PaError(ErrorCategory.INVALID_INPUT, "this skill version was erased")
        return version_from_row(existing)
    support = tuple(dict.fromkeys(support_event_ids))
    personalization = manifest.personalization
    if personalization is not None and not set(personalization.trace_event_ids) <= set(support):
        raise PaError(ErrorCategory.INVALID_INPUT, "every trace event must be a support event")
    for event_id in support:
        retained = conn.execute(
            "SELECT 1 FROM source_events WHERE owner_id = ? AND event_id = ? AND retention = ?",
            (ctx.owner_id, event_id, "retained"),
        ).fetchone()
        if retained is None:
            raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "a supporting event is unavailable")
    parent = manifest.provenance.parent_version
    if parent is not None:
        found = conn.execute(
            "SELECT state FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
            (ctx.owner_id, manifest.name, parent),
        ).fetchone()
        if found is None or found["state"] == SkillVersionState.ERASED.value:
            raise PaError(ErrorCategory.INVALID_INPUT, "the parent version is unavailable")
    conn.execute(
        "INSERT INTO skill_versions (owner_id, name, version, family, origin, state,"
        " manifest_json, body, content_hash, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ctx.owner_id,
            manifest.name,
            manifest.version,
            manifest.family,
            manifest.provenance.origin.value,
            SkillVersionState.CANDIDATE.value,
            manifest_json,
            body,
            digest,
            to_text(created_at),
        ),
    )
    conn.executemany(
        "INSERT INTO skill_version_support (owner_id, name, version, source_event_id)"
        " VALUES (?, ?, ?, ?)",
        ((ctx.owner_id, manifest.name, manifest.version, event_id) for event_id in support),
    )
    return SkillVersion(
        manifest=manifest,
        body=body,
        state=SkillVersionState.CANDIDATE,
        content_hash=digest,
        created_at=ensure_utc(created_at),
    )


@dataclass(frozen=True, slots=True)
class EpisodeSkills:
    """What one episode may load: its pinned context, the servable versions and what was lost."""

    context: SkillContext
    versions: tuple[SkillVersion, ...]
    omitted: tuple[str, ...]


def render_catalog_line(summary_description: str, version: SkillVersion) -> str:
    """`name@version: <compact description> [when field=a,b; field=c]`.

    The structured preconditions are rendered from the manifest, never from the 60-character
    description, so a qualifier written late in the description cannot be truncated away.
    """
    manifest = version.manifest
    conditions = "; ".join(f"{p.field.value}={','.join(p.allowed)}" for p in manifest.preconditions)
    return f"{manifest.name}@{manifest.version}: {summary_description} [when {conditions}]"


class SkillRegistry:
    def __init__(self, store: Store, clock: Clock) -> None:
        self.store = store
        self.clock = clock
        # An episode that pinned nothing has no pin row to remember it by (the schema holds a row
        # per pinned version), so this process remembers it; a restart forgets, which is
        # reported as a limitation of the v1.5 schema rather than worked around.
        self._pinned_empty: set[tuple[str, str]] = set()

    # --- learning policy ---------------------------------------------------------------------

    def set_learning_policy(
        self, ctx: TrustedContext, mode: LearningMode, *, auto_activate_non_effect: bool
    ) -> LearningPolicy:
        """Standing owner policy, set only from an owner channel; never a model argument."""
        require_owner_channel(ctx)
        stamp = to_text(self.clock.now())
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, stamp),
            )
            conn.execute(
                "INSERT INTO skill_learning_policy (owner_id, mode, auto_activate_non_effect,"
                " updated_at) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (owner_id) DO UPDATE SET mode = excluded.mode,"
                " auto_activate_non_effect = excluded.auto_activate_non_effect,"
                " updated_at = excluded.updated_at",
                (ctx.owner_id, LearningMode(mode).value, int(auto_activate_non_effect), stamp),
            )
        return LearningPolicy(LearningMode(mode), auto_activate_non_effect)

    def learning_policy(self, ctx: TrustedContext) -> LearningPolicy | None:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            return learning_policy_in(conn, ctx.owner_id)

    # --- versions ----------------------------------------------------------------------------

    def store_version(
        self,
        ctx: TrustedContext,
        manifest: SkillManifest,
        body: str,
        *,
        support_event_ids: tuple[str, ...] = (),
        created_at: datetime | None = None,
    ) -> SkillVersion:
        with self.store.writer.transaction() as conn:
            return store_version_in(
                conn,
                ctx,
                manifest,
                body,
                support_event_ids=support_event_ids,
                created_at=self.clock.now() if created_at is None else created_at,
            )

    def get_version(self, ctx: TrustedContext, name: str, version: str) -> SkillVersion | None:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
                (ctx.owner_id, name, version),
            ).fetchone()
        return None if row is None else version_from_row(row)

    def list_versions(
        self, ctx: TrustedContext, *, family: str | None = None
    ) -> tuple[SkillVersion, ...]:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM skill_versions WHERE owner_id = ? AND (? IS NULL OR family = ?)"
                " ORDER BY created_at, rowid",
                (ctx.owner_id, family, family),
            ).fetchall()
        return tuple(version_from_row(row) for row in rows)

    def record_validation(self, ctx: TrustedContext, report: ValidationReport) -> ValidationReport:
        """Store one report for an exact candidate and move it to validated or rejected."""
        require_trusted(ctx)
        if report.owner_id != ctx.owner_id:
            raise PaError(ErrorCategory.PERMISSION_DENIED, "report belongs to another owner")
        try:
            report = ValidationReport.model_validate(report.model_dump())
        except ValidationError as exc:
            raise PaError(ErrorCategory.INVALID_INPUT, "invalid validation report") from exc
        report_json = report.model_dump_json()
        if len(report_json.encode("utf-8")) > MAX_REPORT_BYTES:
            raise PaError(ErrorCategory.INVALID_INPUT, "validation report exceeds its byte limit")
        with self.store.writer.transaction() as conn:
            row = conn.execute(
                "SELECT state, content_hash FROM skill_versions"
                " WHERE owner_id = ? AND name = ? AND version = ?",
                (ctx.owner_id, report.name, report.version),
            ).fetchone()
            if row is None:
                raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the skill version is unavailable")
            if row["content_hash"] != report.content_hash:
                raise PaError(ErrorCategory.INVALID_INPUT, "report is for different content")
            if row["state"] != SkillVersionState.CANDIDATE.value:
                raise PaError(ErrorCategory.INVALID_INPUT, "only a candidate version is validated")
            try:
                conn.execute(
                    "INSERT INTO skill_validation_reports (owner_id, report_id, name, version,"
                    " content_hash, suite_id, development_only, passed, report_json, report_hash,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ctx.owner_id,
                        report.report_id,
                        report.name,
                        report.version,
                        report.content_hash,
                        report.suite_id,
                        int(report.development_only),
                        int(report.passed),
                        report_json,
                        payload_hash(report),
                        to_text(report.created_at),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise PaError(ErrorCategory.INVALID_INPUT, "report id is already used") from exc
            conn.execute(
                "UPDATE skill_versions SET state = ? WHERE owner_id = ? AND name = ?"
                " AND version = ? AND state = ?",
                (
                    SkillVersionState.VALIDATED.value
                    if report.passed
                    else SkillVersionState.REJECTED.value,
                    ctx.owner_id,
                    report.name,
                    report.version,
                    SkillVersionState.CANDIDATE.value,
                ),
            )
        return report

    # --- catalog -----------------------------------------------------------------------------

    def catalog_revision(self, ctx: TrustedContext) -> int:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            return _head_revision(conn, ctx.owner_id)

    def active_version(self, ctx: TrustedContext, name: str) -> str | None:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            return _pointer_version(conn, ctx.owner_id, name)

    def active(self, ctx: TrustedContext) -> tuple[SkillVersion, ...]:
        """The owner's active, non-suspended, validated versions, by name."""
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT v.* FROM skill_pointers p JOIN skill_versions v"
                " ON v.owner_id = p.owner_id AND v.name = p.name AND v.version = p.active_version"
                " WHERE p.owner_id = ? AND p.suspended = 0 AND p.active_version IS NOT NULL"
                " AND v.state = ? ORDER BY p.name",
                (ctx.owner_id, SkillVersionState.VALIDATED.value),
            ).fetchall()
        return tuple(version_from_row(row) for row in rows)

    def audit(self, ctx: TrustedContext) -> tuple[ActivationReceipt, ...]:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM skill_activation_audit WHERE owner_id = ? ORDER BY audit_seq",
                (ctx.owner_id,),
            ).fetchall()
        return tuple(
            ActivationReceipt(
                owner_id=ctx.owner_id,
                name=row["name"],
                version=row["version"],
                previous_version=row["previous_version"],
                catalog_revision=row["catalog_revision"],
                report_id=row["report_id"],
                approval_action_id=(
                    None
                    if row["approval_action_id"] is None
                    else ActionId(row["approval_action_id"])
                ),
                reason=row["reason"],
                recorded_at=from_text(row["recorded_at"]),
            )
            for row in rows
        )

    def activate(
        self,
        ctx: TrustedContext,
        name: str,
        version: str,
        *,
        report_id: str,
        expected_active_version: str | None,
        expected_catalog_revision: int,
        reason: str,
    ) -> ActivationReceipt:
        require_trusted(ctx)
        _check_reason(reason)
        with self.store.writer.transaction() as conn:
            _require_development_in(conn, ctx)
            row = _validated_row(conn, ctx, name, version)
            _require_activatable(row)
            _require_passed_report(conn, ctx, row, report_id)
            current = _pointer_version(conn, ctx.owner_id, name)
            if current != expected_active_version:
                raise PaError(ErrorCategory.STALE_REVISION, "the active version changed")
            if current == version:
                raise PaError(ErrorCategory.INVALID_INPUT, "this version is already active")
            return self._move_pointer_in(
                conn,
                ctx,
                name=name,
                family=row["family"],
                new_version=version,
                previous_version=current,
                report_id=report_id,
                expected_revision=expected_catalog_revision,
                reason=reason,
            )

    def disable(
        self, ctx: TrustedContext, name: str, *, expected_catalog_revision: int, reason: str
    ) -> ActivationReceipt:
        """Clear a pointer. Always allowed to a trusted caller, whatever the learning mode:
        turning a procedure off only removes behaviour (FR-25)."""
        require_trusted(ctx)
        _check_reason(reason)
        with self.store.writer.transaction() as conn:
            pointer = conn.execute(
                "SELECT family, active_version FROM skill_pointers WHERE owner_id = ? AND name = ?",
                (ctx.owner_id, name),
            ).fetchone()
            if pointer is None or pointer["active_version"] is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "this skill has no active version")
            return self._move_pointer_in(
                conn,
                ctx,
                name=name,
                family=pointer["family"],
                new_version=None,
                previous_version=pointer["active_version"],
                report_id=None,
                expected_revision=expected_catalog_revision,
                reason=reason,
            )

    def rollback(
        self,
        ctx: TrustedContext,
        name: str,
        to_version: str,
        *,
        expected_catalog_revision: int,
        reason: str,
    ) -> ActivationReceipt:
        """Point back at a retained validated version whose report passed."""
        require_trusted(ctx)
        _check_reason(reason)
        with self.store.writer.transaction() as conn:
            _require_development_in(conn, ctx)
            row = _validated_row(conn, ctx, name, to_version)
            _require_activatable(row)
            report = conn.execute(
                "SELECT report_id FROM skill_validation_reports WHERE owner_id = ? AND name = ?"
                " AND version = ? AND content_hash = ? AND passed = 1"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (ctx.owner_id, name, to_version, row["content_hash"]),
            ).fetchone()
            if report is None:
                raise PaError(ErrorCategory.PERMISSION_DENIED, "no passed report for this version")
            current = _pointer_version(conn, ctx.owner_id, name)
            if current == to_version:
                raise PaError(ErrorCategory.INVALID_INPUT, "this version is already active")
            return self._move_pointer_in(
                conn,
                ctx,
                name=name,
                family=row["family"],
                new_version=to_version,
                previous_version=current,
                report_id=report["report_id"],
                expected_revision=expected_catalog_revision,
                reason=reason,
            )

    def _move_pointer_in(
        self,
        conn: sqlite3.Connection,
        ctx: TrustedContext,
        *,
        name: str,
        family: str,
        new_version: str | None,
        previous_version: str | None,
        report_id: str | None,
        expected_revision: int,
        reason: str,
    ) -> ActivationReceipt:
        """Compare-and-swap the head, move the pointer and audit it; the caller's transaction
        makes the three one change."""
        stamp = ensure_utc(self.clock.now())
        head = conn.execute(
            "SELECT revision FROM skill_catalog_heads WHERE owner_id = ?", (ctx.owner_id,)
        ).fetchone()
        current = 0 if head is None else head["revision"]
        if current != expected_revision:
            raise PaError(ErrorCategory.STALE_REVISION, "the skill catalog changed")
        revision = current + 1
        if head is None:
            conn.execute(
                "INSERT INTO skill_catalog_heads (owner_id, revision, updated_at) VALUES (?, ?, ?)",
                (ctx.owner_id, revision, to_text(stamp)),
            )
        else:
            moved = conn.execute(
                "UPDATE skill_catalog_heads SET revision = ?, updated_at = ?"
                " WHERE owner_id = ? AND revision = ?",
                (revision, to_text(stamp), ctx.owner_id, current),
            )
            if moved.rowcount != 1:
                raise PaError(ErrorCategory.STALE_REVISION, "the skill catalog changed")
        conn.execute(
            "INSERT INTO skill_pointers (owner_id, name, family, active_version, suspended,"
            " catalog_revision) VALUES (?, ?, ?, ?, 0, ?)"
            " ON CONFLICT (owner_id, name) DO UPDATE SET family = excluded.family,"
            " active_version = excluded.active_version, suspended = 0,"
            " catalog_revision = excluded.catalog_revision",
            (ctx.owner_id, name, family, new_version, revision),
        )
        conn.execute(
            "INSERT INTO skill_activation_audit (owner_id, catalog_revision, name, version,"
            " previous_version, report_id, approval_action_id, reason, recorded_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
            (
                ctx.owner_id,
                revision,
                name,
                new_version,
                previous_version,
                report_id,
                reason,
                to_text(stamp),
            ),
        )
        return ActivationReceipt(
            owner_id=ctx.owner_id,
            name=name,
            version=new_version,
            previous_version=previous_version,
            catalog_revision=revision,
            report_id=report_id,
            reason=reason,
            recorded_at=stamp,
        )

    # --- episode pinning ---------------------------------------------------------------------

    def pin_episode(self, ctx: TrustedContext, episode_id: str) -> tuple[PinnedSkill, ...]:
        """Snapshot the owner's active versions for one episode, once.

        Repeat calls return the stored pins and never read the catalog again, so a later
        activation changes only later episodes. A pinned version that was erased since is
        omitted rather than served.
        """
        versions, _ = self._snapshot(ctx, episode_id)
        return tuple(_pin(ctx.owner_id, item) for item in versions)

    def episode_skills(self, ctx: TrustedContext, episode_id: str) -> EpisodeSkills:
        versions, omitted = self._snapshot(ctx, episode_id)
        pins = tuple(_pin(ctx.owner_id, item) for item in versions)
        return EpisodeSkills(SkillContext(ctx.owner_id, episode_id, pins), versions, omitted)

    def skill_context(self, ctx: TrustedContext, episode_id: str) -> SkillContext:
        """R1's context built only from this episode's pins and their stored bodies."""
        return self.episode_skills(ctx, episode_id).context

    def catalog_lines(self, ctx: TrustedContext, episode_id: str) -> tuple[str, ...]:
        skills = self.episode_skills(ctx, episode_id)
        by_name = {item.manifest.name: item for item in skills.versions}
        return tuple(
            render_catalog_line(summary.description, by_name[summary.name])
            for summary in skills.context.index()
        )

    def _snapshot(
        self, ctx: TrustedContext, episode_id: str
    ) -> tuple[tuple[SkillVersion, ...], tuple[str, ...]]:
        require_trusted(ctx)
        with self.store.writer.transaction() as conn:
            known = conn.execute(
                "SELECT 1 FROM episodes WHERE owner_id = ? AND episode_id = ?",
                (ctx.owner_id, episode_id),
            ).fetchone()
            if known is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "unknown episode for this owner")
            pins = conn.execute(
                "SELECT name, version, content_hash FROM episode_skill_pins"
                " WHERE owner_id = ? AND episode_id = ? ORDER BY name",
                (ctx.owner_id, episode_id),
            ).fetchall()
            marker = (str(ctx.owner_id), episode_id)
            if not pins and marker not in self._pinned_empty:
                pins = conn.execute(
                    "SELECT v.name AS name, v.version AS version, v.content_hash AS content_hash"
                    " FROM skill_pointers p JOIN skill_versions v ON v.owner_id = p.owner_id"
                    " AND v.name = p.name AND v.version = p.active_version"
                    " WHERE p.owner_id = ? AND p.suspended = 0 AND p.active_version IS NOT NULL"
                    " AND v.state = ? ORDER BY p.name LIMIT ?",
                    (ctx.owner_id, SkillVersionState.VALIDATED.value, MAX_CATALOG_ITEMS),
                ).fetchall()
                revision = _head_revision(conn, ctx.owner_id)
                conn.executemany(
                    "INSERT INTO episode_skill_pins (owner_id, episode_id, name, version,"
                    " content_hash, catalog_revision, pinned_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        (
                            ctx.owner_id,
                            episode_id,
                            pin["name"],
                            pin["version"],
                            pin["content_hash"],
                            revision,
                            to_text(self.clock.now()),
                        )
                        for pin in pins
                    ),
                )
                if not pins:
                    self._pinned_empty.add(marker)
            versions: list[SkillVersion] = []
            omitted: list[str] = []
            for pin in pins:
                row = conn.execute(
                    "SELECT * FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
                    (ctx.owner_id, pin["name"], pin["version"]),
                ).fetchone()
                label = f"{pin['name']}@{pin['version']}"
                if (
                    row is None
                    or row["state"] != SkillVersionState.VALIDATED.value
                    or row["body"] is None
                    or row["content_hash"] != pin["content_hash"]
                ):
                    omitted.append(label)
                    continue
                item = version_from_row(row)
                digest = hashlib.sha256((item.body or "").encode("utf-8")).hexdigest()
                if digest != item.manifest.body_sha256:
                    omitted.append(label)
                    continue
                versions.append(item)
        return tuple(versions), tuple(omitted)


def _pin(owner_id: OwnerId, item: SkillVersion) -> PinnedSkill:
    if item.body is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "an erased version cannot be pinned")
    return PinnedSkill(
        owner_id=owner_id,
        name=item.manifest.name,
        version=item.manifest.version,
        description=item.manifest.description,
        body=item.body,
        sha256=item.manifest.body_sha256,
    )


def _head_revision(conn: sqlite3.Connection, owner_id: OwnerId) -> int:
    row = conn.execute(
        "SELECT revision FROM skill_catalog_heads WHERE owner_id = ?", (owner_id,)
    ).fetchone()
    return 0 if row is None else row["revision"]


def _pointer_version(conn: sqlite3.Connection, owner_id: OwnerId, name: str) -> str | None:
    row = conn.execute(
        "SELECT active_version FROM skill_pointers WHERE owner_id = ? AND name = ?",
        (owner_id, name),
    ).fetchone()
    return None if row is None else row["active_version"]


def _check_reason(reason: str) -> None:
    if not 1 <= len(reason) <= MAX_REASON_CHARS:
        raise PaError(ErrorCategory.INVALID_INPUT, "a change reason of 1-200 characters is needed")


def _require_development_in(conn: sqlite3.Connection, ctx: TrustedContext) -> None:
    """Plan 3.6: no policy, or paused/frozen, denies pointer changes that add behaviour."""
    policy = learning_policy_in(conn, ctx.owner_id)
    if policy is None or policy.mode is not LearningMode.DEVELOPMENT:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "skill changes are not enabled")


def _validated_row(
    conn: sqlite3.Connection, ctx: TrustedContext, name: str, version: str
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
        (ctx.owner_id, name, version),
    ).fetchone()
    if row is None:
        raise PaError(ErrorCategory.SOURCE_UNAVAILABLE, "the skill version is unavailable")
    return row


def _require_activatable(row: sqlite3.Row) -> None:
    if row["state"] != SkillVersionState.VALIDATED.value or row["body"] is None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "only a validated version can be active")
    manifest = version_from_row(row).manifest
    if manifest.personalization is None or manifest.provenance.origin is SkillOrigin.IMPORTED:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "an imported blueprint is not the owner's own version and cannot be activated",
        )
    if is_effect_bearing(manifest.required_capabilities):
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "action-bearing activation needs owner consent, not available in this slice",
        )


def _require_passed_report(
    conn: sqlite3.Connection, ctx: TrustedContext, row: sqlite3.Row, report_id: str
) -> None:
    report = conn.execute(
        "SELECT name, version, content_hash, passed FROM skill_validation_reports"
        " WHERE owner_id = ? AND report_id = ?",
        (ctx.owner_id, report_id),
    ).fetchone()
    if (
        report is None
        or report["name"] != row["name"]
        or report["version"] != row["version"]
        or report["content_hash"] != row["content_hash"]
        or not report["passed"]
    ):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "no passed report for this exact version")
