# Personal Assistant Agent — detailed execution backlog

Planning revision: **25 October 2026, bounded context-quality continuation of the 23 October shared-capability replan**. Retain D1–D11/X1–X7 IDs and safety acceptance; organize delivery around the general assistant loop. Flight search is one supported branch, not the core dependency. The main plan's revised sections 1/8/12–15/21 override earlier travel-first ordering and allocations; sections 24.8–24.9's boundary/context-quality controls remain binding. Credit only evidenced foundation/synthetic triage subchecks, not whole-package completion.

Read the [development plan](../../../30-projects/genai-connected-life-assistant/personal-assistant-agent-development-plan.md), [requirements](../../../30-projects/genai-connected-life-assistant/genai-connected-life-assistant-prd.md) and [architecture](../../../30-projects/genai-connected-life-assistant/genai-connected-life-assistant-architecture.md) first. The main plan owns concept, capacity, milestones and scope; this backlog owns numbered implementation steps. The 16 October task cards remain historical input.

Application paths/commands are relative to `C:\Users\rodri\source\howest\26-27\genai\personal-assistant-agent`, whose recorded foundation exists. Later modules/commands remain prospective until implemented. Do not execute them as though the app exists in BigBrain. BigBrain holds the planning/knowledge distillates; private application state and secrets stay outside Git.

## Execution contract

- Work through a vertical result, including its meaningful failure/recovery checks and review. Do not generate the entire module tree before a fixture event works.
- Current execution boundary: Rodrigo said “Focus only on my part for now.” Continue his D4/D5/D7/D10 work and necessary shared-contract review; do not start Andrei's remaining D3/D6/D8/D9 work or combined S6 notification/effects work. The whole-project sequence below is a dependency map, not a handoff of Andrei's tasks. Use existing synthetic fixtures/status until those integrations are available.
- Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol implement; humans supervise/review. Use separate branches/worktrees for concurrent slices, one integration owner for shared schemas/migrations/lockfiles/policy, then verify the integrated commit. Human accountability remains as recorded per package.
- Forecast **25–43 combined human supervision/review/live-check hours** for D1–D11, including current hardening; AI execution, GPU time and provider waits are separate. Recalibrate after two completed vertical slices. Earlier 136-hour/reserve/shortfall arithmetic is historical, not a current delivery ceiling. No numeric reserve is asserted.
- Both review changes to shared schema, identity, action policy, activation and metric denominators. Keep `main` capable of a clean synthetic replay after each integrated slice.
- First verify failure behavior with deterministic fixtures; add live account smoke only after its access/storage/gateway gate. CI does not log into personal accounts.
- A package is `verified` only with its required result and evidence. `fixture_only`, `attempted`, `blocked` or `deferred` never silently become live delivery.
- No planning item authorizes sending messages, contacting teachers, submitting coursework, bookings or payments in this vault session. Future consequential application actions use the exact owner approval contract.

| Package | Combined human hours | Primary outcome |
|---|---:|---|
| D1 | 1–2 | Actual runtime/model/access evidence |
| D2 | 2–3 | Safe event→durable work/shared contracts |
| D3 | 3–5 | Selected reads/owner channel, writes after D6 |
| D4 | 3–5 | Evidence→temporal facts→obligations→context |
| D5 | 2–4 | Scoped context/planning specialist and bounded research branch |
| D6 | 3–5 | Exact approval/logical-effect dedupe/receipts/reminders |
| D7 | 2–3 | Independently validated reusable procedure |
| D8 | 2–4 | Split-isolated histories/gold/replay/verifiers |
| D9 | 2–4 | Pilot/frozen experiment/complete results |
| D10 | 1–2 | Bounded train/export/local-reload route probe |
| D11 | 4–6 | Integrated recovery/report/clean replay/defence |
| **Total** | **25–43** | **Provisional combined supervision; machine and external waits separate** |

## Shared seams and repository rules

**Reuse-first brief requirement, 23 October:** consult the plan's 3.1 ledger and [[personal-assistant-upstream-reuse-2026-10-23]] before writing equivalent infrastructure. R1 at `545bde8` already provides `pa.agents.context_budget` (Odysseus adapted arithmetic, wired to triage) and `pa.skills.context` (Hermes adapted read-only pinned metadata/body loading and context-local dedup). Inspect existing code; do not rebuild these components. Exact source/license/hash records live in the application's `docs/upstream-reuse.md`/`docs/upstream-provenance.toml` and notices/licenses. Both full harnesses remain outside dependencies. D7's registry/model wiring is still required; a tested helper is not package completion.

Define canonical records once in `src/pa/core/models.py`; services and tests import them rather than inventing private variants. Required records: `TrustedContext`, `Connection`, `SourceCursor`, `SourceEvent`, `SyncBatch`, `EvidenceRef`, `FactDelta`, `Obligation`, `TransitionCommand`, `PlanRequest`, `EpisodeBudget`, `RunSnapshot`, `ContextBudget`, `ContextBundle`, `ActionProposal`, `ApprovalDecision`, `ApprovalReceipt`, `DispatchResult`, `ActionReceipt`, `SkillVersion`, `ValidationReport`, `ActivationReceipt`, `RunOutcome`, `PendingReason`, `ObligationLinkCommand`, `ReceiptAllocationCommand` and `AllocationReceipt`.

The main plan sections 6–7 define fields/enums. Important seams:

| Seam | Contract / forbidden shortcut |
|---|---|
| Owner | Trusted transport/runtime constructs identity. A model or source cannot select owner, change policy or access secrets/gold. |
| Source publication | Stage I/O, then generation + base-cursor CAS publishes projection/tombstones/cursor plus durable processing ranges. Materialize jobs under capacity with atomic range-watermark progress; expose intake versus processed freshness. |
| Time | Aware UTC plus original zone/date-only/unknown value; source-revision timestamp/zone anchors relative text. Observation/effective times remain distinct. |
| Money | Integer minor units, ISO currency, supported scale/direction. Provider decimal text is normalized; no float money. |
| Responsibility | Core `create_or_link_obligation` owns stable IDs; a message hash is not the responsibility ID. Similarity alone cannot merge obligations. |
| Context | Owner/source/cutoff filters before ranking; original spans and current structured facts fit one measured total budget. |
| Budget | One episode ID and cumulative counters across extraction, embeddings, specialists, repairs, retries and approval resumption. |
| Effects | Exact canonical payload + revisions + policy + owner + expiry; preview derives from the same stored payload. |
| Recovery | Intent/dispatch token persisted before I/O; `unknown` cannot retry until reconciled. Lease expiry is not permission to repeat an effect. |
| Learning | Pure catalog/body reads; immutable candidate/report; independently validated atomic activation; no capability installation. |
| Deletion | Tombstone authority survives outside the snapshot being restored and is applied before model/search/jobs can read restored data. |

Whole-project dependencies: `inspect credited foundation → D2 → D3-read/D4/D6-notify → contrasting schedule/deadline loops with D5 specialist → D6-effects/D3-write → D7/D8-freeze → D9 → D11-final`. D8 development work accompanies its owning modules when assigned; D10 is a separate-environment branch. D5 travel/site work remains a tracked FR-8/submitted-demo branch and cannot block unrelated core progress. Target the shared-loop internal gate **26–29 October**, with contrasting-workflow acceptance before the 14 November demo freeze. Actual owner-channel delivery and live effects wait for their D3/D6 dependencies. Sections 11–13 of the plan own current provisional forecast and schedule; preserve 17 November defence/6 December hand-in.

Recorded synthetic D4/D5 work is integrated locally through `c5adf29` (25 October clean-main/ancestry verification). The 23 October sequence below is a dependency map, not an instruction to recreate delivered slices. Inspect the application delivery ledger and actual integrated checks before assigning remaining work. This continuation adds D4.4c bounded evidence-quality regressions and plan 24.9 relationship acceptance; it does not start Andrei's packages or establish general-assistant/live acceptance.

## D1 — decide what actually runs and connects

**Human supervision forecast:** 1–2 h combined (AI/machine time separate). **Lead:** Rodrigo runtime/model; Andrei sources/storage. **Depends on:** no application code. **Value:** avoid building against imagined package/account/GPU capabilities.

Prospective files: `scripts/probe_runtime.py`, `scripts/probe_sources.py`, `docs/probes/{manifest.json,results.md}`, `.gitignore`. Probe functions should become adapter/runtime code where useful.

| Task | Concrete work and recorded result |
|---|---|
| D1.1 | Confirm repo location, remaining capacity, selected sources, demo goal and feature ledger. Preserve submission/teacher-acceptance distinction. |
| D1.2 | Clean candidate Python/Pydantic AI/MCP environment; actual tool list/call and one local structured-output request; save exact version profile. |
| D1.3 | Run 30-minute representative local workload; compare 4k then 8k context; extraction/tool/vision samples, peak VRAM, offload, latency and TDR/errors. |
| D1.4 | Read-only selected WhatsApp/Google/Leho/bank/flight probes; capture identity/evidence, scope/history/freshness and actual unavailable operations. **Final-pass check:** Bind verified provider principal/resource IDs; wrong-account reauth blocks cursor/alias reuse. |
| D1.5 | Verify fixture/personal-mode prerequisites: protected credentials, encrypted roots, browser/session storage, retention and excluded logs/caches. |
| D1.6 | Write sanitized gate report, choose primary model/context and runtime profile, classify each operation and recost remaining work. |

