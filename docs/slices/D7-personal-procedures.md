# Slice D7 — personal procedures: import, catalog, pinning, selection, learning, validation, activation, rollback

Read `docs/slices/CLOUD-SESSION-ENV.md` first: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | D7.1–D7.5 offline (backlog D7 incl. "D7.1 library acceptance refinement" and "User-tailored autonomous loop"); plan 3.3 (procedure library row), 3.4 (D7.1 60-char qualifier, D7 manifests, imports), 3.6 (all of it), 14 (Skills, Learning rows), 24.7 (derivation/erasure, authored vs learned scope); architecture AD-12, AD-18, AD-20, AD-21, H-3, H-13; FR-23–FR-25, FR-27 |
| Human owner / reviewer | Rodrigo (D7 owner); independent promotion fixtures remain Andrei's (D8) — this slice uses **synthetic development reports only** (`development_only=True`) |
| Base commit | branch head when the worktree is created (contract v1.5 incl. `SkillParameter`, migration 012, `pa/actions/policy.py`) |
| Branch | `slice/d7-personal-procedures` |
| Mode | fixture only; model calls only through `FunctionModel`/`TestModel` |

**Goal:** every active procedure is the trusted owner's own tailored version: strict imports land
inactive; an owner-scoped catalog changes only by an atomic pointer+audit compare-and-swap;
episodes pin exact versions; ordinary intake deterministically selects and loads a matching
procedure through R1 `SkillContext`; verified work and owner corrections queue coalesced reviews
whose restricted generator proposes an inactive candidate; synthetic validation and rollback
work; two synthetic personas get behaviourally different versions.

**Allowed paths:** new `src/pa/skills/{importer,registry,selection,learning,validation}.py`
(split as you see fit inside `src/pa/skills/`), `src/pa/skills/context.py` only if a bug blocks
you (report it), `src/pa/memory/feedback.py` only to add an optional learning hook argument
(default None, existing behaviour unchanged), new fixture skills under
`sim/skills/development/` (synthetic, two personas), new tests in `tests/unit/`,
`tests/integration/`, `tests/policy/`.

**Frozen contracts consumed (do not edit):** `pa.core.models` v1.5 D7 section (`SkillManifest`,
`SkillVersion`, `SkillPrecondition`, `PRECONDITION_VALUES`, `SkillParameter`,
`SkillPersonalization`, `SkillProvenance`, `ValidationReport`, `ActivationReceipt`,
`LearningEvent`, `SkillCandidateDraft`, `Obligation`, `ScheduleRepairRequest`,
`ScheduleWindow`, `EpisodeBudget`), migration 012 (all tables and trigger
`erase_skill_derivatives`), `pa.actions.policy.is_effect_bearing`, `pa.skills.context`
(`SkillContext`, `PinnedSkill`, `MAX_BODY_BYTES`, `MAX_CATALOG_ITEMS`), `pa.agents.llm`
(`is_guarded_model`, `role_settings`), `pa.db.runs.EpisodeRepository`, `pa.obligations.planning
.repair_schedule`, `FeedbackService`. A contract change you need → stop and report.

**Forbidden:** schema/core/policy edits, new dependencies, YAML or other new parsers from
packages (write a small strict parser), executing or importing anything from a skill body,
scanning directories (import takes explicit file bytes or one explicit path), adding tools,
real model calls, reading other owners' data, any hidden-gold or D8 promotion fixture.

### Design decisions (orchestrator, fixed)

