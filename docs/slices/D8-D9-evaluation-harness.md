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

## Review

## Integration (orchestrator)