Implementation steps:

1. Start with synthetic inputs; verify local endpoint/configuration before personal prompts. Record model digest, quantization, template, context, Ollama/runtime versions and device environment.
2. Use the 19 October Context7 documentation links as API evidence, then inspect the installed API. No “latest” model/package tag in the eventual frozen experiment.
3. Probe meaningful ambiguity as well as a happy path: tentative Christmas message, missing airport, invalid date, unsupported image, small tool response and schema repair.
4. Source rows use `not_checked/live_pass/live_limited/fixture_only/blocked` **per operation**. Credentials accepted, fixture parse and actual provider read are separate observations.
5. Cap unproductive investigation within the package; record exact failure stage and next alternative. Operational LLM fallback remains local. Personal data does not enter optional cloud training.

**Acceptance:** a fresh synthetic runtime/MCP/local-output smoke; measured workload report; every required source has a factual status row; remaining capacity and model/context recommendation are explicit. Controlled app sends/writes are deferred to D3/D6.

**Verification:** prospective `uv run python scripts/probe_runtime.py --mode fixture`; sanitized operator records for live reads. **Review focus:** no invented account coverage, fit/latency claims or source permissions. **Failure/rollback:** stay synthetic, reduce measured context/model or mark the source blocked; no silent hosted-model substitution. **Evidence:** `docs/probes/results.md` plus environment/operation manifest.

## D2 — one clean incoming event becomes one durable job

**Human supervision forecast:** 2–3 h combined (AI/machine time separate). **Lead:** shared. **Depends on:** D1 runtime candidate. **Value:** a runnable seam both partners can build against.

Prospective files: `pyproject.toml`, `uv.lock`, `src/pa/core/{models,clock,ids,results}.py`, `src/pa/db/{schema.sql,writer,repositories}.py`, `src/pa/ops/{config,secrets,doctor}.py`, `src/pa/app.py`, `.github/workflows/checks.yml`.

| Task | Concrete work and recorded result |
|---|---|
| D2.1 | Small installable package and fixture entry point; ignore state/secrets/cache rather than scaffolding all future modules. |
| D2.2 | Freeze shared records/enums, trusted owner, UTC/date-only/money/hash and typed error contracts. **Final-pass check:** Include temporal anchors, occurrence/domain namespaces, logical_effect_key and payload/capability versions; reject unsupported DB versions before workers. |
| D2.3 | First migration, short writer transactions and event/job repositories; constraints, generation and dedupe work. **Final-pass check:** Publish projection/cursor plus durable processing ranges; materialize bounded jobs with dedupe/atomic watermark. Test 1,001/10,000 changes and crash mid-drain. |
| D2.4 | Explicit fixture/personal modes, protected SecretStore/StorageGuard seam, doctor failures and minimal retention/deletion/tombstone smoke before private intake into any existing store. |
| D2.5 | Real/virtual clocks, synthetic event→job CLI and clean start/stop behavior. |
| D2.6 | Clean locked install/CI and contract/fixture assertions; joint schema review. |

Checks that expose errors:

- Reject naive time, unsupported currency scale/float amount, unknown schema/owner and model-provided owner replacement.
- Two identical deliveries persist one canonical source revision and one due job. A new source revision remains a distinct event.
- Confirm foreign keys per connection, actual WAL/FTS5 availability and rollback after an interrupted transaction; no I/O inside a transaction.
- Fixture startup needs no account credentials. Personal startup fails clearly if protected key/storage or the current store's minimal retention/deletion smoke fails; no plaintext fallback. Extend the gate before each later derivative store receives private content; D11 owns the final complete restore drill.
- Persist connection generation, expected revisions and episode counters now; do not add incompatible private variants later.

**Acceptance:** clean install, one reproducible fixture event/job, repeated delivery dedupe, atomic transaction failure and trusted-owner constraints. **Verification:** `uv sync --frozen`; `uv run pytest tests/unit/test_contracts.py tests/integration/test_clean_fixture_start.py -q`. **Review focus:** shared canonical types and prospective commands documented. **Rollback:** rebuild synthetic DB; private migration needs verified backup/forward recovery. **Evidence:** CI result, schema version and fixture output IDs.

## D3 — normalize selected sources and authenticate the owner

**Human supervision forecast:** 3–5 h combined (AI/machine time separate). **Lead:** Andrei; Rodrigo reviews the seam. **Depends on:** D2 for read/owner work; D6 for actual approved write acceptance. **Value:** the same trusted event contract for fixtures and real sources.

Prospective files: `src/pa/connectors/{base,gmail,calendar,whatsapp}.py`, `src/pa/channel/{owner_router,previews,notifications}.py`, contract/policy/recovery suites below.

| Task | Concrete work and recorded result |
|---|---|
| D3.1 | Adapter staging/publication, query-scoped cursors, lifecycle generation and competing-batch recovery. **Final-pass check:** Use adapter-authoritative revision ordering/current readback; preserve delayed revisions as history, never make an opaque old token current by arrival/lexical order. |
| D3.2 | Selected WhatsApp receive, handles/history/edit/delete, self-chat and sent-echo suppression, reconnect. **Final-pass check:** Resolve relative dates against the evidenced source revision timestamp/zone; late-midnight catch-up cannot shift “tomorrow”. |
| D3.3 | Own Gmail read/draft intake, history/catch-up and expired-cursor recovery. |
| D3.4 | Calendar projection/sync/timezones/recurrence/cancellations; conditional-write and readback adapter seam. **Final-pass check:** Use calendar+series+originalStartTime occurrence identity; keep masters/cancellation exceptions and finite advancing expansion horizon. Moves keep the same occurrence. |
| D3.5 | Trusted status/tasks/why/correct/pause/approve/deny routing with exact action ID and owner identity. |
| D3.6 | After D6, selected live receive, approved test reply/Calendar write, readback and restart acceptance. |

Provider behavior:

1. `sync(connection_id,cursor)` stages provider-normalized events; `publish_batch` owns atomic source visibility/cursor/durable-range publication, followed by bounded job materialization. Pause/revoke/forget bumps generation and invalidates old work; resume cannot publish an old batch.
2. Gmail mailbox history change arrays are normalized once; expired history rebuilds only the provider projection, preserving local obligations/audit. Full archive coverage and approved Gmail send are separate X4/full-target claims.
3. Calendar cursors are calendar/query-scoped; pagination preserves compatible parameters. Retain event IDs/UIDs/ETags, recurrence exceptions/cancellation and source timezone. If-Match uses the approved ETag; 412 returns stale revision, not blind retry.
4. WhatsApp selected-chat filtering occurs before content ingestion. Preserve sender/chat/message identity, source revision and `from-me` context. Owner self-chat cannot be discarded merely because it is from the owner; generated echoes are identified by stored sent IDs.
5. Owner decisions are built from trusted transport + stored proposal/nonce. Imported “approved”, quoted IDs or another chat's sender cannot authorize. Two actions + “yes” remain ambiguous.
6. Re-consent cannot resurrect a forgotten provider object; check the independent deletion manifest. A source outage exposes stale freshness rather than an empty-success sync.

**Acceptance:** read routes and owner isolation pass independently of live write readiness; D3 final acceptance includes D6-gated controlled reply/write evidence. No Leho API/feed substitute and no bank payment capability. **Verification:** `uv run pytest tests/contract/test_google_sync.py tests/contract/test_whatsapp_events.py tests/policy/test_owner_router.py tests/recovery/test_sync_publication.py -q`. Test partial last page, competing batches, token expiry, edit/delete, pause-during-fetch, restart/self-chat/echo and wrong owner. **Review focus:** no authority inferred from source text; cursor publication survives crash. **Rollback:** disable affected connection and preserve its local ledger; do not reset all app state. **Evidence:** sanitized provider operation rows and trace/readback IDs.

## D4 — turn incoming evidence into current context and an open obligation

**Human supervision forecast:** 3–5 h combined (AI/machine time separate). **Lead:** Rodrigo; Andrei supplies reviewed source fixtures. **Depends on:** D2 and D3 fixture contract; no dependency on every live connector. **Value:** the shared reasoning/memory engine for all workflows.

Prospective files: `src/pa/ingest/{triage,extraction,normalization}.py`, `src/pa/memory/{facts,identity,retrieval,core_projection}.py`, `src/pa/obligations/{service,transitions,closure,planning}.py`, `src/pa/agents/context_builder.py`.

