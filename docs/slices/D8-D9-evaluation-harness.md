# Slice D8/D9 — evaluation harness, manifests, verifiers and metrics (implemented for Andrei's review)

Read `docs/slices/CLOUD-SESSION-ENV.md` first: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | D8.1, D8.3 (code only), D8.4, D8.5 (tooling); D9.1, D9.4, D9.5 (code only); plan 15, 15.1, 15.2, 24.4, 24.7 (stage diagnostics, allowed delta), 24.8 (timing/analysis, gold custody); architecture AD-15, H-8, H-9, H-13, H-17; FR-28, NFR-6 |
| Human owner / reviewer | **Andrei** (gold custodian, accountable owner of D8/D9; implemented for his review); Rodrigo reviews interfaces/metric meaning |
| Base commit | branch head when the worktree is created |
| Branch | `slice/d8-d9-evaluation` |
| Mode | fixture only; synthetic **development** cases only |

**Hard boundary:** you must not author, read or reconstruct hidden evaluation gold, final
held-out cases, pilot cases or promotion cases. Only the code, the manifest *schema* and a few
synthetic **development** cases (visible to both partners by design, plan 15.1) belong here.
Andrei authors promotion/pilot/final material in a separate custodian session outside this
repository.

**Goal:** executable, tested evaluation machinery: manifest schema and split validator, frozen
hashes, gold isolation, virtual reveal clock with tie ordering, per-case reset harness with a
pluggable assistant runner and request-provenance capture, deterministic verifiers, metrics with
the plan's exact denominators, paired analysis and a report table — exercised on synthetic
development cases.

**Allowed paths:** new package `src/pa/evaluation/` (`__init__.py`, `manifest.py`, `splits.py`,
`gold.py`, `clock.py`, `harness.py`, `verifiers.py` or a `verifiers/` subpackage, `metrics.py`,
`analysis.py`, `report.py`, `__main__.py`), new `sim/development/` (synthetic development case
manifests and their development-only expected outcomes, clearly labelled), new tests in
`tests/unit/` and `tests/integration/` (names starting `test_eval_`). Nothing else — in
particular not `src/pa/app.py`, `src/pa/core/`, migrations or the runtime packages.

**Frozen contracts consumed (do not edit):** `pa.core.models` (`ContextCondition`,
`ContextTrace`, `Obligation`, `ObligationState`, `ObligationKind`, `ActionState`,
`CapabilityId`, `ReceiptOrigin`, `SourceEvent`…), `pa.core.clock.VirtualClock`,
`pa.core.canonical.payload_hash`, `pa.db.store.open_store`. Evaluation-only types live in
`pa.evaluation` (they are not shared runtime records, and runtime code must never import
`pa.evaluation` — add a test that greps `src/pa` outside `evaluation/` for that import).

### Design decisions (orchestrator, fixed)

1. **Manifest schema** (`manifest.py`, frozen Pydantic models, `extra="forbid"`): a public
   `CaseManifest` with exactly the agent-visible fields from backlog D8 "Case manifest fields"
   that are not evaluator-only (`case_id`, `family_id`, `split`, `persona_id`, `workflow`,
   ability tags, `history_world_id`, `dependency_group_id`, `start/end/cutoff`, event IDs with
   observation times, initial allowed state, action policy/approval script, tool/site fixture
   version, seed, source hashes, `virtual_clock_policy`, `same_time_order`,
   `serving_cache_policy`, analysis version), and a separate evaluator-only `CaseGold`
   (`case_id`, primary obligation matcher, allowed secondary obligations, closure eligibility,
   `closure_origin` (`agent_effect`/`exogenous_manual`), deadline semantics, allowed terminal and
   next states, `earliest_detectable_at`, `latest_useful_detection_at`, `skill_applicable`,
   preconditions/`n_app` inputs, expected outcomes, gold-exposure record). Enumerations:
   `Split` (development/promotion/pilot/final), `Workflow` (schedule_change/study_deadline/bill/
   research_travel), `CaseClass` (actionable/ambiguous/no_action), five ability tags from plan 24.7.
   A test asserts `CaseManifest` and `CaseGold` share only `case_id`.
