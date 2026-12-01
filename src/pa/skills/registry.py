"""Owner-scoped skill versions, the catalog head and episode pinning (D7.1, D7.4; AD-12, AD-21).

Versions are immutable once stored. The active pointer for a skill name changes only through
`activate`, `disable` and `rollback`, each of which compare-and-swaps the owner's catalog head,
moves the pointer and writes the audit row in one writer transaction, so a failure leaves nothing
partial. A skill is data: nothing here grants a capability, runs a body or lets a model change
the catalog (H-3). Callers are trusted runtime code; there is no model-facing entry point.

Policy gating (plan 3.6): in `frozen` mode every catalog write is denied (import, store, validation
report, activate, rollback, disable). Without a `development` policy (paused or none) activation
and rollback are denied, and `disable` is allowed to an owner channel only because it removes
behaviour.

Chat scope (AD-30 5.1, migration 029). Skills have two scopes. `procedure` is everything above:
versioned manifests, a catalog head, episode pins, intake selection. `chat` is a text-only
SKILL.md the chat agent may write for itself: a name, a one-line "use when" description and a
body of at most about 800 tokens. A chat skill declares no capability and the validator refuses a
file that tries to (`permission_denied`); it grants no tool, and the owner's `OwnerConsent` is
never involved. It lives in its own tables (`chat_skills`, `chat_skill_history`), so it is not in
`skill_versions`, `skill_pointers`, `skill_catalog_heads` or an episode pin: intake selection,
`catalog_revision`, `catalog_lines` and `active` cannot see it, and writing one changes none of
them. The registry API below is the only way to write one; every write is a history row.

Known limitation (follow-up, needs a schema change): an episode that pinned no skill leaves no
`episode_skill_pins` row, so "pinned once" is remembered for it only inside this process. After a
restart such an episode would read the catalog again. A pin-marker table or column would fix it.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pydantic import ValidationError

from pa.actions.policy import is_effect_bearing
from pa.core.canonical import payload_hash
from pa.core.clock import Clock, ensure_utc
from pa.core.ids import ActionId, OwnerId, new_id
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
from pa.core.tokens import estimate_tokens
from pa.db.codec import from_text, to_text
from pa.db.store import Store
from pa.memory.evidence import require_owner_channel
from pa.skills.context import MAX_BODY_BYTES, MAX_CATALOG_ITEMS, PinnedSkill, SkillContext
from pa.skills.skillmd import body_problems

MAX_MANIFEST_BYTES = 16_384
MAX_REPORT_BYTES = 65_536
MAX_REASON_CHARS = 200
MAX_DESCRIPTION_BYTES = 1_024  # SkillContext refuses a longer description for every episode

# The channels an owner types a command on: only these can give the consent an action-bearing
# skill needs (the worker acts on nobody's approval).
_CONSENTING_CHANNELS = frozenset({TrustedChannel.OWNER_CHAT, TrustedChannel.CLI})


_CONSENT_SEAL = object()


# --- chat scope ----------------------------------------------------------------------------------


class SkillScope(StrEnum):
    PROCEDURE = "procedure"  # the study: versioned, validated, pinned per episode
    CHAT = "chat"  # text-only, model-writable, never selected at intake


MAX_CHAT_SKILL_TOKENS = 800
MAX_CHAT_SKILL_DESCRIPTION = 200
MAX_CHAT_SKILLS = 24
_CHAT_SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_FRONTMATTER_LINE = re.compile(r"([^:\s]+):[ \t]*(.*)")
_CHAT_KEYS = ("name", "description")


@dataclass(frozen=True, slots=True)
class ParsedChatSkill:
    name: str
    description: str
    body: str


def parse_chat_skill_md(
    text: str, *, count_tokens: Callable[[str], int] = estimate_tokens
) -> ParsedChatSkill:
    """Read and validate a chat SKILL.md, or raise a typed `PaError`.

    The file is `---`, two single-line keys (`name`, `description`), `---` and a plain-prose body.
    A key that grants anything (a capability, a tool, a permission) is `permission_denied`: a chat
    skill has no way to hold one. Any other key, a malformed block, a body with code, HTML, links
    or control characters, or one over about 800 tokens is `invalid_input`. This reads keys and
    sizes only; it never judges what the prose says."""
    if "\r" in text:
        raise PaError(ErrorCategory.INVALID_INPUT, "use LF line endings in a skill file")
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise PaError(ErrorCategory.INVALID_INPUT, "a skill file starts with a --- block")
    end = lines.index("---", 1)
    values: dict[str, str] = {}
    for line in lines[1:end]:
        match = _FRONTMATTER_LINE.fullmatch(line)
        if match is None:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "skill keys are single-line key: value pairs"
            )
        key, value = match.group(1), match.group(2).strip()
        folded = key.lower().replace("_", "-")
        if any(part in folded for part in ("capab", "tool", "permission", "grant", "allow")):
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "a chat skill cannot declare a capability or a tool",
            )
        if key not in _CHAT_KEYS:
            raise PaError(
                ErrorCategory.INVALID_INPUT, "a chat skill has a name and a description only"
            )
        if key in values:
            raise PaError(ErrorCategory.INVALID_INPUT, "each skill key appears once")
        values[key] = value
    if set(values) != set(_CHAT_KEYS):
        raise PaError(ErrorCategory.INVALID_INPUT, "a chat skill needs a name and a description")
    name, description = values["name"], values["description"]
    if _CHAT_SKILL_NAME.fullmatch(name) is None:
        raise PaError(
            ErrorCategory.INVALID_INPUT, "a skill name is 1-48 lowercase letters, digits or dashes"
        )
    if not 1 <= len(description) <= MAX_CHAT_SKILL_DESCRIPTION or body_problems(description):
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"the description is one plain line of at most {MAX_CHAT_SKILL_DESCRIPTION} characters",
        )
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise PaError(ErrorCategory.INVALID_INPUT, "a skill needs a body")
    if body_problems(body):
        raise PaError(
            ErrorCategory.INVALID_INPUT, "a chat skill is plain text: no code, HTML or links"
        )
    if count_tokens(body) > MAX_CHAT_SKILL_TOKENS:
        raise PaError(
            ErrorCategory.INVALID_INPUT,
            f"a chat skill body is at most {MAX_CHAT_SKILL_TOKENS} tokens",
        )
    return ParsedChatSkill(name, description, body)


CHAT_HISTORY_PER_SKILL = 20
CHAT_HISTORY_PER_OWNER = 200
_EVENT_REF = "event:"
MAX_CHAT_SKILL_SOURCES = 5


@dataclass(frozen=True, slots=True)
class ChatSkill:
    name: str
    description: str
    body: str
    version: int
    content_hash: str
    turn_id: str
    created_at: datetime
    updated_at: datetime
    skill_id: str = ""
    # Third-party text entered the turn that wrote the current text. A turn that loads this skill
    # is then tainted: the body is as untrusted as what it was written from.
    written_in_tainted_turn: bool = False
    # Set while the owner has the skill turned off (D11.7g): it stays stored, but it leaves the
    # chat pack's index and the `skill` tool will not read it. None means on.
    disabled_at: datetime | None = None

    @property
    def scope(self) -> SkillScope:
        return SkillScope.CHAT

    @property
    def enabled(self) -> bool:
        return self.disabled_at is None


@dataclass(frozen=True, slots=True)
class ChatSkillWrite:
    skill: ChatSkill
    created: bool
    unchanged: bool = False


@dataclass(frozen=True, slots=True)
class ChatSkillIndex:
    """The chat skills as the prompt lists them (`name: description`), with the one fact a caller
    needs to taint its turn: whether any listed skill was written in a tainted turn."""

    lines: tuple[str, ...]
    any_tainted: bool
    # The lines of the skills not written in a tainted turn: what the chat prompt lists (D4.20).
    clean_lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ChatSkillHistoryRow:
    seq: int
    name: str
    skill_id: str
    op: str
    version: int
    before_hash: str | None
    after_hash: str | None
    before_description: str | None
    before_body: str | None
    after_description: str | None
    after_body: str | None
    at: datetime
    turn_id: str


def _prune_chat_history(conn: sqlite3.Connection, owner_id: OwnerId) -> None:
    """Keep the last `CHAT_HISTORY_PER_SKILL` history rows of each skill and the newest
    `CHAT_HISTORY_PER_OWNER` of the owner; delete older rows (and the text they held), then the
    derivation rows of a skill that no longer exists and has no history left."""
    conn.execute(
        "DELETE FROM chat_skill_history WHERE owner_id = ? AND seq IN ("
        " SELECT seq FROM (SELECT seq, ROW_NUMBER() OVER (PARTITION BY skill_id ORDER BY seq DESC)"
        " AS n FROM chat_skill_history WHERE owner_id = ?) WHERE n > ?)",
        (owner_id, owner_id, CHAT_HISTORY_PER_SKILL),
    )
    conn.execute(
        "DELETE FROM chat_skill_history WHERE owner_id = ? AND seq IN ("
        " SELECT seq FROM chat_skill_history WHERE owner_id = ? ORDER BY seq DESC LIMIT -1"
        " OFFSET ?)",
        (owner_id, owner_id, CHAT_HISTORY_PER_OWNER),
    )
    conn.execute(
        "DELETE FROM chat_skill_derivations WHERE owner_id = ?"
        " AND skill_id NOT IN (SELECT skill_id FROM chat_skills WHERE owner_id = ?)"
        " AND skill_id NOT IN (SELECT skill_id FROM chat_skill_history WHERE owner_id = ?)",
        (owner_id, owner_id, owner_id),
    )


def _chat_skill(row: sqlite3.Row) -> ChatSkill:
    return ChatSkill(
        name=row["name"],
        description=row["description"],
        body=row["body"],
        version=row["version"],
        content_hash=row["content_hash"],
        turn_id=row["turn_id"],
        created_at=from_text(row["created_at"]),
        updated_at=from_text(row["updated_at"]),
        skill_id=row["skill_id"],
        written_in_tainted_turn=bool(row["written_in_tainted_turn"]),
        disabled_at=None if row["disabled_at"] is None else from_text(row["disabled_at"]),
    )


@dataclass(frozen=True, slots=True)
class OwnerConsent:
    """The owner's own consent to switch one skill on (plan 3.6), as a value.

    Like `TrustedContext` it is not a Pydantic model, so no validator can build one from model
    output or source JSON, and its constructor refuses anything but `issue_owner_consent`. That
    function is called from no module since D4.17c removed `ChatSkills.enable` (the
    `/skills enable` command, the John AI CLI verb and the onboarding section): chat skills are
    text-only notes of the agent now, and no effect skill can be switched on until an owner
    surface for it returns (`tests/policy/test_skill_boundaries.py` pins that nothing else mints
    one). It names the owner and the skill, so a consent given for one skill is no consent for
    another."""

    owner_id: OwnerId
    skill: str
    # The exact version the owner agreed to, so a version validated after they read the listing
    # is not switched on under this consent (D11.7g).
    version: str
    _seal: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._seal is not _CONSENT_SEAL:
            raise PaError(
                ErrorCategory.PERMISSION_DENIED,
                "OwnerConsent must come from issue_owner_consent",
            )


def issue_owner_consent(ctx: TrustedContext, skill: str, version: str) -> OwnerConsent:
    """Consent for one version of `skill`, from an owner channel only (never the worker)."""
    require_trusted(ctx)
    if not _may_consent(ctx):
        raise PaError(ErrorCategory.PERMISSION_DENIED, "consent needs the owner's own channel")
    return OwnerConsent(ctx.owner_id, skill, version, _seal=_CONSENT_SEAL)


def _consent_holds(
    consent: OwnerConsent | None, ctx: TrustedContext, name: str, version: str
) -> bool:
    return (
        isinstance(consent, OwnerConsent)
        and consent._seal is _CONSENT_SEAL
        and consent.owner_id == ctx.owner_id
        and consent.skill == name
        and consent.version == version
        and _may_consent(ctx)
    )


def _may_consent(ctx: TrustedContext) -> bool:
    """An owner channel, as `require_owner_channel` reads it (fixture mode stands in for one)."""
    return ctx.channel in _CONSENTING_CHANNELS or (
        ctx.channel is TrustedChannel.FIXTURE and ctx.mode is RuntimeMode.FIXTURE
    )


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


def refuse_frozen_in(conn: sqlite3.Connection, owner_id: OwnerId) -> None:
    """A frozen owner accepts no candidate, report or pointer change (plan 3.6)."""
    policy = learning_policy_in(conn, owner_id)
    if policy is not None and policy.mode is LearningMode.FROZEN:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "the skill catalog is frozen")


def version_from_row(row: sqlite3.Row) -> SkillVersion:
    """Rebuild a stored version. An erased row holds a scrubbed tombstone manifest (migration
    012), so its digest can no longer match `content_hash`; it is returned without that check
    and with no body, which keeps it unservable, unpinnable and unactivatable."""
    try:
        if row["state"] == SkillVersionState.ERASED.value:
            if row["body"] is not None:
                raise ValueError("an erased version still has a body")
            return SkillVersion.model_construct(
                manifest=SkillManifest.model_validate_json(row["manifest_json"]),
                body=None,
                state=SkillVersionState.ERASED,
                content_hash=row["content_hash"],
                created_at=from_text(row["created_at"]),
            )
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
    refuse_frozen_in(conn, ctx.owner_id)
    if manifest.owner_id != ctx.owner_id:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "manifest belongs to another owner")
    try:
        # A frozen record can be copied without validation; re-check the whole manifest.
        manifest = SkillManifest.model_validate(manifest.model_dump())
    except ValidationError as exc:
        raise PaError(ErrorCategory.INVALID_INPUT, "invalid skill manifest") from exc
    if conn.execute(
        "SELECT 1 FROM chat_skills WHERE owner_id = ? AND name = ?", (ctx.owner_id, manifest.name)
    ).fetchone():
        # The two scopes never share a name: a chat skill must not shadow, or be shadowed by, a
        # procedure skill of the same name.
        raise PaError(ErrorCategory.INVALID_INPUT, "a chat skill already has that name")
    encoded = body.encode("utf-8")
    if not encoded or len(encoded) > MAX_BODY_BYTES:
        raise PaError(ErrorCategory.INVALID_INPUT, "skill body is empty or exceeds its byte limit")
    if hashlib.sha256(encoded).hexdigest() != manifest.body_sha256:
        raise PaError(ErrorCategory.INVALID_INPUT, "skill body does not match its manifest digest")
    if len(manifest.description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        raise PaError(ErrorCategory.INVALID_INPUT, "the description exceeds 1,024 UTF-8 bytes")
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
            "SELECT 1 FROM source_events WHERE owner_id = ? AND event_id = ? AND retention = ?"
            " AND NOT EXISTS (SELECT 1 FROM source_retractions r WHERE"
            " r.owner_id = source_events.owner_id AND r.event_id = source_events.event_id)",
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
        self._cut: dict[tuple[str, str], tuple[str, ...]] = {}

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

    def support_intact(self, ctx: TrustedContext, name: str, version: str) -> bool:
        """Every source event the version rests on is still retained and not retracted. A version
        whose evidence was retracted is not validated, offered or switched on (an erasure moves
        it to ERASED itself; a provider delete only leaves a retraction row)."""
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT 1 FROM skill_version_support s WHERE s.owner_id = ? AND s.name = ?"
                " AND s.version = ? AND NOT EXISTS (SELECT 1 FROM source_events e WHERE"
                " e.owner_id = s.owner_id AND e.event_id = s.source_event_id"
                " AND e.retention = 'retained' AND NOT EXISTS (SELECT 1 FROM source_retractions r"
                " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)) LIMIT 1",
                (ctx.owner_id, name, version),
            ).fetchone()
        return row is None

    def passed_report_id(self, ctx: TrustedContext, name: str, version: str) -> str | None:
        """The newest passed report for this exact stored version, or None."""
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT r.report_id FROM skill_validation_reports r JOIN skill_versions v"
                " ON v.owner_id = r.owner_id AND v.name = r.name AND v.version = r.version"
                " AND v.content_hash = r.content_hash"
                " WHERE r.owner_id = ? AND r.name = ? AND r.version = ? AND r.passed = 1"
                " ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1",
                (ctx.owner_id, name, version),
            ).fetchone()
        return None if row is None else str(row["report_id"])

    def record_validation(self, ctx: TrustedContext, report: ValidationReport) -> ValidationReport:
        """Store one report for an exact candidate and move it to validated or rejected.

        This is the development path: D8's independent promotion reports must not be fed
        through it, because a stored passing report is all activation asks for here.
        """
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
            refuse_frozen_in(conn, ctx.owner_id)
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
        consent: OwnerConsent | None = None,
        shipped_content_hash: str | None = None,
    ) -> ActivationReceipt:
        """Point the skill at one validated version.

        `consent` is what an action-bearing version (one that names a capability) needs: the
        owner's own command for this skill, as a typed value only `issue_owner_consent` makes. The
        worker never has it, and nothing a model returns can produce one.

        `shipped_content_hash` is the content hash of the packaged built-in skill, computed by the
        caller from the file it ships. With a valid `consent` for this skill and a stored version
        whose content hash is exactly that, the activation does not need the `development` learning
        mode: switching on a skill John AI ships is not learning. A paused or frozen policy still
        refuses it, and any other version still needs `development`."""
        require_trusted(ctx)
        _check_reason(reason)
        with self.store.writer.transaction() as conn:
            row = None
            shipped = False
            if shipped_content_hash is not None and _consent_holds(consent, ctx, name, version):
                row = _validated_row(conn, ctx, name, version)
                shipped = row["content_hash"] == shipped_content_hash
            if shipped:
                policy = learning_policy_in(conn, ctx.owner_id)
                if policy is not None and policy.mode is not LearningMode.DEVELOPMENT:
                    raise PaError(ErrorCategory.PERMISSION_DENIED, "skill changes are not enabled")
            else:
                _require_development_in(conn, ctx)
            _require_activation_authority_in(conn, ctx)
            row = _validated_row(conn, ctx, name, version)
            _require_activatable(row, ctx, consented=_consent_holds(consent, ctx, name, version))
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
        """Clear a pointer. Allowed whatever the learning mode short of frozen:
        turning a procedure off only removes behaviour (FR-25) - but only an owner channel may
        do it, and a frozen catalog refuses it."""
        require_owner_channel(ctx)
        _check_reason(reason)
        with self.store.writer.transaction() as conn:
            refuse_frozen_in(conn, ctx.owner_id)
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
            _require_activation_authority_in(conn, ctx)
            row = _validated_row(conn, ctx, name, to_version)
            _require_activatable(row, ctx, consented=False)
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

    # --- chat scope ----------------------------------------------------------------------------

    def write_chat_skill(
        self,
        ctx: TrustedContext,
        skill_md: str,
        *,
        turn_id: str,
        tainted: bool,
        derived_from: Sequence[str] = (),
        count_tokens: Callable[[str], int] = estimate_tokens,
    ) -> ChatSkillWrite:
        """Create a chat skill, or update the one of that name, from a SKILL.md text.

        Owner channel only (the chat agent runs as the owner's turn). The text is validated by
        `parse_chat_skill_md`: no capability, no tool, plain prose, about 800 tokens at most
        (`count_tokens` is the meter; the default is a conservative byte estimate). A name used by
        a `procedure` skill is refused, so the two scopes never share a name. The same text again
        changes nothing. An update is the next version with a history row holding the text before
        and after. Never touches the procedure catalog.

        `tainted` is stated by the caller (third-party text entered this turn) and stored with the
        skill. `derived_from` lists the messages (`event:<id>`) the text was written from; erasing
        or retracting one deletes the skill and blanks its history text, also after it was
        removed (the derivation rows outlive the skill while its history holds text)."""
        require_owner_channel(ctx)
        if not 1 <= len(turn_id) <= 128:
            raise PaError(ErrorCategory.INVALID_INPUT, "a turn id of 1-128 characters is needed")
        sources = tuple(dict.fromkeys(derived_from))
        if len(sources) > MAX_CHAT_SKILL_SOURCES or any(
            not ref.startswith(_EVENT_REF) or not 1 <= len(ref) - len(_EVENT_REF) <= 200
            for ref in sources
        ):
            raise PaError(ErrorCategory.INVALID_INPUT, "a source is written event:<id>, at most 5")
        parsed = parse_chat_skill_md(skill_md, count_tokens=count_tokens)
        digest = payload_hash(
            {"name": parsed.name, "description": parsed.description, "body": parsed.body}
        )
        stamp = ensure_utc(self.clock.now())
        with self.store.writer.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO owners (owner_id, created_at) VALUES (?, ?)",
                (ctx.owner_id, to_text(stamp)),
            )
            if conn.execute(
                "SELECT 1 FROM skill_versions WHERE owner_id = ? AND name = ?"
                " UNION SELECT 1 FROM skill_pointers WHERE owner_id = ? AND name = ?",
                (ctx.owner_id, parsed.name, ctx.owner_id, parsed.name),
            ).fetchone():
                raise PaError(
                    ErrorCategory.INVALID_INPUT, "a procedure skill already has that name"
                )
            held = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND name = ?",
                (ctx.owner_id, parsed.name),
            ).fetchone()
            if held is not None and held["disabled_at"] is not None:
                # The owner turned it off: the model gets the answer for a name that is not there,
                # and cannot replace text the owner has not seen (a later enable would revive it).
                raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
            if held is not None and held["content_hash"] == digest:
                return ChatSkillWrite(_chat_skill(held), created=False, unchanged=True)
            for ref in sources:
                if (
                    conn.execute(
                        "SELECT 1 FROM source_events e WHERE e.owner_id = ? AND e.event_id = ?"
                        " AND e.retention = ? AND NOT EXISTS (SELECT 1 FROM source_retractions r"
                        " WHERE r.owner_id = e.owner_id AND r.event_id = e.event_id)",
                        (ctx.owner_id, ref.removeprefix(_EVENT_REF), "retained"),
                    ).fetchone()
                    is None
                ):
                    raise PaError(
                        ErrorCategory.SOURCE_UNAVAILABLE, "a source of this skill is unavailable"
                    )
            if held is None:
                total = conn.execute(
                    "SELECT COUNT(*) FROM chat_skills WHERE owner_id = ?", (ctx.owner_id,)
                ).fetchone()[0]
                if total >= MAX_CHAT_SKILLS:
                    raise PaError(
                        ErrorCategory.BUDGET_EXHAUSTED, "at most 24 chat skills; remove one first"
                    )
                skill_id = new_id("cskill")
                version = 1
                conn.execute(
                    "INSERT INTO chat_skills (owner_id, name, skill_id, description, body,"
                    " version, content_hash, turn_id, written_in_tainted_turn, created_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ctx.owner_id,
                        parsed.name,
                        skill_id,
                        parsed.description,
                        parsed.body,
                        version,
                        digest,
                        turn_id,
                        int(tainted),
                        to_text(stamp),
                        to_text(stamp),
                    ),
                )
            else:
                skill_id = held["skill_id"]
                version = held["version"] + 1
                conn.execute(
                    "UPDATE chat_skills SET description = ?, body = ?, version = ?,"
                    " content_hash = ?, turn_id = ?, written_in_tainted_turn = ?, updated_at = ?"
                    " WHERE owner_id = ? AND name = ?",
                    (
                        parsed.description,
                        parsed.body,
                        version,
                        digest,
                        turn_id,
                        int(tainted),
                        to_text(stamp),
                        ctx.owner_id,
                        parsed.name,
                    ),
                )
            conn.executemany(
                "INSERT OR IGNORE INTO chat_skill_derivations (owner_id, skill_id, source_ref)"
                " VALUES (?, ?, ?)",
                ((ctx.owner_id, skill_id, ref) for ref in sources),
            )
            conn.execute(
                "INSERT INTO chat_skill_history (owner_id, skill_id, name, op, version,"
                " before_hash, after_hash, before_description, before_body, after_description,"
                " after_body, at, turn_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    skill_id,
                    parsed.name,
                    "create" if held is None else "update",
                    version,
                    None if held is None else held["content_hash"],
                    digest,
                    None if held is None else held["description"],
                    None if held is None else held["body"],
                    parsed.description,
                    parsed.body,
                    to_text(stamp),
                    turn_id,
                ),
            )
            _prune_chat_history(conn, ctx.owner_id)
            row = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND name = ?",
                (ctx.owner_id, parsed.name),
            ).fetchone()
        return ChatSkillWrite(_chat_skill(row), created=held is None)

    def remove_chat_skill(self, ctx: TrustedContext, name: str, *, turn_id: str) -> ChatSkill:
        """Remove a chat skill on the owner's say-so. The history keeps who, when and the
        operation, never the text (OD-3), and the removal is listed in the deletion manifest first,
        so a restored backup loses the skill again."""
        require_owner_channel(ctx)
        stamp = ensure_utc(self.clock.now())
        with self.store.db.reader() as conn:
            seen = conn.execute(
                "SELECT skill_id FROM chat_skills WHERE owner_id = ? AND name = ?",
                (ctx.owner_id, name),
            ).fetchone()
        if seen is None:
            raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
        # Write-ahead: the line is appended before the transaction, so an append that fails for
        # any reason raises and nothing changes; a transaction that fails after it leaves a
        # listed skill that still exists, which a restore removes and a retry records once.
        manifest = self.store.deletion_manifest
        if manifest is not None:
            manifest.record_chat_skill_removed(ctx.owner_id, seen["skill_id"], stamp)
        with self.store.writer.transaction() as conn:
            # By ID, not by name: the line listed this skill, and a skill removed and written
            # again under the same name is another skill that must survive.
            held = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND skill_id = ?",
                (ctx.owner_id, seen["skill_id"]),
            ).fetchone()
            if held is None:
                raise PaError(ErrorCategory.STALE_REVISION, "the skill changed; try again")
            conn.execute(
                "DELETE FROM chat_skills WHERE owner_id = ? AND skill_id = ?",
                (ctx.owner_id, held["skill_id"]),
            )
            # Scrub (OD-3): history keeps who, when and the operation, not the text, in the new
            # row and in every older row of this skill.
            conn.execute(
                "UPDATE chat_skill_history SET before_description = NULL, before_body = NULL,"
                " after_description = NULL, after_body = NULL WHERE owner_id = ? AND skill_id = ?",
                (ctx.owner_id, held["skill_id"]),
            )
            conn.execute(
                "INSERT INTO chat_skill_history (owner_id, skill_id, name, op, version,"
                " before_hash, at, turn_id) VALUES (?, ?, ?, 'remove', ?, ?, ?, ?)",
                (
                    ctx.owner_id,
                    held["skill_id"],
                    held["name"],
                    held["version"],
                    held["content_hash"],
                    to_text(stamp),
                    turn_id,
                ),
            )
            _prune_chat_history(conn, ctx.owner_id)
        return _chat_skill(held)

    def chat_skill_index(self, ctx: TrustedContext) -> ChatSkillIndex:
        """`name: description` for each chat skill the owner has on, and whether any of those
        was written in a tainted turn (the caller then taints the turn that shows the index). A
        skill the owner turned off is not listed, so the model never learns it exists."""
        skills = tuple(skill for skill in self.chat_skills(ctx) if skill.enabled)
        return ChatSkillIndex(
            lines=tuple(f"{skill.name}: {skill.description}" for skill in skills),
            any_tainted=any(skill.written_in_tainted_turn for skill in skills),
            clean_lines=tuple(
                f"{skill.name}: {skill.description}"
                for skill in skills
                if not skill.written_in_tainted_turn
            ),
        )

    def chat_skills(self, ctx: TrustedContext) -> tuple[ChatSkill, ...]:
        """The owner's chat skills, by name. The prompt carries `name: description` for each and
        loads a body only when it applies."""
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? ORDER BY name", (ctx.owner_id,)
            ).fetchall()
        return tuple(_chat_skill(row) for row in rows)

    def set_chat_skill_enabled(self, ctx: TrustedContext, name: str, enabled: bool) -> ChatSkill:
        """Turn a chat skill on or off on the owner's say-so. Its text, taint flag and history are
        not touched and no history row is written: this changes whether the skill is read, not
        what it says. Repeating the same switch changes nothing (the first `disabled_at` stays)."""
        require_owner_channel(ctx)
        stamp = ensure_utc(self.clock.now())
        with self.store.writer.transaction() as conn:
            held = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND name = ?", (ctx.owner_id, name)
            ).fetchone()
            if held is None:
                raise PaError(ErrorCategory.INVALID_INPUT, "no chat skill has that name")
            if (held["disabled_at"] is None) != enabled:
                conn.execute(
                    "UPDATE chat_skills SET disabled_at = ? WHERE owner_id = ? AND name = ?",
                    (None if enabled else to_text(stamp), ctx.owner_id, name),
                )
            row = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND name = ?", (ctx.owner_id, name)
            ).fetchone()
        return _chat_skill(row)

    def get_chat_skill(self, ctx: TrustedContext, name: str) -> ChatSkill | None:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            row = conn.execute(
                "SELECT * FROM chat_skills WHERE owner_id = ? AND name = ?", (ctx.owner_id, name)
            ).fetchone()
        return None if row is None else _chat_skill(row)

    def chat_skill_history(
        self, ctx: TrustedContext, name: str | None = None
    ) -> tuple[ChatSkillHistoryRow, ...]:
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_skill_history WHERE owner_id = ? AND (? IS NULL OR name = ?)"
                " ORDER BY seq",
                (ctx.owner_id, name, name),
            ).fetchall()
        return tuple(
            ChatSkillHistoryRow(
                seq=row["seq"],
                skill_id=row["skill_id"],
                name=row["name"],
                op=row["op"],
                version=row["version"],
                before_hash=row["before_hash"],
                after_hash=row["after_hash"],
                before_description=row["before_description"],
                before_body=row["before_body"],
                after_description=row["after_description"],
                after_body=row["after_body"],
                at=from_text(row["at"]),
                turn_id=row["turn_id"],
            )
            for row in rows
        )

    def scope_of(self, ctx: TrustedContext, name: str) -> SkillScope | None:
        """Which scope a skill name lives in for this owner, or None."""
        require_trusted(ctx)
        with self.store.db.reader() as conn:
            if conn.execute(
                "SELECT 1 FROM chat_skills WHERE owner_id = ? AND name = ?", (ctx.owner_id, name)
            ).fetchone():
                return SkillScope.CHAT
            if conn.execute(
                "SELECT 1 FROM skill_versions WHERE owner_id = ? AND name = ?", (ctx.owner_id, name)
            ).fetchone():
                return SkillScope.PROCEDURE
        return None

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
        marker = (str(ctx.owner_id), episode_id)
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
            if not pins and marker not in self._pinned_empty:
                active = conn.execute(
                    "SELECT v.name AS name, v.version AS version, v.content_hash AS content_hash"
                    " FROM skill_pointers p JOIN skill_versions v ON v.owner_id = p.owner_id"
                    " AND v.name = p.name AND v.version = p.active_version"
                    " WHERE p.owner_id = ? AND p.suspended = 0 AND p.active_version IS NOT NULL"
                    " AND v.state = ? ORDER BY p.name",
                    (ctx.owner_id, SkillVersionState.VALIDATED.value),
                ).fetchall()
                pins = active[:MAX_CATALOG_ITEMS]
                if len(active) > MAX_CATALOG_ITEMS:
                    # Reported, not silent: these skills exist but this episode cannot hold them.
                    self._cut[marker] = tuple(
                        f"{row['name']}@{row['version']}" for row in active[MAX_CATALOG_ITEMS:]
                    )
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
            omitted: list[str] = list(self._cut.get(marker, ()))
            for pin in pins:
                row = conn.execute(
                    "SELECT * FROM skill_versions WHERE owner_id = ? AND name = ? AND version = ?",
                    (ctx.owner_id, pin["name"], pin["version"]),
                ).fetchone()
                served = self._servable(ctx, episode_id, pin, row)
                if served is None:
                    omitted.append(f"{pin['name']}@{pin['version']}")
                else:
                    versions.append(served)
        return tuple(versions), tuple(omitted)

    @staticmethod
    def _servable(
        ctx: TrustedContext, episode_id: str, pin: sqlite3.Row, row: sqlite3.Row | None
    ) -> SkillVersion | None:
        """The pinned version if it can be served; None (never an error) otherwise, so one bad
        row cannot break every later episode."""
        if (
            row is None
            or row["state"] != SkillVersionState.VALIDATED.value
            or row["body"] is None
            or row["content_hash"] != pin["content_hash"]
        ):
            return None
        try:
            item = version_from_row(row)
            digest = hashlib.sha256((item.body or "").encode("utf-8")).hexdigest()
            if digest != item.manifest.body_sha256:
                return None
            # The same checks the episode's SkillContext will make, applied to this one version.
            SkillContext(ctx.owner_id, episode_id, [_pin(ctx.owner_id, item)])
        except (PaError, ValueError):
            return None
        return item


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


def _require_activation_authority_in(conn: sqlite3.Connection, ctx: TrustedContext) -> None:
    """An owner channel may move a pointer; the worker only under the owner's standing consent
    (`auto_activate_non_effect`), because a worker acts on nobody's approval (plan 3.6)."""
    if ctx.channel is not TrustedChannel.WORKER:
        return
    policy = learning_policy_in(conn, ctx.owner_id)
    if policy is None or not policy.auto_activate_non_effect:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "activation by the worker needs the owner's standing consent",
        )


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


def _require_activatable(row: sqlite3.Row, ctx: TrustedContext, *, consented: bool) -> None:
    if row["state"] != SkillVersionState.VALIDATED.value or row["body"] is None:
        raise PaError(ErrorCategory.PERMISSION_DENIED, "only a validated version can be active")
    manifest = version_from_row(row).manifest
    if manifest.personalization is None or manifest.provenance.origin is SkillOrigin.IMPORTED:
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "an imported blueprint is not the owner's own version and cannot be activated",
        )
    if is_effect_bearing(manifest.required_capabilities) and not consented:
        # Plan 3.6: an action-bearing procedure is switched on by the owner's own command from
        # their own channel, never by the worker, by a learning path or by anything a model said.
        raise PaError(
            ErrorCategory.PERMISSION_DENIED,
            "action-bearing activation needs owner consent from the owner's own channel",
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