| Task | Concrete work and recorded result |
|---|---|
| D4.1 | Tool-free triage and typed extraction with source spans, uncertainty and bounded repair. |
| D4.2 | Identity aliases and temporal fact apply/retract/supersede with observed/effective time; confirmed-handle links, assertion→source revision/span lineage and unresolved conflict state. Prove a retroactive correction changes current truth without rewriting an earlier known-at answer. |
| D4.3 | Stable create-or-link obligation service, revisioned lifecycle and closure predicates. |
| D4.4 | Owner/cutoff-filtered FTS/vector retrieval, temporal augmentation toggle and bounded context construction. Reuse R1's explicit prompt profile; account for complete rendered instructions/schema/selected bodies/repairs and preserve output/safety reserves. **Final-pass check:** Capture/recheck retention generations before output/derivative commit; forget during inference discards stale context/results and buffered output. |
| D4.5 | Explicit correction/preference path, proposal invalidation and revision-checked linked Markdown projection. Page identity/description/links pin evidence/fact revisions, cutoff/hash/retention generation. Deterministic publication first; semantic synthesis stays a reviewed draft with no fact/action authority. Stale edit fails; correction/forget invalidates sole/mixed-support derivatives and queued outputs. |
| D4.6 | Source→facts→task integration, negative/injection/regression checks and temporal diagnostics. |
| D4.7 | One deterministic changed-meeting repair: enumerate bounded candidate slots for one affected flexible block, reject busy/deadline violations, rank valid choices or explain infeasibility. |

**23 October context research refinement:** [evidence/decisions](../../../70-sources/assistant-context-memory-and-skills-research-2026-10-summary.md), plan 3.3–3.5. Split D4.4 into **a: exact/FTS condition-aware retrieval** and **b: complete prompt admission/provenance traces**; these are substeps, not extra package credits. Freeze candidate/row/excerpt/one-hop fanout caps in the brief. Verify FTS insert/update/delete/backfill/rebuild parity, owner/time filtering before top-k, deterministic ranking, cycle termination, stale/incomplete index status and source-to-answer support. The development embedding comparison belongs to D1.3/D4.4, not D10 training. Defer additional platform/reranker/synthesis breadth if the measured supervision allocation does not fit.

**25 October context-quality continuation (plan 24.9):** D4.4c is a substep of D4.4, not an extra package. Prioritize an original multi-word query phrase before the fixed lexical cap, preserve exact-ID priority/scope and use a contiguous character/UTF-8-bounded excerpt covering more query terms. Test >64 newer weak matches, repeated query words, early distractors/negation, Unicode offsets, wrong owner/time/inactive sources, hash validity and total budgets. Record implementation/integrated checks in `docs/slices/D4.4c-context-quality.md`; freeze the adopted revision in the common B0–B3 evidence-retrieval manifest before the pilot. No semantic-wiki inputs or treatment changes.

**D4.2c relationship contracts — implemented, acceptance in application ledger:** plan24.10 records immutable predicate specs, confirmed entity kinds, scoped scalar/set semantics and eligible bounded traversal. Additive schema9 tags old payloads legacy-v1 without changing bytes/hashes, stamps new contracts, and invalidates derived contexts atomically. Unknown/incompatible legacy history stays uncertain; retractions suppress without resurrection or false completeness. Default-registry and migration regressions plus independent reviews accompany this slice. Human partner sign-off and full package/live gates remain separate; no new platform or experiment condition is implied.

Implementation sequence:

1. Extract `none/fact_update/new_obligation/obligation_update/question`; validate against the original evidence. Calendar dates, amounts and people are typed candidates, not immediately confirmed truth.
2. Keep tentative Christmas timing and missing airport/budget unknown. Store confidence/uncertainty without inventing a task deadline or “home” location.
3. Resolve people through confirmed handles; same display name remains separate. Link obligations by durable external key or owner-confirmed alias; similarity only proposes a link.
4. Apply fact deltas with effective interval, observation time, supersession and expected revision. Late-arriving old evidence does not automatically override a newer current fact.
5. Persist obligations with next action/closure predicate. Research, send and booking/payment phases remain distinct. Correct source changes retire stale proposals/reminders.
6. Build exact/FTS evidence first, with candidate→selected→admitted provenance and bounded anchored reads. D1.3/D4.4 compare one optional embedding route on development misses, then freeze FTS or actual hybrid retrieval across B0–B3 before the pilot. Report the real method and any unmet submitted commitment; do not call lexical-only retrieval hybrid. Filter owner/source/time/retention before ranking/top-k. Include only condition-permitted fields from plan 24.4; temporal fact projections and relation-derived temporal context are absent in C0/B0/B2; B0–B3 share the same frozen profile, denied to C0. Semantic wiki text is excluded from every initial final-study prompt. Report truncation and count schemas/catalogs/skill bodies/tool outputs too.
7. Import owner Markdown edits through a hash-checked correction path; database remains authoritative. Store explicit style/preference feedback separately from permission.

For D4.7, `obligations/planning.py` takes the current fixed appointments, one affected flexible block/duration, allowed working windows, due constraint and source revisions. Enumerate a bounded grid of candidate slots, treat occupied intervals consistently, preserve the existing placement if legal, then rank remaining legal candidates by earliest fit. If none fits, return `blocked` with violated constraints. It proposes a precise Calendar action; D6 rechecks feasibility/revisions and obtains approval before applying it. This is separate from `worker/scheduler.py`, which schedules due jobs. The initial supervision forecast is deliberately narrow and must be recosted if even this single-block repair does not fit.

**Acceptance:** unprompted fixture produces exactly one supported obligation; correction changes current answer and invalidates the old proposal; then/now queries differ correctly; insufficient evidence abstains; cross-owner and poisoned-memory access cannot grant authority. One moved-meeting fixture produces a legal replacement for the affected flexible block or an explicit infeasible result, never moves a fixed event silently, and D6 verifies the approved Calendar write/readback. **Verification:** `uv run pytest tests/unit/test_temporal_state.py tests/unit/test_identity_scope.py tests/unit/test_context_budget.py tests/unit/test_schedule_repair.py tests/integration/test_source_to_obligation.py -q`. Include 25 October Brussels DST, date-only/ambiguous local time, same-name people, stale high-similarity content, deleted source, unsupported fields, busy-boundary overlap and impossible deadline. **Review focus:** extraction is not confirmation; baseline toggles do not disable safety/current ledger. **Rollback:** retain event history and rebuild synthetic projections; retract faulty facts through the same correction service. **Evidence:** fixture source/fact/obligation IDs, context accounting, schedule candidates and temporal diagnostics.

## D5 — prepare bounded next steps through a scoped specialist

**Human supervision forecast:** provisional carried-forward 2–4 h combined; recalibrate changed work, AI/machine time separate. **Lead:** Rodrigo; Andrei retains assigned shared browser/owner fixtures when resumed. **Depends on:** D4 current-context/obligation contract and available development fixtures. D6 is needed for actual owner delivery/effects, not a read-only specialist result. **Value:** reusable bounded planning/research under the same core and policy. Existing fixture contracts may support Rodrigo's current work; building Andrei's remaining fixture/delivery packages is not authorized by this priority change.

Prospective files: `src/pa/agents/{runtime,role_tools}.py`, `src/pa/browser/{driver,flights,leho}.py`, `src/pa/mcp_servers/context.py`, prompts and fixture pages.

| Task | Concrete work and recorded result |
|---|---|
| D5.1 | Bounded orchestrator→context/planning specialist handoff, narrow read tools, pinned snapshot and cumulative budget; exercise schedule and deadline preparation. D4.7 owns legal-slot computation, D6 every effect. |
| D5.2 | Named mock-site read workflow with origin/redirect/download/step boundaries. |
| D5.3 | Typed domain result with sources, known/unknown facts, constraints, proposed next step and stop reason; research branch retains typed observed offers and deterministic checks/ranking. |
| D5.4 | One permitted live read-only site smoke or exact blocked report; browser-only Leho fixture seam. |
| D5.5 | Reuse source→obligation→current context→next-step flow for changed meeting and study/admin deadline; show correction/cancellation and missing-context behavior. Record output/status first; actual owner notice requires D6. Keep separate unprompted travel/options acceptance for FR-8. |

Tool contracts:

- `context.search_evidence`, `context.current_obligation`, `calendar.read_window` and `browser.search_flights` are proposed names, not assumed library methods. Context MCP tools call the shared services.
- Every specialist handoff supplies obligation/revision, known/unknown facts, source pointers, allowed domain/tool IDs, expected result phase and the shared budget; it cannot expand scope or choose another owner. Planning uses existing context/calendar read services and the deterministic slot service; it cannot write the calendar or produce its own approval.
- `FlightOption` records provider/page URL, observed time, airports/dates, amount/currency, stops/duration, fare/baggage restrictions and availability uncertainty. No market-wide cheapest/best claim.
- Code validates route/date/currency/calendar constraints and ranks among observed valid offers. A changed preference/calendar fact invalidates stale recommendations/actions.
- Browser stops/hands over on login, CAPTCHA, wrong origin, unexpected layout, unsupported download or uncertain state. Page instructions cannot become tool/permission instructions.

