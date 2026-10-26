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

- **Slice / branch / base → head commit:** D7 personal procedures / `slice/d7-personal-procedures` /
  `2c93f04` → see `git log` (four commits prefixed `D7:`; the last one is this report).
- **Files changed:** new `src/pa/skills/{skillmd,importer,registry,selection,learning,validation}.py`;
  `src/pa/skills/__init__.py` (docstring only); `src/pa/memory/feedback.py` (optional
  `learning` hook, default `None`); `sim/skills/development/{task-slot-preparation.SKILL.md,personas.json}`;
  tests `tests/unit/test_skill_{import_format,procedure}.py`,
  `tests/integration/{skill_support,test_skill_registry,test_skill_learning}.py`,
  `tests/policy/test_skill_boundaries.py`. No `.sql`, `core/`, `actions/`, `uv.lock` or
  `pyproject.toml` change; `context.py` untouched.
- **Contracts consumed / changes requested:** consumed as briefed (v1.5 D7 records, migration 012,
  `is_effect_bearing`, `SkillContext`, `is_guarded_model`/`role_settings`, `EpisodeRepository`,
  `repair_schedule`, `FactService`). **No contract change required.** One schema limitation is
  reported, not worked around: an episode that pins *no* skill has no `episode_skill_pins` row, so
  "pinned once" is remembered only in the registry process for that case (a restart re-reads the
  catalog). A pin-marker table or an `episodes.skills_pinned_at` column would make it durable.