1. **Strict SKILL.md subset import (D7.1).** `import_skill(ctx, data: bytes, *, source_url,
   source_commit, license, now) -> SkillVersion`. Accept UTF-8 only, ≤ 32 KiB. Format: a
   frontmatter block between `---` lines with exactly these single-line `key: value` keys:
   `name`, `version`, `family`, `description`, `preconditions`, `stop` (others → reject);
   `preconditions` is `field=v1,v2; field=v3` using `PreconditionField` names; `stop` is
   `a | b`. Reject: missing/extra/duplicate keys, multi-line values, tabs/control characters,
   fenced code blocks (any ```` ``` ```` or `~~~`), HTML tags, markdown links or images to
   anything (resource references are unsupported — say so in the error), a body over
   `MAX_BODY_BYTES` or empty, name/version collision with a *different* content hash for this
   owner (same hash → idempotent return). Store as `origin=imported`, `state=candidate`,
   `personalization=None`, `body_sha256 = sha256(body).hexdigest()`, `content_hash =
   payload_hash(manifest)`. An imported blueprint can never be activated (decision 4).
2. **Registry and catalog (D7.1/D7.4).** `SkillRegistry(store, clock)`:
   `store_version(ctx, manifest, body, *, support_event_ids) -> SkillVersion` (immutable;
   writes `skill_version_support` rows for the personalization trace events, which must be this
   owner's retained events — else `source_unavailable`); `catalog_revision(ctx) -> int`
   (0 when no head row); `active(ctx) -> tuple[SkillVersion, ...]`;
   `activate(ctx, name, version, *, report_id, expected_active_version, expected_catalog_revision,
   reason) -> ActivationReceipt`; `disable(ctx, name, *, expected_catalog_revision, reason)`;
   `rollback(ctx, name, to_version, *, expected_catalog_revision, reason)` (target must be a
   retained `validated` version of the same name whose report passed). Every pointer change, in
   one writer transaction: CAS on the head revision (missing head = 0) and on the current
   `active_version` → `stale_revision` on mismatch; bump the head; upsert the pointer with the
   new `catalog_revision`; insert the audit row; nothing partial on failure.
3. **Activation checks (D7.4).** The version is this owner's, `validated`, not erased or
   suspended; the report is this owner's, for this exact `content_hash`, `passed`; the manifest
   has personalization (imported blueprints fail `permission_denied`); `is_effect_bearing(
   manifest.required_capabilities)` → **fail closed** with `permission_denied`
   ("action-bearing activation needs owner consent, not available in this slice"); the owner's
   `skill_learning_policy` must exist with `mode='development'` (missing/`paused`/`frozen` →
   `permission_denied`, plan 3.6: frozen modes deny pointer changes). `auto_activate_non_effect`
   decides only whether the *learning* path may call `activate` itself; manual activation by a
   trusted CLI/fixture context is allowed under `development` mode.
4. **Episode pinning (AD-12).** `pin_episode(ctx, episode_id) -> tuple[PinnedSkill, ...]`
   snapshots the owner's active, non-suspended versions into `episode_skill_pins` once (repeat
   calls return the stored pins, never re-read the catalog), at most `MAX_CATALOG_ITEMS`.
   `skill_context(ctx, episode_id) -> SkillContext` builds R1's `SkillContext` **only** from those
   pins plus the stored bodies, re-checking `body_sha256`; a pinned version erased later is
   omitted (and reported) rather than served. An activation after pinning does not change that
   episode's pins (test it).
5. **Display keeps qualifiers (plan 3.4).** `catalog_lines(ctx_or_pins) -> tuple[str, ...]`
   renders `name@version: <R1 compact description> [when obligation_kind=deadline;
   tentative=false]` — the structured preconditions are rendered from the manifest, not from the
   description, so a qualifier written after character 60 of the description survives. Test with
   a description whose only applicability qualifier is after character 60.
6. **Deterministic selection during intake (plan 3.6 "Use without prompting").**
   `select_procedure(ctx, episode_id, obligation) -> Selection` where `Selection` is a frozen
   dataclass `(name: str | None, version: str | None, fallback: bool, reason: str)`. Evaluate each
   pinned version's preconditions against public observations of the obligation only: `kind`,
   `state`, due precision (`instant` if `due.start` or `due.end`, `date` if `start_day` or
   `end_day`, else `unknown`), `tentative`. Prefer a matching `learned` version, then a matching
   `authored` one (`fallback=True`), ties by name; none → `name=None` (abstain). Pins only —
   never another owner's or an unpinned version. No model call. Then
   `load_for_prompt(skill_context, name, admit: Callable[[str], bool]) -> SkillView`: call
   `SkillContext.load`; call `mark_admitted` only when `admit(content)` returns True; a rejected
   admission stays loadable with full content next time; after `reset_context()` the full body
   is returned again (prune/reset). Test all three.
7. **Behaviour from typed parameters (plan 3.6 "must change a relevant decision").**
   `apply_procedure(version, request: ScheduleRepairRequest) -> ScheduleRepairRequest` narrows
   `working_windows` to the intersection with the version's `preferred_local_window`
   (Europe/Brussels wall clock per day, converted with `zoneinfo`, correct on 25 Oct 2026),
   never widening and never touching `fixed` appointments; a version with no parameter returns
   the request unchanged; an empty intersection returns the unchanged request and the caller
   reports "preference cannot be met" (do not drop legality). Two synthetic personas
   (`persona_a` prefers `07:00-12:00`, `persona_b` prefers `18:00-22:00`, each from that
   persona's own owner-authority `timing.study_window` feedback fact) must get different
   `repair_schedule` slots for the same synthetic deadline request.
8. **Learning events and coalesced reviews (D7.2).** `LearningService(store, clock)`:
   `record(ctx, event: LearningEvent) -> bool` (trusted callers only: require `ctx.channel` in
   `WORKER`/`OWNER_CHAT`/`CLI`/`FIXTURE`; trace events must be this owner's retained events; an
   `owner_correction` must name an existing `feedback_receipts` key of this owner; idempotent by
   `learning_event_id`); it then upserts the single open `skill_reviews` row for
   `(owner, family)` — new row `pending` with `first_enqueued_at = recorded_at`, or raise the
   existing row's `high_watermark` to the new `seq`, keeping `first_enqueued_at`. Global cap: at
   most 32 open reviews across owners; beyond it the event is still stored and
   `backlog(ctx)` reports it (no review row, nothing dropped). Policy missing/paused/frozen →
   the event is stored but no review is enqueued (frozen modes deny learning publication).
   Add an optional `learning: LearningService | None = None` hook to `FeedbackService` that, for
   `style`/`timing`/`preference` feedback, records an `owner_correction` event for the family
   `task-slot-preparation` after the feedback commits (outside its transaction). Default None:
   existing feedback tests must not change.
9. **Restricted generator (D7.2).** `process_next_review(ctx, model, worker_id) -> ReviewOutcome`:
   lease one review (lease 2 minutes); build the input **only** from this owner's data: the exact
   current version of the family the owner has (parent), the learning events up to the
   watermark (IDs and kinds, no third-party text), and the owner's `timing.*`/`style.*` fact
   values as supplied by `FactService` for this owner; compute `input_hash`; if equal to the
   last succeeded review's `input_hash` for this family → succeed with outcome "unchanged" and
   **no model call**. Otherwise run a Pydantic AI `Agent` with `output_type=SkillCandidateDraft`,
   no tools, `role_settings(thinking=False, max_tokens=512, timeout_s=...)`, require
   `is_guarded_model(model)`, and an episode budget of at most 2 calls (one repair) and 60 000 ms
   persisted through the existing `episodes` table (read `pa/db/runs.py`). Code, not the model,
   builds the manifest: `origin=learned`, `parent_version` = parent, `required_capabilities=()`,
   preconditions copied from the parent, `parameters` built from the owner's
   `timing.study_window` fact when present (value validated by the contract pattern),
   personalization from the event trace IDs and fact IDs, body rendered from the draft's steps
   and stop conditions by a fixed template. `cited_preference_ids` not in the supplied input are
   dropped. Store as `candidate`. Never activate from inside the generator.
10. **Synthetic development validation (D7.3) and auto-activation (D7.4).**
    `validate_development(ctx, name, version, cases) -> ValidationReport` with
    `development_only=True`, `suite_id="dev-synthetic"`: policy check (no capability, no
    executable/link content — reuse the importer's body checks), isolation (every
    personalization ID belongs to this owner; body contains no other persona's fixture
    identifiers), leakage (body has no digits forming dates, times, amounts or fixture case IDs,
    no quotes copied from trace bodies longer than 20 characters), and behavioural cases: run
    `apply_procedure` + `repair_schedule` on synthetic dev requests and check the slot lies in the
    preferred window and stays legal. Store the report; version → `validated` if passed else
    `rejected`. Then, if policy `auto_activate_non_effect` and the candidate is non-effect and
    passed, the learning path may `activate` with the current head revision as CAS input.
11. **Erasure/stale publication.** Migration 012's trigger handles erasure; your code must
    re-check, inside the publication transaction, that the review is still leased to this worker,
    the trace events are still retained, and the policy is still `development` — else discard the
    draft (no version written). Test: forget/erase a trace source while the generator call is in
    flight (inside the `FunctionModel` callback) → no candidate stored.

### Acceptance behaviour (each item maps to a test)

1. Import accepts a valid synthetic SKILL.md and stores an inactive imported candidate; rejects
   each forbidden construct in decision 1 (one parametrised case each); same bytes twice →
   idempotent; same name/version different bytes → collision rejected (plan 14 "Skills").
2. Activation of an imported blueprint, a rejected version, a report for a different content
   hash, another owner's report, an action-bearing manifest and a frozen-mode owner are each
   denied; a stale `expected_catalog_revision` or `expected_active_version` → `stale_revision`
   with nothing written (pointer, head and audit unchanged).
3. Activate v1 → activate v2 → rollback to v1: pointer, head revision (1,2,3) and three audit
   rows; disable clears the pointer with an audit row (FR-25).
4. Episode pinning: pins survive a later activation; erased pinned version is omitted.
5. 60-character qualifier: decision 5 test.
6. Selection: learned beats authored; non-matching preconditions abstain; another owner's
   active skill is never selected; selection uses no model (`TestModel` would fail if called —
   pass none).
7. Load/admission: decision 6 tests (rejected admission retry, acknowledged repeat suppression,
   reset reload).
8. Two personas: decision 7 test plus the full loop — persona A's and persona B's timing
   corrections → learning events (no "save skill" command) → coalesced review (two events, one
   review row, watermark at the second) → `FunctionModel` draft → candidate → dev validation →
   auto-activation → a later normal deadline obligation selects that persona's version and the
   repaired slot differs between A and B; persona A's generator input contains nothing from B
   (capture the `FunctionModel` messages and assert B's fact IDs/values are absent).
9. No churn: re-running the review with unchanged input makes no model call and stores nothing;
   an irrelevant event kind for a different family does not touch this family's review.
10. Malicious candidate: a draft whose steps contain a fenced block / a link / a date and price /
    the other persona's identifier is rejected by validation and the active version is unchanged
    (plan 14 "Learning": prior skill unchanged after failed candidate).
11. Learning policy off/frozen: events stored, no review enqueued, no pointer change.
12. Erasure: erasing a trace source suspends the active pointer (audit row), purges the body,
    removes the learning events; a restart (reopen `Store`) does not revive anything; decision
    11 in-flight test.
13. Budget: the generator never makes more than 2 model calls per review; a third would-be repair
    stops with `budget_exhausted` and stores nothing.

**Evidence required:** acceptance item → test names; `ruff`/`py_compile` output; list any
assumption about an existing helper you could not confirm by reading it.

**Out of scope / follow-ups:** wiring selection into the D5 specialist prompt (planner
integration), D8 independent promotion cases (Andrei), owner-consented action-bearing activation,
export of SKILL.md, MCP surfaces.

## Implementer report

## Review

## Integration (orchestrator)