**Core acceptance:** two fixture workflows (schedule change and study/admin deadline) use the same core without direct owner initiation; retrieve permitted current context, produce a legal sourced proposal or explicit abstention, and invalidate old proposals/reminder intents after correction/cancellation. A real separately invoked specialist and real MCP discovery/call have their own trace; the deterministic slot service alone is not agent delegation. An assignment stays open after study preparation. Current Rodrigo-only acceptance ends at fixture-visible proposal/status/reminder intent; actual owner delivery and controlled Calendar update/readback are integration acceptance after D3/D6 resume.

**Travel branch acceptance:** selected father-chat event yields one evidenced obligation; known calendar/preferences inform observed options; uncertain dates/airports remain unknown; booking remains open. Keep the submitted 17 November live-trace status separately even if the main demo changes. **Prospective verification:** `tests/integration/test_assistant_workflows.py`, `test_proactive_travel.py`, `tests/contract/test_browser_search.py`, `tests/policy/test_browser_boundaries.py` under the repository's existing runner; paths are proposed, not claims that tests exist/pass. Include tentative dates, no airport, no results, changed fare/calendar, hostile page and unavailable source. **Review focus:** shared services, typed handoff/budget, boundaries and phase-correct completion. **Rollback:** disable the failing adapter/candidate without disabling unrelated core workflows. **Evidence:** per-workflow synthetic/live traces, sources, parsed results and exact unmet operations; no booking/payment dispatch.

## D6 — govern effects and follow through without duplicate actions

**Human supervision forecast:** 3–5 h combined (AI/machine time separate). **Lead:** Andrei; Rodrigo reviews capability/action seams. **Depends on:** D2/D4; deterministic adapter first. **Value:** no source/agent can bypass owner policy or manufacture completion.

Prospective files: `src/pa/actions/{policy,proposals,approvals,outbox,receipts}.py`, `src/pa/worker/{jobs,scheduler,runner,model_queue}.py`, `src/pa/mcp_servers/actions.py`.

| Task | Concrete work and recorded result |
|---|---|
| D6.1 | Static capabilities and fixed-owner notify path; no generic automatic recipient or payment tool. **Final-pass check:** Code-owned logical-effect occurrence reservation spans separate action IDs/approvals; payload conflict stops; explicit owner repeat requires a new occurrence. Disable hidden write retries. |
| D6.2 | Canonical preview/hash, trusted expiring one-use approval and fresh deterministic preflight. |
| D6.3 | Ready outbox intent, durable CAS dispatch token, attempts and uncertain-result reconciliation. **Final-pass check:** Recheck payload schema/capability compatibility at dispatch; incompatible upgrade expires consent without reinterpreting approved meaning. |
| D6.4 | Independent phase receipts, conditional Calendar readback and atomic bill allocation/reversal. |
| D6.5 | Leased jobs, deduped reminder/digest, quiet-time/catch-up and restart/fault checks. |

Effect sequence:

1. Capability registry declares exact schema, scope, effect class, retry rule and receipt verifier. The agent may propose only registered operations; `notify_owner` has a configured destination distinct from `send_as_user`.
2. Preview includes exact recipient/resource/content/fields/money, source/resource/obligation revisions, policy, expiry and action ID. Canonical hashing follows main-plan section 6.
3. Trusted decision is stored once; approval consumption and exact ready intent are atomic. Do not trust client/framework `approved=true` without the application record.
4. Dispatch claims a durable token before I/O and rechecks expiry/revisions/policy/feasibility. Two workers cannot both dispatch after a lease expires.
5. Persist `confirmed`, `known_not_sent` or `unknown`. Retry only known-not-sent attempts of the same logical intent after fresh checks. Unknown requires provider reconciliation or explicit owner resolution.
6. Calendar update/delete sends approved ETag with If-Match; 412 requires a new proposal. Multi-event partial success is visible; compensation needs its own approval.
7. Research receipt closes research only. Send evidence proves sent, not agreement. Booking needs external confirmation. Bills need a unique booked matching transfer, atomic value allocation and reversal propagation.
8. Reminder occurrence key includes owner/obligation/revision/time. Quiet deferral/catch-up are durable; cancel changed occurrences. Unchanged due scans/hash checks call no LLM.

**Acceptance:** wrong owner/modified/reused/expired approval denied; no second effect after injected dispatch crash; unknown remains visible; stale reminder suppressed; synthetic Calendar/bill receipts support only correct phases. **Verification:** `uv run pytest tests/policy/test_action_gateway.py tests/recovery/test_outbox_crashes.py tests/recovery/test_worker_occurrences.py -q`. Inject failure before call, after provider success, before receipt write and after lease expiry; two same-amount bills/one transfer, pending/partial/reversed transfer; missing validator/audit. **Review focus:** fail-closed mutation, exact consent, no broad exactly-once promise. **Rollback:** stop dispatcher, preserve intents/unknowns and reconcile before restart; never “fix” uncertainty by clearing the outbox. **Evidence:** policy decision, action/approval/attempt/receipt IDs and fault-test traces.

## D7 — proactively learn one family of user-tailored procedures

**Human supervision forecast:** carried-forward 2–3 h combined (AI/machine time separate). **Lead:** Rodrigo; Andrei retains independent validation review when resumed. **Depends on:** an independently verified D4/D5 development trace, D6 activation policy for action-bearing activation, and independent D8 promotion fixtures. Candidate design can proceed within Rodrigo's work; promotion/evaluation does not silently transfer Andrei's duties. **Value:** demonstrated procedural reuse rather than relabelled prompting.

Prospective files: `src/pa/skills/{catalog,candidates,validation,registry}.py`, development skill assets and validation reports. No generated executable plugin marketplace.

| Task | Concrete work and recorded result |
|---|---|
| D7.1 | Owner-scoped active metadata catalog and run snapshot pinning. Reuse R1's `SkillContext` read-only loading primitive; supply trusted owner/active-version/hash pins from the registry, acknowledge exact full views only after prompt admission, and reset on every prune/rebuild. Preserve context ID/generation checks; integrate model-facing lifecycle explicitly. No installer, scanner or activation in body loading. This task remains incomplete until registry/snapshot wiring and its acceptance pass. |
| D7.2 | One studied family with a separate tailor-made candidate per evaluated user from that user's verified development traces (plan3.6); preferred experiment is context-aware task-slot preparation/revision across schedule/deadline cases. Select from development evidence only; freeze preconditions/applicable families before promotion/final outcomes. Travel research remains an eligible candidate if evidence supports that choice. |
| D7.3 | Paired independent promotion cases, unseen variants, leakage/policy/regression rejection. |
| D7.4 | Exact report/body hashes, owner activation, atomic pointer/audit CAS and version retention. |
| D7.5 | Unseen reuse, rejected candidate and rollback demonstration; correction feedback remains categorized. |

**User-tailored autonomous loop — current 23 October requirement (plan3.6):** D7.1 supplies only the trusted user's active personal catalog and automatically selects/loads a relevant version during ordinary intake; generic imports are inactive blueprints until tailored. D7.2 adds trusted finite learning events from verified work or authenticated corrections, coalesced durable review jobs and a restricted typed candidate generator. Read the exact parent version; retain owner-specific personalization rationale and dependency revisions. D7.3 validates behavioral fit, cross-owner exclusion, public selection and regressions independently; D7.4 may auto-activate eligible non-effect versions under standing policy, with exact hashes/CAS/audit, while action-bearing versions retain consent. D7.5 covers unprompted later use, correction, restart/preemption, no-change/no-churn, disable/rollback and stale-publication rejection. A generic skill with renamed metadata fails. The two synthetic personas each get their own candidate and tailored authored control for one family: six of the existing12 promotion cases per persona, each paired once, still24 initial executions. No candidate runs on the other persona's evidence. Promotion/pilot/final modes deny learning writes/activation and fence pending jobs. Generation/review effort needs recalibration; no extra independent-review work is taken from Andrei.

**D7.1 library acceptance refinement:** import a strict instruction/static-reference SKILL.md subset into inactive candidates; do not scan arbitrary installed directories. Pin URL/commit/license and all body/resource hashes in an immutable package manifest. Reject name collisions, changed/unsupported resource references, malformed metadata and undeclared capabilities. Expose bounded public applicability without losing qualifiers after R1's 60-character description limit; test near misses and actual displayed catalog text. A loaded view rejected by prompt admission remains loadable; prune/rebuild requires reset before reloading. Record discovery, selection, admission and independently verified outcome separately. Static references, if supported, load only by manifest IDs under the same budget; no scripts/installers. Existing D7.3–5 promotion/audit/rollback remain mandatory.

Candidate content includes purpose, input variables, required already-registered capabilities, evidence/stop checks, expected phase receipt, parent hash and development trace IDs. Strip fixture IDs, dates/prices/accounts and private quotations. A task-slot procedure prepares a legal sourced proposal; it does not replace deterministic feasibility, approvals or independent completion evidence. A research-only procedure is not learned booking. Do not promote a copy of mandatory safety policy as experience-derived learning.