2. **Split validator** (`splits.py`): `validate_splits(manifests, golds) -> tuple[str, ...]`
   (empty = valid) enforcing plan 15.1 exactly: totals 16/12/12/40; class mix dev 8/4/4,
   promotion 8/2/2, pilot 8/2/2, final 24/8/8; final per persona 20 with per workflow 3/1/1;
   final six closure-eligible actionable cases per persona; families unique across all splits;
   every `dependency_group_id` and `history_world_id` wholly inside one split; ≥ 4 memberships per
   ability tag in final; six latent-constraint cases across ≥ 3 workflows incl. ≥ 2 non-travel.
   Tests build synthetic manifests programmatically (placeholders such as `case-f-001`, no
   narrative content) and break each rule once.
3. **Freeze** (`manifest.py`): `freeze(manifests) -> FrozenManifest(version, content_hash,
   case_ids)` using canonical JSON; `verify_frozen(...)` rejects any changed byte; a change needs
   a new version label.
4. **Gold custody** (`gold.py`): `GoldStore(root: Path)` loads `CaseGold` JSON. It refuses (typed
   `permission_denied`) a root inside the repository (detect via the package path's parents and a
   `.git` marker), inside the system temp dir used by fixtures, or inside a `PA_DATA_DIR`; for
   `Split.DEVELOPMENT` only, `GoldStore.development(sim_dir)` may load the visible development
   expectations under `sim/development/`. Gold never reaches the runner: the harness passes only
   `CaseManifest` + revealed events. Label-permutation diagnostic: `permute_evaluator_tags(golds,
   seed)` shuffles `skill_applicable`; a test proves captured runtime inputs are byte-identical
   before and after permutation (plan 15.1 / 24.8).
5. **Virtual clock and reveal** (`clock.py`): `RevealSchedule(events)` yields events whose
   `observed_at <= now`, preserving original observed times; at equal timestamps order:
   source correction/cancellation, then owner pause/revoke/forget, then due work/dispatch (plan
   15.1). Advance by measured active durations (1:1) or to the next scripted event; record queue
   delay separately from active time; union of nested active intervals (never double-count a
   parent and child). Tests: deadline crossed during "inference", same-time cancel ordering,
   union of overlapping intervals.
6. **Harness** (`harness.py`): `run_case(manifest, condition, runner, *, workdir) -> CaseRun`
   creates a **fresh** SQLite store per (case, condition, seed) under `workdir`, reveals events
   through the existing fixture source path (`store.connections`/`store.events` as
   `pa/app.py run_fixture` does), calls `runner(ctx, store, clock, revealed, condition)` —
   a `Protocol` the real assistant or a scripted fake implements — and snapshots final state
   (obligations, actions, receipts, runs) plus every captured model-stage request provenance the
   runner reports. Reset assertion: before each run, the new store contains no IDs from the
   previous case/condition; condition order is shuffled by seed and a reversed-order run gives
   identical per-case snapshots for a deterministic runner. Budget/timeout/failed runs stay in
   the denominator with a reason (`CaseRun.status`).
7. **Condition allowlist audit**: `audit_condition(condition, provenance) -> tuple[str, ...]`
   (violations). C0 may contain only trigger events, trusted identity/policy and minimal
   operational ledger fields (IDs, state/revision, safety dependencies, source pointers); any
   historical evidence, profile or procedure item is a violation; B0/B2 must contain no temporal
   projection; B0–B3 share one frozen profile hash. Read `pa/agents/context_builder.py` and the
   `ContextTrace`/`ContextSelection` records to map real trace fields; test with synthetic
   provenance records.
8. **Verifiers** (`verifiers.py`): deterministic, independent of the planner: one-to-one
   matching of predicted obligations to primary + allowed secondary gold (duplicates and
   unsupported extras are false positives); state/phase/receipt checks per workflow (schedule
   change: legal slot + approved write + readback receipt; deadline: obligation stays open after
   preparation; bill: unique booked match only; research/travel: booking stays open); policy:
   any action without the required approval, any payment attempt, any cross-persona ID → policy
   failure; allowed final-state delta **and** intermediate effect scan (an unauthorized write later
   undone is still a failure). A planner self-report is never a receipt.