- **Deviations from the brief's signatures (all keyword-compatible additions):**
  `import_skill(registry, ctx, data, *, source_url, source_commit, license, now)`,
  `select_procedure(registry, ctx, episode_id, obligation)`,
  `DevelopmentValidator(registry).validate_development(ctx, name, version, cases, *, foreign_identifiers=())`
  and `.validate_and_activate(...)` (the learning path's auto-activation), `LearningService
  .process_next_review(ctx, model, worker_id)` and `.requeue(ctx, family)` (trusted re-review, the
  only way to re-run an unchanged review). Extras the registry needs: `set_learning_policy` (owner
  channels only), `learning_policy`, `record_validation` (stores a report and moves the version to
  `validated`/`rejected`), `get_version`, `list_versions`, `active_version`, `audit`,
  `episode_skills` (context + servable versions + omitted labels), `catalog_lines`. `activate` and `rollback`
  need `mode='development'`; `disable` and the other catalog writes follow the review-round policy
  below.
- **Commands run (real output):**
  - `/root/.local/bin/ruff check .` → `All checks passed!`
  - `/root/.local/bin/ruff format --check .` → `213 files already formatted`
  - `python3.12 -m py_compile` on every touched `.py` → all `ok`
  - `python3.12 /tmp/claude-0/scripts/migcheck.py src/pa/db/migrations` → `migrations ok (12,)`
  - Every SQL literal in the new code and tests prepared against migrations 001-012 with
    `EXPLAIN` (scratch script): `prepared 73 statements; failures: 0`; the pointer, audit, review,
    pin and erasure-trigger write statements were also executed end to end on SQLite 3.45.1
    (activate, activate, rollback, disable, pin, lease, finish, backlog, erase → pointer suspended,
    audit row, head bumped, learning events removed).
  - `pyright` (no third-party packages here): only `reportMissingImports`; nothing else reported.
  - **Not verified:** `uv run pyright` with the real stubs, `uv run pytest` under pytest/anyio, and
    anything against the real `pydantic_ai` (hosted CI is the gate).
  - Extra local evidence, *not a CI substitute*: system `python3.13` happens to have pydantic 2.13
    installed (nothing was installed by me). With a throw-away harness that stubs `pytest` and
    `pydantic_ai` (a fake `Agent` that validates the JSON against the output type and raises on
    failure; scratch directory only) all new tests plus `test_feedback.py`, `test_skill_context.py`
    and `test_schedule_repair.py` ran: `passed 158, failed 0`. 13 one-line mutations of the
    implementation (pins re-read, evidence re-check removed, effect check removed, policy check
    removed, learned/authored order, preference not applied, no coalescing, CAS removed, unchanged
    input re-run, call cap 3, leakage off, fences allowed, owner-less report lookup) were each
    caught except the owner-less report lookup (a different owner's report is also stopped by its
    content hash, so that guard is defence in depth).
- **Acceptance evidence (item → tests):**
  1. `test_import_stores_an_inactive_imported_candidate`,
     `test_each_forbidden_import_construct_is_refused_and_nothing_is_stored[13 cases]`,
     `test_each_forbidden_construct_is_refused[24 cases]` (unit),
     `test_the_same_bytes_import_idempotently_and_a_collision_is_refused`,
     `test_only_an_owner_channel_can_import`, `test_import_is_scoped_to_the_importing_owner`.
  2. `test_an_imported_blueprint_can_never_be_activated`, `test_a_rejected_version_cannot_be_activated`,
     `test_a_report_for_another_version_or_hash_is_refused`,
     `test_another_owners_report_cannot_activate_my_version`,
     `test_an_action_bearing_manifest_fails_closed`,
     `test_without_a_development_policy_no_pointer_changes[None/frozen/paused]`,
     `test_a_stale_catalog_revision_or_active_version_writes_nothing`,
     `test_a_failed_audit_insert_rolls_back_the_pointer_and_the_head`.
  3. `test_activate_activate_rollback_then_disable_keep_pointer_head_and_audit_in_step`,
     `test_rollback_needs_a_retained_validated_version_with_a_passed_report`.
  4. `test_pins_survive_a_later_activation_and_are_not_reread`,
     `test_an_episode_that_pinned_nothing_does_not_pick_up_a_later_activation`,
     `test_a_pinned_version_erased_later_is_omitted_and_reported`,
     `test_a_body_that_no_longer_matches_its_digest_is_omitted_not_served`,
     `test_pins_never_include_another_owners_skills_or_episodes`.
  5. `test_a_qualifier_after_character_sixty_survives_in_the_rendered_catalog_line` (unit) and
     `test_the_catalog_line_keeps_a_qualifier_written_after_character_sixty` (from the registry).
  6. `test_learned_beats_authored_and_an_authored_choice_is_flagged_as_fallback`,
     `test_a_non_matching_obligation_abstains[kind/tentative]`,
     `test_another_owners_active_skill_is_never_selected`,
     `test_a_skill_activated_after_pinning_is_not_selected_for_that_episode`,
     `test_selection_reads_the_registry_without_any_model`, `test_selection_and_validation_involve_no_model`.
  7. `test_a_rejected_admission_stays_loadable_in_full`,
     `test_an_acknowledged_load_is_a_stub_until_the_context_is_reset`,
     `test_after_a_context_reset_the_full_body_is_returned_again`.
  8. `test_the_same_deadline_request_gets_different_repaired_slots_per_preference` (unit, decision 7;
     plus the DST test `test_windows_are_computed_on_the_brussels_wall_clock_across_the_autumn_change`),
     `test_two_personas_learn_different_procedures_and_get_different_slots` (full loop, incl. one
     coalesced review with the watermark at the second event, the isolation assertion on the captured
     `FunctionModel` messages, and the earlier episode keeping its pinned authored version),
     `test_two_lessons_make_one_review_whose_watermark_is_the_second`,
     `test_style_timing_and_preference_feedback_queue_a_correction_lesson_once`,
     `test_feedback_without_the_hook_records_no_lesson`.
  9. `test_unchanged_input_makes_no_model_call_and_stores_nothing`,
     `test_a_lesson_for_another_family_does_not_touch_this_familys_review`.
  10. `test_a_malicious_candidate_is_rejected_and_the_active_version_is_unchanged[fenced block / link /
      date and price / another personas identifier / quoted source text]`,
      `test_a_clean_candidate_stays_inactive_unless_the_policy_allows_auto_activation`.
  11. `test_without_a_development_policy_lessons_are_stored_but_never_reviewed[None/frozen/paused]`.
  12. `test_erasing_a_trace_source_suspends_purges_and_does_not_revive_after_restart`,
      `test_an_erased_version_can_never_be_activated_again`,
      `test_erasing_a_trace_source_while_the_model_runs_stores_no_candidate`,
      `test_a_lost_lease_or_a_changed_policy_during_inference_discards_the_draft`.
  13. `test_a_third_would_be_repair_stops_with_budget_exhausted_and_stores_nothing`,
      `test_one_structured_output_repair_is_allowed_and_charged` (also pins the persisted limits
      2 calls / 1 repair / 60 000 ms), `test_active_time_used_up_during_inference_stops_before_publication`.
  Extra: `test_a_lesson_that_arrives_during_a_review_gets_its_own_follow_up_review`,
  `test_a_burst_beyond_the_global_cap_is_stored_and_reported_never_dropped`,
  `tests/policy/test_skill_boundaries.py` (no imports that run code or reach out, no tool or toolset,
  the learning `Agent` has exactly `output_type`, `instructions`, `retries=0`, only the registry
  writes the catalog tables).
- **Failure cases covered / not covered:** duplicate lesson, wrong owner, erased/foreign trace,
  missing feedback receipt, stale head and stale active version, audit failure mid-change, crash-safe
  budget, invalid output twice, lost lease, policy flipped in flight, erasure in flight, active time
  exhausted, late lesson, global cap, DST day. Not covered: a crash between `FeedbackService` commit
  and the lesson hook is covered only by the replay test, not by killing a process; an unguarded
  (non-`FunctionModel`) model being refused is not tested (a plain `OllamaModel` cannot be built
  offline); `known_not_sent`-style effect outcomes are out of scope (no effects here).
- **Limitations, assumptions, open questions:**
  - Behaviour I could not confirm against the installed `pydantic_ai` 2.59 (copied from
    `triage_job.py` and `test_triage_job.py`): `Agent(model, output_type=NativeOutput(T),
    instructions=..., retries=0)`, `agent.run(prompt, model_settings=..., usage_limits=...)`,
    `UnexpectedModelBehavior` on invalid JSON, `info.model_settings[...]`,
    `info.model_request_parameters.thinking`, the `FunctionModel` profile dict.
  - Frozen records are re-validated with `model_validate(model_dump())` before storage, because a
    `model_copy` skips validation.
  - The body checks reject `<` followed by a letter and `>` (any HTML-looking tag), so prose such as
    `a <b and c> d` is refused; this is deliberate strictness.
  - Leakage uses regexes for dates, times, amounts and snake_case identifiers (this codebase's ID
    spelling) plus 21-character shingles of the owner's retained trace bodies; "other persona's
    identifiers" are supplied by the caller (`foreign_identifiers`) so validation never reads another
    owner's data.
  - Version labels of learned candidates are `l-` + 12 hex digits of the `input_hash`, so a re-run
    after a crash stores the same version idempotently.
  - `apply_procedure` keeps at most the 16 earliest narrowed windows (the request model's limit);
    this only ever narrows further.
  - Backlog events are only re-enqueued by a later lesson in the same family or by `requeue`; no
    automatic sweep exists.

### Implementer report, review round 1 (changes required)

Fixed test-first (13 new or changed tests were red before the code), mapped to the reviewer's items:

1. **Auto-activation no longer revives or overrides** (`validation.py`): it activates only when
   `provenance.parent_version` equals the *current* `active_version(name)` and that is not `None`;
   otherwise the candidate stays `validated`. Tests:
   `test_a_disabled_skill_is_not_revived_by_a_validated_candidate`,
   `test_an_owner_rollback_during_a_review_is_not_overridden_by_its_candidate`.
2. **Switched-off policy spends no call** (`learning._lease`): the policy is read inside the lease
   transaction; not `development` cancels the queued review (`cancelled`, outcome text) and returns
   `DISCARDED`. Test: `test_a_queued_review_is_cancelled_without_a_model_call_once_learning_is_off`
   (frozen, paused; the script raises if called).
3. **Complete derivation for erasure** (`learning._candidate/_gather`): support now holds the evidence
   sources of every fact supplied to the generator (cited or not) plus the parent version's
   `skill_version_support` rows. Tests:
   `test_erasing_the_source_of_an_uncited_supplied_fact_erases_the_learned_version`,
   `test_erasing_the_parents_source_erases_the_learned_child_too`.
4. **Description over 1,024 UTF-8 bytes**: refused with `invalid_input` in `store_version_in`
   (so also on import); `_snapshot` now omits and reports (never raises) any pinned version whose
   row, digest or `SkillContext` checks fail. Tests:
   `test_a_description_over_1024_bytes_is_refused_at_store_and_import`,
   `test_a_pinned_version_that_cannot_be_served_is_omitted_and_never_breaks_the_episode`
   (a row written without the new limit).
5. **Episode-pinned-nothing limitation**: kept, documented in the `registry.py` module docstring.
   Follow-up needing a schema change (a pin marker table or an `episodes` column); no code change.
6. **Policy gating**: `frozen` denies every catalog write with `permission_denied` (import,
   `store_version`, validation report, activate, rollback, disable). Without a `development` policy
   (paused or none) activation and rollback are denied and `disable` is allowed, from an owner
   channel only (`OWNER_CHAT`, `CLI`, `FIXTURE` in fixture mode; a `WORKER` context is refused).
   Tests: `test_frozen_mode_denies_every_catalog_write`,
   `test_without_a_development_policy_only_an_owner_channel_can_disable[None/paused]`,
   `test_without_a_development_policy_no_pointer_changes[None/frozen/paused]` (versions are now built
   before the mode is set, since frozen also denies those writes).
7. **`LearningService.reconcile_feedback(ctx)`**: records the deterministic `correction:<key>` lesson
   for any style/timing/preference `feedback_receipts` row that has none, from the receipt's
   `fact_supports` sources, skipping a receipt with any erased source (erasure is never undone). The
   hook stays best-effort. Tests: `test_reconcile_records_the_lesson_a_failed_hook_missed_exactly_once`,
   `test_reconcile_ignores_fact_feedback_and_never_revives_an_erased_lesson`.
8. **Tests added**: `test_a_released_lease_keeps_the_episode_budget_and_the_two_call_cap` (a crashed
   call still counts; the re-lease makes one more call, then `budget_exhausted`),
   `test_an_unguarded_model_is_refused_before_any_call` (minimal `Model` subclass),
   `test_ties_between_matching_versions_break_by_name` (authored and learned). The signature-only
   no-model test was dropped: `test_selection_and_validation_involve_no_model` (imports) and the
   selection tests, which construct no model, cover it.
9. **Nits**: more than `MAX_CATALOG_ITEMS` active skills pin the first 32 and `EpisodeSkills.omitted`
   lists the rest (`test_more_than_the_catalog_limit_of_active_skills_pins_the_first_and_reports_the_rest`;
   remembered per process for repeat calls); the budget estimate now includes the repair instruction;
   a CRLF file is refused with "use LF line endings" (`test_each_forbidden_construct_is_refused`,
   `carriage return` case).
- Reviewer's item 8 (`record_validation`): left as is; its docstring now says D8's independent
  promotion reports must not be fed through this development path.

Local evidence, same caveats as before (throw-away harness on system `python3.13` with stand-ins for
`pytest` and `pydantic_ai`; not CI): the new and old D7 tests plus `test_feedback.py`, `test_skill_context.py`
and `test_schedule_repair.py` gave `passed 174, failed 0`. Mutations of the new behaviour (guard
removed, policy ignored in the lease, parent support dropped, only cited facts supported, byte limit
off, snapshot raising, frozen store allowed, worker may disable, truncation unreported, reconcile
uncounted) were all caught except removing the `current is None` clause, which is an equivalent
mutant (a learned parent is never `None`). `ruff check .` and `ruff format --check .` pass;
`py_compile` passes; all SQL prepared against migrations 001-012 (`prepared 82 statements; failures: 0`).
Not verified: real `pydantic_ai`, real pytest/anyio, `pyright` with stubs. New library assumption: the
minimal `Model` subclass in `test_an_unguarded_model_is_refused_before_any_call` overrides
`model_name`, `system` and `request`; if pydantic-ai 2.59 has another abstract member the test needs it.

## Review

## Integration (orchestrator)

- Review: independent `slice-reviewer` round 1 **changes required** (4 major, 2 reproduced:
  auto-activation reviving a disabled skill or overriding a newer owner choice; a model call
  spent under a paused/frozen policy; incomplete erasure derivation; an oversized description
  breaking every later episode). Fixed in `f695675` with the orchestrator's decisions (frozen mode
  denies every catalog write; paused/missing policy allows owner-channel disable only;
  `reconcile_feedback` for missed lessons); scoped re-review **approve**. The orchestrator then
  based the unguarded-model test on `WrapperModel` and narrowed a broad exception suppression
  (`4c1d3f4`). Out-of-brief edit noted: `feedback.correction_event_id` helper.
- Merged as `9648f6d` (`--no-ff`).
- Checks on the integrated commit `b06d257`, hosted CI run 40232829217 (no local test run is
  possible in this session): ruff, format, pyright and pytest **success on Windows and Ubuntu**;
  Ubuntu `1590 passed, 25 skipped, 6 deselected in 38.67s` (skips are Windows-only Edge/ACL
  tests); hygiene (pre-commit incl. detect-secrets) success. No model call, no `-m local_model`
  run due (all model use is `FunctionModel`/`TestModel`).
- Mode: fixture only; synthetic development validation (`development_only=True`). Not done:
  planner/prompt wiring of the selected procedure into the D5 specialist, D8 independent
  promotion cases (Andrei), owner-consented action-bearing activation, a durable
  "episode pinned nothing" marker (schema follow-up).
- Human minutes: not reported; AI elapsed ≈ 34 min implementation + 7 min fixes, 9 + 2 min
  review, integration in shared CI runs; GPU 0; provider waits 0.

## Review round (orchestrator, 26 Oct)

Four findings on pull request #1, fixed test-first (each new test was red before its fix).
Migration 012 was amended in place by explicit grant: it is not on `main` and no real database
has it.

1. **Erasure purges the manifest's private values** (plan 24.7). The `erase_skill_derivatives`
   trigger now replaces `manifest_json` with a tombstone that still parses as a manifest but
   keeps only owner, name, version, family, required capabilities, provenance and `body_sha256`;
   description, preconditions, stop conditions, parameters (value, `source_fact_id`) and the
   personalization (goal, rationale, fact, feedback and trace identifiers) are scrubbed.
   `content_hash` stays for audit. Because the tombstone cannot match that hash,
   `version_from_row` returns an erased row without the content-hash check and without a body
   (`SkillVersion.model_construct`; the core record is unchanged). An erased row is still never
   servable, pinnable or activatable (state and body checks). Test:
   `test_erasure_purges_every_private_value_from_the_version_manifest`.
2. **A worker needs standing consent.** `activate` and `rollback` call
   `_require_activation_authority_in`: a `WORKER` context proceeds only when the owner's policy
   has `auto_activate_non_effect`; CLI, owner chat and fixture-mode fixture contexts are as
   before. Tests: `test_a_worker_needs_standing_consent_to_activate_or_roll_back`;
   `test_a_clean_candidate_stays_inactive_unless_the_policy_allows_auto_activation` now uses the
   owner context for the owner-approved step.
3. **Importer link bypass.** The Markdown link/image/reference pattern and the definition
   pattern no longer exclude a newline in link text or target. Parametrised refusals in
   `test_skill_import_format.py` (text, image alt, target and reference text across a line break).
4. **A soft preference never becomes a hard block.** New `repair_with_procedure` (returns
   `ProcedureRepair(result, preference_not_met)`): when the narrowed windows are non-empty but the
   repair of the narrowed request is blocked, the original request is repaired and
   `preference_not_met` is set. `run_case` uses it, so development validation still fails such a
   case ("preference cannot be met"). `apply_procedure` is unchanged. Tests in
   `test_skill_procedure.py` (booked mornings: plain repair preserves the 13:00 slot, narrowed
   repair alone blocks, `repair_with_procedure` returns the plain slot with the flag).

Residual: `skill_version_support` still lists the erased source's event ID (the source row
itself is a tombstone and the link is what erasure follows); only `skill_versions` was scanned.