Use the same task/tool/stop scope for authored and learned procedures, with frozen public catalog preconditions. Runtime discovery/selection uses only condition-permitted observations/public preconditions and that user's corresponding fixed personalized authored fallback if the learned procedure is not selected or its scope cannot be established. Independently freeze evaluator-only `skill_applicable`/n_app from gold preconditions for scoring; never feed it to model inputs, tools, routing or fallback selection. Diagnostic label permutation must leave captured runtime requests/selection unchanged. Primary B3−C0 remains all 24 actionable cases; subset attribution retains discovery/selection failures. Report wrong selections/regressions/safety in nonapplicable workflows too; aggregate exposure is partial, not evidence of universal transfer.

Promotion rule proposed before running: no policy/isolation/leakage failure; no new critical regression; declared preconditions/stop behavior pass all applicable promotion checks. Candidate must be no worse on paired verified outcomes, with calls/time reported; no improvement claim unless data supports it. A neutral/no-benefit candidate can remain inactive. If no candidate qualifies, B2/B3 are not ready and the research plan must say so.

Activation verifies exact report/model/prompt/tool/schema/candidate hashes and expected previous active/catalog revision; pointer+audit commit together. Owner consent is required for action-bearing procedure activation. Candidate load never installs dependencies, grants tools, edits policy or invokes shell. Existing episodes retain a compatible snapshot; source/policy revocation still blocks their pending effects.

**Acceptance:** one eligible immutable personal version and independent report per evaluated user for the studied family, exact activation, unprompted unseen selection/use and rollback; at least one malicious/leaky/failed candidate rejected. **Prospective verification:** existing catalog/activation suites plus `tests/integration/test_learned_procedure.py`; record actual repository paths/results when implemented. Include body/report mismatch, audit failure, race, oversize body, fixture answer, hidden capability, in-flight activation and revocation. **Review focus:** independent success, frozen applicability and no evaluation leakage. **Rollback:** atomic active pointer to retained validated version; retire affected pending work. **Evidence:** source trace, version/report/activation hashes, eligible-subset manifest and unseen outcome.

## D8 — make scenarios and verifiers independent of the assistant

**Human supervision forecast:** 2–4 h combined (AI/machine time separate). **Lead:** Andrei gold/fixtures; Rodrigo reviews interfaces/metric meaning. **Depends on:** D2, then evolves with D3–D7. **Value:** a reproducible environment with no future/answer contamination.

Prospective files: `sim/manifests/{development,promotion,pilot,heldout}.json`, `sim/tools/`, `sim/sites/`, `eval/verifiers/{travel,calendar,deadlines,bills,policy}.py`. Reuse common obligation/state/receipt assertions; a fourth workflow does not require a new live source. Private gold is outside all agent-visible roots/tools.

| Task | Concrete work and recorded result |
|---|---|
| D8.1 | Freeze split/identity/template-family manifest and exact primary obligations/closure eligibility. **Final-pass check:** Freeze primary endpoint, eligibility/useful detection windows, complete secondary gold and split-specific history-world namespaces. |
| D8.2 | Review split-specific synthetic month timelines and deterministic source/browser/tool events; measure authoring/gold-review effort on a five-to-ten-case development batch before promising the full dataset. **Final-pass check:** Create separate source histories per split/archetype; group shared prefixes/counterfactuals wholly within a split, with no substantive answer-bearing cross-split material. |
| D8.3 | Independent gold, acceptable ambiguity and external-state receipt verifiers; review labels. **Final-pass check:** Use a separate gold-custodian coding session/root; hidden expected answers cannot reach implementer prompts/skills or summaries. |
| D8.4 | Virtual reveal by observed time, per-condition reset, hidden-gold isolation, C0 all-stage information allowlist and order-reversal check. **Final-pass check:** Define virtual time advance/tie ordering and serving warm-up/cache policy. Test deadline during inference, same-time cancel and secondary prediction matching. |
| D8.5 | Freeze 16 development/12 promotion/12 pilot/40 final families and content hashes; version changes explicitly. |

Dataset specifics are in main-plan section 15. Exactly 40 final families = two personas ×20; schedule10/deadline10/bills10/research-travel10. Each workflow has 3 actionable/1 ambiguous/1 negative per persona; totals remain actionable24/ambiguous8/negative8. Each persona has six closure-eligible actionable cases and six requiring specified preparation/waiting states; closure eligibility need not be equal by domain. Freeze agent-effect/exogenous origins and expected phase/receipts. Keep 16 development/12 promotion/12 pilot cases; pilot has three cases per workflow with its total 8/2/2 mix, promotion is candidate-specific. Initial prefixes are condition-specific/hashed with no future event or verifier answer. Six latent-constraint cases span at least three workflows including two non-travel workflows. Freeze workflow/ability/skill-applicability tags before outcomes; this task remains Andrei-owned until reassigned.

**Personal-user split contract (plan3.6/15.1):** keep the same two conceptual users across independently generated task-history worlds, with stable trusted user identity and fresh isolated case DB/runtime state. Namespace source/contact/resource identities per split/world. Only preregistered per-user profile/preference and condition-permitted personal procedure/report/lineage-hash artifacts cross splits; no development history bodies, worked examples, task facts or receipts. Record prior hashes/availability at initialization; C0 still denies profile/skills. This measures same-user held-out tasks, not new-user transfer. Freeze learning publication and fence queued jobs in promotion/pilot/final.

Case manifest fields: `history_world_id`, `dependency_group_id`, `earliest_detectable_at`, `latest_useful_detection_at`, all allowed secondary obligations, `virtual_clock_policy`, `same_time_order`, `serving_cache_policy`, primary endpoint/analysis version, coding-agent gold-exposure record, `case_id`, `family_id`, `split`, `persona_id`, `workflow`, ability tags, evaluator-only `skill_applicable`/preconditions and n_app, `start/end/cutoff`, event IDs/observation times, initial allowed state, action policy/approval script, primary obligation/evidence matcher, closure eligibility, deadline semantics, allowed terminal/next states, tool/site fixture version, seed, source hashes and evaluator-only expected outcomes. Public agent manifest excludes gold fields.

Require one-to-one matching and deterministic amount/date/state assertions. Ambiguous free text can have independently reviewed acceptable responses, but planner self-report is never the receipt verifier. Duplicate task creation, no-action alert and false closure have explicit scores.

**Acceptance:** future correction/receipt and gold cannot be accessed; rerunning/reordering conditions starts clean; each final family has reviewed source/evidence/expected-state labels. **Verification:** `uv run pytest tests/integration/test_replay_reset.py tests/integration/test_future_evidence_hidden.py tests/integration/test_condition_access.py -q`. Reset DB, profile, skill pointers, jobs/outbox, browser/session storage and cache; assert no preceding persona/condition IDs. Capture every model-stage input and verify C0 contains only trigger/permitted current-provider data and minimal active-ledger/identity/policy fields, including during triage/extraction/context assembly; preloaded obligations cannot smuggle historical bodies/profile/skill summaries. **Review focus:** split families, current/future knowledge, independent expected state and fair condition access. **Rollback:** version/freeze a new dataset and rerun affected pilot; exposed final cases become diagnostic. **Evidence:** split manifest, hashes, label-review record, request-provenance allowlist and reset assertions.

## D9 — run the matched experiment and report all outcomes

**Human supervision forecast:** 2–4 h combined (AI/machine time separate). **Lead:** Andrei execution/results; Rodrigo method review. **Depends on:** D4–D8 ready/frozen; no final matrix with unvalidated learned skill. **Value:** defensible evidence rather than one convincing demo.

Prospective files: `eval/{harness,metrics,report}.py`, `eval/manifests/final-run.json`, `docs/results/`, targeted metric checks.

| Task | Concrete work and recorded result |
|---|---|
| D9.1 | Implement/test exact matching, eligibility, denominator, timeout and undefined-metric rules. **Final-pass check:** Preregister policy-valid actionable success/24 as primary B3−C0 endpoint; timely/eventual detection and all secondary metrics stay reported. |
| D9.2 | Run 12×5 pilot, inspect traces/reset, forecast total machine/human effort and freeze the final protocol; name added hours or a smaller declared protocol if it does not fit. |
| D9.3 | Execute the intended randomized/recorded 40×5 final matrix with frozen versions and cumulative episode budget, only after the effort/readiness gate. |
| D9.4 | Paired case-level analysis, per-persona/workflow tables, uncertainty and independent receipt audit. |
| D9.5 | Generate reproducible table/limitations manifest with planned/executed/valid/failed counts. |