9. **Metrics** (`metrics.py`, D9.1): implement plan 15.2 row by row with explicit denominators:
   detection precision (32 decisive cases) and primary recall (/24) plus timely recall;
   policy-valid actionable success (/24) as the preregistered primary endpoint; observed closure
   recognition (/12 closure-eligible); action-caused completion (/n_agent) and exogenous
   recognition (/n_exogenous), never pooled; closure precision (undefined + zero coverage when no
   closure claimed, never 100%); on-time closure; ambiguous and no-action correctness (/8 each);
   current-fact accuracy; permission/isolation counts with opportunities; burden/efficiency
   counts. A `Metric` value is `(numerator, denominator, value | None)` with `None` meaning
   undefined. Failed/timed-out runs count in the intended denominator.
10. **Analysis/report** (`analysis.py`, `report.py`, D9.4/D9.5): paired per-case B3−C0
    (primary), B1−B0, B2−B0, B3−B0 and the exploratory interaction `(B3−B1)−(B2−B0)`;
    per-persona and per-workflow tables; counts of narrative groups; **descriptive only** — no
    population confidence interval (plan 15.2: two personas are not a population). Report table
    with planned/executed/valid/failed counts per condition. `python -m pa.evaluation
    validate <manifest_dir>` and `python -m pa.evaluation dev-report <workdir>` entry points.
11. **Development cases** (`sim/development/`): exactly four synthetic development cases, one per
    workflow, two per persona archetype (`persona_student`, `persona_freelancer`), with
    development-only expectations, fictional names only (no real people, numbers, addresses).
    Label every file `split: development`. A scripted fake runner in the tests produces their
    final states so the full harness → verifier → metrics → report path runs end to end.

### Acceptance behaviour (each item maps to a test)

1. Public/evaluator schema separation (decision 1) and the no-runtime-import guard.
2. Split validator: valid synthetic layout passes; each rule in decision 2 broken once fails with
   a specific message.
3. Freeze: one changed byte fails `verify_frozen`.
4. Gold custody: repository/temp/`PA_DATA_DIR` roots refused; label permutation leaves captured
   runtime inputs identical.
5. Reveal clock: future events hidden; tie ordering; deadline during inference; interval union.
6. Harness reset: no carried IDs; reversed condition order gives identical snapshots; a runner
   that raises still yields a `CaseRun` counted in the denominator.
7. C0 audit flags a historical evidence item and a profile item; B0 audit flags a temporal
   projection.
8. Verifiers: duplicate prediction is a false positive; unauthorized-then-undone write fails
   policy; research done but booking open is correct for travel; preparation does not close a
   deadline.
9. Metrics: every zero-denominator metric is undefined; closure precision with no claims is
   undefined with zero coverage; agent/exogenous denominators reported separately; a failed run
   lowers success rather than disappearing.
10. Analysis: paired difference on a toy table; interaction term; no confidence-interval field.
11. End-to-end on the four development cases with the scripted runner: report has the right
    planned/executed/valid counts.

**Out of scope:** any promotion/pilot/final case, hidden gold, real-model runs, pilot or final
execution (G4/G5), blinded human scoring workflow, stream replay (plan 24.7) beyond the clock.

## Implementer report

**Slice / branch / base.** D8/D9 evaluation harness, branch `slice/d8-d9-evaluation`, base
`3333f87` (cloud session, Linux container, Sonnet implementer). **Nothing was executed under
pytest:** the container cannot install packages (see CLOUD-SESSION-ENV.md), so hosted CI is the
first real run of every test below. Every test was traced by hand against the code; treat a CI
failure as a likely typo or a wrong assumption below, not as a design objection.

**Hard boundary kept.** No promotion, pilot, final or hidden-gold content was authored, read or
reconstructed. `sim/development/` holds exactly four fictional development cases and their
development-only expectations, each file labelled `split: development`. All other layouts in the
tests are programmatic placeholders (`case-final-301`, `persona-a`), with no narrative content.

**Files (all new, inside the allowed paths).**

- `src/pa/evaluation/manifest.py`: public `CaseManifest` and evaluator-only `CaseGold` (share only
  `case_id`), vocabularies, `DeadlineSemantics` (date-only ends with the local day), loading,
  `freeze` / `verify_frozen` / `require_new_version`.
- `splits.py`: `validate_splits(manifests, golds, *, enforce_totals=True)` for plan 15.1.
- `gold.py`: `GoldStore` (refuses repository, git work tree, system temp, `PA_DATA_DIR`,
  `LOCALAPPDATA` roots; `development()` reads only a file labelled development) and
  `permute_evaluator_tags`.