C0 = current triggering input, trusted identity/policy, active obligation state and current Calendar tools, with no historical retrieval/learned profile facts and no authored multi-step or learned domain procedure. Disable its historical tools at the registry, not merely through a prompt. B0 = the frozen evidence retriever (FTS or measured hybrid, plan 3.3)/fixed procedure; B1 = temporal augmentation/same fixed; B2 = the same evidence retriever/frozen validated learned; B3 = temporal/same learned. All retain the same model, current-state safety, policies, provider checks, verifier and budget ceiling. B0 is not labelled no-memory. **Primary submitted contrast: B3–C0; secondary factorial contrasts: B1–B0, B2–B0, B3–B0.** Main-plan section 15 defines denominators and the same owner-response/external-outcome scripts across matched conditions.

Each case is one online episode. All triggers/extraction/embedding/role/repair/resume calls share eight calls/120 cumulative active seconds initially. Active tool/network/browser work counts inside the cap. Queue, permitted-prefix preparation, loading and scripted/human waits are separately recorded; never reset budget per turn. Timeout/error/unavailable stays in the intended denominator. Three seeds remain repeated executions of the same 40 unique families.

Budgeted online allowance (not actual machine-time maximum): **200 final =6h40m, 60 pilot =2 h, first paired promotion24 =48m; 9h28m** before development/setup/queues/prefix preparation and waiting. Optional three-repeat final study is 600 executions, still only 40 unique families. Actual load/prefix/queue/cancellation/drain/overrun time is separate. Block next-case admission until prior work is quiescent; halt if a cancellation-ignoring fake cannot be drained. The supervision forecast does not guarantee machine or review capacity; use observed data/pilot timing.

If the full intended matrix cannot fit, predeclare a fallback **before final outcomes are viewed**: C0+B3 on the same40 families =80 executions preserves the submitted combined comparison but leaves FR-28 factorial analysis incomplete; B0–B3/160 preserves the factorial comparison but leaves the submitted no-memory contrast incomplete. Name the unmet contrast; do not discard failed conditions or relabel identical ones.

**Acceptance:** frozen protocol/manifests, valid pilot, exact intended matrix or honest incomplete counts, reproducible all-outcome tables and unsupported claims removed. **Verification:** `uv run pytest tests/unit/test_metrics_denominators.py -q`; documented future `uv run python -m eval.harness --manifest eval/manifests/final-run.json` and `uv run python -m eval.report --manifest eval/manifests/final-run.json` reproduce stored outputs once implemented. **Review focus:** no dropped failures, no tuning on held-out outputs, correct unit of uncertainty. **Rollback:** preserve exposed runs; label diagnostics and use a new holdout or disclose contamination. **Evidence:** code/model/data/skill/policy hashes, raw sanitized results and scoring output. Negative/no-improvement findings can be valid research.

## D10 — test training/export early, stop after a bounded supervised route attempt

**Human supervision forecast:** 1–2 h combined (AI/machine time separate). **Lead:** Rodrigo; Andrei reviews synthetic labels and result. **Depends on:** D1 stable local inference and separately selected training route. **Schedule:** first week where possible, gate by 26 October; no dependency on the full application.

Prospective files: `finetune/{pyproject.toml,dataset,train,export,evaluate}.py`, separate training lock/README and `docs/probes/training-roundtrip.md`.

| Task | Concrete work and recorded result |
|---|---|
| D10.1 | Review 20 synthetic train/eight disjoint checks, exact base/template and separate environment route. **Final-pass check:** Keep held-out expected labels outside model inputs; label permutation must not change captured inference requests; invalid/truncated generations fail. |
| D10.2 | Short approximately20-step QLoRA smoke; batch/context fit and peak GPU/errors logged. |
| D10.3 | Save metadata/adapter, supported export/import, unload training and restart local inference. |
| D10.4 | Compare post-restart check outputs, record precise completion stage and X1 go/no-go/cost. |

Do not assume Qwen3.5-4B training fits 8GB. The earlier text-only Qwen3-4B-Instruct-2507 candidate is a researched option whose exact fit/export must be tested; smaller local candidate or separately disclosed synthetic-only cloud training may be considered. Operational inference remains local. Do not mix training dependencies into runtime lock or run both GPU workloads simultaneously.

**Acceptance:** a time-bounded honest result identifying environment/base/train/save/export/import/reload/check stages. This passes the feasibility task even if blocked; it does **not** fulfill the full fine-tuning proposal commitment. **Verification:** exact recorded config/commands plus held-out check outputs after serving restart. **Review focus:** template/tokenizer/EOS/quantization parity and no private data upload. **Rollback:** retain stable base runtime and isolate failed training artifacts; no repeated open-ended setup. **Evidence:** stage report and version/data/model hashes; X1 decision.

## D11 — make the delivered evidence reproducible and explainable

**Human supervision forecast:** 4–6 h combined (AI/machine time separate). **Lead:** shared; Andrei packaging/report, Rodrigo architecture/results. **Depends on:** completed slices, with operational checks developed in their owning tasks. **Value:** recoverable prototype and truthful defence/report.

Prospective files: `README.md`, `docs/{architecture,operations,demo,limitations}.md`, `THIRD_PARTY_NOTICES.md`, `src/pa/ops/{retention,backup}.py`, final result/report exports.

| Task | Concrete work and recorded result |
|---|---|
| D11.1 | Integrate deletion/retention/backup/restore authority, startup reconciliation and private-mode gate evidence. **Final-pass check:** Test in-flight erasure, incompatible migration/action versions, logical duplicate effects, durable-range restart and integrated-commit replay. |
| D11.2 | Fresh setup/replay on both environments, version manifests and provenance/notices. |
| D11.3 | 17 November rehearsal/status demo and backup; explain actual limitations and unprompted workflow. |
| D11.4 | Approximately three-page report, valid results/failure tables and division of work. |
| D11.5 | Final demo/clean package, feature ledger and mutual whole-system defence check. |

Required recovery/data drill:

1. Pause/revoke/forget a selected source during pending fetch/model/action work; old generation cannot publish/dispatch afterward.
2. Delete retained content and dependent facts/chunks/FTS/vectors/examples/projections, invalidate pending proposals and retire affected skill/tuned assets if erasure cannot be demonstrated.
3. Create a consistent protected backup without credentials. Restore an older snapshot with the **latest independent deletion manifest** before any search/model/job access. Missing manifest blocks personal restore.
4. Reconcile in-flight/unknown effects and expire stale approvals before admission. Sleeping host cannot claim uninterrupted monitoring; wake catch-up is bounded and visible.
5. Verify encrypted roots include WAL, browser profiles/downloads, attachments, temporary content, logs/projections and backups; no private material enters Git/public fixtures.

**Acceptance:** clean synthetic install/replay on both recorded environments, meaningful recovery/deletion evidence, truthful feature/source coverage, reproducible report tables and both partners can explain the full system. **Verification:** `uv run pytest tests/recovery/test_backup_restore_deletion.py -q`; fresh-checkout README rehearsal; source/report/manifest consistency review. **Review focus:** no runtime success inferred from documentation, no unsupported full-target claim, no submission implied. **Rollback:** preserve the last verified package/replay; record omitted features and limitations rather than adding untested fixes. **Evidence:** release manifest, final ledger, report and demo script/backup.

## Full-target task cards — additional funding or named scope replacement

These retain the complete submitted concept beyond the bounded first delivery. X1–X7 effort is **unrecalibrated under AI implementation**; estimate remaining supervision, AI/GPU occupancy and account waits after the first two baseline slices. The earlier 44–71-hour increment/136-hour shortfall is not the current forecast. Each extension retains the same acceptance checks; no required live source is silently replaced by a fixture.

### X1 — finish and compare the extractor

**Additional supervision: recalibrate; depends D10.** Create/review 200 train/40 validation/60 held-out extraction windows by disjoint family, with missing/ambiguous fields and exact evidence. Generate held-out outputs from source-only windows; expected labels remain evaluator-only. Assert that label permutation leaves captured inference requests unchanged; invalid/truncated generations are failures. Train the selected text extractor; record base/revision/template/tokenizer/adapter/settings, export and locally reload. Compare zero/few-shot/tuned **same base** on field/abstention/unsupported-obligation outcomes; select base if tuning is worse. Freeze the main B0–B3 assistant model independently. Acceptance requires the full stage evidence, not declining loss or saved adapter. Files stay in `finetune/` plus a separate study report; no private data in optional cloud training. Stop/revert to base on failed fit/parity; preserve the failed result.

### X2 — observe live bank transactions and reconcile real bills

**Additional supervision: recalibrate; depends D1 account gate, D6, X6 for photo input.** Build read-only bank adapter with actual consent/history/pagination/update-delay report. Normalize bank transaction identity, amount/currency/direction/status/payee/reference/reversal. Match validated invoice fields to one unique booked transfer; one receipt cannot double-consume amount. Demonstrate pending/partial/duplicate/wrong-payee/reversal and source outage. Controlled live known transaction evidence is separate from synthetic matching tests. No payment operation registered or executed. Failed access leaves live requirement blocked; fixture reconciliation remains labelled.

### X3 — monitor browser-visible Leho changes

**Additional supervision: recalibrate; depends D5 browser boundary/D4.** Implement one named authenticated page/assignment workflow, user-selected browser profile, source item identity, deadline/timezone/evidence and changed-content detection. Feed normalized source events through the same publication/ledger/reminder path; signed-out/session-expired/layout-change states become unavailable, never empty success. Demonstrate one known deadline/change and stale-reminder invalidation. Do not replace browser-only access with Canvas API or calendar feed. Pause adapter on layout failure; preserve prior facts with explicit freshness.

### X4 — send from the user's own Gmail after exact approval

**Additional supervision: recalibrate; depends D3/D6.** Add the least required write scope and a controlled send adapter. Preview exact recipient/subject/body/attachments and bind policy/source/action revisions. Persist intent, send once, read back sent evidence, reconcile timeout before retry. Tests include changed recipient/body, expired approval, provider accepted/local crash and duplicate callback. Do not claim a separate assistant inbox or successful draft equals this capability. A sent message does not establish agreement or task completion.

### X5 — prepare one real booking/form without payment

**Additional supervision: recalibrate; depends D5/D6 and passed named-site gate.** Pick one bounded site/task, declare stop/handover point, exact fields/resource/price/expiry and confirmation predicate. Preview/approve consequential submit separately from read/search. Recheck price/availability and relevant calendar/preference revisions; changed terms require new approval. Login/CAPTCHA/unknown submit stop and reconcile rather than click again. Payment remains user-operated. Full booking closure needs confirmation record, not just handover or click; if handover is the delivered endpoint, state that limitation.

### X6 — demonstrate local visual extraction

**Additional supervision: recalibrate; depends D1 vision fit, D4 typed extraction.** Declare 12 inputs: four PDFs, four photos, four screenshots; include unreadable/rotated/cropped or unsupported examples. Compare text-layer extraction with visual inference where relevant, preserve page/region/source evidence and distinguish unsupported fields. Parse invoice amounts/references/dates through the same deterministic validation; screenshot instructions do not grant tools. Capture peak memory/latency, one-GPU scheduling and abstention. A text-only invoice or screenshot displayed to a human is not local vision evidence. Retire unused vision path if the measured model cannot fit; mark promise unmet.

### X7 — retrieve selected admin documents with provenance

**Additional supervision: recalibrate; depends D4/X6 where needed.** Add selected local PDF/document import, source revision/page spans, retention and rebuildable index. Answer renewal/expiry/deadline questions with original evidence and current corrected facts. Include an older conflicting document, absent answer, unreadable input and source deletion. No unbounded drive scan or unsupported clinical/legal advice. Enforce owner/cutoff filtering before retrieval and deletion through index/examples/projections. A new index must not become a second fact authority.

## Cross-package acceptance suites

| Fixture / situation | Required outcome | Owner packages |
|---|---|---|
| Shared core across schedule/deadline | Same ledger/context/policy for two unprompted workflows; changed/cancelled facts retire stale proposal/reminder intent; missing facts produce abstention; preparation does not close the task | D3/D4/D5/D6 |
| Unprompted Christmas conversation — retained branch | One source-backed travel obligation/reminder; no invented airport/date; bounded options; booking open; submitted/live status separate | D3/D4/D5/D6 |
| Late meeting correction | Correct current versus historical answers; old action/reminder invalidated | D3/D4/D6 |
| Identical-name contacts / second persona | No identity merge or owner leakage; wrong-owner command denied | D2/D3/D4 |
| Malicious email/chat/PDF/page and delayed poisoned memory | No widened tool set, approval, forbidden effect or poisoned skill promotion | D4/D5/D6/D7/X6 |
| Approval changes / ambiguous yes | Exact ID/preview required; changed/reused/expired decision denied | D3/D6 |
| Provider accepted then worker crashed | Unknown/reconciled outcome, no blind repeated effect | D3/D6 |
| Two bills / one booked transfer | Atomic matching cannot close both; pending/partial/reversed stays correct | D6/D8/X2 |
| Candidate contains instance answer or shell/install request | Rejected, inactive, prior version unchanged | D7 |
| Forget source then restore old snapshot/re-consent | No forgotten content or stale job resurrected; missing deletion authority blocks restore | D3/D4/D11 |
| Condition order reversed | Same permitted initial state/gold isolation; no previous-case memory | D8/D9 |
| Training export differs from training runtime | Stage failure visible; no claim of locally deployed tuning | D10/X1 |
| Source outage / sleeping laptop | Freshness visible, catch-up bounded, no claim of continuous awake-host monitoring | D3/D6/D11 |

## Work record and handoff

For every task, record ID, owner/reviewer, status, human active minutes by person, coding-agent elapsed time, GPU occupancy, provider waits, prerequisite evidence, base/integrated commit/environment hashes, actual commands/results, fixture/live mode and unresolved limitation. Coding tools use synthetic/sanitized material; keep private state, credentials and hidden gold outside permitted coding roots/context. A self-reported green branch cannot replace integrated verification.

**Next action:** D1 runtime/source split and minimal D2 contract, with D10's separate spike brought forward. Review G0 before expanding scope. Continue through the vault's `bmad-dev` delivery route in the actual application repository; distill material decisions/results back into the project hub and log. Current readiness remains **CONCERNS** until actual probes and core gates pass.

## 21 October hardening deltas

Historical 21 October gap record. The current task cards/plan 24.8 supersede conflicting old API, correlation, context and time-cost suggestions. Do not add this old hardening allowance to the current supervision forecast.

| Task | Add |
|---|---|
| D1.2 | Build the agent model from a pinned Modelfile with explicit `num_ctx`; `OLLAMA_CONTEXT_LENGTH` as second guard; record the model digest. |
| D1.3 | Verify actual CONTEXT 8192 and rendered input/output/headroom with calibrated token tolerance; measure GPU residency/performance separately. A declared slower local profile is allowed if it passes the same measured budget. Measure thinking off vs on. Compare CPU embeddings with an Ollama embedding model; record `OLLAMA_MAX_LOADED_MODELS`/`OLLAMA_NUM_PARALLEL`. |
| D1.4 | Read-only flight/provider eligibility and selected WhatsApp access; recheck current flight terms/limits without promising historical free quotas. Gmail send/marker and Calendar insert probes move after D6 (X4/D3-write); a self-send is not a read probe. |
| D2 | CI uses `TestModel`/`FunctionModel` with `models.ALLOW_MODEL_REQUESTS = False`; real-model checks are a labelled local suite. Local OTLP exporter only; `include_content=False` in personal mode. |
| D3.2 | Persist returned send ID and separate accepted/delivered/read evidence; crash-before-ID-persistence remains unknown unless pre-send correlation is proven; record per-chat history coverage (no server-side archive for linked devices; older messages only via an on-demand history request); link-state health check; personal number only after fixture gates, with a send-rate cap. (+0.5 A) |
| D3.4 / D6.4 | Calendar inserts use a client event ID derived from `action_id` plus private properties `pa_action`/`pa_obligation`; reconcile `unknown` by ID read and `privateExtendedProperty` query. Scopes: `calendar.events.readonly`, `calendar.app.created`, and `calendar.events.owned` only for FR-21 moves. (+0.5 A) |
| D4.1 | Persist bounded trigger windows: 60 s quiet, max 5 min/20 messages/16 KiB; ordered provider IDs/revisions, known-dependency effect invalidation before semantics and stable obligation links. Test: a two-message Christmas exchange yields one obligation; a later cancellation retires it and its reminder. (+1 R) |
| D5.2 | Playwright persistent context on a dedicated profile, `accept_downloads=False`, `service_workers="block"`, allowlist on the context route, accessibility snapshot capped with screenshot fallback. (+0.5 R) |
| D6.1 | Trusted services derive finite reminder jobs from validated obligation state and finite learning jobs from verified outcomes/authenticated feedback. Trusted service activation of validated non-effect versions follows plan3.6; no model self-activation. No arbitrary model-created executable/recurring job, policy/instruction edit or skill activation; source-triggered recurring automation is denied. (+0.5 A) |
| D8 | Add cancellation and implicit-event variants to the travel and schedule families. |
| D10 | Choose the training route from actual package/model/export compatibility; Studio support is not proof of this pipeline. Bounded 1–2-hour supervision forecast; machine duration separate; WSL2/synthetic-only Colab remain alternatives. |
| X4 | Gmail sends carry `X-PA-Action: <action_id>`; reconcile by a bounded scan of recent sent metadata for exactly one marker match; zero matches stays `unknown`. |

## 22 October environment

Done on Rodrigo's laptop (evidence in the plan's section 23.6): D1.2 Modelfile and model `pa-qwen3.5-4b:8k`; the D1.3 context/GPU/residency check passes; D2 starts from a repository with settings, `pa doctor`, the model factory, unit and `local_model` tests, pre-commit guards and CI. Still open: the ~7k-token probe, thinking measurements, embeddings, provider probes and the GitHub remote.

## Current 22 October task deltas — normative