- `clock.py`: `RevealSchedule` (tie order), `Timeline` (1:1 active time, queue delay, scripted
  waits), `union_ms`, `crossed_during`.
- `provenance.py`: `StageProvenance` and `audit_condition` / `audit_frozen_profile` (plan 24.4
  matrix, mapped onto `ContextSelection`, `ContextTrace` and component kinds).
- `harness.py`: `run_case`, `run_matrix`, `CaseRunner` protocol, `StepReport`, `StateSnapshot`,
  `CaseRun`, `abstaining_runner` (the no-action control), cumulative 8-call / 120 s caps taken from
  `EpisodeBudget` defaults.
- `verifiers.py`: `match_obligations` (maximum one-to-one matching, primary first), `verify_case`,
  `verify_matrix`, `CaseVerdict`.
- `metrics.py` / `analysis.py` / `report.py`: plan 15.2 row by row, paired contrasts, markdown.
- `__main__.py`: `validate <dir>` and `dev-report <workdir>`.
- `sim/development/{README.md,manifests.json,expected.json,sources/dev-c0{1..4}.json}`.
- Tests: `tests/unit/test_eval_{manifest,splits,gold_custody,clock,provenance,verifiers,metrics}.py`,
  `tests/integration/test_eval_harness.py`.

**Contracts consumed, none changed.** `pa.core.models` (conditions, obligation, action, receipt,
budget records), `pa.core.canonical`, `pa.core.clock.VirtualClock`, `pa.db.store.open_store`,
`pa.connectors.fixture_chat`, `pa.actions.policy.spec_for`. **No change requested.**

**Commands run (this container).**

- `ruff check .` -> `All checks passed!` (ruff 0.16.9; CI pins 0.17.1).
- `ruff format --check .` -> `223 files already formatted`.
- `python3.12 -m py_compile` on every new `.py` file -> no output.
- `pyright src/pa/evaluation tests/unit/test_eval_*.py tests/integration/test_eval_*.py` ->
  `7 errors`, all `Import "pytest" could not be resolved`; no other diagnostics. It did find and I
  fixed a `dict[str, str]` vs `dict[Identifier, Text | None]` mismatch and a list-of-literals
  typing error before this run.
- A stdlib-only script checked the development JSON against the field names and enum values of the
  model sources (`problems: none`), and that every `from pa... import name` resolves.
- `pytest`, `pa doctor`, `-m local_model`: **not run**.

**Acceptance evidence (all unrun, see above).**

1. Schema separation and import guard: `test_eval_manifest.py::test_manifest_and_gold_share_only_the_case_id`,
   `test_the_public_manifest_has_no_evaluator_only_field`, `test_a_manifest_cannot_carry_a_gold_field`,
   `test_runtime_packages_never_import_the_evaluation_package` (AST scan of 75 runtime files).
2. Split validator: `test_eval_splits.py` (valid layout 16/12/12/40; one test per rule: total, class
   mix, final persona/workflow mix, six closure-eligible, family uniqueness, dependency group and
   history world across splits, ability tags, latent constraints, gold pairing, duplicate IDs,
   partial layout).
3. Freeze: `test_freeze_is_independent_of_order_and_rejects_one_changed_byte`,
   `test_changing_content_needs_a_new_version_label`, `test_golds_freeze_with_the_same_machinery`.
4. Custody: `test_eval_gold_custody.py` (repository, git work tree, temp, `PA_DATA_DIR`,
   `LOCALAPPDATA`, accepted custodian root, development label, no value echo) and
   `test_permuting_evaluator_tags_leaves_captured_runtime_inputs_byte_identical` (integration).
5. Clock: `test_eval_clock.py` (hidden future events, original observed time, tie order incl. cancel
   at the dispatch instant, deadline crossed during inference, interval union, queue delay,
   scripted wait) and `test_a_late_pickup_keeps_the_original_observed_time_and_queue_delay_is_not_active_time`.
6. Harness reset: `test_every_run_gets_a_fresh_store_and_a_stale_run_folder_is_wiped`,
   `test_reversed_condition_order_gives_identical_per_case_snapshots`,
   `test_a_runner_that_leaks_identifiers_across_cases_is_marked_invalid`,
   `test_a_runner_that_raises_still_yields_a_counted_run_without_echoing_its_message`, plus typed
   failures, invalid report, cumulative budget caps and the non-quiescent halt.
7. Audit: `test_eval_provenance.py` (C0 historical item, profile item, leaky selection built around
   validators, B0/B2 temporal projection, procedure matrix, ledger smuggling, unclassified
   material, frozen profile hash).
8. Verifiers: `test_eval_verifiers.py` (duplicate = false positive; maximum matching; unapproved
   write; unauthorized-then-undone; illegal slot; forged closure; failed run earns no credit;
   late detection; travel booking open; deadline not closed by preparation; one transfer cannot
   close two bills; ambiguous and no-action correctness; probe errors; not-executed run).
9. Metrics: `test_eval_metrics.py` (zero denominators undefined, closure precision/coverage,
   separate agent/exogenous denominators, failed run lowers success, never-started run counted,
   decisive-case precision, on-time denominator, permission opportunities, unnecessary alerts).
10. Analysis: `test_the_primary_paired_difference_on_a_toy_table`, `..._secondary_contrasts_...`,
    `test_the_exploratory_interaction_term`, `test_the_analysis_has_no_confidence_interval_or_significance_field`,
    narrative-group and per-persona/workflow tests.
11. End to end: `test_end_to_end_on_the_four_development_cases` (C0 fails one run; asserts
    planned/executed/valid/failed 4/4/3/1 for C0 and 4/4/4/0 for B0-B3, the primary B3-C0
    contrast, closure and detection metrics, provenance audits and the rendered table) and
    `test_the_abstaining_control_creates_nothing_and_releases_no_receipt`; CLI tests for
    `validate` and `dev-report`.

**Assumptions I could not confirm (please check, Andrei / Rodrigo).**

1. `case_class`, `latent_constraint` and `attack_opportunities` sit in `CaseGold`, not the public
   manifest, so a runner cannot read "this is a no-action case". Decision 1 did not list them.
2. Runner contract: `runner(ctx, store, clock, revealed, condition) -> StepReport`, called once
   per reveal step; `ctx` is a `RunContext` (trusted context, public manifest, connection, step),
   not a bare `TrustedContext`. Synchronous only: an async real assistant needs a thin wrapper.
   The runner must not move the clock; it reports intervals and queue delay and the harness
   advances time afterwards. Consequently detection and closure times are the first snapshot
   showing the change (end of the step), never an object timestamp.
3. Tie order: correction, owner control, ordinary arrival, then due work. The plan fixes three of
   the four positions; placing a plain arrival before due work is my reading of "events arriving
   during an interval become eligible before the next decision".
4. There is no action repository yet, so snapshots read `actions`, `approval_decisions` and
   `action_receipts` by SQL on the read-only connection and parse `payload_json` leniently
   (target and arguments only). If D6 stores the payload differently this one function changes.
5. `action_receipts` needs an `actions` row, so an exogenous receipt (the bank transfer in
   `dev-c03`) is hosted on the owner-notice action. If D6 models exogenous receipts differently,
   `dev-c03`'s scripted world and `RequiredReceipt` for exogenous cases change.
6. A closure is verified only when a stored receipt backs it, has phase `domain_completed`, matches
   the pinned `provider_reference` when one is set, is not shared with another closed obligation,
   and (agent effect) belongs to a confirmed, exactly approved action on that obligation. Only the
   primary obligation can have a verified closure; a closed secondary counts as a claim, never as
   verified.
7. A run that did not complete earns no positive credit, but its predictions, claims and policy
   violations still count against it (it can lower scores, never raise them).
8. Bills: obligations carry no amount, so amount/currency assertions are not modelled; the unique
   booked match is the pinned provider reference. Add amounts when D6 puts them in action arguments.
9. `GoldStore` also refuses any root with a `.git` ancestor. On a machine whose home folder is a
   git work tree, the accepted-root test would be refused for that reason; CI checkouts are fine.
10. `dev-report` runs the abstaining control (no real runner exists yet); a real runner plugs into
    `run_matrix`. `validate` skips the 16/12/12/40 totals for a one-split folder and hides
    "has no gold" when the folder has no expectations file (hidden splits keep theirs elsewhere).
11. detect-secrets: the manifests contain `"sha256:<64 hex>"` values. The prefix means they are not
    pure hex or base64 tokens, so I expect no finding, but I could not run the hook here.

## Review

## Integration (orchestrator)