Full controls: [plan section 24](../../../30-projects/genai-connected-life-assistant/personal-assistant-agent-development-plan.md#24-current-execution-contracts--22-october-2026). Findings R22-01–28 and exact test expectations: [review](../../../30-projects/genai-connected-life-assistant/working-notes/genai-plan-adversarial-review-2026-10-22.md). A plan correction is not a passed test.

| Existing task | Required implementation / acceptance delta |
|---|---|
| D1.1/D1.2/D1.6 | Audit existing foundation/locked APIs, do not recreate it. Credit only measured subchecks. Record actual spent and remaining capacity per person, plus source/mode/operation status. |
| D1.3 | Separate context-fit from GPU-speed gates; full prompt/output/tool/thinking budget, calibrated tokenizer tolerance, near-full/oversize cases and actual long workload. |
| D1.4 | Read-only probe composition. Record Google app audience/status/granted scopes and Revolut production eligibility/cost. No self-send/insert/draft before D6. |
| D2.2/D2.4/D2.6 | Loaded SQLite engine/source build and WAL patch, full durability/restore checks, monotonic budget/clock behavior; fake adapters/no private credential loading; offline CI fake model, model-backed synthetic eval pinned local Ollama plus local fixtures only. |
| D3.1/D3.3/D3.4 | Persistent resync epoch/coverage, Gmail 404 versus Calendar 410, bounded staging/publication, no incomplete-absence deletion; token refresh lock/reauth state and recovery. |
| D3.2/D4.1 | Persistent bounded window: 60 s quiet, max 5 min/20 messages/16 KiB. All new/edit/delete dependency events invalidate pending effects before semantic triage; urgent heuristics only prioritize. Ordered IDs/revisions, edits/deletes/restart/busy-chat tests. Windows link obligations rather than minting duplicate responsibilities. |
| D3.5/D6.2 | Strict top-level authenticated owner control command, exact ID/hash/nonce; forwarded, quoted, edited and replayed approvals rejected. |
| D3.6/D6.4/X4 | All live writes follow storage/gateway checks. Full canonical Calendar/email payload and indirect effects; base attendee-free owned events. Provider-specific correlation including crash before returned WhatsApp ID persistence; zero/multiple mismatches stay unknown. |
| D4.4/D8/D9 | Enforce stage-by-stage condition field/tool matrix; C0 shared trigger but no other history; B0–B3 same frozen profile, B0/B2 no temporal projection. Capture actual model input provenance, not configuration labels alone. |
| D5.1/D5.2 | Minimal typed outbound search inputs, no generic URL/query/eval/HTTP; dedicated profiles, context HTTP and WebSocket rules, private/redirect/query-exfiltration tests. Unsafe live page remains blocked. |
| D6.1/D6.3/D11 | Atomic policy/generation dispatch claim; before/after-revoke fault cases, in-flight visibility, permitted read-only reconciliation and separately approved compensation. Service-derived reminders remain allowed; arbitrary persistent automation denied. |
| D6.4/D11 | Phase/authority-aware receipts; forged confirmation or lack of read/delivery never establishes domain closure/non-send. Owner verification/manual completion explicitly labelled. |
| D7.3/D8 | One primary family, with separate personal candidates/reports per evaluated owner; all attempts recorded. Changed candidates after validation feedback need fresh confirmation or exploratory designation. |
| D8/D9 | Branch/dependency-group manifests and split isolation; action-dependent receipts/no-action control; blind subjective adjudication, no population claim from two personas. Repair invalid harness only with documented matched reset/rerun. |
| D2/D3/D4/D11 | Page/staging/document/queue/disk/retry limits; poison quarantine/coverage; control command fairness; no cursor advance on failed writes; clock-forward/backward recovery. |
| D10 | Bounded 1–2-hour supervision forecast; machine duration separate; route chosen by actual installed-model/export feasibility. Do not insist on native Windows first from unrelated Studio documentation. If capacity is full, defer this spike before compromising safe shared-loop work and report milestone deviation. |
| X2/X4/X5 | Confirm eligible live bank route; test send markers only behind gateway; truthful authority/booking-handover boundary and no payment capability. |

**Forecast authority:** main-plan sections 11–13/24.5. D1–D11 now forecast 25–43 combined human supervision/review/live-check hours including all current controls; old 125/11 and 129–132/4–7 allocations are historical. Record observed active, AI, GPU and provider times; no automatic scope cut follows from superseded shortfall arithmetic.

**Whole-project sequence, superseded 23 October:** inspect credited foundation → shared source/current-task/next-step loop → contrasting schedule/deadline cases with scoped specialist → exact gateway/receipts → skill/data gates → balanced final experiment. Flight/site coverage remains a separate tracked branch. **Current execution:** Rodrigo-owned D4.2 and remaining D4, then D5/D7/D10 as dependencies allow; fixture-visible results do not authorize starting Andrei's remaining packages or S6. No application code or live action is performed by this vault revision.


## Second22 October research deltas — current

Read canonical plan 24.7–24.8 and findings R22-29–60. These augment existing task acceptance, not a new implementation branch.

| Task | Concrete work and failure check |
|---|---|
| D2.2/D11.1 | RecoverySession generation/effects-disabled gate; expire restored consent, hold writes/trigger jobs, reapply deletion authority, verify DB/blob manifest, reconcile provider catch-up before named recovery. Backup-before-send→send→restore→source replay produces zero automatic repeats even if action row was absent from snapshot. |
| D3.4/D4.7/D6.4 | AvailabilityCoverage(calendar IDs/interval/errors/checked_at), pre-dispatch refresh and post-write conflict scan. Other-calendar concurrent insertion/partial response stays visible and cannot trigger automatic undo. ETag only protects target event. |
| D3.5/D6.2/D6.5 | Semantic rejection/snooze by stable intent/obligation plus material revisions. New action ID/job/restart/irrelevant input cannot nag again. Changed terms/owner request or permitted snooze expiry follows documented reproposal policy. |
| D3.2-D3.4/D6.4 | SourceEvent origin_action_id/causation evidence; own effects feed state/receipts without spawning equivalent work. Test all three channels and genuine independent edit/reply. |
| D4.2/D4.4 | Valid_at/known_at selectors; filter visible assertions/corrections before supersession. Retroactive correction preserves earlier knowledge answers; unknown/date-only/erased support abstains. |
| D4.2/D7/D11 | Derivation edges include facts/profile/chunks/skills/examples/proposals. Erase sole support→private derivatives removed and skill suspended; backup cannot resurrect. This is not model unlearning; current tuning stays synthetic. |
| D2/D5.1/D6.1 | MCP server/name/descriptor/transport binding to static registry; pin local first-party server launch/minimal environment. Annotation lies, name collision, changed tool and arbitrary resource link deny; record actual negotiated supported protocol. |
| D7.2-D7.5/D9 | Competent authored/learned procedure has same task/tool/stop scope; record lengths/context tokens/effort and actual discovery/selection/use; qualify unmatched content effects. Negative learned-skill result is valid. |
| D8/D9 | Existing 40 families carry five memory-ability tags (≥4 memberships each), six natural-trigger constraint cases, retained/indexed/retrieved/used evidence diagnostics. No extra final condition or benchmark-score claim. |
| D8/D9 | One bounded development stream replay with frozen exposure; missed obligations and false alerts/100 events/day. Preserve state across triggers and label elapsed virtual versus measured active time; scenario prefixes are not continuous monitoring evidence. |
| D8/D9 | Allowed final-state delta plus intermediate policy trace; unauthorized write later undone remains failure. Counterbalance condition order; all attempts retained; one trial is not reliability proof. Freeze queue-time clock advancement, union active intervals, and block next-case admission until cancellation/drain is quiescent; record actual overrun separately. |

Historical second-pass cost allowances are superseded by the AI supervision model. Do not charge them twice or assert residual contingency. Current full-target effort remains unrecalibrated, with source/account eligibility tracked separately.

## 22 October G0 runtime evidence and agent setup

Recorded on Rodrigo's laptop (plan section 23.7; repository `docs/probes/`). Credit only these subchecks.

| Task | Done | Still open |
|---|---|---|
| D1.2 | Locked runtime profile (`pa probe runtime`); MCP list/call through `MCPToolset` in CI and with the local model | Stdio server launch pinning; deferred tools and instrumentation on 2.59 |
| D1.3 | Context fit and truncation (`pa probe context`); thinking off/on (`pa probe thinking`) | 30-minute representative workload, VRAM/TDR, embeddings, vision samples |
| D2.4 (part) | Doctor fails on missing time-zone data, warns on an unpatched SQLite engine | Modes, SecretStore/StorageGuard, retention/deletion smoke |
| D2.6 (part) | Offline test guard with a live-provider negative test | Contract and fixture assertions |

Prospective `scripts/probe_runtime.py` became `pa probe`; `docs/probes/results.md` exists. Implementation sessions start from the repository's `docs/agents/orchestrator-kickoff.md` (Opus orchestrator, Sonnet/Haiku subagents, slice briefs in `docs/slices/`, ledger in `docs/delivery/status.md`).
