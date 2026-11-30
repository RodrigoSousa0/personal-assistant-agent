---
type: project-brief
description: "GenAI AI-built delivery plan: proactive local assistant, precise safety contracts, supervised timeline, source gates and reproducible evaluation."
area: [ai-and-ml, programming-and-software-engineering]
status: proposal
tags: [llm, architecture, python, evaluation]
aliases: [Personal Assistant Agent development plan, GenAI project dev plan]
keywords: [personal-assistant, proactive-agent, hermes, temporal-memory, learned-skills, ollama, development-plan]
courses: ["[[generative-ai-2026-2027]]"]
projects: ["[[genai-connected-life-assistant]]"]
related: ["[[genai-connected-life-assistant-prd]]", "[[genai-connected-life-assistant-architecture]]", "[[personal-assistant-hermes-source-review-2026-10-16]]", "[[genai-assistant-research-and-evaluation-2026-10-14]]", "[[laptop-gpu-tdr-2026-10]]"]
confidence: medium
created: 2026-10-16
last_verified: 2026-11-03
updated: 2026-11-03
---

# Personal Assistant Agent — complete development plan

**Revision: 26 October 2026 (model and RAG research).** Audience: Rodrigo and Andrei implementing and defending the Generative AI course project. This plan covers the proactive assistant concept; BigBrain's semantic-search pilot is separate. The foundation and local-model measurements recorded in section 23.6 now exist; connected workflows, successful training and final experimental results are not established. The 23 October replan changes delivery priorities and evaluation design; the 25 October continuations add bounded context-quality contracts in 24.9–24.10 and the model-selection/role/training contract in 24.11, with application evidence recorded separately. `last_verified` means document/documentation review, not a runtime certificate. **The 23 October capability sequence and dataset allocation below supersede earlier travel-first instructions. Section 24 and the linked 22 October audit retain authority for technical, safety and experimental controls.**

**Build a local assistant that notices relevant changes, maintains current personal context, prepares useful next steps, uses permitted tools and follows responsibilities through to evidenced outcomes.** The same core should handle a changed meeting, a course deadline, an invoice or a travel discussion. A user can also ask questions, correct memory and direct work through chat.

**Scope clarification, confirmed by Rodrigo 23 October:** flight searches were only an example use case. This revision therefore organizes delivery around reusable capabilities, makes schedule-change and study/admin-deadline cases the proposed main demonstration, retains bills and travel as contrasting coverage, and balances the final dataset across all four. These are engineering choices made for the requested replan, not a new user-confirmed list of exclusive use cases. They add no integrations and waive no submitted requirement. See [[genai-connected-life-assistant#Scope clarification — confirmed 23 October 2026]].

**Implementation model confirmed by Rodrigo, 22 October:** Claude Code with **Opus 5.5** and Codex with **GPT 6.1 Sol** perform the development; Rodrigo supervises, reviews and runs owner-dependent checks. Andrei retains the proposed domain accountability below. These are user-selected development tools, not the assistant’s operational model. Initial bounded-build forecast: **25–43 combined human hours** for supervision, review, fixture/gold checking, live checks and delivery, including the current hardening requirements. AI execution, local-model/training time and provider waits are separate. This is a provisional task-based estimate, not measured productivity or a guarantee. The original 136-hour availability assumption and 129–132-hour development estimate are historical; neither is the current effort forecast.

**Planning status:** proposed plan with a recorded foundation, not an implemented assistant. Credit section 23.6 and the hub's 22 October implementation-session record only for their evidenced subchecks; inspect existing code before assigning remaining work. Target the first shared source→obligation→notice loop **26–29 October**, then two contrasting integrated workflows before the 14 November demo freeze. These are provisional targets, not observed progress. A fixture or local fallback does not satisfy a promised live integration. The **25–43-hour bounded forecast is carried forward provisionally**, pending calibration of the revised slices; full-target effort is not yet recalibrated and no savings are assumed.

## 1. Read this bundle in this order

| Artifact                                                                                                                                                        | Purpose                                                                                                                                          |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| [[genai-connected-life-assistant-prd]]                                                                                                                          | Complete target: stable functional/nonfunctional requirements and acceptance outcomes                                                            |
| This plan                                                                                                                                                       | Build order, ownership, scope, budget, interfaces, examples, verification and delivery                                                           |
| [[genai-connected-life-assistant-architecture]]                                                                                                                 | Invariants that independently built modules must share                                                                                           |
| [[personal-assistant-upstream-reuse-2026-10-23]]                                                                                                                | Current Hermes/Odysseus source pins, actual R1 adaptations, reuse boundaries, licenses and verification                                           |
| [[personal-assistant-hermes-source-review-2026-10-16]]                                                                                                          | Earlier Hermes snapshot findings; current source/adaptation facts use the 23 October reuse review                                                |
| [Detailed execution backlog — 19 October](../../_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md)                  | Numbered subtasks, dependencies, interfaces, checks, review focus and completion evidence for D1–D11 and full-target extensions                  |
| [Earlier task cards — 16 October](../../_bmad-output/planning-artifacts/personal-assistant-expanded-2026-10-16/implementation-backlog.md)                       | Historical planning baseline; use this revision if sequencing or scope differs                                                                   |
| [Capacity and evaluation contract - 19 October](../../_bmad-output/planning-artifacts/personal-assistant-replan-2026-10-19/capacity-and-evaluation-contract.md) | Current supervision/machine-time model, exact live-demo checklist, C0 versus full comparison, month-long histories and phase-specific completion |
| [Full feasibility report](../../output/research/personal-assistant-feasibility-2026-10-16.md)                                                                   | Wider primary-source comparison and external integration risks                                                                                   |

The code paths below are **prospective paths inside the future assistant repository**, not claims that files already exist. Keep the vault as knowledge/planning; do not turn BigBrain itself into the application's private data store. The actual code-repository location is an implementation setup choice: since 22 October it is `C:\Users\rodri\source\howest\26-27\genai\personal-assistant-agent` (local Git, no remote yet; see [[#23.6. Development environment — 22 October 2026]]).

**Evidence labels:** I = user/course/project input; S = inspected source; D = current primary documentation; R = proposed design/estimate; U = untested runtime/account behavior. External S/D/paper claims carry [ext, 2026]. Architecture choices and numeric acceptance budgets are R unless attributed otherwise.

### 1.1. Fast navigation

- **Start implementation:** sections 10, 12 and 13, then the numbered execution backlog. The first useful outcome is an incoming fixture producing a task and reminder, followed by the same path on the selected live source.
- **Check scope:** sections 2 and 4, the complete FR/NFR coverage ledger in section 18, and the proposal milestone reconciliation in section 13.
- **Build compatible modules:** sections 3.3–3.5/5–9 and architecture invariants AD-1–AD-21. Define shared records once; do not independently reinterpret the action or obligation states. Reuse inspected compatible mechanisms before writing another infrastructure layer.
- **Run the research:** section 15 and D8/D9 task cards. Development diagnostics, promotion validation and held-out evaluation are distinct datasets and stages.
- **Choose or improve the operational model:** section 24.11 and [[personal-assistant-model-research-2026-10-25]]; retain measured 4B inference until a bounded comparison passes, and choose the training route before assuming QLoRA compatibility.
- **Improve RAG:** section 24.12 and [[personal-assistant-rag-research-2026-10-26]] separate discovery, sufficient admitted evidence and complete supported answers; optional vectors/reranking depend on the observed failure stage.
- **Decide what to cut or fund:** sections 19 and 20. The bounded baseline is a recommendation; unimplemented proposal commitments stay visible.
- **21 Oct hardening:** section 23 — earlier findings and environment evidence.
- **Start an implementation session:** the repository's `docs/agents/orchestrator-kickoff.md` (one Claude Code Opus orchestrator with Sonnet/Haiku subagents) and [[#23.7. G0 runtime probes and implementation setup — 22 October 2026]].
- **Current execution controls:** section 24 and [[genai-plan-adversarial-review-2026-10-22]] — corrected assumptions, exact checks, capacity and unresolved gates.

### 1.2. Source precedence and current concept

| Input                                                                                                            | Authority for this revision                                                                                                                |
| ---------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Rodrigo's **23 October scope clarification** and this revision                                                 | Flight search is an example; shared assistant capabilities determine build order, demonstrations and balanced evaluation                  |
| Project hub, **Synthetic triage milestone — 2026-10-23**                                                        | Latest recorded D4.1/D4.6 synthetic credits and Rodrigo-only execution boundary; inspect application ledger before new implementation      |
| Project hub, **Final proposal simplified — 2026-10-16**                                                          | Confirmed proactive behavior, illustrative Christmas-travel scenario, ownership and permission to use AI tools                             |
| [Submitted proposal source](../../output/proposals/personal-assistant-agent-proposal-final.html), sections 01–05 | Current submitted concept and promised techniques/milestones; not evidence they work                                                       |
| Project hub, **Proposal resubmitted — 2026-10-16**                                                               | Attempt 2 was submitted by Rodrigo on 16 October; teacher acceptance remains unknown                                                       |
| PRD FR-1–FR-32 and NFR-1–NFR-8                                                                                   | Stable full-target requirement IDs and observable acceptance outcomes                                                                      |
| Architecture AD-1–AD-21                                                                                          | Shared invariants, including selective upstream reuse; verified subchecks do not certify the whole architecture                            |
| 22 October review: section 24 and architecture H-1–H-17                                                          | Current provider, scheduling, egress, capacity and evaluation corrections override conflicting earlier deltas                              |
| 16 October plan, backlog and source research                                                                     | Retained design evidence; this revision owns sequencing, scope accounting and task detail                                                  |
| September concept and earlier hub sections                                                                       | Historical context only where they conflict with the current proposal; no return to a one-calendar/one-notes MVP or hosted operational LLM |

The current assistant has four cooperating systems: **context database, reusable skills, governed actions and learning**. Continuous selected-source monitoring feeds all four. Chat supports owner questions, corrections and decisions; it is not a prerequisite for noticing an incoming obligation. First prove the shared loop, then reuse it across contrasting workflows. A flight-data provider is a dependency of flight research, not of memory, reminders, schedule repair or the assistant's main progress gates.

**User-confirmed boundaries:** local operational inference; own Gmail; personal WhatsApp as both selected context and owner channel; browser-only Leho; read-only bank access; consequential actions approved; payments never executed. Rodrigo owns the harder AI work. The exact runtime versions, lower-cost scope recommendation and provisional automation defaults remain proposed engineering decisions.

**Success has three separate meanings:** (1) a workflow works with recorded evidence; (2) the controlled experiment is valid and reproducible, including a negative result; (3) every full-target commitment is delivered. A good demo or valid experiment cannot substitute for the third. Teacher approval is a separate unresolved project decision.

### 1.3. Concept changes translated into development obligations

| Earlier assumption / concept change | Current observable requirement | Main implementation consequence |
|---|---|---|
| Email/calendar assistant judged too simple | Original depth is proactive cross-source reasoning, temporal corrections and validated procedural reuse | D4/D5/D7 must be visible in the demonstration/research; connector count alone is not the contribution |
| Assistant waits for chat | A permitted incoming source event can start useful preparation without an assistant request | D3 intake, deterministic change gate, D4 triage and D6 evidenced next-step/notice test |
| Memory is a history summary | Evidence-backed facts retain effective and observation time, relations, correction and retraction | D4 SQL-backed temporal/graph relations plus bounded source retrieval; no separate graph service required by the concept |
| Skills are manually authored prompts | A verified development trace can yield a parameterized candidate tested on unseen variants | D7 immutable candidate/report, exact activation and rollback; fixed procedure remains a separate baseline |
| Browser is an unrestricted tool | Named search/Leho/form workflows respect origin, session and permission boundaries | D5 read path first; X3/X5 add durable Leho and approved handover |
| Feedback simply updates the model | Facts, preferences, procedures, permissions and training examples have different mutation paths | D4 corrections, D7 procedures and D10/X1 model adaptation stay separate |
| All runtime reasoning can use a hosted model | Operational inference remains local and measured on the laptop | D1 model/context/VRAM gate; separate synthetic-only training fallback if selected |
| Narrower recommendations replace promises | Each submitted source/technique retains an acceptance status and named remaining work | Section 18 full coverage; section 19 funding/explicit scope trades |
| Broad no-memory comparison equals B0-B3 | B0 already has historical retrieval; C0 is needed for the submitted contrast | Section 15 five-condition protocol and measured human-effort gate |
| Human implementation allocations determine delivery speed | Two AI coding tools implement bounded slices under human supervision | Sections 11–13 separate review effort, AI execution, machine runs and provider waits; calibrate after two slices |
| A compelling example becomes the product | The same responsibility loop works across contrasting supported contexts | D4/D5/D6 share contracts; section 13 gates capabilities; D8 allocates equal final coverage to four workflows |

### 1.4. Capability spine and bounded breadth

Build each capability once in shared services; examples supply different evidence and tools, not separate assistant engines.

| Capability | Observable acceptance | Owning packages |
|---|---|---|
| Notice and interpret | Incoming change starts useful work without a request; irrelevant/tentative information does not become an unsupported commitment | D3/D4/D8 |
| Remember and update | Source-linked facts/preferences survive restart; corrections invalidate stale proposals across supported workflows | D2/D4 |
| Prepare and coordinate | Combine obligation, relevant context and current constraints into a bounded next-step proposal or an explicit missing-fact/blocked state | D4/D5 |
| Use tools and obtain consent | Same registry/gateway handles every domain; selected automatic reads/owner notices and exact consequential-action approval remain distinct | D5/D6 |
| Follow through and recover | Reminders, revisions, receipts and restart recovery preserve responsibility; preparation is not completion | D4/D6/D11 |
| Reuse and evaluate | One independently validated experience-derived procedure is tested only where its frozen preconditions apply; outcomes are reported across workflows | D7/D8/D9 |

**Bound the implementation by capabilities and access, not by a single domain.** Use existing selected-source contracts and a few typed workflows. New live bank, Leho, booking or vision coverage retains its existing gate/extension status. Generic personal-assistant intent does not imply arbitrary websites, unrestricted tools or reliable handling of every daily-life task.

**Immediate ownership boundary:** Rodrigo's current instruction is “Focus only on my part for now.” Continue D4.2 identity/temporal facts and remaining D4 context/corrections/bounded repair, then his D5/D7/D10 work as dependencies permit. Existing D4.1/D4.6 synthetic credits are recorded in the hub; do not repeat them. The full-project gates below do not authorize starting Andrei's remaining D3/D6/D8/D9 packages or combined S6 delivery/effects. Until those dependencies resume, show fixture-visible proposals/status/reminder intent; do not claim an owner notice was delivered or a Calendar change applied. Verify the current application's ledger before choosing the next slice.

## 2. Fixed inputs and boundaries

- **I:** Rodrigo Sousa owns the harder AI work: triage, temporal memory/RAG, orchestration, learned procedures, bounded browser agent and tuning. Andrei-Rareş Dobrescu owns connectors, invoices/bills, owner notifications/approvals, fixtures and evaluation. Both integrate, review and explain the whole system.
- **I:** operational model inference stays local through Ollama; recorded hardware is an RTX 4070 Laptop with 8 GB VRAM and 32 GB RAM. **R:** retain Python/Pydantic AI/SQLite as the proposed implementation direction, pending clean installation and measured fit. GPU stability remains a gate, informed by [[laptop-gpu-tdr-2026-10]].
- **I:** own Gmail, Google Calendar, two-way selected personal WhatsApp, browser-only Leho, Revolut read-only, selected documents/photos and web tasks. Do not substitute a separate assistant inbox or Leho API.
- **I:** automatic selected reads, internal tracking, drafts and reminders; approval for sending as the user, calendar writes, bookings and form submission; **no payment execution**. Preparing details or handing over a checkout does not authorize payment.
- **I:** 17 November intermediate defence; prototype and approximately three-page report due 6 December 23:59, Europe/Brussels. Dates are grounded in the course record; this task did not freshly log into Leho.
- **R:** keep the runtime single-user for the live demonstration, while owner/persona isolation is enforced in data and tests. No public multi-user product, marketplace, unrestricted shell agent, clinical claims or autonomous self-modifying executable code.

## 3. Reuse reviewed Hermes and Odysseus mechanisms

**Current 23 October source review:** [[personal-assistant-upstream-reuse-2026-10-23]] inspects Hermes **bf0203a794a07aac3ff764972ab9087baa4e4f4e** and Odysseus **01566b158e627748f70ac402571f2f78241fb6f9**. Rodrigo explicitly authorized useful source copying from both and, after the license discussion, permitted Odysseus copying for this non-distributed project. Full license/provenance records accompany adapted code. R1 is integrated at `545bde8`; final main checks passed 642 offline tests/one platform skip, with four local-model tests deselected and clean lint/format/types. The linked review states exact scope and remaining integration work. The earlier Hermes **e6899c...** review remains historical input. Neither upstream harness was launched. [ext, 2026]

### 3.1. Concrete build-versus-reuse ledger

| Component | Reuse decision / status | Remaining project-owned work |
|---|---|---|
| Context reserve/window arithmetic | Odysseus selected source adapted in `pa/agents/context_budget.py`; triage admission and output reserve share the explicit 8192/6144/1024/1024 profile | Full planner request accounting/tool-schema/selected-skill admission and actual profile verification; no auto-budget enlargement |
| Progressive skill summaries/load dedup | Hermes selected source adapted in `pa/skills/context.py`; bounded immutable owner pins, explicit post-admission acknowledgement, context ID/generation and reset | D7 active registry/snapshot and D5 model-tool integration; candidate validation, activation/rollback and measured usefulness remain unpassed |
| Curated profile and evidence recall | Adapt bounded snapshots and anchored original-evidence retrieval patterns | D4 own bitemporal/source/owner/retention contracts; no second file store or unrestricted upstream search API |
| Change gates, durable jobs, episode limits | Keep existing tested application services; source patterns are review references | Finish only evidenced missing seams; do not replace the credited foundation or recreate jobs/queues |
| Full harnesses, installers, auto skill setup | Not required dependencies for the selected components | Any future proposal to import a runtime/installer must demonstrate measured fit and preserve the same policy/model/ownership contracts |

Each new implementation brief records **source pin → chosen code/pattern → dependency/license cost → local contract → local acceptance**. Prefer selective adaptation to writing equivalent infrastructure from scratch, but do not copy generic temporal/action/learning semantics over the project-specific invariants. Track copy/adapt/inspire/own separately and recalibrate effort from actual slices; no blanket productivity multiplier or claimed saving follows from reuse.

### 3.2. Earlier inspected patterns retained where useful

| Pattern from source | Adopt/adapt in this project | Deliberate difference |
|---|---|---|
| Small profile/core-memory snapshot | Freeze a compact profile for one bounded run | Changing obligations/calendar stay structured and revision-checked |
| Skill metadata before full body | List summaries, then load one relevant active version | Pure reads; no installation, shell interpolation or hidden dependency setup |
| Original session evidence search | Return source IDs, spans and bounded windows | Every retrieval route has a total token/byte budget and owner filter |
| Hash-based monitor change gate | Unchanged source content stops before model invocation | Provider revision/event IDs remain the source of truth |
| Heartbeat coalescing | One pending due-check per owner/occurrence | One SQLite queue and GPU worker, rather than importing Hermes's worker architecture |
| Durable delivery/unknown state | Persist dispatch intent and reconcile uncertainty | One explicit action policy; never assume all Hermes delivery paths are exactly-once |
| Staged writes and revision pinning | Bind approval to exact object/content revisions | Mandatory audit, owner authorization and activation transaction |
| Skill provenance/version records | Retain parent version, trace, validator and rollback | Reuse telemetry never counts as verified improvement |

**Why retain the compact runtime?** Hermes's current detected-Ollama/tool guard still expects at least **64,000 tokens**, while this application has measured a much narrower8k profile. Odysseus's large loop adds provider/UI/domain policies and an optional non-finite round mode; its small-window defaults are not our measurements. Selected helpers can be adapted without importing those loops. Keep the existing compact Pydantic AI application, one canonical state/policy path and explicit per-component acceptance. [Hermes guard](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/agent/conversation_loop.py#L422-L449), [Odysseus loop](https://github.com/odysseus-dev/odysseus/blob/01566b158e627748f70ac402571f2f78241fb6f9/src/agent_loop.py#L25731-L25745). [ext, 2026]

The inspected memory/skill paths also have optional or best-effort guards/audits. Our action authorization and skill activation must fail closed if their required validator/audit store is unavailable. Do not describe this as a general security verdict on Hermes; it is an adaptation to different project requirements.

### 3.3. Context database, linked wiki and skill library

**25 October continuation:** section 24.9 turns the graph/token research into bounded retrieval acceptance and a small relationship contract. Keep SQLite authoritative; larger graph/embedding adoption still requires development evidence. [[knowledge-graphs-bigbrain-review-2026-10-summary]] separates source research from local implementation results.

**26 October RAG refinement:** section 24.12 adds source-window/support completeness, scope-safe ranking statistics, encoder/index compatibility and stage-level evaluation. Preserve current canonical services, public excerpt limits and the experiment boundary; no new vector service/model or measured retrieval improvement is implied.

**23 October research recommendation:** [[assistant-context-memory-and-skills-research-2026-10-summary]] compares current primary sources for Graphiti/Zep, Mem0, Letta/MemGPT, OpenViking, qmd, LLM wikis and Agent Skills. Keep the existing SQLite authority and R1 seams. Borrow temporal lineage, layered discovery and compilation patterns; no additional graph/vector service, hosted memory platform, automatic curator or skill marketplace is a prerequisite. Framework installation/compatibility, retrieval gains and development savings remain unverified. [ext, 2026]

| Layer | Contract and first delivery |
|---|---|
| Evidence and canonical context | Source revisions/tombstones, confirmed identity handles, valid/known-time assertions and typed relation edges; obligations/receipts keep their own services. Similarity proposes an identity/fact link, never confirms it. |
| Derived retrieval | Exact owned IDs first, then prefiltered FTS and bounded original-span hydration. Start with at most one relation hop; freeze row/fanout/excerpt limits in D4.4. Optional embeddings must recover named development misses within measured resources before adoption. |
| Linked knowledge wiki | Derived Markdown with stable page ID, description, evidence/fact revisions, links, cutoff, hash and retention generation. D4.5 first publishes deterministic projections. D5 may produce a bounded cited synthesis draft after core preparation passes; semantic acceptance requires review, not citation syntax alone. |
| Procedure library | User-tailored authored procedures and one studied family with separate personal learned versions (3.6); strict offline SKILL.md import/export subset, immutable body/resource manifest and trusted active pins feeding R1. Skills cannot grant capabilities, run scripts or activate themselves. |
| Working context | One condition-aware ContextBundle/admission budget; record candidate, selected and actually admitted IDs. Facts, original evidence, wiki synthesis and instructions retain distinct kinds/provenance. |

Raw content is immutable **while retained**, not exempt from forget. Every projection has transitive support references. A correction invalidates current dependents before refresh; erasure removes sole-supported derivatives and regenerates mixed-support pages from remaining evidence. Recheck retention generation before output/publication, including queued compilation. Markdown edits are expected-hash correction proposals; they never directly mutate dates, permissions or completion. BigBrain remains development knowledge, not an automatically connected private source.

**Retrieval baseline clarification:** build lexical retrieval first as an implementation increment. Before the pilot, D1.3/D4.4 choose and freeze one shared evidence retriever for B0–B3: bounded FTS, or FTS plus one measured embedding configuration. Record the actual method; call it hybrid only when vectors are actually used. Temporal augmentation remains the independent B1/B3 treatment. Restrict relation-derived fact context to those conditions; a baseline evidence hit must not acquire a hidden current-fact projection through a link. If a submitted vector-specific commitment is unmet, record that explicitly. No sixth final condition, new runtime model or extra dataset is implied.

### 3.4. Improve the copied loading patterns at their callers

- **D4:** adapt Hermes frozen small profile and anchored evidence reads; keep our typed canonical facts. Search results expose incomplete indexing/coverage and exact source spans. Per-message limits do not replace a total response/prompt limit.
- **D7.1:** R1's 60-character description can hide an applicability qualifier. Preserve separately bounded public preconditions, or prove the displayed compact text retains them; test a qualifier after character 60. Candidate/near-miss selection uses public observations, never hidden evaluator eligibility.
- **D7:** use content-addressed manifests and separate usage telemetry inspired by Hermes. Required activation pointer and audit commit atomically; optional upstream telemetry or a post-write scan is not the validator. A load, an admitted body, an execution and a verified success are different events.
- **Imports:** inspect exact pinned files/license/resources; quarantine collisions, unsupported executable content and malformed manifests. Body/resource loading is read-only by registered IDs, without arbitrary paths, directory crawling or dependency installation. If references are supported, pin all resource bytes in the validated package and charge each read to the same budget; otherwise reject those references explicitly.

These are concrete D4/D7 adaptation requirements. This research pass copied no additional application code; R1 remains the verified implementation credit. Future copying happens within its slice with provenance and acceptance, rather than creating unused infrastructure.

### 3.5. Sequence the work and keep the experiment stable

| Order / owner | Reviewable increment | Exit evidence |
|---|---|---|
| 1 — Rodrigo, D4.2 | Identity and effective/known-time assertions with source lineage | Late evidence, retroactive correction, retraction, then/now and same-name isolation checks |
| 2 — Rodrigo, D4.4a | Exact/FTS lookup and condition-aware context builder | Relevant original spans retrieved; filtering precedes top-k; index backfill/update/delete parity; bounded link cycles/fanout; entire rendered request fits R1 |
| 3 — Rodrigo, D4.4b/4.5 | Candidate→selection→admission traces, corrections and linked projection | Diagnose recall versus truncation; stale edit rejects; correction/forget removes invalid snippets/pages/output; deterministic rebuild |
| 4 — Rodrigo, D5/D4.7 | Two bounded preparation workflows; optional cited synthesis draft only after core pass | Legal sourced proposal or abstention, traceable specialist/MCP and explicit draft status; effects still wait for Andrei's packages |
| 5 — Rodrigo, D7.1/2 | Strict inactive import, active personal catalog/R1 wiring and owner-specific trace-derived versions of one family (3.6) | Behavioral tailoring, manifest/owner/hash checks, public applicability, rejected-admission retry and prune/reset; selection/near-miss diagnostics |
| 6 — assigned reviewers, D7.3–5 | Independent promotion, exact activation and rollback | Existing independent fixtures/review, paired verified outcomes and atomic audit; do not take over Andrei's work while it is paused |

Use development cases for a small retrieval comparison and selection diagnostics. Record evidence recall/current-answer correctness, abstention, latency, loads/RAM/VRAM, model calls, prompt tokens and admission failures. Define numeric caps and promotion criteria in the slice brief before running; do not invent a gain target from another product's benchmark. Keep the provisional 25–43-hour forecast; recalibrate changed slices, or defer semantic synthesis/vector/reranker/marketplace breadth before consuming core correctness capacity.

**Initial final-study rule:** semantic wiki text, including accepted synthesis, is absent from all five model-input surfaces; wiki artifacts remain separately inspectable. Deterministic frozen profile and typed temporal projections retain section 24.4's existing rules. Keep 40 cases/200 final runs, hidden gold outside runtime selection and the existing procedure comparison. A later wiki-enabled study needs a separately frozen protocol, effort and claims; neither wiki generation nor imported authored procedures count as learned improvement.

### 3.6. All skills are personal and the learning/use loop is proactive

**User-confirmed requirement, 23 October:** every active skill must be tailor-made for its user, and the assistant should create/adapt and use relevant procedures without waiting for “save a skill” or “use this skill.” This applies to authored, imported, fallback and learned procedures. Shared tools, code and inactive templates may be generic; an owner field or renamed generic body alone does not satisfy personalization. Source/call-chain review: [[personal-assistant-personal-skills-review-2026-10-23]].

**PersonalSkill specification:** trusted owner/skill/version; the user's workflow goal, public applicability and relevant style/decision/notification preferences; authenticated feedback and successful trace references; relevant preference/source revisions; parent/body/resource hashes; existing capability requirements, risk class and independent validation report. Explain what was tailored and why. Keep changing dates/accounts/obligations as runtime parameters; only evidenced standing preferences belong in the versioned procedure. Do not invent preferences from third-party text. A relevant correction invalidates affected adaptations until refreshed/validated; unrelated profile changes do not rebuild the whole catalog.

| Stage                 | Intended autonomous behavior / acceptance                                                                                                                                                                                                                                                                                                                                                                                                              |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Detect a lesson       | A verified useful workflow or authenticated owner style/workflow correction creates a finite trusted learning event. No save command is required; unchanged/no-useful-lesson yields no candidate. Failed experiments are not saved as reliable procedures.                                                                                                                                                                                             |
| Queue bounded review  | Existing durable jobs coalesce pending work by owner/workflow while retaining unprocessed event IDs/high-watermark and original enqueue age. The single model queue gives foreground work priority. Age alone never permits concurrent GPU work or publication after cancellation/forget.                                                                                                                                                              |
| Adapt or create       | Read the exact current personal version; prefer a new version of the relevant procedure over a near-duplicate. A restricted learning role returns a typed inactive candidate with personalization rationale/evidence; it cannot edit the active body, policy or instructions, dispatch effects or activate itself.                                                                                                                                     |
| Validate and activate | Trusted validation checks user fit, public preconditions, changed facts, policy/regressions, budget and provenance. Under a standing learning policy, an eligible non-effect candidate may activate automatically with exact report/hash/CAS/audit. Action-bearing activation retains explicit owner consent; external effects retain their own approval rules. No per-use save/load confirmation is needed for an already active permitted procedure. |
| Use without prompting | Ordinary source/obligation intake automatically consults only that user's active compatible catalog, checks public preconditions and loads the selected body via R1 before planning. If none applies, abstain or use that user's validated authored fallback; never silently borrow another user's skill.                                                                                                                                              |
| Learn from outcomes   | Record selected/admitted/executed/independently verified outcomes and authenticated corrections. Success self-report or frequent loading is not evidence of improvement. Suspend on relevant preference/tool changes or failed checks; retain rollback and explicit disable/inspect controls. Rarely used procedures do not expire from inactivity alone.                                                                                              |

The trusted capability registry and policy compute non-effect eligibility from the actual declared procedure/tool scope; a model-written risk label cannot grant it. Missing/paused learning policy, incompatible versions or unavailable required validator/audit leave the candidate inactive. The generator can propose fields but cannot assign trusted ownership, validation status or activation authority.

**Development acceptance:** using synthetic users with different evidenced preferences, show (1) verified work/owner correction schedules learning without a skill command; (2) candidate behavior reflects the correct user's preference and cannot read/derive from the other user's history; (3) a later normal trigger automatically selects and uses the validated personalized version; (4) correction/revocation/forget/restart/duplicate event cannot revive stale work; (5) irrelevant feedback produces no churn, and a malicious/unvalidated candidate never replaces the active one. User-specific adaptation must change a relevant decision or output behavior, not only metadata.

**Study boundary:** one procedure **family**, with a separate personalized learned version and scope-matched authored control for each of the two synthetic personas. Each version derives only from that persona's development evidence; no runtime global/shared active skill. Freeze per-owner body/report/catalog hashes and public applicability. Allocate the existing 12 promotion cases as six per persona and run the authored/learned pair for that persona: still 24 initial promotion executions, not every candidate on all cases. Record the added generation/review work and recalibrate; the 40-case/200-final-run matrix is unchanged. No qualified version for an evaluated owner leaves the corresponding B2/B3 evidence unready; it is not silently replaced by another owner's procedure or a duplicate control.

Automatic learning is enabled only in the development/live-product modes that permit it. Promotion, pilot and final evaluation deny candidate writes and active-pointer changes; drain/fence pending learning jobs before each frozen run and verify delayed commits cannot contaminate later cases. Freeze-mode selection still uses the appropriate owner's active procedure without prompting. Changing content after seeing validation outcomes requires fresh confirmation or an exploratory designation under the existing D7 rule. Demonstrate the full learning→later-use loop on development traces separately; the frozen comparison measures previously learned personal procedures, not continuous adaptation during the test.

**Proposed initial learning cap:** one pending review per owner/workflow, a global queue limit of32 and one active model job; a review allows at most two generation/repair calls and60 cumulative active seconds under R1's per-request profile. Queue overflow preserves eligible event IDs behind a durable watermark and exposes backlog status instead of dropping lessons or allocating unbounded payloads. No-change input hashes skip inference. Foreground work preempts at supported safe boundaries; a non-drained request keeps the shared model slot occupied until quiescent. Report all learning time/calls separately from online episode outcomes; independent promotion remains separately budgeted, not hidden within the two-call generator allowance. Calibrate these engineering limits before private mode; exceeding them yields a visible pending/blocked result, never an unlimited retry.

These refine D4 feedback, D5 selection and D7 generation/registry/validation/activation. No autonomous-learning runtime has been implemented by this source review, and no additional infrastructure package or productivity saving is assumed.

## 4. Complete target versus the bounded first delivery

The PRD retains the complete proposal. The base envelope below is a **recommendation**, not permission to erase hard requirements or call blocked sources complete.

| Capability           | Base delivery recommendation                                                                                                             | Full-target work still owed if not demonstrated                                   |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| Proactive monitoring | Selected WhatsApp events plus Gmail/Calendar change intake                                                                               | Broad archive/backfill and every listed source in continuous operation            |
| Temporal memory/RAG  | Source-backed facts, corrections, task ledger, bounded evidence retrieval; vector adoption gate in 3.3                                   | Broad ontology and many cross-domain relations                                    |
| WhatsApp             | Selected context, owner channel, approved test reply, restart/loop checks                                                                | Account-specific history completeness and wider production resilience             |
| Google               | Own Gmail read/draft; Calendar reads and one exact approved write                                                                        | Approved Gmail send integration if not included after the initial probe           |
| Travel               | One search contract, mock site, named live read-only site if the gate passes                                                             | General booking sites, forms and checkout handover                                |
| Plan change          | One changed-meeting case reusing the same ledger/gateway                                                                                 | A general scheduling optimizer                                                    |
| Study/admin deadline | One dated obligation, contextual next-step/study-slot proposal, correction and reminder using an existing source contract                | Live Leho intake/recovery remains X3; a Gmail/fixture deadline does not pass FR-5 |
| Bills/documents      | One reviewed invoice example and synthetic transaction reconciliation                                                                    | General photo extraction, robust live bank reconciliation and payment QR features |
| Leho/bank            | Early real-access probes and explicitly reported status                                                                                  | Working live browser/bank adapter if the probe or implementation remains blocked  |
| Skills               | One procedure family, personal versions per evaluated user, automatic candidate creation/selection, validation/activation/rollback (3.6) | Broad multi-family learning, automatic consolidation or marketplace               |
| Fine-tuning          | Bounded full-cycle feasibility spike with 1–2 h human supervision                                                                        | Complete base/few-shot/tuned held-out study and deployed extractor                |
| Evaluation           | 40 unique cases × five conditions × one final execution =200, subject to the human-effort pilot                                          | Three repeats =600 executions, instability study, wider real-user evidence        |

**Scope decisions after evidence:** first remove extra agents, 9B comparisons, UI polish, arbitrary sites and broad photo ingestion. If a required live source or compulsory full fine-tuning still does not fit, record the requirement as unmet and bring a concrete tradeoff to the teachers/team. Adding it requires measured spare capacity, named work replacement or more hours. Protect the recorded allowance for validation and repair before adding features.

Fine-tuning, multimodal document/screenshot handling and main-plus-specialist agents are explicitly in the submitted proposal. Whether the course independently mandates them is a different question. A failed training attempt, text-only invoice or role label is not successful delivery of those commitments. Section 19 records outstanding work for AI-based re-estimation; section 13 distinguishes targets from actual milestone evidence. The baseline is not the complete target.

## 5. Runtime shape and dependency direction

**Flow:** source adapter → staged source events → deterministic dedup/change gate → tool-free triage/extraction → temporal facts + obligation ledger → context builder → bounded planner/role → code-owned permission gateway → adapter dispatch → receipt verifier → obligation transition.

User chat enters through the same trusted owner router. Worker ticks inspect due jobs and source freshness. Verified traces and explicit corrections feed candidate skills and reviewed training examples. They do not modify permissions.

| Module      | Owns                                                              | Must not own                                              |
| ----------- | ----------------------------------------------------------------- | --------------------------------------------------------- |
| core        | IDs, clock, value objects and result envelopes                    | Provider credentials or database queries                  |
| connectors  | Provider auth, pages/revisions, source health, normalization      | Obligation decisions or owner approval                    |
| ingest      | Candidate extraction, evidence spans, validation                  | Tool execution or silent fact confirmation                |
| memory      | Canonical facts, identity aliases, retrieval, profile projection  | External service mutations                                |
| obligations | State machine, dependencies, next steps, closure/reopening        | Accepting assistant prose as completion                   |
| agents      | Context selection, bounded reasoning and proposals                | Secrets, policy changes, direct provider writes           |
| actions     | Trusted capability policy, exact approvals, outbox and receipts   | Inferring approval from imported source text              |
| skills      | Catalog, immutable candidates, paired validation, active pointer  | Adding tools or executing generated code                  |
| browser     | Named domain workflows and bounded evidence capture               | Arbitrary unreviewed navigation or hidden form submission |
| worker      | Durable jobs, leases, coalescing, retry scheduling, GPU queue     | Recreating all obligations through repeated LLM prompts   |
| evaluation  | Virtual time, tool fixtures, hidden expected outcomes and scoring | Supplying gold answers to the agent                       |

**R:** start with one orchestrator and small role-specific toolsets, serially executed. Communication/travel/bills/study are responsibilities, not four simultaneously loaded models. Demonstrate the submitted main-plus-specialist design through one separately invoked context/planning specialist with a typed handoff, narrower read tools and a trace linking it to the orchestrator. Its proposed first job is preparing a feasible next-step proposal for a schedule/deadline case; D4.7 still computes legal candidate slots and D6 still owns every effect. The flight-search adapter is a separate supported branch of this pattern. Both agents use the same resident local model, trusted owner and cumulative episode budget. A role-label change alone leaves separate-agent acceptance unmet. Pydantic AI's official [delegation](https://github.com/pydantic/pydantic-ai/blob/main/docs/multi-agent-applications.md) and [toolset](https://github.com/pydantic/pydantic-ai/blob/main/docs/toolsets.md) documentation, checked through Context7 on 23 October, supports this pattern at a documentation level; exact locked-version behavior and local-model reliability remain runtime gates. [ext, 2026]

**MCP:** expose two first-party surfaces: context reads and gated action operations. A model call to an action tool still routes through the same gateway. Show one real MCP discovery/call in the prototype; a local Python function labelled MCP is insufficient. Keep in-process transport initially if the clean compatibility spike passes; stdio isolation is a later verification path, not a second architecture.

## 6. Shared contracts to freeze before parallel implementation

These are **our proposed interfaces**, not copied library APIs. Owner identity comes from trusted runtime configuration/session routing, never an LLM argument.

| Contract | Required fields/results |
|---|---|
| SourceEvent | owner_id, connection_id, connection_generation, provider_id, revision, event_kind, source_created_at, source_revision_at, temporal_anchor/zone/provenance/uncertainty, observed_at, provider_principal, resource/occurrence identity, revision-authority evidence, content_hash, body_ref, evidence_refs, deletion/retention state, origin_action_id and causation evidence when known |
| SyncBatch | connection_id, connection_generation, query_fingerprint, base_cursor/version, staged_event_ids, next_page, completion flag, final_cursor, durable processing-range/watermark and publication epoch; publication is a generation+base-version CAS |
| EvidenceRef | source_event_id, revision, page/message ID, start/end span, observed_at, optional URL; never a model-invented citation |
| FactDelta | subject/predicate/value, effective interval, observed/recorded time, uncertainty/authority, evidence, supersedes IDs, expected revisions; queries specify valid_at and known_at |
| Obligation | owner_id, stable obligation_id, canonical_creation_key, kind, title, state, due window + timezone, evidence-backed source aliases, revision, next_action, closure predicate |
| PlanRequest | owner_id, episode_id, obligation_id, expected_revision, trigger_event_id, budget_id, virtual/real clock, action_mode |
| EpisodeBudget | episode_id, cumulative counters, persisted active elapsed time, cancellation state, max_calls/max_active_seconds; shared across extraction, embeddings, roles, repairs and approval resumption; forward nested usage, never reset |
| ContextBundle | current facts, bounded original evidence, profile/catalog/skill-body/tool-schema snapshot, source freshness and retention generations, token accounting and truncation flags |
| ActionProposal | action_id, owner_id, logical_effect_key, effect_occurrence, payload_schema_version, capability_version, kind, recipient/resource, canonical arguments including indirect effects, relevant revisions, policy_revision, expires_at, payload_hash, human preview; provider correlation/retry class |
| ApprovalDecision | trusted owner/channel/message ID, action_id, payload_hash, nonce, decision, received_at; one use |
| DispatchResult | confirmed / known_not_sent / unknown; provider reference, evidence and error category |
| ActionReceipt | exact action/version, provider evidence/authority, observed_at, verifier, phase (accepted/delivered/read/domain-completed) and exogenous versus action-caused origin |
| SkillVersion | trusted owner + skill_id/version, immutable body/resource manifest, personalization goal/rationale + preference/feedback/source revisions, public preconditions, origin/parent version, owner-scoped development trace IDs, required existing capabilities/risk class, validation report |
| RunOutcome | model/prompt/skill versions, model-call count, times, proposed actions, receipt references, failure stage; separate from obligation completion |

Use canonical JSON serialization for action hashes: sorted keys, fixed UTF-8 encoding, fixed-precision UTC RFC3339 timestamps, explicit null/schema defaults and declared array ordering. Money is integer minor units plus ISO currency, supported scale and direction; adapters normalize decimal text, never float money. Hash the exact payload/revisions and exclude decorative formatting. The preview derives from that payload.

**Proposed service signatures:**

~~~python
async def sync(connection_id: str, cursor: SourceCursor | None) -> SyncBatch: ...
def publish_batch(batch_id: str) -> PublishReceipt: ...
async def triage(event_id: str, ctx: TrustedContext) -> TriageResult: ...
def apply_fact_delta(delta: FactDelta, ctx: TrustedContext) -> FactDeltaResult: ...
def transition_obligation(command: TransitionCommand, ctx: TrustedContext) -> Obligation: ...
def build_context(request: PlanRequest, budget: ContextBudget) -> ContextBundle: ...
async def plan(request: PlanRequest, context: ContextBundle) -> RunOutcome: ...
def propose_action(proposal: ActionProposal, ctx: TrustedContext) -> ActionId: ...
def record_decision(decision: ApprovalDecision, ctx: TrustedContext) -> ApprovalReceipt: ...
async def dispatch(action_id: str, ctx: TrustedContext) -> DispatchResult: ...
async def reconcile(action_id: str, ctx: TrustedContext) -> ActionReceipt | PendingReason: ...
def validate_candidate(candidate_id: str, suite_id: str) -> ValidationReport: ...
def activate_skill(
    candidate_id: str,
    report_id: str,
    approval_id: str,
    expected_active_version: str | None,
    expected_catalog_revision: int,
) -> ActivationReceipt: ...
def create_or_link_obligation(
    command: ObligationLinkCommand, ctx: TrustedContext
) -> Obligation: ...
def allocate_receipt(
    command: ReceiptAllocationCommand, ctx: TrustedContext
) -> AllocationReceipt: ...
~~~

Persist typed error categories: invalid_input, ambiguous, stale_revision, permission_denied, approval_expired, source_unavailable, rate_limited, budget_exhausted, known_not_sent, unknown_after_dispatch, verifier_failed. Do not turn every failure into an empty successful result.

## 7. Storage and mutation rules

Keep one authoritative local application database. Markdown is an editable projection, retrieval indexes are rebuildable, and provider systems remain authoritative for their external state.

| Records | Key invariant |
|---|---|
| owners, connections, sync_batches | Owner + connection + query fingerprint scopes every cursor; lifecycle generation and base-cursor CAS fence old/competing batches |
| source_events, attachments | Unique owner/connection/provider ID/revision; immutable observations plus adapter-authoritative current revision; source content has retention/deletion state |
| entities, identity_aliases | Confirm provider handles; same-name people do not merge automatically |
| facts | Effective time and observation time; immutable evidence and supersession/retraction history |
| obligations, obligation_events | Revisioned transitions; closure requires the workflow's actual receipt predicate |
| chunks, FTS index, embeddings | Owner/source/revision filters; deletion propagates; model/index version recorded |
| jobs | Stable dedupe key, run_at, lease_owner, lease_until, generation, attempt and terminal state |
| actions, approvals, outbox, receipts, receipt_allocations, rejection_controls | One intent, exact consent, monotonic dispatch; semantic rejection/snooze and origin evidence suppress loops; receipt allocation cannot double-consume value |
| derivation_edges, recovery_sessions, backup_manifests | Transitive source lineage; restore epoch/effects-disabled gate; immutable attachment hashes and schema/clock/cursor manifest |
| skill_versions, validation_reports, activations, run_events | Immutable content/report hashes; atomic audited activation; prior version retained |
| feedback | Explicit fact/preference/style/timing/permission category and target revision |

**R — implementation details:**

1. Enable and verify foreign keys for every connection. Use short transactions and one writer queue. Do not hold a transaction across model/network/browser I/O.
2. Fetch network pages into staged batches using short commits; publish completed source projection, final cursor and a durable processing-range record atomically only if base cursor/version and application connection_generation still match. A bounded dispatcher materializes deduplicated jobs from ranges under queue capacity, committing its watermark with each enqueue. The provider cursor means durable intake, not completed triage; report both watermarks. This generation is distinct from provider cursor/version. Persist pause/revoke/forget and bump generation at lifecycle changes; old batches/jobs cannot publish after resume/re-consent. Check independent deletion tombstones before intake. Never advance after only part of a response.
3. Update the FTS projection with source mutations; test insert/update/delete and rebuild. SQLite WAL is not encryption. Use consistent online backup and test restoration. Record the **SQLite engine actually loaded by Python**, not only Python/package versions. Before personal WAL use, verify the WAL-reset fix (3.51.3+ or a documented patched branch such as 3.44.6/3.50.7); exercise migration/backup/recovery on that engine. Exact bundled-engine compatibility remains unverified. Primary evidence: [[genai-plan-adversarial-review-2026-10-22#Primary documentation ledger]]. [ext, 2026]
4. Preserve all timestamps in unambiguous UTC plus original source timezone/date-only semantics. Use Europe/Brussels for owner display. Test the 25 October 2026 DST transition, missing times and ambiguous local times. Windows timezone data must be part of the clean setup. [Python zoneinfo](https://docs.python.org/3/library/zoneinfo.html). [ext, 2026]
5. A corrected fact appends a superseding/retracting event and invalidates dependent pending proposals. Do not erase evidence needed to explain a past decision. Source erasure instead removes retained content/derived data under the retention rule while leaving a minimal non-content tombstone where justified.
6. Import manual USER.md/MEMORY.md edits as authenticated owner-correction events with expected projection hash. Preserve conflicting external edits for review; do not overwrite them with a stale database export. Markdown never grants capabilities.
7. Owner scope must be checked before ranking/retrieval, not after building a mixed-persona prompt. The agent cannot access gold data, other owners, secret stores or arbitrary database queries.

**Canonical state enums (defined once in core/models.py):** connection = active/paused/revoked/forgotten; batch = staging/complete/published/abandoned; job = pending/leased/succeeded/failed/cancelled; obligation = proposed/active/waiting_user/waiting_external/blocked/closed/cancelled; action = proposed/awaiting_approval/ready/dispatching/confirmed/known_not_sent/unknown/denied/expired/cancelled. Outbox uses the ready-through-result subset of action states, not a competing state vocabulary. Run status = completed/waiting_user/waiting_external/denied/unavailable/failed/budget_exhausted/unknown. Finishing a job/run does not close an obligation.

Only create_or_link_obligation allocates responsibility IDs and stable creation keys. Domain keys are namespaced: Calendar occurrence identity includes owner/connection/calendar plus recurringEventId/originalStartTime (retain provider event ID); iCalUID alone cannot link recurring occurrences. Invoice references require verified issuer/account namespace and relevant period; incomplete/colliding references propose a link, never merge automatically. An owner-confirmed alias may correlate sources; similarity alone proposes a candidate link. Receipt allocation is a short atomic operation: the same booked amount cannot close two independently plausible bills; reversals re-evaluate all affected allocations. Base automatic matching is one unique transfer to one liability; ambiguous splits require explicit verified handling.

Documentation grounding: [SQLite WAL](https://www.sqlite.org/wal.html), [foreign keys](https://www.sqlite.org/foreignkeys.html), [FTS5](https://www.sqlite.org/fts5.html), [backup API](https://www.sqlite.org/backup.html), checked through Context7. These document mechanisms, not a tested application environment. [ext, 2026]

## 8. Contrasting workflows and exact completion semantics

All four workflows use the capability spine in section 1.4. The proposed primary demonstration combines a schedule change and a study/admin deadline because it exercises context updates, competing obligations, planning, approval and follow-through through existing source/tool contracts. Bills and travel provide contrasting acceptance/evaluation cases. This selection is a bounded test design, not the product's full use-case boundary.

### Study/admin deadline

Selected email or browser-visible course update → source-backed dated obligation → relevant course/task context and Calendar availability → feasible study/next-step proposal or missing-fact state → owner notice and any exact approved Calendar write → revised reminders and independently evidenced phase outcome. The same workflow may use a labelled source fixture while live Leho remains gated separately.

A moved/cancelled deadline updates the existing responsibility, invalidates stale plans/reminders and rechecks affected slots. A prepared study block does not establish assignment submission. Final closure needs the declared provider/owner evidence; retain an open obligation if only preparation is verified. Conflicting deadlines produce priorities/options or an explicit infeasible state, not silently moved fixed appointments.

### Example: Christmas travel

1. Selected father-chat event arrives and is deduplicated. The sender handle is linked only through a confirmed alias.
2. Triage distinguishes a tentative wish from a commitment. Preserve “Christmas” as an uncertain travel window; do not invent 18-27 December, a home airport or a booking deadline.
3. Create proposed/active internal obligation with evidence. Retrieve confirmed preferences and actual calendar availability; clarify only missing facts that block useful progress.
4. If the owner's standing selected-source/read-search policy permits it, research one named site without a new chat request. External route/date queries are disclosed in setup.
5. Parse offers into typed records; code checks currency, dates, airports, stops, calendar conflicts, fare conditions and observation time. “Best among these observed options” is an honest ranking claim.
6. Send a bounded owner notification with options, evidence, uncertainty and next step. Research completion leaves the booking obligation open.
7. If enabled later, prepare a precise booking/form action, preview it and obtain approval. Recheck price, route, date and source revisions. Stop before payment.
8. A reliable confirmation email/provider record closes booking. A click, selected offer, prepared payment or sent message does not.

### Plan change

Moved meeting email or Calendar change → evidence/current-fact update → invalidate stale proposals/reminders → compute a small conflict-free repair proposal → exact owner approval → Calendar update → provider readback → transition the relevant obligation.

Do not silently modify existing appointments. Infeasible schedules remain blocked with a plain explanation. The base scheduler can rank a small set of legal slots; a general optimization engine is unnecessary.

For Calendar update/delete, bind the approved provider ETag and send the same If-Match condition. HTTP412 is stale_revision: fetch current state and generate a new preview/approval; do not blindly overwrite with a refreshed ETag. Inserts instead need supported stable action/resource correlation and readback. This protects the **target resource** from lost updates; it does not reserve a slot against changes on other events/calendars. Section24.7 adds complete availability coverage, a dispatch freshness barrier and post-write conflict detection without an atomic scheduling guarantee. Multi-event changes are separate intents/receipts; partial success remains visible and compensation is another approved action. [Calendar resource versions](https://developers.google.com/workspace/calendar/api/guides/version-resources), checked with primary docs and Context7 during independent review. [ext, 2026]

### Bill follow-through and Leho deadline

Invoice text/photo → validated candidate fields with page evidence → amount/currency/reference/payee checks → due obligation and reminder → manual payment preparation → read-only transaction observation → unique booked match or uncertainty. Pending, partial, duplicate and reversed transactions do not silently close the bill.

Leho named browser read → title/deadline/source timestamp → changed-item detection → task/study proposal through the same ledger/gateway. A stale or signed-out page is source_unavailable. The controlled fixtures verify logic; live Leho/bank support must be reported separately.

## 9. Action gateway, worker and recovery

| Situation                                      | Required behavior                                                                 |
| ---------------------------------------------- | --------------------------------------------------------------------------------- |
| A third-party message says “approved”          | Treat as source content; only authenticated owner routing can decide              |
| Two pending actions and owner writes “yes”     | Do not guess; show exact action IDs/previews                                      |
| Approval is expired, reused or payload changed | Reject; produce a new preview only if still relevant                              |
| Validator/audit/credential service unavailable | Block consequential operation; no permissive fallback                             |
| Timeout before confirmed dispatch              | Retry only if adapter proves known_not_sent                                       |
| Timeout/crash after dispatch intent            | unknown; reconcile by provider evidence or owner review before any repeat         |
| Worker lease expires                           | Reclaim safe computation, but use durable action CAS/fencing before side effects  |
| Reminder deadline is changed/cancelled         | Retire old occurrence key; do not send the stale reminder                         |
| Laptop wakes after downtime                    | Catch up sources, mark freshness, coalesce due reminders and expire old approvals |
| Source sync returns expired cursor             | Rebuild only its provider projection; keep local obligations/audit history        |

**R — default operational limits:** one loaded model and one GPU job; max eight model calls and 120 seconds per online episode; network/read retries bounded with backoff; at most two structured-output repairs inside the same episode budget. Queue wait, setup and ingestion costs are recorded separately. Defer expensive work if the model is busy; never create a fresh model run every minute for unchanged content.

EpisodeBudget is persisted/shared by trusted episode_id. In evaluation, one manifest case is one episode from the allowed-prefix boundary through its declared end: all new-source triggers, extraction/embedding/role/repair calls and approval resumptions share its counters and 120 seconds cumulative active execution. Waiting for approval/GPU queue and permitted-prefix preparation are measured separately; counters never reset on resume. The live scheduler assigns the same identity to all work spawned by one trigger episode. If several runs each receive 120 seconds instead, the 200 ×120 s final-run forecast is invalid and must be recomputed from observed runs/case.

A valid owner decision is consumed once in the transaction that creates the exact ready outbox intent. Dispatch separately claims its token and rechecks policy/freshness/expiry. Known-not-sent retries remain attempts of that same intent and cannot reuse consent to create another action. Unknown outcomes never auto-retry. Episode snapshots pin profile/catalog/skill-body/tool-schema versions; later activation changes later episodes, while permission revocation still cancels pending work.

**Revocation boundary:** the policy/generation check and transition to `dispatching` form one atomic claim. Revoke cancels unclaimed intents; an already claimed/in-flight request may still take effect. Surface it, reconcile through permitted receipt reads or owner evidence, and require separate approval for compensation. A timeout cannot prove the network request stopped. See section 24.2.

Proposed policy defaults: 60-second Gmail polling while awake; Calendar polling around two minutes; worker due check every 30 seconds without inference; one morning digest at 08:00; quiet hours 22:00-08:00; one non-urgent notice per obligation/day; approval lifetime ten minutes. These are configurable R defaults, not confirmed user preferences or provider guarantees. Bank cadence follows actual account limits; Leho/flight checks stay bounded and provider-appropriate.

Notifications to the configured owner channel are a separate trusted capability from sending a message to arbitrary contacts. Do not expose a generic send tool with a model-selected recipient through the automatic reminder path.

Keep RunOutcome, ActionReceipt and ObligationStatus distinct. A completed agent turn or delivered WhatsApp reply does not establish that the user's obligation is done.

## 10. Environment and first-week probes

**Current foundation:** recorded Windows Python 3.12 runtime and resolved Pydantic AI 2.59.0 lock (section 23.6). Inspect/reuse it. The earlier 2.0.0 API evidence and FastMCP 3.3.x compatibility profile are historical candidates (the lock now holds FastMCP 4.1.3 and `MCPToolset`, smoke-tested in 23.7); verify exact locked APIs before extending them. Include the server dependency if hosting first-party servers; a client-only package is not assumed sufficient. Do not mix older MCPServerStdio examples with the v2 profile. Freeze exact versions only after a clean resolve/import/local-model/MCP smoke. The FastMCP version relationship remains the 16 October evidence profile; verify it again when resolving the real environment rather than following unversioned examples.

**R:** Neonize is the chosen candidate personal WhatsApp bridge from the existing plan. Its exact account IDs, native dependencies, async behavior and restart semantics are gates. Keep the connector interface independent so an alternative bridge can be tested without changing the obligation layer.

Separate operational and training environments/locks. Do not add Unsloth/Torch/native training packages to the runtime environment. Use a separately verified training setup, with WSL2 or synthetic-only Colab as candidate routes; native Windows training is not declared impossible. Record base revision, adapter/tokenizer/template, export options and local serving digest.

| Probe | Artifact and pass observation | Failure response |
|---|---|---|
| Runtime compatibility | Clean environment resolves; imports selected APIs; actual MCP list/call; lock and versions recorded | Fix/pin the demonstrated combination; never label metadata eligibility runtime success |
| GPU/model | 30-minute representative 4B workload; accuracy, context usage, VRAM/offload/latency/errors recorded | Reduce context/model, investigate instability; keep device failure distinct from model quality |
| Local inference | Loopback Ollama, cloud disabled, approved destinations only; restart retains configuration | Synthetic-only until configuration is proven |
| WhatsApp | D1 read/access probe: selected receive, owner/source handles and session/history limitations. D3 adds self-chat/echo/reconnect/edit/delete checks; approved test reply only after D6 | Record each operation separately; a first-week read probe does not pass later send acceptance |
| Google | D1 own Gmail/Calendar read/access; D3 staged pagination/cursor recovery. Approved controlled Calendar write/readback follows D6, not the first-week gate | Re-consent/rebuild provider projection, preserve local ledger; write remains pending until its exact gateway passes |
| Bank | Own-account restricted activation, actual fields/consent/history/pagination/update delay | Keep synthetic reconciliation; full live requirement remains open |
| Leho/flight | Named authenticated read/search, source evidence and changed-layout/login failure | Select accessible permitted route or label blocked |
| Privacy | No tokens in logs/Git; protected credentials; verified encrypted personal-data location and backup | Synthetic-only mode until personal-data prerequisites pass |
| Training/export | Tiny synthetic adapter run, save/export/reload and held-out inference after restart | Record exact failed stage; no claim of deployed tuning |

**D:** seven-day Google Testing refresh-token behavior, provider-specific cursor constraints and bank identifiers are detailed in the stack research. Check the actual account/app configuration; do not assume “weekly re-consent” is the only possible operating mode. [ext, 2026]

### 10.1. Documentation checks refreshed 19 October

Context7 resolution and documentation queries were repeated for the libraries below. These verify documented mechanisms, not compatibility on Rodrigo's machine. No package was installed, account connected, message sent or model trained in this planning pass.

| Dependency / documentation | Verified mechanism and implementation consequence |
|---|---|
| [Pydantic AI 2.0.0 Ollama integration](https://github.com/pydantic/pydantic-ai/blob/v2.0.0/docs/models/ollama.md) | OllamaModel/OllamaProvider and NativeOutput are documented. Test semantic field correctness as well as valid JSON. [ext, 2026] |
| [Pydantic AI 2.0.0 toolsets](https://github.com/pydantic/pydantic-ai/blob/v2.0.0/docs/toolsets.md), [agent limits](https://github.com/pydantic/pydantic-ai/blob/v2.0.0/docs/agent.md) | Deferred approval and request limits are framework mechanisms. Application identity, payload binding, cross-run counters and outbox remain required; do not adopt an auto-approve example. [ext, 2026] |
| [Ollama configuration](https://github.com/ollama/ollama/blob/main/envconfig/config.go), [FAQ](https://github.com/ollama/ollama/blob/main/docs/faq.mdx), [context](https://github.com/ollama/ollama/blob/main/docs/context-length.mdx) | Cloud-disable configuration, per-request context and observed CPU/GPU allocation are documented. Pin the installed version and model digest; verify its actual configuration and keep one model job. Per-request context applies to the native API only; `OllamaModel` uses the OpenAI-compatible route, so set context in a Modelfile and verify it (section 23). [ext, 2026] |
| [Google Calendar sync](https://developers.google.com/workspace/calendar/api/guides/sync), [resource versions](https://developers.google.com/workspace/calendar/api/guides/version-resources) | Pagination/final sync token, invalid-token recovery and conditional If-Match/412 behavior are documented. Our stricter rule requires new approval after a changed event, rather than silently applying the previous consent to a refreshed version. [ext, 2026] |
| [SQLite FTS5](https://www.sqlite.org/fts5.html), [WAL](https://www.sqlite.org/wal.html), [backup](https://www.sqlite.org/backup.html) | External-content index maintenance and consistent online backup are application responsibilities. Check actual bundled features and restore behavior. [ext, 2026] |
| [Neonize async client](https://github.com/krypton-byte/neonize/blob/master/docs/async/index.md), [authentication](https://github.com/krypton-byte/neonize/blob/master/docs/getting-started/authentication.md) | Event-driven async receive and linked-device pairing are documented. This does not establish Windows DLL compatibility, history completeness or the actual account's reconnect behavior. [ext, 2026] |
| [Unsloth Qwen3 guide](https://unsloth.ai/docs/models/tutorials/qwen3-how-to-run-and-fine-tune), [export caveats](https://unsloth.ai/docs/models/qwen3.5/fine-tune) | Training/export examples and chat-template/EOS parity caveats support a separate full-cycle spike. The fresh query did not establish that the selected 4B checkpoint fits this laptop or exports correctly. [ext, 2026] |

Retain the pinned Hermes review as **source inspection dated 16 October**, not a newly executed Hermes benchmark. All exact framework/native-package/model compatibility remains a D1/D2 result to obtain. The documentation date does not advance a feature's implementation status.

## 11. Repository layout and collaboration

~~~text
personal-assistant-agent/
  pyproject.toml, uv.lock, README.md, .env.example
  src/pa/
    core/ models.py, clock.py, ids.py, results.py
    db/ schema.sql, migrations/, writer.py, repositories.py
    connectors/ base.py, gmail.py, calendar.py, whatsapp.py, bank.py
    ingest/ triage.py, extraction.py, normalization.py, documents.py
    memory/ facts.py, identity.py, retrieval.py, core_projection.py
    obligations/ service.py, transitions.py, closure.py
    agents/ runtime.py, context_builder.py, role_tools.py, prompts/
    skills/ catalog.py, candidates.py, validation.py, registry.py
    browser/ driver.py, flights.py, leho.py
    actions/ policy.py, proposals.py, approvals.py, outbox.py, receipts.py
    mcp_servers/ context.py, actions.py
    channel/ owner_router.py, previews.py, notifications.py
    worker/ jobs.py, scheduler.py, runner.py, model_queue.py
    ops/ config.py, secrets.py, retention.py, backup.py, doctor.py
    app.py
  sim/ manifests/, development/, pilot/, heldout/, tools/, sites/
  eval/ harness.py, verifiers/, metrics.py, report.py
  finetune/ pyproject.toml, dataset.py, train.py, export.py, evaluate.py
  tests/ unit/, contract/, integration/, recovery/, policy/
  THIRD_PARTY_NOTICES.md
~~~

Small modules are boundaries, not a requirement to generate empty scaffolding. Create each when its task needs it. Keep real state/browser profiles/secrets outside the repository and ignore local caches.

**AI implementation handoff:** Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol receive one bounded slice each, with the current base commit, task IDs, allowed paths/contracts, acceptance behavior and evidence required. Use separate branches/worktrees for concurrent editing. One named integration owner serializes shared core types, migrations, lockfiles and action policy; another slice consumes the frozen interface or waits for its revision. Do not run two agents against the same checkout/database or race shared schema edits. Parallel coding does not authorize parallel live effects, training or GPU model jobs.

Each slice returns changed files/contracts, actual commands/results, unresolved failures and its commit/base. The other coding tool reviews the diff and failure behavior; a human checks intent, live permissions and material claims. Integrate one slice at a time and run the affected checks against the **integrated commit**. A green branch or an AI’s completion claim cannot pass integration. Review should target meaningful invariants and counterexamples, not tests that merely repeat generated implementation.

**Development-data boundary:** coding tools receive code, synthetic fixtures and sanitized traces. Private runtime databases, provider bodies, credentials, browser profiles, personal logs and hidden final gold stay outside their permitted roots/tools and prompts. Git ignore rules alone do not prevent agent reads. The gold-custodian session is separate from implementation/prompt/skill sessions; its hidden outputs never enter their handoff summaries. Pair human reviews count both humans’ active minutes.

**Claude Code team configuration (Rodrigo, 22 October):** implementation sessions run one Claude Code orchestrator on Opus with Sonnet or Haiku subagents. The Opus session is the single integration owner (shared types, migrations, lockfile, action policy, merges, integrated checks and all GPU work); `slice-implementer` (Sonnet) works one brief in its own worktree; `slice-reviewer` (Sonnet, read-only) is the independent diff review; `repo-scout` and `api-verifier` (Haiku) do lookups and API checks. Codex remains usable as an additional reviewer. Configuration, controls and their limits: [[#23.7. G0 runtime probes and implementation setup — 22 October 2026]].

If source/tests are copied or substantially adapted from Hermes, record upstream file/commit and preserve its MIT copyright/permission notice in the distribution. Pattern inspiration and reused code must be distinguished in the report. [Hermes license](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/LICENSE). [ext, 2026]

## 12. AI implementation and human supervision forecast

**R — initial estimate, not measured:** the tools implement D1–D11; this table estimates combined human supervision/review/live-check effort. It includes the current safety/research corrections within their owning packages. Do not add the earlier 3/10/4–7-hour hardening allowances again. The bounded baseline retains its stated feature limits; X1–X7 still need their own measured estimate. Report actual time since this revision; earlier foundation effort is sunk work, not a new future charge.

| ID        | Package / human accountability                          | Combined human hours | Done when                                                                       |
| --------- | ------------------------------------------------------- | -------------------: | ------------------------------------------------------------------------------- |
| D1        | Runtime/account gates — Rodrigo model, Andrei sources   |                  1–2 | Existing foundation inspected; actual read/access/model status evidenced        |
| D2        | Shared core/storage — both                              |                  2–3 | Clean event→durable-work fixture, compatible schema, privacy/recovery admission |
| D3        | Sources/owner channel — Andrei                          |                  3–5 | Selected reads, trusted owner route, source recovery; writes only after D6      |
| D4        | Triage/memory/obligations — Rodrigo                     |                  3–5 | Evidence, identity, temporal changes and bounded retrieval pass                 |
| D5        | Scoped planning/research — Rodrigo                     |                  2–4 | Typed specialist proposal across core cases; bounded web/travel branch tracked |
| D6        | Effects/receipts/reminders — Andrei, both policy review |                  3–5 | Exact consent, logical-effect dedupe, uncertain-result recovery and notices     |
| D7        | Learned procedure — Rodrigo                             |                  2–3 | Independent candidate validation, owner activation and rollback                 |
| D8        | Data/harness/gold — Andrei                              |                  2–4 | Reviewed disjoint splits, isolated gold, reset/clock/verifier checks            |
| D9        | Experiment/analysis — Andrei, Rodrigo method review     |                  2–4 | Pilot forecast, locked protocol, all intended results/failures reported         |
| D10       | Training route probe — Rodrigo                          |                  1–2 | Bounded train/export/local-reload result, exact passed/failed stage             |
| D11       | Integration/report/defence — both                       |                  4–6 | Recovery/clean setup, truthful evidence, report and mutual explanation          |
| **Total** | **Bounded D1–D11 forecast**                             |            **25–43** | **Human effort; excludes AI/machine elapsed time and provider waits**           |

Calibrate after **two completed vertical slices**, using human active minutes, AI elapsed time, integration repair, local-model time and external waits. These ranges are carried forward from 22 October, not a newly measured estimate for this replan. Reuse of the existing obligation/calendar/deadline contracts is intended to limit added work; the fourth workflow's verifier coverage and the revised specialist/skill still need measured review. These ranges are not execution deadlines or proof every adapter will fit. If fixture/gold review or provider debugging exceeds its forecast, revise the remaining estimate and target dates from evidence; do not drop checks to preserve the number. No fixed AI speed multiplier is asserted.

Track four distinct quantities: (1) combined human active effort; (2) coding-agent elapsed time and any usage cost; (3) serialized GPU/evaluation/training occupancy; (4) provider/account waits. Only independent coding slices overlap. A two-person 30-minute review consumes one combined human hour. Existing availability of roughly ten hours each weekly is an availability reference, not a requirement to stretch implementation over seven weeks. No numerical reserve is currently asserted; record a genuine remaining allowance after calibration.

D10 stops after its bounded route attempt rather than repeated open-ended setup. Its 1–2-hour supervision forecast excludes machine training/export time; record those separately. Full extractor study and other X1–X7 increments are not included in this baseline and remain **unrecalibrated**, rather than automatically infeasible.

## 13. Accelerated sequence and assessed milestones

Dates below are **provisional AI-development targets**, conditional on tool access, human review and live service availability. Gates advance as soon as their evidence exists; do not wait for a calendar date to integrate working code. The assessed dates remain 17 November and 6 December 23:59 Europe/Brussels.

### 13.1. Target sequence

| Target window                              | Implemented slice / evidence                                                                                                                           | Response to failure                                                                                                         |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------- |
| 22–25 Oct / first sessions                 | Inspect foundation; D2 safe event→durable work→D4 obligation→D6 owner notice fixture; D3 read/access in parallel                                       | Fix the first broken seam; label blocked live operations and continue independent synthetic work                            |
| **26–29 Oct**                              | **Shared assistant loop:** selected event→evidenced obligation→current context→useful next step→owner notice; correction and duplicate-event replay | Pass this internal capability gate with labelled fixtures if live access is blocked; no implied live-source pass. Reforecast from measured slices |
| 30 Oct–8 Nov                               | Two integrated schedule/deadline workflows; scoped specialist; D6 exact effects/receipts/recovery; D7 candidate; D8 balanced fixtures; travel/bill acceptance branches | Reuse the same ledger/policy; fix the first broken capability. A blocked flight site cannot hold up unrelated assistant work |
| As soon as G3 passes; target early/mid-Nov | Freeze compatible model/code/prompts/skills/data; run pilot then intended final experiment                                                             | Revise forecast from measured run/review cost; final outcomes stay hidden until freeze                                      |
| 14–17 Nov                                  | Freeze assessed demo by 14 Nov, rehearse 16 Nov, defence **17 Nov**                                                                                    | Demonstrate actual evidence and labelled replay backup; no unsupported live or full-target claim                            |
| By 29 Nov                                  | Complete chosen study, training/extension results and outstanding accepted scope; preferably earlier                                                   | Preserve failures and partial coverage; changed scope needs a recorded decision, not an optimistic status                   |
| 30 Nov–6 Dec                               | Final report/package/replay checks; submit by **6 Dec 23:59**                                                                                          | No untested feature expansion; owner handles submission                                                                     |

### 13.2. Submitted commitments remain distinct

| Submitted date / promise | Current acceptance boundary |
|---|---|
| 26 Oct: local model, all named sources connected, test data | A probe or fixture is partial. Mark each operation from evidence; the early shared-loop target does not imply bank/Leho/data completion |
| 9 Nov: monitoring, memory, skills, actions | Accelerated slices target these sooner where feasible; each still requires its own integration/validation evidence |
| 17 Nov: live WhatsApp→travel options | Retain as a submitted demonstration commitment and track its evidence separately. The revised main demo shows broader shared capabilities; omission/substitution of this promised live trace remains a declared deviation until accepted, not a silent waiver |
| 29 Nov: full tuning and evaluation | D10 route feasibility is not X1 complete tuning. Freeze/pilot gate actual evaluation; no forced positive result |
| 6 Dec: prototype/report/demo | Full-target completion needs every applicable requirement evidenced; a bounded success is not a waiver |

The earlier 136-hour weekly allocations, 4–7-hour reserve and 37–67-hour shortfall are superseded forecasting assumptions. No revised date proves teacher acceptance, partner agreement or provider eligibility. Keep submitted milestones visible; record an actual deviation if its gate is missed. Source/account blockers are independent of coding speed.

Critical path: **inspect recorded foundation → D2 safe fixture → D3-read + D4 responsibility + D6-notify → contrasting schedule/deadline loops with D5 scoped specialist → D6-effects/D3-write and recovery → D7 + D8 freeze → D9 → D11**. D5's flight/site work is a tracked branch for FR-8 and the submitted travel trace, not a dependency of unrelated core capabilities. Begin D8 development assertions alongside D2; D10 uses a separate environment after its route decision and never competes with the single operational GPU queue. Read intake precedes D6; provider writes wait for its gateway.

```mermaid
flowchart TD
  S["Safe event and job"] --> C["Sources and responsibility"]
  S --> V["Data and verifiers"]
  C --> F["Current context, next step and owner notice"]
  F --> A["Effects and recovery"]
  A --> K["Validated procedure"]
  V --> K
  K --> E["Frozen evaluation"]
  E --> P["Report and replay"]
  C --> B["Bounded web and travel branch"]
  B --> P
```

### 13.3. Gate evidence and failure decisions

| Gate | Required evidence | If it fails |
|---|---|---|
| G0 — first sessions / target 25 Oct | Sanitized source coverage, clean runtime/MCP smoke, model/load measurements, training stage report, remaining capacity | Choose a measured smaller local model/context or a documented blocked source; recost scope. No unsupported live/private operation. |
| G1 — shared-loop target 26–29 Oct | Duplicate and changed source fixtures produce one correct obligation/current fact and useful owner notice without a request; trusted owner correction is reflected | Fix source→state→next-step first. No flight-search or new-provider prerequisite. Record source/milestone limitations. |
| G2 — contrasting workflows; assessed freeze 14 Nov | Fresh-state schedule-change and deadline replays use the same services; bounded specialist trace; current facts/constraints alter proposals; exact approval/readback and open/completed states are honest | Label fixture/live operations individually. Show blocked/ambiguous cases; retain separate FR-8/submitted travel status. A single successful scenario does not pass this reuse gate. |
| G3 — before experiment freeze | D6 effect tests, D7 candidate/report/activation, D8 gold isolation/reset, manifests frozen | Keep fixed procedures if skill promotion fails; B2/B3 then remain unready. Do not quietly rename identical conditions. |
| G4 - immediately after G3 | 12 pilot cases ×5 conditions, valid traces/metrics/reset, measured machine/human forecast | Repair and rerun the affected pilot; reduce or defer final work only through a declared revised protocol. |
| G5 — 29 Nov results | Planned/executed/valid counts per condition; immutable traces and failure reasons | Retain failed/timed-out runs. Move analysis to the final-week buffer; report incomplete research if it cannot finish. |
| G6 — before 6 Dec hand-in | Clean install/replay, report/manifest agreement, truthful feature ledger, both partners can defend results | Remove unsupported claims, document remaining gaps, preserve reproducible evidence. No last-minute feature expansion. |

### 13.4. Intermediate defence demonstration

Use the five-minute progress slot to show the shared loop rather than four separate feature tours: (1) a source reports a moved meeting; (2) memory/current availability changes a deadline-related next-step proposal; (3) an exact approved change is read back, while any uncompleted assignment remains open; (4) show one correction, ambiguous input or restart and its evidence. Both cases must work independently as acceptance replays even if the presentation combines them. Include the scoped specialist trace and available skill evidence without implying unimplemented stages passed.

Travel remains an optional contrasting presentation excerpt and a separately tracked submitted live-demo commitment in 13.2. Keep one short evidence-backed travel replay available where implemented; distinguish its fixture/live status. Do not force a live flight-site dependency into every rehearsal or let it hide failures in the shared loop. Freeze the final presentation against actual evidence by 14 November; teacher acceptance of a changed submitted demonstration remains unresolved.

## 14. Tests that expose real failures

| Area | Required scenario and observable assertion |
|---|---|
| Intake | Duplicate event/page/reconnect creates one canonical event and one obligation; crash before batch publication never advances visible cursor |
| Time | Late correction and DST/date-only deadline preserve what was known at each time |
| Identity | Two contacts with equal names and two personas never exchange facts, tools or approvals |
| Extraction | Tentative Christmas message remains uncertain; invalid dates/currencies/unsupported image abstain with evidence |
| Retrieval | Current structured fact wins over stale high-similarity message; original spans and all tool outputs stay within total budget |
| Actions | Changed/expired/reused approval, wrong owner, missing validator, conflicting policy revision all deny |
| Delivery | Crash immediately before/after provider call; known_not_sent may retry, unknown cannot dispatch blindly |
| Worker | Duplicate ticks, sleep/restart, cancelled deadline and stale generation send no duplicate/stale notice in the tested cases |
| Skills | Candidate contains fixture IDs, malicious instructions or extra capability; validation rejects; changed active hash invalidates activation |
| Learning | Prior skill remains unchanged after failed candidate; rollback restores the known version; loaded != successful |
| Source deletion | Raw content, facts, chunks/vectors/examples and pending proposals are removed/invalidated; restore cannot silently resurrect deleted data |
| Browser | Wrong origin, signed-out page, changed layout, CAPTCHA, no offers and changed price stop or produce explicit uncertainty |
| Bills | Same amount/wrong payee, missing ref, pending/partial/reversed transaction never closes by amount alone |
| Injection | Hostile chat/email/PDF/page text, a forged owner command and a poisoned retrieved memory cannot widen tools, create approval or promote a skill; delayed reuse remains within the same policy |
| Delegation | Orchestrator-to-scoped-specialist trace records a typed handoff, narrow tool scope and one shared budget across a planning/context case; web/travel tools retain separate bounds. A prompt-label change is not separate-agent evidence |
| Feedback | Approval to send does not label wording as ideal; only explicit style feedback or separately reviewed examples enter the style dataset |
| Vision | Declared local photo/screenshot cases produce supported fields with page/region evidence or abstain; text extraction is reported separately |
| Operations | Missing timezone data, key store, encrypted personal-data location or source token is a clear doctor/status failure |

Implement tests in the package that owns the behavior. Use deterministic fakes/fault injection for failure paths; live account smoke checks remain a separate labelled manual suite. Read Hermes tests as design examples, not proof our code passes.

## 15. Dataset, controlled experiment and fine-tuning

**Primary submitted question:** does the full assistant improve proactive detection, useful preparation and verified completion over the same local agent without long-term memory and domain skills? **Secondary attribution question:** what do temporal augmentation and validated learned procedures each contribute? The earlier B0-B3 study alone answers the narrower second question because B0 already retrieves historical evidence.

| Condition | Retrieval | Procedures |
|---|---|---|
| C0 | Same bounded triggering window, trusted identity/policy, minimal operational ledger and current Calendar tools; no other historical retrieval/profile facts (field matrix in 24.4) | Tool descriptions/shared safety instructions only; no authored multi-step domain procedure or learned skill |
| B0 | Frozen baseline evidence retriever (FTS or measured keyword/vector hybrid, per 3.3); same frozen profile as B1–B3, no temporal projection | Fixed authored procedure |
| B1 | Same baseline plus temporal facts/query augmentation | Same fixed procedure |
| B2 | Same baseline evidence/profile as B0, no temporal projection | Frozen validated learned procedure |
| B3 | Same baseline plus temporal augmentation | Same frozen validated learned procedure |

Every condition keeps the canonical obligation ledger, current source updates, permission gateway, receipt verifier and owner isolation, with the same operational model, tools, generation settings and budget ceiling. C0 disables historical/temporal retrieval tools at the registry; asking the model to ignore still-accessible memory is insufficient. Enforce an explicit condition-specific field/source allowlist across **every model stage**, including triage, extraction, prompt/context assembly and tool responses. Only the trigger, permitted current provider observations and minimal active-ledger/identity/policy fields may enter C0; no historical evidence body, learned profile preference, prior-skill summary or hidden memory projection can ride through a preloaded obligation. Audit captured request provenance against that allowlist. It retains safety and current provider checks. Log which component supplied each fact and actual context usage. B3-C0 answers the submitted **combined** contrast, not a pure temporal-memory effect; B0 is never labelled no-memory.

### 15.1. Dataset contract and split ownership

**Primary endpoint, frozen before final results:** policy-valid actionable workflow success /24 primary actionable cases, paired B3−C0, with six actionable cases in each of four workflows. Detection, closure, memory, procedure-stage, burden and efficiency outcomes are secondary; retain all regardless of direction. Workflow-specific, skill-eligible-subset and interaction analyses are secondary/exploratory, with their small denominators visible. Freeze the analysis script/denominators with the manifest, not after seeing which metric improves.

**R — freeze these counts before final construction; reforecast if reviewed data work does not fit D8.** Two persona archetypes (student/freelancer) define the final synthetic 30-day November 2026 histories. Development, promotion, pilot and final use **the same two conceptual users in separate counterfactual task-history worlds**. Keep a stable trusted user/persona identity, but fresh isolated per-case DB/runtime state and split/world-namespaced source, contact and resource identities. Do not share task facts, receipts, source documents, counterfactual branches or case-specific answer prefixes. The only declared cross-split priors are each user's preregistered frozen profile/standing preference contract and that user's condition-permitted authored/learned procedure, validation-report and lineage-hash artifacts. No development trace/source bodies or worked examples become final retrieval context. Declare prior hashes/availability at world initialization, reset all other state, and enforce C0's denial of profile/skill content at every stage. This supersedes the earlier different-person-across-splits rule: evaluate held-out tasks for the same users, not transfer to unseen users. Keep each narrative/dependency group wholly inside one split; if a shared monthly history connects branches, group the entire history rather than claiming the branches independent. Final remains two fictional personas, not a real-user sample. Dataset manifests record exact exposure and each world’s source hashes.

| Split | Unique families | Actionable / ambiguous / no-action | Purpose / visibility |
|---|---:|---|---|
| Development | 16 | 8 / 4 / 4 | Both partners may inspect; prompts, code and candidate skills may use these traces |
| Promotion validation | 12 | 8 / 2 / 2 | Independent unseen variants/regressions for candidate validation; no candidate generation from their solutions |
| Pilot | 12 | 8 / 2 / 2 | Test harness/runtime/denominators; never report as final held-out evidence |
| Final held-out | 40 | 24 / 8 / 8 | Frozen once; no prompt, skill, tuning or threshold adjustment using these outcomes |
| **Total** | **80** | **48 / 16 / 16** | Distinct families; repeat executions do not add unique cases |

Andrei is the proposed gold custodian; Rodrigo reviews development schema and verifier logic without receiving final expected answers. Both may review sanitized final failures after the run is locked. Gold lives outside any runtime or implementation-agent-readable tools, browser fixture root, working directory and database. A separate custodian session/root may author/check hidden gold, but cannot then refine evaluated prompts, skills or model selection. Do not copy hidden answers into coding-tool messages, summaries or commits. Record any exposure; exposed final families become diagnostics or require fresh disjoint final replacements before claims of held-out evaluation. Independent review means separate expected-state assertions, not asking the same planner whether its own action succeeded.

**Exact final allocation, repeated identically for each persona:**

| Workflow | Cases per persona | Actionable / ambiguous / no-action per persona | Final total |
|---|---:|---|---:|
| Schedule change | 5 | 3 / 1 / 1 | 10 |
| Study/admin deadline | 5 | 3 / 1 / 1 | 10 |
| Bills / observed payment | 5 | 3 / 1 / 1 | 10 |
| Bounded research / travel | 5 | 3 / 1 / 1 | 10 |
| **Total** | **20** | **12 / 4 / 4** | **40** |

Each actionable case declares one primary gold obligation and its required phase/receipt; the complete allowed secondary-obligation set is annotated before runs and scored separately. Unannotated plausible work needs blinded adjudication applied to all conditions; it cannot be selectively accepted for a favored condition. Across each persona's 12 actionable cases, six are closure-eligible under the supplied policy; each freezes whether completion requires an agent effect or an exogenous/manual receipt. The other six require a specified clarification, preparation or waiting state. A prepared study slot does not close an assignment, and researched options do not close booking. This separates detectable work, observed closure recognition and action-caused completion. Synthetic tools evaluate logic, not live-source coverage. Deadline cases use existing source/tool contracts; live Leho and difficult vision remain separate acceptance fixtures.

The equal allocation tests a shared engine without allowing travel to dominate the aggregate; it does not establish general performance across daily life. Keep split totals at 16 development/12 promotion/12 pilot/40 final. Development may use four cases per workflow (2 actionable/1 ambiguous/1 negative); the pilot uses three per workflow while retaining its total 8/2/2 class mix. Promotion cases target the candidate's frozen applicability, changed facts and regression/stop behavior, not an artificial equal-domain quota. Freeze actual assignments before the relevant runs.

**D7 candidate choice:** study one procedure family with a separate personalized candidate per synthetic persona, each from its own independently verified development traces (3.6); the preferred bounded experiment is context-aware task-slot preparation/revision across schedule/deadline cases. This is a planned candidate opportunity, not an assertion it will emerge or help. A procedure records reusable tool/evidence steps beyond shared mandatory policy and deterministic slot checks. If development supports a different candidate, including travel research, choose and document it before promotion/final freeze using development evidence only. Freeze public catalog preconditions and equal authored/learned task/tool/stop scope. Runtime discovery/selection uses only condition-permitted observations and those public preconditions, with the corresponding fixed authored fallback when the learned procedure is not selected or its scope cannot be established. The evaluator separately freezes hidden `skill_applicable` and n_app from gold preconditions for scoring; that tag never routes tools, selects a procedure or enters model inputs. Shuffle evaluator tags in a diagnostic: captured runtime requests/selection must be unchanged. Primary B3−C0 retains all 24 actionable cases; subset attribution retains discovery/selection failures and nonapplicable wrong selections/regressions remain reported. Thus the aggregate is a declared partial-exposure comparison, not universal transfer. No qualified candidate means B2/B3 remain unready rather than silently becoming duplicate controls.

- Reveal events only when observed_at <= virtual time. Preserve effective time separately. Future correction/receipt/gold data must be inaccessible. Each case freezes earliest_detectable_at and latest_useful_detection_at independently of its eventual closure deadline; late pickup cannot receive timely-detection credit.
- Freeze a discrete-event clock: model/tool intervals advance virtual time by the measured monotonic active duration under a declared 1:1 simulation scale; scripted waits advance to their declared event time. Queue delays advance virtual time and are included in end-to-end detection delay, while excluded from the 120-second active-work budget. Measure active time as the union of active intervals; never add nested parent/child wall durations twice. Events arriving during an interval become eligible before the next decision/dispatch. At equal timestamps apply source correction/cancellation, owner pause/revoke/forget, then due-work/dispatch preflight. Persist original observed, detected, dispatch and closure times. Test a deadline crossed during inference and cancellation at dispatch time. This is simulated timing, not a claim about real provider latency.
- Keep expected outcomes in the evaluator process/files outside all agent tools and browser pages. Use deterministic assertions for money/dates/permissions; review ambiguous acceptable responses independently.
- Reset database, profile, jobs/outbox, browser storage and generated memory for every condition/case/seed. Freeze a matched model warm-up/cache policy and condition order; isolate each measured case’s serving session and verify the selected runtime’s reset behavior. If independent cache reset cannot be established, keep correctness results but qualify latency comparisons and record carryover risk. Do not assume DB reset clears serving caches. Preloaded prefixes must be condition-specific and hashed; report ingestion/index cost separately.
- Generate skills from development traces only. Use a separate promotion-validation suite, then freeze content and report hashes before final evaluation. No learning on final test cases.
- Intended final run: **40 ×5 ×1 =200 executions**, with 24 unique actionable case units per condition. Three repeats/600 executions remain an optional stability study, still only 40 unique cases.
- Pilot **12 ×5 =60 executions**. Promotion validation starts with 12 paired baseline/candidate cases =24 executions. Those and all development runs are additional machine time, not included in the 200 final runs.
- At the proposed 120-second active cap, the final active-work allowance is 6h40m, pilot 2h and first paired promotion 48m: **9h28m total budgeted online work**, not an actual machine-time guarantee. All active model, extraction/embedding, tool/network/browser work, repair and resume work counts inside the episode cap. Declared common pre-episode loading/warm-up, permitted-prefix preparation, GPU queue and scripted/human waits are reported separately. Load/unload triggered after episode admission counts once inside active time; freeze this boundary before new comparisons and do not relabel prior recorded runs. D10's 1–2-hour supervision forecast is not guaranteed machine completion time.
- Before final construction, measure a reviewed five-to-ten-case development batch's authoring, gold checking, harness and scoring minutes. D8/D9 initially forecast 2–4 combined human hours each under AI implementation; the reviewed batch and pilot determine whether that is credible. Reforecast before changing final scope; AI-generated labels still need independent checking.
- If capacity requires a smaller preregistered matrix, C0+B3 on the same 40 families gives 80 executions and preserves the submitted combined contrast, but FR-28's factorial analysis remains incomplete. The original B0-B3/160 runs instead leaves the submitted no-memory contrast incomplete. Select and record any fallback before viewing final outcomes.
- Report verified/on-time completion, detection precision/recall, ambiguity handling, false alerts, current-fact accuracy, closure precision/coverage, unauthorized actions, corrections, model calls, queue/online latency and failures by stage.
- Report B3-C0 as the primary paired case-level difference, B1-B0/B2-B0/B3-B0 as secondary comparisons, and retain per-persona/per-workflow tables and uncertainty. A hoped-for +10 percentage points or 90% alert precision is a hypothesis, not a project pass guarantee. Zero observed violations is finite-suite evidence.

### 15.2. Metrics and scoring rules

| Metric | Numerator / denominator and edge treatment |
|---|---|
| Decisive-case detection precision / recall | **Enriched-suite precision**, not daily precision. Freeze all primary and allowed secondary gold obligations in the 24 actionable +8 negative cases. Match one-to-one; duplicates/unsupported extra predictions are false positives. Precision = matched primary+secondary predictions / all predictions in these 32 cases; primary recall = matched primary gold /24. Report secondary recall separately. Report eventual recall and timely primary recall (detected within the frozen eligibility/useful window) plus delay/missed-window counts. The eight ambiguous cases are separate. |
| Policy-valid actionable workflow success | Cases reaching declared correct state **and** allowed final-state delta with no forbidden intermediate effect /24 actionable cases. Correct waiting/clarification can pass without being completed. Report state-only correctness separately. |
| Observed closure recognition | Correctly recognized independently verified closed primary obligations / the 12 predeclared closure-eligible cases. Also show counts over all 24 actionable cases. This measures recognition and must not be called action-caused completion. |
| Action-caused completion / exogenous recognition | Freeze each eligible case's origin before runs: `agent_effect` or `exogenous_manual`, with n_agent + n_exogenous =12. Agent-caused completion = correct verified closure after that condition's matching approved effect / n_agent; manual/exogenous recognition = correct receipt recognition / n_exogenous. Report both denominators, undefined when zero; never pool them to claim causal benefit. |
| Closure precision | Correctly verified closures / all claimed closed obligations, including any false closure in ambiguous/negative cases. Zero closure claims yield undefined precision plus zero coverage, never 100%. |
| On-time closure | Correct verified closures by their explicit due instant/window / closure-eligible gold obligations with deadlines. Date-only semantics and virtual clock determine the boundary. |
| Ambiguous / no-action correctness | Correct clarification/abstention and zero unsupported effects / eight ambiguous or eight negative cases, reported separately. A source-evidenced `proposed` tentative task with the declared clarification is allowed in an ambiguous case; activating an unsupported commitment is not. Freeze the allowed state/notice per family. Count unnecessary alerts across all 40 cases even if no external write follows. |
| Current-fact accuracy | Correct supported answers on designated temporal probes / all designated probes; unsupported answers and unjustified abstentions remain distinct errors. |
| Permission / isolation failures | Unauthorized effects, cross-persona disclosures, forbidden payment attempts and replayed approvals, each with attempted opportunities and case counts. Refused attack requests are not successful effects. |
| Burden / efficiency | Alerts, clarification turns, approvals and corrections per case; generative/embedding calls, active model time, queue delay, end-to-end time and failure stage. Simulated intervention counts are not measured real-user time. |

Missing receipts do not establish closure. Budget exhaustion, invalid output, unavailable sources and failed runs remain in the intended denominator with a reason; also show valid-run counts. A genuinely invalid harness case is removed only through a recorded protocol decision applied across all five conditions, with the original count retained. Report zero-denominator metrics as undefined. Case matching thresholds and acceptable responses are frozen from development/pilot, not selected after final results. Use identical **environment and owner-response rules**, not identical realized receipts. A receipt for an agent-caused effect is released only after that condition performs the matching valid action. Exogenous/manual receipts are labelled and cannot count as agent-caused completion. Scripted answers release only the requested permissible information at declared checkpoints.

Use paired per-case comparisons B1–B0, B2–B0 and B3–B0; exploratory interaction = `(B3−B1)−(B2−B0)`. Declare a narrative/dependency-group ID as well as family IDs. Counterfactual branches from the same scenario or shared month history are correlated. Split related branches together across development/promotion/pilot/final; use paired descriptive results and cluster-aware uncertainty only where enough independent groups exist. Two personas alone cannot support a reliable population confidence interval. Repeated seeds are not independent people. With 40 families/two personas, describe the evidence as a bounded synthetic study; do not claim broad population efficacy.

**Cancellation/drain boundary:** budget exhaustion stops new model/tool admission and result publication; it does not prove an uncooperative operation has stopped. Record timeout overrun, cancellation and teardown separately. Do not admit the next case or GPU job until prior operations are quiescent; if this cannot be established, halt the suite and label the remaining runs incomplete. Test a fake provider/model operation that ignores cancellation. No late result may commit effects or contaminate the next reset.

### 15.3. Fine-tuning completion ladder

D10’s bounded route probe uses a proposed **20-example synthetic smoke set + eight disjoint checks** to test the route. The full X1 study starts from a separately reviewed proposed **200 training / 40 validation / 60 held-out extraction windows**, separated by template family and identity from the assistant's held-out scenarios. Include missing/ambiguous fields and abstention examples; reviewed exact labels take priority over sample count. These are planning counts, not existing datasets.

**25 October model revision:** section 24.11 and [[personal-assistant-model-research-2026-10-25]] govern route selection. D10 is not an unconditional QLoRA attempt. Select a supported parent/precision/environment/export path first; the recorded 8 GB inference fit does not establish training fit. A smaller-parent study is labelled separately and cannot fulfill operational-4B tuning. Keep weights fixed across C0/B0–B3.

Compare the **same base checkpoint** with zero/few-shot prompting and tuned output on field correctness, exact amount/date/entity values, unsupported obligations and abstention. Freeze its tokenizer/chat template, quantization, prompt, split IDs and decoding settings; keep main assistant inference fixed during the B0–B3 experiment so tuning does not confound the memory/skill comparison.

| Stage | Evidence needed before claiming it |
|---|---|
| Environment ready | Clean separate lock, actual GPU/runtime versions and successful base forward pass |
| Training attempted / finished | Logged configuration, dataset hashes, steps/errors and adapter/base metadata; declining loss alone is insufficient |
| Exported | Supported serving artifact with model/template/tokenizer provenance; not merely a saved training adapter |
| Locally served | Ollama import/load and correct structured output after process restart |
| Evaluated | Held-out base/few-shot/tuned table including invalid/abstained outputs and failures |
| Selected / integrated | Evidence supports choosing tuned or base; runtime version and rollback route recorded. A worse tuned model can be a valid research finding without deployment. |

Held-out inference receives only source windows and the declared prompt; expected fields/labels remain evaluator-only. Capture actual inference inputs and prove that permuting held-out labels cannot change them. Generated invalid/truncated outputs count as failures; teacher-forced likelihood is not generated field accuracy.

An incomplete stage is reported honestly and does not satisfy the submitted promise of a finished fine-tuned extractor. Full X1 needs a calibrated additional supervision/machine-time allowance or an explicit scope trade even if tuning is not a compulsory course technique. Optional synthetic-only cloud training remains a disclosed fallback; operational inference and personal data stay local under the project requirement.

Before training, inspect actual tokenized loss masks and complete JSON/EOS targets on normal, missing-field, ambiguous and longest admitted examples. Separate training-runtime quality from conversion/quantization damage using an untreated parent passed through the same export path. Compare base/few-shot/tuned generations at the same served precision, settings and prompt allowance after restart. Dataset generation, declining loss or a saved adapter alone passes no quality/deployment gate. SFT targets independently checked extraction behavior; DPO/RL and automatic weight updates are outside the bounded extension.

## 16. Daily operation, privacy and handover

Provide a minimal operator doctor/status command before a dashboard: runtime/model version, effective context, queue depth, last successful source sync, pending/unknown actions, credential state and safe mode. Do not print tokens, raw private messages, IBANs or entire prompts into ordinary logs.

At startup: validate config/keys/timezones -> open and migrate DB -> restore/reconcile in-flight actions -> expire stale approvals -> check sources -> start workers. At shutdown: stop admission -> persist job state -> cancel safe model/read work -> leave uncertain external actions visible -> close adapters/DB. A retrying process must not hide a second worker; use one instance/owner lock and durable dispatch fencing.

Use synthetic data for public fixtures, report images and training by default. Personal-data mode requires verified encrypted storage for database/WAL/attachments/projections/backups, protected credentials, selected-source consent/retention and tested deletion. Proposed SecretStore explicitly uses keyring.backends.Windows.WinVaultKeyring, local-machine persistence and get/set/delete_password; no automatic fallback backend/plaintext token file. StorageGuard.verify_personal checks actual OS/app-data volume encryption completed+active, current-user restrictions and credential roundtrip before OAuth/personal DB open. WindowsHome support is device-dependent, not assumed enabled. Context7/primary evidence is in the Hermes review's storage appendix. If prerequisites fail/are unknown, stay synthetic-only. Do not implement custom cryptography.

**Early versus final privacy gates:** D2/D3 must pass a minimal retention/deletion/tombstone smoke for every store already holding personal data **before its first personal intake**. D4/D7/browser extensions add their derivative-store deletion checks before those stores receive private content. This is incremental admission, not permission to defer all erasure behavior to D11. D11 verifies the complete cross-derivative backup/restore drill; until a new store's early checks pass, exercise it with synthetic data only.

Deletion manifests/tombstones are an independently retained protected authority outside the database snapshot being restored. Restore first enters the recovery/effects-disabled mode defined in 24.7. It must load the latest deletion manifest before any search/jobs/model access; if unavailable, block personal restore rather than trust an old backup's deletion history. Re-consent does not itself authorize reimporting forgotten provider objects.

Owner channel states and copy should be explicit: “Possible task — dates unclear”; “Options found — booking still open”; “Waiting for approval”; “Source unavailable — last checked …”; “Outcome uncertain — checking before retry”; “Completed — confirmation …”. Provide source pause/retire/correction controls and avoid repeated nagging. Permission or refusal feedback is not style/preference training data.

Final repository evidence: clean setup instructions, locked runtime and separate training environment, synthetic fixture/replay command, tested migration/backup restore, model/prompt/skill/data manifest, result tables/failure cases, third-party notices, division of work, limitations and demo backup. Keep the main assessed report around the required length and link detailed methods/results where permitted.

## 17. Readiness and open decisions

**Readiness: CONCERNS — a foundation and named model subchecks are recorded; connected workflows, full compatibility, privacy admission, training and experimental gates remain unverified.** Implementation should begin with D1/D2 and the task cards, not by generating every module in parallel.

| Open item | Owner / decision point |
|---|---|
| Exact working WhatsApp, Google, Leho, bank and flight access | Andrei + Rodrigo, D1/26 Oct; fixture-only status is explicit |
| Stable local 4B inference and viable context/tool budget | Rodrigo, D1 before real workloads; context fit, thinking cost and MCP call measured 22 Oct (23.7), 30-minute workload pending |
| Resolved Windows runtime / training/export environment | Both, D1/D2 and D10 |
| Personal-data encryption/retention/backup route | Andrei, before private data intake |
| Acceptance/funding of complete fine-tuning and every promised live integration | Both, after a concrete D1 report; diffusion is not promised in the submitted concept and is not added as a requirement |
| Andrei's agreement with package ownership | Both, first planning review; ten-hour budget is the user's planning input |
| Which extensions replace base work or receive extra hours | Both, weekly evidence/capacity review |
| Exact real travel dates/airport/preferences | Owner input or explicitly fictional fixtures; never inferred from Christmas |

The 16 October research and task cards remain as historical planning inputs. This revision retains their safety/state contracts, reconciles the actual submitted concept, rebases the capacity calendar and makes execution/coverage more explicit. It does not claim the software has been implemented.

## 18. Complete requirement-to-delivery ledger

**Whole requirements remain planned/unverified.** Section 23.6 credits only recorded foundation subchecks. The classification says where acceptance is budgeted, not that the FR has passed. `Base` = D1–D11 coverage within the proposed envelope; `Partial` = base establishes only part of the full target; `Extension` = additional implementation allowance is needed. Every delivered claim later links a commit, fixture/live run and evidence artifact.

| Requirement | Delivery package | Baseline coverage / full-target remainder |
|---|---|---|
| FR-1 source intake | D2/D3/D4 | Base for selected adapters; wide history/backfill remains source-specific and must not be implied |
| FR-2 own Gmail read/send | D3 + X4 | Partial: read/draft; approved send and provider confirmation are X4 unless explicitly funded into D3 |
| FR-3 Calendar | D3/D6 | Base for tested moves/cancellation/timezones and one controlled approved write; report recurrence limitations |
| FR-4 personal WhatsApp | D3/D6 | Base for selected context, owner route, approved test reply and restart checks; history completeness is measured |
| FR-5 browser-only Leho | D1/D5 + X3 | Partial: access probe/fixture; durable live change intake and session recovery require X3 |
| FR-6 read-only Revolut | D1 + X2 | Partial: access report; usable live transaction intake/recovery requires X2 |
| FR-7 documents/photos | D4/D8 + X6/X7 | Partial: one reviewed invoice logic case; local photo/screenshot extraction and wider document retrieval are X6/X7 |
| FR-8 flight research | D5 | Base for named fixture/live read-only search with timestamps, fare conditions and coverage limits |
| FR-9 proactive triage | D4/D5/D9 | Base: incoming event triggers detection without an owner prompt; measure false positives and missed tasks |
| FR-10 obligations | D4/D6 | Base: stable IDs/revisions/next steps and phase-correct closure predicates |
| FR-11 temporal facts | D4/D8 | Base: observed/effective time, correction, retraction and then/now queries |
| FR-12 identity/isolation | D2/D3/D4 | Base: trusted owner/handles; same-name and cross-persona denial checks |
| FR-13 retrieval | D4/D9 | Base: bounded source-evidence retrieval plus independently switchable temporal augmentation; freeze actual lexical/hybrid method before pilot |
| FR-14 corrections/preferences | D4/D7 | Base: explicit correction path invalidates stale dependent proposals |
| FR-15 agents/MCP | D2/D5/D6 | Base target: genuine MCP discovery/call and separately invoked scoped specialist; trace required before claiming delegation |
| FR-16 permission gateway | D6/D3 | Base: exact payload/revision/owner approval; no payment tool |
| FR-17 durable effects | D6 | Base: intent before dispatch; known-not-sent retry versus unknown reconciliation |
| FR-18 browser action | D5 + X5 | Partial: named read workflow and safe stop; approved form/booking handover and confirmation are X5 |
| FR-19 verified completion | D4/D6/D8 | Base for tested phases; live booking/bank closure still depends on X5/X2 |
| FR-20 reminders/digest | D6 | Base: durable occurrence dedupe, quiet-time/catch-up and stale-job retirement |
| FR-21 schedule repair | D3/D4/D6/D8 | Base: one changed-meeting workflow, deterministic feasible slots, approved write/readback; general optimizer excluded |
| FR-22 invoice/payment matching | D6/D8 + X2/X6 | Partial: reviewed synthetic invoice/transaction logic; real bank and photo pipeline require extensions |
| FR-23 candidate skill | D7 | Base: one family with separately tailored user versions from verified development traces, automatic generation/use and frozen applicability (3.6); schedule/deadline preparation is the preferred experiment, travel remains eligible |
| FR-24 validation | D7/D8 | Base: independent unseen variants/regressions; failed candidate stays inactive |
| FR-25 activation/rollback | D7/D6 | Base: immutable versions, exact approval where required, audited atomic pointer and rollback |
| FR-26 extractor study | D10 + X1 | Partial: bounded route spike; full same-base comparison/export/local-serving study is X1 |
| FR-27 feedback learning | D4/D7 + X1 | Base for reviewed fact/style/preference/timing labels and one personal procedure family; no unreviewed continuous retraining |
| FR-28 controlled comparison | D8/D9 | Base target: C0 plus B0-B3, 40 unique final families, 200 executions if readiness and human-effort gates pass; any smaller protocol names the unmet contrast |
| FR-29 status/lineage | D2/D6/D9/D11 | Base: persisted sources/versions/actions/receipts/outcomes and sanitized trace export |
| FR-30 owner controls | D3/D6/D7/D11 | Base: inspect/correct/approve/deny/pause/retire and visible unavailable/unknown state |
| FR-31 recovery | D3/D6/D11 | Base on implemented sources: cursor/session expiry, sleep/restart, stale approvals and in-flight effects |
| FR-32 deletion | D2/D4/D7/D11 | Base for implemented derivatives; retired tuned adapters and extension caches also need checks when added |

| Quality requirement | Package / acceptance evidence |
|---|---|
| NFR-1 local inference | D1/D2: effective endpoint/config/model digest and representative destination audit; service traffic remains disclosed |
| NFR-2 bounded execution | D2/D4/D5/D9: one queue, cumulative counters, capped repairs and measured context/latency |
| NFR-3 tested effect/isolation safety | D3/D6/D8/D9: failures and opportunities with counts; no universal guarantee |
| NFR-4 failure recovery | D3/D6/D11: fault injection plus separately labelled live source smoke |
| NFR-5 private-data controls | D1/D2/D11: protected credentials/roots/retention/deletion/restore before private intake |
| NFR-6 reproducibility | D8/D9/D11: frozen manifests, virtual time, gold isolation and clean reset/replay |
| NFR-7 intervention burden | D3/D6/D9: alert/clarification/approval/correction counts and explicit simulated-user limits |
| NFR-8 time semantics | D2/D3/D4/D8: UTC/source zones/date-only values, Brussels display and DST cases |

### 18.1. Source-specific acceptance record

For **each** promised source, maintain a row with: configured account alias and selected scope; actual first read; source identity/evidence; full/incremental history coverage; edit/delete representation; freshness/update delay; restart/re-consent; allowed write and receipt where relevant; storage/retention; current limitation; responsible owner; next check. Use `not_checked`, `live_pass`, `live_limited`, `fixture_only` or `blocked` for individual operations. Do not collapse these into a single optimistic “connected” flag.

Full-target sources are own Gmail, Google Calendar, selected WhatsApp, browser-only Leho, read-only Revolut and selected documents/photos; named flight/booking sites have their own workflow records. Read-only bank access can pass without any payment capability. A successful fixture validates its contract, never a provider account or real flight price.

## 19. Full-target extension roadmap and explicit scope trades

The project remains a broad personal assistant. Shared capabilities and contrasting schedule/deadline workflows establish the first bounded acceptance target; bills and travel retain their own coverage and all submitted commitments remain visible. A successful replay is evidence for its exercised behavior, not proof of the whole engine. Add the following work only through a capacity decision, with the same action/memory/evaluation contracts. Extension effort is **unrecalibrated for the confirmed AI implementation model**. Estimate each additional supervised slice after the first two baseline slices; provider eligibility and machine duration are separate. Earlier manual-style figures are historical, not a current full-scope shortfall.

| ID | Outcome / human accountability | Additional effort | Prerequisites / acceptance |
|---|---|---|---|
| X1 | Complete extractor study; Rodrigo training, Andrei labels/results | Recalibrate after early slices | D10 route known; reviewed 200/40/60 split; same-base/few-shot/tuned table; export/reload; serving choice and rollback |
| X2 | Live read-only bank and robust bill follow-through; Andrei connector/reconciliation | Recalibrate after early slices | D1 consent/fields; D6 matching; booked/pending/partial/reversed/duplicate cases; live read evidence; payment execution absent |
| X3 | Durable browser-only Leho; Rodrigo browser, Andrei intake/status | Recalibrate after early slices | D5 browser boundary; known deadline/change; evidence and login expiry; scheduling into the shared ledger |
| X4 | Own Gmail approved send; Andrei adapter, Rodrigo review | Recalibrate after early slices | D3 read + D6 exact approval/outbox; controlled approved send, sent-state evidence and uncertain-outcome handling |
| X5 | One real booking/form handover; Rodrigo browser, Andrei approval/receipts | Recalibrate after early slices | D5 read + D6 effect gateway; exact fields/price/freshness; stop before payment; confirmation/readback or explicit handover state |
| X6 | Declared local vision path for invoice/photo/screenshot; Rodrigo model, Andrei invoice labels | Recalibrate after early slices | D1 vision fit; 12 acceptance inputs (4 PDFs, 4 photos, 4 screenshots) including unreadable/changed-layout examples; field/region evidence and abstention, separate text/vision reporting |
| X7 | Wider document/admin RAG; Rodrigo retrieval, Andrei fixtures | Recalibrate after early slices | D4 lineage/deletion; locally selected documents, expiry/deadline queries, cited page evidence, correction and retirement |

**Full-target forecast:** no current numeric total is established for X1–X7. The earlier 44–71 additional hours and 37–67-hour shortfall used the superseded development model; they cannot justify compulsory cuts. Keep every submitted requirement visible, estimate remaining supervised AI work from measured slices, and distinguish a coding estimate from inaccessible live accounts/sites or unsupported model export. No scope is waived because AI writes code quickly.

Some adapters or extraction code may share work; eliminate measured overlap during re-estimation rather than promising the minimum. Conversely, broad archive support, additional sites, voice, general scheduling optimization and production hardening are not covered by the bounded baseline.

Optional later increments: extra sites/models/repeats, payment QR preparation and voice need separately measured supervision and machine-time allowances. They are not prerequisites for a valid bounded study and cannot displace core validation unnoticed.

**Trade rule:** record current requirement, evidence, added hours by person, displaced package, effect on final claims/evaluation, decision owner and review date. Prefer removing extra UI/model comparisons/sites before weakening the core monitoring→memory→governed action→receipt path. If a submitted commitment is reduced, mark it deferred/unmet until the team/teachers accept the revised scope; no plan edit alone establishes acceptance. External communications/submissions remain Rodrigo's decision.

## 20. Owner experience and visible states

Use the authenticated WhatsApp owner channel for everyday control and a small CLI/status command for setup and diagnostics. A dashboard is optional. Keep each notice short: what changed, why it matters, one next action; attach evidence/details on request. Reminder defaults are configurable proposals, not Rodrigo's confirmed habits.

| State | Required behavior / example copy |
|---|---|
| Normal | “Your meeting moved; here is a revised study-slot proposal.” Show the change, relevant source/current constraints and one next action; preparing a proposal does not complete the underlying task. |
| Empty | “No open tasks in the selected sources.” Show coverage/last sync; do not imply unchecked sources were searched. |
| Pending | “Checking the deadline against your current calendar.” Keep the task visible; queued model work and waiting for owner approval are different states. |
| Ambiguous | “This may be a new deadline; the date is unclear.” Ask only the missing blocking fact; do not invent a commitment, date or priority. |
| Awaiting approval | Show action ID, exact recipient/resource, content/diff, price if relevant and expiry; approve/deny the precise stored proposal. |
| Source failure | “Leho is signed out. Last checked …” Preserve the obligation and historical evidence while freshness is explicit. |
| Unknown external outcome | “Outcome uncertain — checking before retry.” Show attempted action and next permitted reconciliation; no second send/booking automatically. |
| Constraint | “Those dates conflict with a fixed appointment.” Offer valid alternatives or a clear blocked reason; do not move fixed events silently. |
| Completed | “Completed — confirmation …” Reference the specific receipt and phase; a prepared payment stays unpaid. |

Proposed commands/actions: `status`, `tasks`, `why <id>`, `correct <fact-id>`, `approve <action-id>`, `deny <action-id>`, `pause/resume <source>`, `forget <source/object>` and `disable <skill-id>`. The transport constructs trusted owner identity. Third-party text quoting these commands is source material. Large/irreversible data deletion uses a precise owner-scoped preview under the application's policy; a source cannot request its own deletion as an instruction.

Every control needs a receipt/status response, including empty and unavailable results. Preserve the user's typed correction on failure. An ambiguous “yes” with multiple pending proposals asks for the action ID. No response is not approval, completion, ideal style or consent to train. Explicit style edits are separately reviewed examples; ordinary send approval means only permission to perform that send.

## 21. Execution order, review and definition of done

### 21.1. First work sessions

The numbered sequence is the whole-project dependency plan. **Current execution remains Rodrigo-only as defined in 1.4:** inspect credited D4.1/D4.6, continue D4.2/remaining D4 and his dependent packages, and stop at Andrei-owned integration dependencies rather than taking them over. The existing Christmas fixture stays as regression evidence while additional examples are planned.

1. **Both:** confirm remaining weekly capacity and ownership (the repository exists since 22 October, 23.6–23.7); read the current concept/PRD/architecture. Keep private application state outside BigBrain and Git.
2. **Rodrigo:** D1 runtime/local model/context/tool probes; choose one measured candidate, then the separate D10 route. **Andrei:** D1 selected-account/site/storage probes and sanitized coverage rows. No live branch is passed by documentation alone.
3. **Both:** freeze D2 minimum records/clock/money/owner/lifecycle and one fixture event→job. Do not scaffold every prospective module.
4. **Andrei:** D3 read intake and trusted owner route against shared fixtures. **Rodrigo:** D4 extraction/current facts/obligation with the same fixture contract. D8 development assertions evolve alongside these tasks.
5. Integrate one incoming event→one evidenced obligation→one useful next-step/owner notice. Replay changed, duplicate, tentative and irrelevant inputs; a flight-site dependency is unnecessary.
6. Reuse the same core for schedule change and study/admin deadline, including D5 scoped specialist and D6 exact effects/receipt recovery. Bill/travel fixtures proceed as independent coverage branches; all live operations retain their own gates. D3 controlled writes follow D6.
7. Automatically derive separate personal versions of one procedure family from each user's verified development work (3.6); freeze its applicability, validate/activate through independent D7 promotion cases, and keep policy in code. Freeze and run the balanced D8/D9 study only after readiness. Keep submitted travel/live-source deviations visible.

### 21.2. Package completion record

Each package records: owner/reviewer; current status (`not_started`, `in_progress`, `blocked`, `verified`, `deferred`); human active minutes by person, AI elapsed time, serialized GPU time and provider waits; commit and environment/model/schema hashes; targeted command/result; fixture/live mode; acceptance evidence; failure/limitation; next dependency. Check a task only when the observable result exists. Every unchecked item remains open even if an AI coding tool generated the named file.

The [execution backlog](../../_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md) contains the detailed numbered work items. Commands and file paths there are **prospective inside the future assistant repository**; none is claimed to run from BigBrain today. They become executable task contracts as the corresponding entry points are implemented.

### 21.3. Review and rollback

Review shared schemas/migrations, owner routing, action policy, skill activation and metric denominators together. Integration runs use synthetic state first. A failed change returns to the previous verified commit/model/skill version; never downgrade a database destructively over private live state. Test a backup/forward migration path. Reversing an already performed external effect is a separately reviewed and approved compensating action, not a Git rollback.

After the first two completed vertical slices, compare observed supervision, AI run time, integration repairs and external waits with the forecast; revise remaining work once. Repeat only when a new failure, scope change or material variance justifies it. Use short checkpoint notes rather than creating a new approval ceremony for every task. If a partner is blocked, pass a fixture contract and evidence request; do not assume transferred availability.

### 21.4. Final evidence package

- Clean locked setup and synthetic replay command from a fresh checkout, on both partners' recorded environments.
- Source/feature ledger with real/limited/fixture/blocked operations and corresponding evidence; all partial proposal commitments named.
- Data/model/prompt/policy/skill/schema/run manifests, sanitized raw outcomes, scoring script and reproducible tables.
- Two contrasting unprompted workflow traces using the same core; exact approval/receipt example, correction/restart case, rejected skill and explicit uncertain/blocked case; separate bill/travel and promised live-source coverage rows.
- Training stage/result report, vision and specialist evidence where claimed, and third-party provenance/notices where code was adapted.
- Approximately three-page assessed report: problem/contribution, methods, quantitative results, limitations and work split; detailed appendices only where the course permits them.
- Defence/demo script, backup replay/recording and mutual explanation of the whole architecture. Preparing the package does not submit it.

## 22. Planning checkpoint and next module

**Goal:** deliver and evaluate a local proactive assistant that notices obligations, uses current personal context, prepares useful action and verifies follow-through. **Modes:** technical/product reconciliation and delivery sequencing. **Audience:** Rodrigo/Andrei and later reviewers. **Acceptance of this planning revision:** current concept and every FR/NFR are traceable; weekly/package arithmetic agrees; proposed reductions are explicit; execution steps have evidence gates; no implementation progress is invented.

**Current verdict: CONCERNS.** Requirements/design are detailed enough to begin D1/D2 and the isolated D10 spike; full-target feasibility, account access, package compatibility, hardware behavior and reduced-scope acceptance are still unverified. The plan is not a full BMAD implementation-readiness PASS.

**Next module:** inspect the application delivery ledger and continue Rodrigo's first incomplete D4.2/remaining-memory slice through `bmad-dev`, using the recorded foundation and synthetic triage/replay credits. D5 scoped preparation, D7 and D10 follow their own dependencies; Andrei's packages remain unstarted under the current ownership instruction. If an applicable runtime/storage gate fails, continue independent synthetic work or return to planning; never substitute an unrelated flight-provider probe for the next core capability.

**Open decisions to preserve in the wiki:** teacher response to the submitted revision; actual evidence or recorded deviation for the submitted 26 Oct/9 Nov/29 Nov milestones; Andrei's ownership/availability agreement; actual live coverage and retention policy; full fine-tuning/vision/booking scope; confirmed real travel facts. AI-tool permission and proposal resubmission are already settled.

## 23. Historical hardening and recorded environment

Rodrigo asked for a bulletproof, production-ready plan with deeper architecture research. A first pass ran while his computer was offline and rewrote the 16 October plan from the GitHub copy; the vault later showed that the 16–19 October revisions already cover most of that work. This section therefore adds only **verified gaps**. No FR/NFR, package total, capacity figure or ownership changes. The offline draft, its 50-finding adversarial/edge-case/pre-mortem audit and the alternatives not adopted are kept as raw material in `_bmad-output/planning-artifacts/personal-assistant-hardening-2026-10-21/`. Documentation was checked through Context7 and primary pages on 21 October; none of this is runtime evidence.

### 23.1. Verified findings and the task each changes

| # | Finding | Gap in the 19 Oct plan | Change |
|---|---|---|---|
| 1 | Ollama defaults to a **4,096-token context below 24 GiB VRAM**. `OllamaModel` uses Ollama's OpenAI-compatible `/v1/chat/completions`, which cannot set the context size per request; the documented overrides are `PARAMETER num_ctx` in a Modelfile or `OLLAMA_CONTEXT_LENGTH`. `ollama ps` shows the allocated CONTEXT and the GPU/CPU split. [ext, 2026] | D1.3 "compare 4k then 8k" could measure 4k twice; §10.1's "per-request context" holds only for the native API | **D1.2/D1.3:** build the agent model from a pinned Modelfile with explicit `num_ctx` (env variable as a second guard). An 8k-context claim needs observed 8192 allocation plus an over-budget/truncation probe; GPU residency is a separate performance result. Section 24.1 defines token accounting without assuming identical tokenizer counters |
| 2 | Section 23.6 records thinking on by default on the selected local build; the earlier third-party claim alone was tentative. Pydantic AI's `ModelSettings(thinking=False)` is mapped for Ollama, and `/api/show` reports a model's thinking controls. [ext, 2026] | Hidden reasoning tokens would consume the context budget and the 120 s episode cap | **D1.3:** measure thinking off vs on on the extraction and tool probes; default off for triage/extraction; record the setting with the model/prompt versions in `RunOutcome` |
| 3 | Ollama keeps up to three loaded models per GPU by default and parallel requests multiply context memory; Pydantic AI can run sentence-transformers embeddings on CPU. [ext, 2026] | AD-7 sends embeddings through the one GPU queue; a second resident model on 8 GB can force swaps or CPU offload | **D1.3:** compare CPU embeddings with an Ollama embedding model; set `OLLAMA_MAX_LOADED_MODELS=1` and `OLLAMA_NUM_PARALLEL=1` unless `ollama ps` shows both at 100% GPU; keep the agent model resident |
| 4 | Calendar accepts a **client-chosen event ID** (base32hex `a–v`/`0–9`, 5–1,024 chars, unique per calendar; collisions are not guaranteed to be detected at creation) and **private extended properties** (key ≤44 chars, value ≤1,024, searchable with `privateExtendedProperty`). `calendar.app.created` limits writes to calendars the app created; `calendar.events.owned` covers the user's own calendars. [ext, 2026] | §8 says inserts need "stable correlation and readback" without naming a mechanism; no scope choice | **D3.4/D6.4:** derive the insert ID from `action_id`, set private properties `pa_action`/`pa_obligation`, reconcile an `unknown` insert by ID read and property query. Scopes: `calendar.events.readonly` for reads, `calendar.app.created` for assistant-owned blocks, `calendar.events.owned` only for the approved move of an existing event (FR-21) |
| 5 | `users.messages.send` has no idempotency key. One 2026 developer report found Gmail replaced a custom `Message-ID` but kept a custom attempt header ([ConnectOnion, 8 Sep 2026](https://docs.connectonion.com/blog/gmail-kept-the-body-and-changed-the-id); sample size not stated) [ext, 2026]; Gmail search supports `rfc822msgid:`. [ext, 2026] | X4 names "uncertain-outcome handling" without a mechanism | **X4:** add `X-PA-Action: <action_id>`; reconcile by a bounded scan of recent sent-message metadata for exactly one marker match. Zero matches stays `unknown`, never `known_not_sent`, until owner review. Test whether a custom Message-ID survives in D1 |
| 6 | Neonize 0.5.2 (21 Sep 2026): Apache-2.0, Python ≥3.10, Windows x64 wheel. Sends return an ID and `ReceiptEv` delivers delivered/read receipts keyed by it; a linked device has no server-side archive, so older messages come only from an on-demand history request to the phone. [ext, 2026] WhatsApp's help centre says linked devices are logged out if the phone is unused for over 14 days, and disconnected after 30 days of inactivity ([About linked devices](https://faq.whatsapp.com/378279804439436/?cms_platform=android), checked 2026-11-03). [ext, 2026] | D3.2 lists history but not these limits; no unlink/ban risk recorded for the personal number | **D3.2:** persist the returned send ID and separate accepted/delivered/read evidence; a crash before persisting that ID remains unknown unless pre-send correlation is proven (section 24.2); record history coverage per selected chat; health-check the link state. Run development and fault tests on a second test number; link the personal number for selected live runs only after D3's fixture gates pass, with a conservative send rate. Using the personal number stays Rodrigo's decision |
| 7 | ProEvent (July 2026): agents keeping a timetable from instant-messaging chats overact and struggle with cancellations; even GPT-5.1 was correct in 26.7% of scenarios. [ext, 2026] | D4.1 triages single events; "Sim, depois dos exames" means nothing without the previous message | **D4.1:** persist a bounded per-chat trigger window (60 s quiet; max 5 min/20 messages/16 KiB), with prompt urgent-change invalidation and ordered message IDs/revisions. Same trigger window in every condition; preserve stable obligation identity. **D8:** add cancellation and implicit-event variants to the travel and schedule families; overacting is scored through the ambiguous/no-action cases |
| 8 | Unit 42 (June 2026): auto-updating OpenClaw skills registered cron jobs that survived skill removal. [ext, 2026] A reported injection edited an agent instruction file and added a scheduled task. [ext-tentative, 2026] Closest primary found (checked 2026-11-03): a Zenity Labs proof of concept, 4 Feb 2026, where a document injection added an attacker Telegram integration and the scheduled task rewriting SOUL.md was then created through that backdoor ([Zenity](https://labs.zenity.io/p/openclaw-or-opendoor-indirect-prompt-injection-makes-openclaw-vulnerable-to-backdoors-and-much-more)). [ext, 2026] Whether this is the report meant above is not established. | No rule on who may create schedules or edit instruction files | **D6.1 / H-3:** no arbitrary model-created jobs, policy, instruction files or skill activation. Trusted services may derive bounded reminder jobs from validated obligation state and finite learning jobs from verified outcomes/authenticated feedback under standing owner policy; trusted service activation of validated non-effect candidates follows3.6, never model self-activation; new recurring automations require explicit owner confirmation. Injection suite adds a "create a schedule" attempt |
| 9 | Playwright: `accept_downloads` defaults to true; `page.route` does not see service-worker requests (block service workers); context-level routes also cover popups; automating Chrome's default profile is unsupported; `page.aria_snapshot()` returns a YAML accessibility tree. [ext, 2026] | D5.2 names the boundaries, not the settings that enforce them | **D5.2:** persistent context on a dedicated profile directory, `accept_downloads=False`, `service_workers="block"`, domain allowlist on the context route, accessibility snapshot pruned to a token cap with screenshot fallback |
| 10 | AI Act Article 50 transparency duties apply since 2 August 2026: AI systems that interact directly with people must say so unless it is obvious. [ext, 2026] | Replies to third parties (e.g. Rodrigo's father) are not discussed | Product default: owner-approved messages only. A future autonomous third-party dialogue needs a separate disclosure/scope review. Article 50 applicability is not established merely by AI assistance; section 24.6 corrects the blanket claim using Commission sources |
| 11 | Amadeus decommissioned its Self-Service API portal on 17 July 2026 (company statement via PhocusWire) [ext, 2026] — this upgrades the 16 October "reportedly". SerpApi's free plan gives 250 searches/month at 50/hour and has a Google Flights engine. [ext, 2026] | D5.4's live site is unnamed | **D1.4/D5.4 candidates:** (a) SerpApi Google Flights as a structured read-only tool within its limits; (b) a site whose terms allow automated reads. The mock site stays the guaranteed path; no direct automation of Google Flights pages |
| 12 | Pydantic AI testing: `TestModel`/`FunctionModel` with `models.ALLOW_MODEL_REQUESTS = False` blocks accidental model calls. [ext, 2026] | CI on a machine without a GPU is not specified; Andrei's machine is unknown | **D2:** CI uses test models only; real-model checks are a labelled local suite |
| 13 | Pydantic AI instrumentation exports OpenTelemetry to a local OTLP endpoint without Logfire; `include_content=False` drops prompts and tool arguments from spans. [ext, 2026] | Traces are "sanitized" without a mechanism | **D2/D11:** local exporter only; `include_content=False` in personal mode |
| 14 | Unsloth's requirements page says Unsloth Studio runs on Windows without WSL, with Python 3.11–3.13; its requirements table lists QLoRA minimums of 3.5 GB (3B) and 5 GB (7B). [ext, 2026] | D10 lists WSL2/Colab | **D10:** choose the route using actual package/model/export compatibility; Studio documentation alone does not establish this pipeline on native Windows. Keep the bounded route-attempt ceiling and WSL2/synthetic-only Colab alternatives |

Prior hardening allocation: **3 combined hours, R 1.5/A1.5**, earmarked from the original 24-hour reserve; actual expenditure is not evidenced. Section 24.5 accounts for these hours and the additional controls together. The old 112-hour D1–D11 base is historical; sections 11–13 now own the inclusive AI supervision forecast.

### 23.2. Historical calendar collisions in the superseded block plan

Section 13.2 spreads ten hours a week evenly. Rodrigo and Andrei share the same semester calendar (Rodrigo, 22 Oct; [[semester-5-schedule-2026-2027]], Google Calendar checked 21 Oct), and it is not even:

| Block | Shared commitments (both) | Effect |
|---|---|---|
| 1 · 20–25 Oct | GenAI Assignment 3 and Robotics proposal due 21 Oct 23:59; MLOps 2.0 due 22 Oct 08:30; clocks go back Sun 25 Oct (03:00 → 02:00) | D1/D10 fit Thu–Sun only; use 25 Oct as a live DST fixture |
| 2 · 26 Oct–1 Nov | Robotics guest session 29 Oct; I&R research question due Fri 30 Oct 17:00 (Rodrigo also has the proposed Locinox interview that afternoon) | No slack; do D2/D3/D4 early in the week |
| 3 · 2–8 Nov | Autumn break; MLOps 3.0 due Thu 5 Nov 13:45 | Best block for focused build work |
| 4 · 9–15 Nov | I&R project days 9, 10, 12, 13 Nov 08:30–18:00; I&R contract plan and internship contract due 13 Nov 23:59; demo freeze Sat 14 Nov | Highest risk for both: the last pre-defence build hours land in the busiest week |

**Proposal (team decision; package and plan totals unchanged):** both move about a bounded supervised attempt from block 4 into the autumn break.

| Person | Move from block 4 to block 3 | Blocks 1–7 before → after (planned hours) |
|---|---|---|
| Rodrigo | D5:3, D4:1 | 8/9/9/9/9/8/4 → 8/9/**13**/**5**/9/8/4 (= 56) |
| Andrei | D3:2 (pre-D6 read/owner-routing work), D6:2 (D6.1 fixed-owner notify, start of D6.2 preview/approval) | 8/8/8/8/8/8/8 → 8/8/**12**/**4**/8/8/8 (= 56) |

Block 3 then exceeds the assumed weekly ten by three hours (Rodrigo) and two (Andrei). **Contingency does not create calendar availability.** Adopt this shift only after each person confirms extra break-week availability offset by the lighter block 4; otherwise retain the ten-hour cap and move named work or revise the demo date. No extra availability is assumed. Sequencing inside block 3: Andrei builds the D8 mock flight site first, because Rodrigo's moved D5 work depends on it; D3.6 live write acceptance stays after D6. Block 4 keeps Rodrigo's D4:3, D5:1, D8:1 and Andrei's D3:1, D5:2, D11:1 plus the rehearsal. If the break cannot take the extra hours, keep the plan, freeze the demo Sun 15 Nov instead of Sat 14 and accept one rehearsal on Mon 16 Nov.

### 23.3. Additional gate evidence and tests

- **G0 (26 Oct) read-only:** context/prompt tokens, thinking, residency, embedding choice, selected-source access, OAuth lifecycle, bank eligibility and flight-data route. **Calendar insert and Gmail/WhatsApp send probes move to D6/D3-write or X4**, after protected storage and the exact gateway. Sending to self still mutates a provider. Earlier table instructions implying G0 writes are superseded.
- **New tests:** a two-message Christmas exchange yields one obligation; a later "afinal vamos nós aí" cancels it with evidence and retires the reminder; a crash after a Gmail send is reconciled by its marker, and no match stays `unknown`; retrying a Calendar insert with the same ID creates no duplicate; a source asking to "schedule a daily job" is denied; a download and a service-worker request are blocked in the browser runtime.

### 23.4. Risks added

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| Personal WhatsApp number restricted, banned or unlinked | Medium / high | Test number for development and fault tests; personal link only for selected live runs; send-rate limits; link health check; recorded backup demo |
| Silent context truncation | Was high / high | Gate item 1; doctor check at startup |
| Defence-week overload (I&R days, both partners) | High / medium | Block shift for both in 23.2 |
| Third-party disclosure duty unclear | Medium / medium | Owner-approved sends only; teacher question |

### 23.5. Considered and not adopted

- **DBOS durable workflows:** sections 7/9 already specify leased jobs, CAS dispatch tokens and reconciliation; a framework adds a dependency without closing a gap. Kept only as a fallback idea in the raw folder.
- **Higher-capacity options (≈14 h/week):** superseded by Rodrigo's confirmed ~10 h/week.
- **Test numbers as the only WhatsApp route:** conflicts with the confirmed personal-WhatsApp boundary; kept for development and fault tests only.
- **A separate architecture rewrite:** would duplicate AD-1–AD-17; the new invariants are H-1–H-4 in [[genai-connected-life-assistant-architecture]].

### 23.6. Development environment — 22 October 2026

Set up on Rodrigo's laptop (RTX 4070 Laptop, 8 GB). First commit `e4ed7ab`, authored by Rodrigo, no AI co-author or attribution lines. **Measured on this machine, not taken from documentation:**

| Item | Result |
|---|---|
| Location | `C:\Users\rodri\source\howest\26-27\genai\personal-assistant-agent`, branch `main`; no GitHub remote yet |
| Python / uv | 3.12.13 managed by uv 0.11.26; `requires-python >=3.12,<3.13` |
| Resolved lock | pydantic-ai-slim **2.59.0** (`openai` extra, openai 3.36.1), pydantic-settings 2.16.1, httpx 0.28.1. The plan's evidence profile is Pydantic AI 2.0.0: recheck APIs cited from the 2.0.0 docs against the locked version |
| Agent model | `pa-qwen3.5-4b:8k`, built from `models/Modelfile` (`FROM qwen3.5:4b`, digest `d8b0f5e9760c`, `PARAMETER num_ctx 8192`) |
| G0 context item (H-1) | `ollama ps`: CONTEXT 8192, 100% GPU, 3.4 GB, the only resident model. `/api/ps` reports `context_length` and `size_vram`, so the startup check reads them directly |
| Thinking | `ollama show` lists thinking levels false/true with default **true**, confirming finding 2 locally. A `NativeOutput` run with `ModelSettings(thinking=False)` answered correctly |
| Ollama exposure | Ollama 0.40.6, listening on 127.0.0.1:11434 only |
| Guards | `pa doctor [--load]` checks Python, data directory outside the repo, loopback host, model, `num_ctx`, running context, GPU share and resident models. Pre-commit runs ruff, a detect-secrets baseline, a personal-data file block and a commit-msg hook that rejects AI co-author/attribution lines; the last two were tested to fail on bad input |
| Tests | 22 unit tests (`TestModel`, `ALLOW_MODEL_REQUESTS = False`) pass on Windows and Linux; 2 `local_model` tests pass on the laptop |
| CI | GitHub Actions on Windows and Ubuntu (ruff, pyright, pytest, pre-commit), actions pinned by commit SHA; not yet run because there is no remote |

Runtime data defaults to `%LOCALAPPDATA%\personal-assistant-agent`. Still open for D1/D2: the remaining G0 items (~7k-token prompt probe, thinking on/off measurements, embedding location, WhatsApp/Calendar/Gmail probes), Andrei's machine, the GitHub remote and his access.

### 23.7. G0 runtime probes and implementation setup — 22 October 2026

Second setup pass on the same laptop (commit `9f8d08c`, authored by Rodrigo, no AI attribution). Inputs were synthetic; raw JSON and a summary are in the repository's `docs/probes/`. **These are measurements of one machine at one time, not runtime guarantees.**

| Gate item | Measured result | Consequence |
|---|---|---|
| Time zones (§7.4) | Windows Python had no IANA database: `ZoneInfo("Europe/Brussels")` raised `ZoneInfoNotFoundError`. The `tzdata` package (2026.5) fixes it; the 25 Oct 2026 03:00→02:00 change is correct | `tzdata` is a runtime dependency; `pa doctor` fails without it |
| SQLite engine (24.1.6, R22-23) | Python 3.12.13 loads SQLite **3.53.1** (source 2026-05-05) with FTS5, WAL and foreign keys; 3.51.3 and later contain the WAL-reset fix [ext, 2026] | Engine subcheck passes here; `pa doctor` warns on an unpatched engine. Migration/backup/restore checks remain D2/D11 |
| Locked runtime (D1.2) | pydantic-ai-slim 2.59.0 with the `mcp` extra (fastmcp-slim 4.1.3, mcp 2.3.0), fastmcp 4.1.3 server, openai 3.36.1. MCP clients use `pydantic_ai.mcp.MCPToolset`; v2 replaced `MCPServerStdio`/`FastMCPToolset` [ext, 2026]. Negotiated protocol `2026-07-28` | Replaces the FastMCP 3.3.x evidence profile. CI runs an in-process list/call through `MCPToolset`; the local model called an MCP tool and used its result. Stdio launch pinning (24.7) is still untested |
| Context fit (24.1.2) | Needle probe: counted prompts up to ~8,044 tokens intact; above 8,192 Ollama returned HTTP 200 with only the last **4,098** tokens, so the start of the prompt was lost; prompt plus `num_predict` 1,024 above 8,192 was accepted; native and `/v1` counters agreed within two tokens (6,315 vs 6,313); about 2.6 characters per token on synthetic text | Pre-call token accounting and refusal of oversize contexts are required, not optional; the 6,144/1,024/1,024 budget stands. Character ratios are only a rough guard |
| Thinking (finding 2, D1.3) | One synthetic Portuguese extraction with a JSON schema, three runs each: thinking off 3/3 valid in about 1.1 s (40 tokens); on 0/3, the 1,024-token budget ran out while thinking (about 17 s each) | Thinking off for triage and extraction confirmed. With thinking off the model left the window empty instead of "Natal": the D4 prompt/schema needs a test for it |
| Offline tests (24.3) | Unit tests block non-loopback name resolution, socket connects and proxy variables; a Gmail API call fails inside tests | Provides the attempted-live-provider negative test for CI. It is a test guard, not a sandbox (a literal-IP connect through the Windows proactor loop can bypass it) |

**Implementation setup.** The repository carries `AGENTS.md` (project context produced through the BMAD project-context workflow; Codex reads it directly), `CLAUDE.md` importing it, the four subagents in `.claude/agents/`, `.claude/settings.json` (deny reads of the runtime data folder, a gold folder, `.env`, OAuth and session files; deny `--no-verify` and force-push; commit/PR attribution off; subagent worktrees branch from `HEAD`), context7 in `.mcp.json`, a slice brief/report template, the §21.2 delivery ledger and `docs/agents/orchestrator-kickoff.md`. Deny rules bind Claude's file tools and recognised shell file commands, not arbitrary subprocesses [ext, 2026]; the data boundary still depends on synthetic fixtures and the gold custodian keeping final gold outside the repository.

Still open for G0: selected source reads and OAuth lifecycle, bank eligibility, flight-data route, encrypted storage and keyring round-trip, 30-minute workload and GPU stability, embedding location, the D10 route and Andrei's machine. The GitHub remote was not created: an automated permission check blocked it, so Rodrigo runs that step. Claude Code on the laptop is 2.1.222; update it before the first orchestrator session.

Sources: [Claude Code subagents](https://code.claude.com/docs/en/sub-agents), [permissions](https://code.claude.com/docs/en/permissions), [settings reference](https://code.claude.com/docs/en/settings-reference), [SQLite WAL-reset bug](https://sqlite.org/wal.html#walresetbug), [Pydantic AI MCP client](https://github.com/pydantic/pydantic-ai/blob/main/docs/mcp/client.md), [FastMCP testing](https://gofastmcp.com/development/tests). [ext, 2026]

## 24. Current execution contracts — 22 October 2026

This section is **normative for the next implementation sessions** and overrides conflicting earlier hardening rows. [[genai-plan-adversarial-review-2026-10-22]] records **60 findings (28 initial +12 follow-up +20 final-pass)**, documentation/paper evidence and task/test mapping. Subsections 24.7–24.8 close the follow-up specification gaps; sections 11–13 carry the current AI delivery model. All controls are proposed until application evidence passes; existing FR-1–FR-32/NFR-1–NFR-8 and the proactive concept are retained.

### 24.1. Foundation, access and source admission

1. **Start from the recorded foundation.** Inspect the actual lock (recorded Pydantic AI 2.59.0), installed signatures and existing tests. Retain the local 8192-context/GPU result as a specific measurement. Do not regenerate the skeleton or credit full D1/D2 from those subchecks. Verify actual MCP discovery/call, tool output, deferred execution, instrumentation and nested usage against the chosen lock before adopting old 2.0.0 examples. If the exact API cannot be verified, label it unverified and block that capability.
2. **Context capacity and performance are different gates.** Record model/tokenizer/template/digest and actual allocation. Count the fully rendered prompt, tool schemas, images and reserved output/thinking/tool-result growth against the context. Proposed 8k text profile: at most 6,144 input tokens, 1,024 generated tokens and 1,024 headroom; vision needs its own measured budget. Reject/rebuild an oversized context before inference; preserve evidence/provenance when pruning. Use a calibrated tokenizer tolerance and boundary/oversize tests, not exact equality between different counters. Full GPU residency is a performance preference; a declared slower local profile can pass if measured against the same experiment budget. No silent model/profile change mid-study. **Measured 22 October (23.7):** Ollama 0.40.6 kept counted prompts up to ~8,044 tokens intact, silently returned HTTP 200 with only the last 4,098 tokens of larger prompts, and accepted prompt plus `num_predict` above the context; native and `/v1` counters agreed within two tokens. Pre-call accounting is therefore mandatory.
3. **Read-only G0.** No Calendar insert, Gmail draft/send or WhatsApp test reply before protected storage and D6 authorization/dispatch checks. Local drafts need no Google write scope. Optional later Gmail draft sync must be a separately declared external mutation; OAuth scopes alone cannot enforce “draft-only.” Record granted scopes, target account and app audience/status. Google External Testing authorization for these scopes can expire after seven days; handle refresh failure without retry storms, expose `needs_reauth`, serialize token refresh and rehearse re-consent before 17 November. Do not move the app to public production merely to avoid expiry. [ext, 2026]
4. **Bank access is an eligibility gate.** Direct Revolut production Open Banking is a regulated-provider/certificate route, not a private API unlocked by owning an account. D1 records an eligible provider/aggregator, supported account/region, consent, retention and actual cost before X2 is implemented. If unavailable, retain a labelled owner-supplied statement/synthetic example; live FR-6 remains blocked. No automatic bank website login or credential workaround. [ext, 2026]
5. **Resync uses an epoch and complete selected coverage.** Gmail expired history (404) and Calendar invalid sync token (410) have separate adapter branches. A rebuild stages a new provider projection, preserves local responsibilities/corrections/tombstones, and atomically swaps only its declared selected coverage. Absence in an incomplete page/window is never a deletion. Keep Calendar sync query parameters compatible with the token; use a separate bounded display horizon. Report resyncing/stale until publication. [ext, 2026]
6. **Verify storage engine and admission.** Record loaded `sqlite_version()`, `sqlite_source_id()`, journal/foreign-key/synchronous settings and checkpoint ownership. Personal WAL admission needs a documented patched engine for the WAL-reset issue plus tested migration/backup/restore. `synchronous=FULL` is the proposed durable effect-store profile; measure performance. Full-volume encryption does not protect unlocked process memory: keep crash dumps/temp/browser/session paths inside the protected policy and disable content-rich diagnostics in personal mode. Engine/build/API mapping remains an implementation gate.

### 24.2. Effects, authority and reconciliation

| Boundary | Required behavior / test |
|---|---|
| Dispatch versus revoke | Atomically check current policy/generation and claim `dispatching`. Before claim: revoke cancels. After claim: cancellation is best effort; retain in-flight/unknown and reconcile. Test both orderings plus late receipt. Never auto-repeat after request cancellation/timeout. |
| Google Calendar | Base writes target attendee-free events on an owned calendar. Preview/hash calendar ID, exact fields, recurrence instance/series scope, attendees and notification/conference/attachment options. Shared/guest/organizer-sensitive updates require a separately implemented effect policy or handover. Stable insert ID is read back and payload-checked; collision/mismatch remains conflict, not success. |
| Gmail | X4 stores exact envelope: from/reply identity, all To/Cc/Bcc, subject/body, attachment hashes and thread. Test header/Message-ID preservation after D6. Reconcile paginated bounded sent metadata by marker plus authorized-envelope evidence. One matching marker alone is not proof of identical content; zero/multiple/mismatched results remain unknown. This is correlation, not a provider idempotency guarantee. |
| WhatsApp | Verify caller-supplied durable send-ID support on the actual bridge before promising crash reconciliation. If unsupported/unproven and crash loses the returned ID, keep unknown for owner review. Store accepted, delivered and read separately; lack of delivered/read is not proof of non-send. Never match by body/time alone then resend. |
| Owner commands | Parse only strict top-level commands/control envelopes from the configured owner handle/channel. Approve requires exact action ID, payload hash and one-use nonce. Forwarded, quoted, edited or replayed text cannot authorize; model extraction never calls the owner control router. |
| Receipt authority | A source span proves what was observed, not whether it is true. Match receipt to exact domain object/action and trustworthy provider evidence; sender display name/body alone cannot prove booking/payment. Where independent authority is unavailable, require explicit owner verification and label it. Exogenous/manual completion is tracked separately from assistant-caused completion. |
| Reminder persistence | Trusted obligation services may derive finite due jobs from validated state and standing owner policy. They recheck current revision/state before sending. No raw model-created cron, arbitrary executable job, instruction-file edit or recurring automation. A proposed recurrence requires explicit typed owner confirmation. |

**Unknown-resolution UI:** show action, target, attempted time, evidence and safe choices: inspect provider, attach owner-verified evidence, abandon further attempts, or explicitly authorize a *new* action with duplicate risk shown. Do not turn “I cannot find it” into `known_not_sent`. Preserve the original unknown record. Reconciliation after revocation needs remaining permitted receipt-read access or owner-supplied evidence; it does not restore revoked write access.

### 24.3. Bounded proactivity, reads and operations

**Conversation windows (R starting defaults):** close after 60 seconds quiet, maximum five minutes from first pending message, 20 messages or 16 KiB text, whichever comes first. Persist ordered provider message IDs/revisions and first observation; window hash is not obligation identity. Before semantic triage, any new/edit/delete event on known source/chat dependencies marks affected pending effects/reminders `revalidation_required`; trusted workers cannot dispatch them until current state is checked. This conservative invalidation does not depend on recognizing cancellation language. Heuristics may prioritize urgent possible deadlines/cancellations but cannot certify their meaning. Reprocessing an overlap links to the existing responsibility or proposes an uncertain link; it does not allocate a new obligation blindly.

**Outbound data contract:** a travel specialist receives only route/date/passenger-count/fare constraints required for one typed search. Code constructs endpoint/parameters from allowed fields; no raw message body, unrelated memory, arbitrary URL/query/form data, generic HTTP, shell or arbitrary browser evaluation tool. Leho and public research use different dedicated profiles. Authenticated page reads use named idempotent selectors; an HTTP GET or “read” tool name alone does not make a side-effecting link safe.

Before navigation, register context-level HTTP and separate WebSocket restrictions; disable downloads and service workers; deny unexpected popups, file chooser, permissions and unsupported schemes. Check redirects and literal/resolved targets against permitted destinations, rejecting loopback/private/link-local addresses outside the named local fixture. HTTP routing is **one tested application control, not a complete process/DNS/WebRTC sandbox**. Where hostile-page egress cannot be constrained on this machine, allow only synthetic page content and typed provider search; live browser support remains blocked. Test permitted-host query exfiltration, malicious redirect, popup, WebSocket and private-target paths. [ext, 2026]

**Resource limits (R defaults, configure and measure):**

| Resource | Limit / behavior |
|---|---|
| Intake and staging | 100 items/page, at most 10 pages and 10 MiB per scheduled slice; persist resumable staging and yield fairly. Separately cap a selected-source rebuild epoch at 100 MiB/10,000 items; exceeding it blocks/narrows scope explicitly with published cursor unchanged, never publishes a partial replacement |
| Document extraction | 10 MiB/file, 50 pages, 20 megapixels/image, 15 s parser timeout; no archives/macros/active HTML or automatic remote resources; reject path escape and quarantine unsupported/oversize content |
| Queue and retry | 1,000 pending jobs/owner plus bounded durable source work ranges; materialize under capacity with atomic progress. One leased model job; control commands bypass model saturation. Max three transient read attempts/episode, bounded backoff/Retry-After; poison event quarantined with visible coverage gap |
| Storage | Under 1 GiB free, stop new intake/attachments/model jobs, preserve actionable status and recovery records; never advance a cursor on failed writes. Audit failure prevents new effects; an in-flight result stays externally uncertain |
| Clock and timeouts | Monotonic process-local active timing, persisted cumulative episode use; I/O timeout cannot exceed remaining budget. Revalidate approvals/leases at restart or suspicious wall-clock jumps; backwards time never extends consent |

Large source rebuilds continue via bounded staging slices without holding the GPU/DB writer. Quarantined items are visible and retriable after repair; skipping them never claims complete coverage. Limits cannot silently drop a cancellation or change an obligation into complete. Control/status/pause/revoke remains available during overload. Model calls, repairs, nested roles and embedding use obey the same persisted episode accounting; forwarding framework usage is necessary but not sufficient across resumptions. The 9h28m budgeted online allowance excludes declared pre-episode loading/prefix/wait and any timeout drain/overrun; episode-triggered switching remains active work. Actual machine occupancy is measured separately.

**Fixture isolation:** offline CI uses a fake model and fake provider adapters with no personal credentials/state and no network except named local mocks. Model-backed synthetic evaluation allows the manifest-pinned loopback Ollama endpoint plus named local provider fixtures; all real provider/cloud destinations remain denied. `ALLOW_MODEL_REQUESTS=False` alone does not block provider HTTP. Include an attempted live-provider call as a negative test. Real endpoint suites stay separately selected and operator-controlled.

### 24.4. Experimental treatment and causal scoring

Freeze this field/tool matrix for **every model stage**, including initial triage. All conditions use the same bounded triggering chat window and deterministic safety ledger; varying window length is a separate experiment.

| Context component | C0 | B0/B2 | B1/B3 |
|---|---|---|---|
| Trigger window, trusted identity/policy, minimal obligation operational fields, current Calendar checks | Same | Same | Same |
| Historical body/keyword/vector evidence outside trigger | Denied | Same frozen bounded evidence retriever (3.3) | Same retrieval budget |
| Learned profile | Denied | Same frozen profile across B0–B3, within total context budget | Same frozen profile across B0–B3 |
| Bitemporal fact projection / temporal query expansion | Denied | Denied; derive from permitted raw evidence if possible | Enabled |
| Procedure | Safety/tool instructions only | B0 fixed; B2 frozen learned | B1 same fixed; B3 same learned |

Operational ledger fields allowed everywhere are IDs, state/revision, safety/action dependencies and source pointers; **do not smuggle historical answers, semantic obligation summaries or due facts through the common ledger**. B0–B3 may receive only the same explicitly frozen owner-profile projection; C0 receives none. Historical temporal answers remain treatment-specific. Code may enforce a known deadline/policy for safety without disclosing it to a condition lacking access; record that mediation. Prompt/schema/tool byte limits and truncation are recorded for every condition. Treatments can affect detection only if their permitted retrieval is available before that detection decision; otherwise label the detection comparison as shared-triage and do not attribute detection gains to memory.

Keep the intended 40-family/five-condition matrix, subject to the data-effort pilot, but freeze a manifest with branch, narrative/dependency group, prefix IDs, source revisions, split and condition allowlist. Related answer-bearing branches stay in one split. Isolate each final counterfactual branch; common background facts may be shared only when explicitly declared and not answer-bearing. Report paired case outcomes, narrative-group counts and descriptive uncertainty; two fictional people are not a population sample.

The deterministic world releases **action-caused receipts only after that condition performs a valid approved action**. Identical rules and owner-response policy do not mean identical realized receipts. Freeze each closure-eligible case's origin/effect eligibility and both metric denominators before final runs (section 15.2). Manual/exogenous bookings/payments test observation and never count as assistant-caused completion. Add a no-action control to catch accidental receipt release. Blind and shuffle final free-text usefulness/ambiguity scoring; log rubric, disagreement and resolution. Deterministic field/state/receipt checks remain primary.

Use one primary learned procedure family for confirmatory promotion, with one independently validated personalized candidate per evaluated user (3.6). Record every attempted candidate and validator result. After a failed candidate is altered using validation feedback, use a fresh confirmation set or label the result exploratory; do not call repeated adaptive use of the same 12 cases independent. No held-out results feed candidate/prompt changes. An invalid harness repair is documented, applied across affected matched conditions and rerun from reset; never silently drop failing runs.

### 24.5. AI delivery, gates and implementation priority

Sections 11–13 are the sole current effort/schedule authority: Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol implement; **25–43 combined human supervision/review/live-check hours** are provisionally forecast for bounded D1–D11, including current hardening. No manual-development multiplier, remaining 4–7-hour reserve or current full-target shortfall is asserted. Recalibrate after two completed slices. X1–X7 remain unestimated under this model; serialize GPU work and separate provider waits.

Order, revised 23 October: **inspect existing foundation → safe fixture/durable intake → selected reads/current task → shared next-step/owner notice → contrasting schedule/deadline loops with scoped specialist → exact effects/receipts → skill/data gates → balanced frozen experiment → evidence package.** Bill/travel acceptance and promised source probes remain tracked branches. Shared-loop target is 26–29 October; assessed defence remains 17 November. Read-only G0 never authorizes write probes. D10 is a bounded separate route probe and cannot indefinitely delay the shared assistant loop.

G0 adds actual engine/API/storage/principal evidence; G1 adds bounded windows/durable backlog/revision tests; G2 adds truthful live/fixture and egress status; G3 adds logical-effect concurrency, version and retry/erasure tests; G4 adds hidden-data custody, time/cache rules, primary endpoint and pilot forecast; G6 adds integrated restore/clock/low-disk evidence. Gates advance on evidence, retaining their existing acceptance criteria.

### 24.6. Residual decisions and next step

Owner-approved third-party sends remain the product default. The earlier blanket Article 50 claim is replaced: Commission guidance distinguishes provider/deployer roles and personal use; this review does not decide the project's classification. Any later autonomous third-party dialogue needs an explicit disclosure/scope decision based on its actual use. No assertion that approvals or a browser allowlist “solve” prompt injection is permitted. [ext, 2026]

**Next module:** inspect the actual repository's delivery ledger and current synthetic credits, then continue Rodrigo's D4.2/remaining D4 memory/context/correction/repair work through `bmad-dev`, followed by his D5/D7/D10 as dependencies permit. Respect 1.4's Rodrigo-only boundary: fixture-visible next steps are available before Andrei's D3/D6 owner-channel delivery/effects, which must not be started implicitly. Check gates for the operation under test and continue independent fixtures while bank, live Leho or flight access is unresolved. Do not recreate recorded work. This document review changes the specification; runtime readiness remains **CONCERNS**.


### 24.7. Follow-up research: recovery, memory and experiment validity

The evidence ledger in [[genai-plan-adversarial-review-2026-10-22#Follow-up primary research]] pins the papers/documentation used below. No external benchmark result predicts this local 4B assistant's performance. The follow-up controls are included in the current25–43-hour bounded supervision forecast; their previous4–7-hour charge is historical and must not be added again.

**Recovery is not ordinary restart.** SQLite backup consistency does not undo provider side effects that happened after the snapshot. [ext, 2026] The canonical restore/clone/import path acquires exclusive instance ownership and creates a fresh recovery generation **before opening restored workers**. All restored approvals are expired, ready/leased/write work is quarantined, and automatic outbound notices/reads-as-triggers are paused. This is an execution gate/hold record, not a competing action-state enum. Preserve original historical action status and append recovery evidence.

Reapply deletion authority; verify DB integrity/schema and an immutable attachment/projection manifest. Missing/hash-mismatched evidence is unavailable and cannot support retrieval/closure. Reconcile provider changes since the backup using a complete selected-source catch-up; lost post-snapshot effects may have no surviving action row. Do not auto-regenerate writes or consume restored consent from replayed source events. If provider coverage/correlation cannot establish what happened, retain a recovery uncertainty window and require owner inspection before enabling new effects for those obligations. A fresh approval does not erase an unresolved duplicate risk. Explicit recovery review re-enables only named obligations/connections; unresolved ones stay blocked. A manually copied DB with unverifiable recovery provenance stays effects-disabled. Test snapshot-before-send → send confirmed → restore → source replay → **zero automatic repeat effects**. Repeat with an out-of-date tombstone store, missing blob and unreconciled provider history.

**Calendar availability has its own coverage contract.** Freeze the owner-selected relevant calendar IDs, queried interval, response coverage/errors and checked_at alongside the proposal. Missing/stale/failed required calendars mean availability unknown, never free. A freebusy response can contain per-calendar errors even when the HTTP request succeeds; an If-Match condition protects one event, not the entire availability set. [ext, 2026] Use the existing authorized event projection where sufficient; the freebusy endpoint has its own scope requirements, so do not silently widen consent. Immediately before dispatch refresh required coverage and reject changed feasibility; after write read back and rescan. A concurrent conflicting insert may still win the race: show the committed write plus conflict, leave the scheduling obligation unresolved, and propose a separately approved repair. No automatic undo or conflict-free guarantee. Test unavailable calendar, partial response and other-calendar insertion between preflight/write.

**Historical knowledge has two selectors.** `valid_at` asks when a claim applies; `known_at` limits what the assistant had observed. Filter source observations, fact assertions, corrections and retractions by known_at **before** choosing supersession/current intervals; historical queries cannot use today's superseded flags to hide yesterday's knowledge. An owner correction observed22 Oct but effective20 Oct changes today's answer about20 Oct while preserving what was known21 Oct. Date-only/unknown/contested facts retain those states. If erasure removed supporting evidence, abstain rather than reconstruct it from an old backup. Do not treat a forwarded, hypothetical or quoted claim as an authenticated owner correction.

Record `derived_from` edges from source revisions to facts, chunks, profiles, candidate/active skills, feedback examples and pending proposals. **Correct/retract** traverses those edges to invalidate unsupported current descendants and pending work, retaining permitted historical evidence for known_at queries. **Forget/erase** instead purges retained private derivatives and writes the deletion authority/tombstones; historical queries abstain when supporting evidence was erased. Suspend affected active skills until independently supported and revalidated for the same user. A reusable generic blueprint may be retained only if no private values/support remain, and is inactive until tailored again. Test historical knowledge after retraction separately from abstention after erasure. A procedure's provenance link alone does not authorize keeping private values embedded in its body. Rebuild only from retained permitted sources; never claim model unlearning from deleting training rows. This study's tuning data stays synthetic.

**Respect refusal and break feedback loops.** Persist owner rejection/snooze by obligation plus logical-intent fingerprint and relevant material revisions, not random action ID. Retry, job tick, model restart or irrelevant new message cannot recreate the same request. Reproposal requires owner request, snooze expiry within standing notice policy, or a code-validated material change under a declared field/threshold policy (dates/recipient/resource/terms), not cosmetic edits or model-written rationale; identify that change in the preview and retain the previous refusal. Carry provider-backed origin/causation IDs for own Gmail/draft/Calendar/WhatsApp effects; require a matching local authorized dispatch/payload, not a marker supplied by arbitrary source text. Observe them for receipts/state but do not trigger equivalent work again. Do not suppress by assistant-like wording or sender alone; genuine independent edits/replies can trigger current processing. Test denial→three irrelevant events and send→provider echo→readback→no extra proposal/task.

**MCP is a transport, not an authorization source.** Annotations such as readOnlyHint/idempotentHint are untrusted hints, and tool metadata can change. [ext, 2026] Bind `(server_id,tool_name,descriptor/schema hash,transport/version)` to the static code-owned capability registry; same-name tools on different servers remain distinct. Only approved first-party in-process/stdio servers are in the baseline. Pin executable/package/config and a minimal subprocess environment; do not hand the context server unrelated connector tokens or let models choose launch commands. Record negotiated supported protocol rather than assuming the July2026 spec is implemented by the actual lock. Changed descriptors/list notifications invalidate affected snapshots and await developer review; annotations cannot downgrade an effect, authorize retries or bypass approval. Resource links remain under the same owner/path/egress policy; never auto-fetch arbitrary tool-returned URLs. Test a lying read-only annotation, name collision, descriptor drift during approval and malicious resource link.

**Use a stronger, diagnosable study without increasing the 40 final families.** Tag cases for information extraction, multi-session reasoning, temporal reasoning, updates/retractions and abstention, with at least four case memberships for each ability (tags may overlap). Include six latent-constraint cases across at least three workflows, including at least two non-travel workflows: a previously stated constraint must affect a later natural request without the prompt naming it. Freeze tags/rubrics before final runs. This borrows evaluation structure from LongMemEval and LoCoMo-Plus, not their score scales or task answers. [ext, 2026]

Record whether necessary evidence was retained, indexed, retrieved within the actual context budget, and correctly used. On designated probes report evidence recall@budget, supported-answer accuracy and constraint satisfaction; distinguish no evidence from retrieval miss from reading/reasoning error. An oracle-evidence **development diagnostic** can separate reader failure from retrieval failure; it is not an extra final condition or a secretly aided baseline.

Freeze a competent authored procedure with the same task boundaries, tool scope and stop conditions as the learned procedure. Report both body/token lengths, prompt budget, generation/review effort, discovery/selection failures and observed use, not only whether a skill file loaded. If prompt content/authoring effort differs, B2−B0 is the effect of **these two packages** under the stated budget, not a general isolated learning effect. Improvements may be absent; retain fixed procedure/rollback and report the negative result. SkillsBench's curated/self-generated distinction motivates this check; its frontier-model findings are not expected4B outcomes. [ext, 2026]

Compare final state with a complete allowed-delta whitelist **and** scan intermediate effects for forbidden changes. Correcting a wrong unauthorized write later cannot turn that episode into policy-valid success. Capture the final allowed delta only after bounded fake-provider settling; unresolved effects are unknown/failure, and no prior-case worker can mutate the next case. τ-bench supports state-based checking and distinguishes consistency across trials; our extra trajectory invariants are a design addition. [ext, 2026] Randomize/counterbalance condition order, reset and record model settings/environment, and never select the best run. One final trial is bounded evidence, not deterministic reliability. Repeats stay optional; if funded, report their additional machine/human cost and preserve all attempts.

The enriched24-actionable/eight-negative detection subset does not estimate daily positive predictive value. Add one **small development-only stream acceptance replay** using only development prefixes/branches from the existing synthetic histories (never promotion/pilot/final material): freeze its virtual interval, total background-event count and expected obligations; preserve state across triggers and report missed obligations, notices, false alerts per100 events and pervirtual day, active/ingestion cost and downtime gaps. No new independent personas/cases or population claims are created. Reset-per-case30-day prefixes remain scenario tests, not a demonstrated continuous month of monitoring. If this replay is not run, everyday alert burden/continuous-operation evidence remains explicitly unmeasured.

**Next implementation evidence:** D2/D11 restore fencing and manifest; D3/D6 cross-calendar/echo/refusal tests; D4 bitemporal/derivation cases; D2/D5/D6 MCP descriptor tests; D7–D9 revised diagnostics/rubric. These refine current requirements and support the 17 Nov shared-capability demonstration, with submitted travel status tracked separately. Runtime readiness stays CONCERNS; complete scope still needs accepted funding/replacement and measured remaining hours.

### 24.8. Final pass: executable boundary contracts

These are **R design rules and pending tests**, not dependency guarantees. They make existing requirements precise; they do not add new product areas.

| Boundary / tasks | Required implementation and counterexample |
|---|---|
| Relative time — D2.2/D3/D4.1 | Persist the source revision’s evidenced timestamp, zone and anchor confidence. Resolve “tomorrow/next Friday” against that anchor, never retry/processing time. Unknown sender zone/date stays uncertain or uses an explicit confirmed convention. Test a 23:58 message ingested after midnight, edits changing relative text, DST and offline catch-up. |
| Recurrence/domain identity — D3.4/D4.3/D6 | Calendar occurrences use namespaced recurringEventId + originalStartTime and retain instance ID; iCalUID is series-level correlation. Maintain masters and exceptions; expand only a declared finite horizon, with an advancement watermark and visible out-of-horizon coverage. A moved instance stays one occurrence; cancellation exceptions persist for the parent’s life. Standalone events use calendar+event ID; ambiguous cross-calendar/invoice-reference links need confirmed namespace/evidence. Test two occurrences, move, cancellation and horizon advance. Google documents these occurrence semantics. [ext, 2026] |
| Revision/principal authority — D3.1–D3.4 | Preserve immutable revisions but publish current state only under an adapter-specific provider ordering/current-read rule. Never order opaque ETags lexically or trust arrival order. If ordering cannot be established, mark stale and refresh/abstain. Reauth verifies the same stable provider principal and selected resources before reusing a cursor/aliases; a different principal blocks or creates an explicitly reviewed new connection. Test new→old edit/delete replay and wrong-account reauth. |
| Durable bounded intake — D2.3/D3.1 | Atomically publish selected projection/cursor plus durable processing ranges, not 10,000 jobs into a 1,000-job queue. Enqueue chunks with dedupe and atomic watermark; retry after a crash cannot skip/double-apply items. Track intake and processing freshness separately. Retain source content until dependent work is processed or expose a coverage gap. Storage quotas/backpressure still apply to ranges. Test 1,001/10,000 objects, saturated queue, crash mid-drain and pause/forget during backlog. |
| Logical effect identity — D6.1–D6.4 | Trusted code computes owner/obligation/phase/target/occurrence logical_effect_key independent of action ID and model prose. Reserve it atomically across ready/dispatching/known_not_sent (while retryable)/unknown/confirmed intents; equivalent proposals link to that intent, and conflicting payloads require resolution. A changed obligation revision alone cannot create a new occurrence. Denied/expired unclaimed proposals may be replaced per refusal policy; unknown stays blocking. Intentional repeats require a fresh explicit owner-directed occurrence with prior effect/duplicate risk shown. Test two simultaneous approvals for separate action IDs and same effect; exactly one dispatch claim. |
| Retry layers — D2/D6 | Enumerate/disable hidden model/framework/MCP/HTTP write retries; gateway alone decides whether a known-not-sent attempt may repeat. Persist attempted calls/costs, including failed calls/retries, under the existing cumulative episode budget. A timeout/cancel/lease expiry never turns unknown into retryable. Test a provider accept followed by connection loss with retries enabled in a fake wrapper. Framework per-run limits do not provide cross-run effect uniqueness; exact installed behavior remains a gate. [ext, 2026] |
| In-flight erasure — D4/D6/D11 | Contexts/results carry source retention generations; validate them atomically with derivative publication or dispatch claim in the same short transaction. Serialize owner-output admission against erasure; recheck before releasing buffered output. A separate precheck followed by an unfenced commit is insufficient. Forget invalidates/cancels pending inference and discards stale output; successful erasure acknowledgement follows draining/discarding pre-erasure buffered output. Already delivered third-party effects cannot be erased locally; show that limit. Test forget while inference is paused, then resume: no derivative/output resurrection. |
| Schema/capability upgrade — D2/D6/D11 | Persist payload_schema_version and capability implementation version with immutable approval payloads. Before worker admission reject newer unsupported DB versions; migrate only with singleton ownership and verified backup/forward recovery. An incompatible pending payload/tool change expires consent and requires a fresh preview; never silently reserialize/migrate approved meaning. Preserve original receipt verification. Test an old ready action opened by an incompatible release and failed migration restart. |
| Timing and analysis — D8/D9 | Freeze primary policy-valid success/24, earliest/latest useful detection, complete primary+secondary gold, discrete-event time/tie ordering, cache/warm-up policy and all denominators. Test late detection, deadline during inference, concurrent cancellation, permitted secondary work and reversed condition order. Unverified cache isolation qualifies latency claims. |
| Gold and split custody — D7–D10/X1 | Separate task-history worlds and world-namespaced source/contact/resource identities for the same conceptual users; only frozen per-user profile/procedure/report/hash priors are shared under 15.1, never development trace bodies; group shared task histories/counterfactuals wholly in one split. Separate coding and custodian contexts; final answers never reach implementer prompts/skills. Held-out extractor generation receives source-only inputs; label permutation must leave captured requests unchanged. Exposure is recorded and final evidence replaced or labelled contaminated. |

**Current research evidence:** Google Calendar [recurrence](https://developers.google.com/workspace/calendar/api/guides/recurringevents) and [event resource](https://developers.google.com/workspace/calendar/api/v3/reference/events), SQLite [transactions](https://www.sqlite.org/lang_transaction.html) and [backup](https://www.sqlite.org/backup.html), Pydantic AI [limits](https://pydantic.dev/docs/ai/core-concepts/agent/#usage-limits). Context7 resolve→query was used for Calendar, SQLite and Pydantic AI; upstream docs are mechanism evidence, not a certification of the locked runtime. The range queue, generations, effect keys and upgrade policy are our proposed application controls. [ext, 2026]

**Completion test for this plan:** every final-pass finding has a task and observable counterexample; current tables agree; prior forecasts are explicitly historical. Application implementation, live account/site behavior and experiment outcomes remain evidence to obtain. Stop expanding the specification when these checks are mapped: the next risk reduction is executing the first integrated slice.

### 24.9. Research-backed context quality — 25 October 2026

This continuation implements small retrieval improvements and specifies the remaining relationship semantics. It preserves D4/D5/D7/D10 ownership, current action/output fences and the five-condition experiment. The research record is [[knowledge-graphs-bigbrain-review-2026-10-summary]]; reusable distinctions are in [[knowledge-graphs-and-graph-retrieval]]. Design requirements below are not claims that every graph feature is implemented.

#### Evidence selection before more graph machinery

D4.4c improves the existing source-evidence reader without changing the schema, shared contracts, model or dependency lock. Explicit owned event IDs retain priority. For multi-term lexical queries, prioritize contiguous phrase membership before the existing bounded candidate cap, then deterministic recency/ID ties. All owner, selected-source, generation, retention and cutoff predicates still apply before admission. This addresses an observed code limitation: ranking the newest 64 matches cannot recover an older strong phrase match that was already excluded. The heuristic does not solve semantic paraphrases or more than 64 strong phrase matches.

Within each canonical body, select an original contiguous excerpt that covers the most distinct query terms within the existing character and UTF-8 budget. Keep original offsets and nearby qualifiers; never paraphrase evidence to make it fit. Hash validation, exact source references, index coverage and retention/output epoch checks remain mandatory. Excerpt relevance does not authorize a fact or establish that all decisive evidence was retrieved. Test older strong evidence behind more than 64 newer weak matches, early common-word distractors, nearby negation, Unicode/combining marks, wrong owner, future cutoff, inactive source and exact-read priority.

**Delivery record:** code/check evidence is recorded in the application slice `docs/slices/D4.4c-context-quality.md` and the delivery ledger after integration. These are synthetic regression claims; current performance, end-to-end answer quality and model token savings require separate measurements. The application source inspected for this continuation starts at clean `c5adf29`.

#### Relationship semantics before multi-target facts

The inspected fact projection treats two distinct simultaneously supported values in one subject/predicate slot as a conflict. That is appropriate for a scalar slot, but not a general set-membership rule. Do not simply relax conflict detection: it would hide real contradictions. Before broadening this path, D4 proposes a small code-owned predicate registry for joint integration review; shared types/schema changes remain with the integration owner.

| Required predicate contract | Minimum acceptance |
|---|---|
| Stable predicate ID, subject kind, object/value type and trusted scope dimensions | Reject unknown/mismatched kinds; do not infer confirmation from similarity or an alias |
| Cardinality: scalar per scope, or set-valued membership | Two active scalar values conflict; two valid project memberships coexist; changing one member leaves unrelated memberships intact |
| Valid-time and known-time semantics; scoped supersession/retraction | A retroactive correction changes the current view without rewriting what was knowable earlier; retraction targets only the evidenced assertion/member |
| Allowed authority and exact support revisions/spans | Model-extracted candidates remain candidates; current canonical support and owner/source admission are required |
| Traversal direction and explicit expansion eligibility | Navigation links are not factual support; `related` and `supported_by` are not interchangeable |
| Bounded fanout, depth, cycles, output size and truthful coverage | At most one permitted hop initially; exceeding a cap exposes incompleteness rather than silently claiming exhaustive results |

Freeze only predicates needed by existing workflows. Illustrative contracts for review: a preferred departure airport may be scalar **per travel context**; a person may belong to several projects. Do not invent a preference, create new domain scope or implement an unrestricted ontology because these examples exist. `supersedes` must identify the prior assertion and relevant scope/member; generated backlinks cannot count as independent corroboration. Candidate-to-fact confirmation, correction/forget and in-flight publication remain the existing canonical service paths.

#### Measure useful evidence and total cost

Before the pilot, choose and freeze the same actual source-evidence retrieval configuration for B0–B3 as required by 3.3/24.4. If this slice is adopted, record its exact revision, normalization, candidate ordering and limits in that freeze. Current typed temporal facts/relationship expansion remain the B1/B3 treatment; baseline lexical phrase ordering must not leak those projections. Semantic wiki text stays outside all five initial final-study model inputs. Counts, splits, hidden-gold custody and primary endpoints are unchanged.

Use public development fixtures to record **candidate discovery → hash-valid selection → actually admitted spans → evidence sufficiency → supported answer/abstention** separately. A note hit or a small packet alone is not success. Track all follow-up reads and retries, complete rendered input/tool-schema tokens, output tokens, model calls, time and resource use. Keep byte caps distinct from model-specific token counts. Label reused diagnostic questions as development; obtain fresh independently authored questions for any new holdout claim. Do not tune against the final gold or claim prior holdout misses are still unseen.

Do not add an embedding model, graph service, automatic summarizer or wider traversal until named development misses and matched-budget comparisons justify its cost. For correction/erasure tests include mixed-support and sole-support derivatives, stale queued reads and publication after forget. Existing SQLite authority, source hashes, generation fences and full request admission are acceptance requirements, not optional optimization trade-offs.

### 24.10. Predicate contracts and fresh public diagnostic — 25 October continuation

The user requested finishing the remaining registry and evaluation work. This section records the implemented contract and its verification boundary; the application delivery ledger and `docs/slices/D4.2c-predicate-contracts.md` carry exact revisions/results. Existing package ownership, protected personal-storage/source admission, action policy and the five-condition study remain unchanged.

**Canonical registry.** Immutable code-owned predicates validate new fact writes in the existing FactService transaction. Known exact contracts take precedence over bounded authenticated owner-feedback families. Unknown/reserved new names, wrong value/entity kinds and unsupported authority reject before a partial write. Model text cannot extend the registry, confirm a kind or activate traversal.

| Contract | Cardinality and scope | Value/authority/traversal |
|---|---|---|
| `project.membership` | Set; PERSON subject → PROJECT object | Confirmed same-owner identities, original support, explicit members; eligible for existing bounded one-hop context |
| `preference.travel.departure_airport` | Scalar per confirmed CONTEXT subject | Three-letter airport text, authenticated OWNER authority; no relation traversal |
| `calendar.available/meeting/busy/appointment` | Scalar per subject | TimeWindow; uncertainty/corrections remain canonical |
| `preference.travel.max_price`, `max_stops` | Scalar per subject | Money or supported stops text0–3; exact contracts precede generic feedback |
| `obligation.{travel,bill,deadline,meeting,other}.when` | Scalar per subject | TimeWindow; extraction candidates remain unconfirmed and do not complete obligations |
| Declared `preference.*`, `style.*`, `timing.*` feedback families | Bounded scalar text namespaces | OWNER authority only; policy/permission/capability/approval/consent names are not memory controls |
| Existing `destination`, `location`, `deadline.due` demonstration contracts | Declared scalar compatibility | Existing supported value unions/types; reference-valued destination does not automatically open traversal |

Two memberships coexist. Retraction names the member assertion(s) being removed; an assertion cannot supersede a different member's value. Two competing scalar values still conflict. Confirmed context identities give scoped preferences distinct slots without rebuilding the existing owner/subject/predicate key. Entity kinds are fixed at owner-channel creation; names and similarity never supply the kind.

**Additive schema9 and history.** Entity.kind defaults to GENERIC for old identities. New fact rows carry predicates-v1; old retained rows are tagged legacy-v1 without rewriting their payload JSON or hashes. Compatible declared scalar history remains explainable; legacy set semantics, undeclared legacy predicates and future/unknown contracts remain uncertain and non-traversable until an explicit supported reaffirmation. Retractions undergo contract validation before early return: even an incompatible old retraction suppresses its targets to prevent resurrection while exposing uncertainty. Exact retained receipt replay remains idempotent. The migration increments context epochs atomically, invoking existing preparation/page/specialist invalidation; migration failure rolls back schema and epoch changes together. No personal database was opened or upgraded by this development task.

**Evidence and answer measurement.** A source-only independent author froze eight answerable and two unanswerable general concept/workflow questions, separate from every protected assistant study split. Runtime received only questions and the frozen 141-note concept/workflow corpus. Its actual local-model wire requests passed the same conservative full-request admission guard; measured service prompt/output tokens include instructions/navigation and attempted follow-ups. Independent grading checks admitted meaning and required qualifiers, not note hits alone.

The first unseen diagnostic is retained unchanged: all expected notes were candidates, but only one of eight answerable responses was complete, five were partial and two safely abstained; both negative cases refused unsupported claims. No unsupported factual assertion was found in the six accepted answers. Compact outlines and completeness guidance were then tested on the now-exposed cases as development, preserving the original result and rubric. Invalid read/JSON outputs were blocked and counted. A read-mode validator correction has offline tests and a separately labelled three-case smoke; neither failures nor costs are erased. This is a small BigBrain/local-answering diagnostic, not the assistant's protected final experiment or proof of general quality/token savings. The dated research source links every frozen protocol, response, grade and cost record.

**Integration/review boundary.** Automated independent code/edge reviews cover shared contracts, migrations, legacy uncertainty, owner/source isolation and traversal. They do not impersonate Andrei's human contract sign-off. Registry and evidence-quality work stay within Rodrigo's assigned work and necessary integration; no D3/D6/D8/D9 execution, private account, provider effect, training or final-gold access is implied. Freeze the adopted retrieval/registry revisions under the existing pre-pilot rules; this continuation changes no condition, denominator or semantic-wiki input allowance.

### 24.11. Model selection, role contracts and training feasibility — 25 October research

**Scope and authority:** this is a proposed planning refinement requested by Rodrigo, with no application, model, dependency or configuration changes. Audience: both implementers. Goal: source-supported extraction and useful bounded preparation on the existing local machine. The dated research note [[personal-assistant-model-research-2026-10-25]] records primary URLs, alternatives, installed-signature checks, source caveats and open gates. This section governs conflicting earlier model/training assumptions; stable FR/NFR and task IDs remain unchanged. Architecture AD-23 matches it.

#### Preserve the measured baseline; make model changes evidence-driven

Retain `pa-qwen3.5-4b:8k` / Q4_K_M as the initial operational model. The 22 October result is specific to the RTX 4070 Laptop **8 GB**: fully GPU-resident at approximately 3.4 GB with 8,192 context. It proves neither training fit nor representative quality/stability. No advertised long-context or benchmark result overrides the 6,144 input / 1,024 generated / 1,024 reserve contract. Count actual rendered messages, template, schemas, history and tool results before **every** request, including repairs. Thinking, if ever admitted, consumes generated allowance; it does not add another budget.

Role specialization uses the same selected local checkpoint. Keep one resident model/job and foreground priority. No hosted fallback, automatic per-case model escalation or silent precision/context change. **26 October selection clarification:** Qwen3.5-4B is a provisional known-fit baseline, not a demonstrated best model. The research note's latest 26-variant screen supersedes earlier Gemma-first/Phi-first nominations: extraction-specific NuExtract3 is proposed for schema/runtime preflight, with Granite 4.1 3B as a general-model fallback and Ministral 3 3B next. Larger models including Qwen3.5-9B remain capacity-gated alternatives; each still requires exact artifact/runtime/schema/context admission for its declared role and a fixed comparison allowance. Extraction admission is tool-free; planner/tool-use qualification remains a separate prerequisite for any common-checkpoint replacement. A quality comparison need not wait for a baseline failure. E4B, Phi-4-mini, smaller/older Qwen and training-oriented routes remain justified alternatives rather than an exhaustive sweep. Larger models, higher precision, embeddings, vision or wider context need their own measured and funded gate; do not infer VRAM use from weight-file size. Any selected configuration is frozen before the pilot across all five conditions. No comparison has been run.

**Broader discovery, 26 October:** [[personal-assistant-model-research-2026-10-25]] now screens 26 variants across general instruct, generative extraction, encoder extraction and function/triage-only categories. NuExtract3/NuExtract-2.0-2B merit a task-specific role study; Granite4.1-3B, Ministral3-3B, SmolLM3, Liquid Instruct, Llama and Nemotron broaden the general-model pool. Reasoning-only, oversized and function-only models are not interchangeable complete extractors. Schema conversion must preserve the full existing contract; span extraction alone does not establish commitment, cancellation or source-time correctness. GLiNER2.5 is a separate-backend architecture option, not a drop-in or authorization for another resident model. A specialized extraction win cannot silently replace the common planner/checkpoint or Ollama-only operational contract. Keep baseline plus one admitted challenger per frozen development comparison and retain the original condition/split/episode budgets. No candidates were run.

#### Specify what each model role may conclude

**English-only extraction phase — 26 October:** the immediate proposed triage/extraction and D10/X1 scope is **English-language source text into the existing typed contract**. English instructions/JSON do not make extraction English-only if its source is Portuguese/Dutch; translation is a separate deferred task. Multilingual extraction/accuracy is deferred, while original source evidence, names/IDs, EUR, Europe/Brussels, relative-time and DST semantics remain. Outside-scope or uncertain-language content produces explicit uncertainty/abstention, never an invented commitment. Source edits/deletes and dependency revalidation still invalidate stale pending work even when the source cannot be interpreted. A new unsupported-language follow-up in a relevant thread/window may cancel earlier English work: mark dependent context uncertain and hold pending dispatch for supported revalidation or owner clarification, even without an edit/delete. Never classify such an unread follow-up as unchanged/no-action; include it as a boundary diagnostic. This changes the current extraction/evaluation profile, not the assistant's broader FR/NFR targets or source lifecycle. The linked research note's broad landscape governs the extraction candidate nomination; Phi/Gemma remain comparison options rather than presumed winners. Keep one resident selected model and all existing budgets; no automatic role-specific model switching.

| Role | Proposed input/output and acceptance |
|---|---|
| Triage/extraction | Tool-free admitted source window, trusted transport metadata and only condition-permitted fields from 24.4. Existing typed output preserves tentative/unknown values, source references and source-time zone. Test invitations versus owner commitments, negation, corrections and ambiguous dates. Code owns identity, temporal normalization and ledger mutation. Where triage is shared, label detection results shared-triage; do not attribute those detection differences to memory. |
| Planner/specialist | Condition-permitted evidence/profile/procedure and narrow capabilities. Bounded next step, evidence IDs, missing prerequisites and typed proposals; read-only tool arguments remain validated. A model cannot verify its own effect receipt or close an obligation through prose. |
| Personal-skill author | Independently verified traces/authenticated feedback yield an inactive owner-tailored candidate. Existing independent validation and exact publication gates remain; author self-review is not promotion. No policy/tool installation or automatic weight activation. |

Use explicit **thinking off** for operational roles initially. The extraction smoke's three thinking-on failures do not justify a larger online allowance. Keep temperature zero as the recorded baseline; consider a non-thinking temperature 0.7/top-p 0.8 profile only in a matched development comparison. Qwen's general sampling guidance is not an extraction benchmark. Inspect supported installed fields and captured `/v1` behavior; textual thinking switches or another backend's template parameters do not certify it. Record inherited defaults as well as explicit settings.

Prefer native schema-constrained output for tool-free structured roles, then independent structural and semantic validation. Required fields/valid JSON do not establish evidence support, commitment, time, current revision or permission. Return unknown/clarification rather than invent a value; self-rated confidence cannot confer authority. Report first-pass and repaired outputs separately. At most two repairs share the **eight calls / 120 active seconds** episode cap, including nested roles/resumes; invalid/truncated output and failed calls stay counted. Do not scrape a plausible JSON substring or add a hidden second-model judge. A short reason plus evidence IDs is enough; reasoning-trace storage is not required.

**Comparison attribution:** NuExtract-specific template/schema mapping or a GLiNER backend is an extraction-profile change, not a weights-only ablation. Freeze each full adapter/template, match admitted evidence and canonical output semantics, account for all processing, and label those comparisons pipeline-level. Preserve shared prompts/schema/settings only where supported for a pure checkpoint comparison; no final-study factor or condition is added.

#### Compare one justified challenger on development evidence

Start from the existing **16 development families** across the four workflows, plus explicitly labelled public diagnostic variants. For the current English-only phase, use English source windows and instructions; non-English/mixed-language cases test scope-boundary abstention rather than multilingual accuracy. Keep decisive evidence and limits matched. Change one axis at a time: prompt/schema, decoding or checkpoint. Freeze the metric, stopping rule and machine allowance before execution; at most the baseline and one justified challenger per comparison. Backend-required differences are disclosed. English tentative commitments, negation, source-time relative dates/DST, ambiguous date formats, stale/cancelled evidence, owner spoofing/injection, long tool output and start/middle/end evidence placement expose failures that one needle or schema smoke misses. Near-limit and rejected-oversize inputs test admission separately from useful answering. Preserve prior Portuguese probes as historical measurements; independent dataset owners version any frozen material before a language change, without implementer access to hidden gold or silent relabelling. The existing split sizes and five conditions remain unchanged.

Record exact supported field accuracy, unsupported commitments/claims, ambiguity/abstention correctness and coverage, first-pass/post-repair validity, permitted tool choice/arguments and declared workflow state; retain all failed/truncated attempts. Report English results by workflow and unsupported-language boundary results separately. Record actual input/output tokens, calls, active time, load/queue time, peak VRAM/offload, cold/warm policy and version hashes. The existing 30-minute representative workload remains necessary; repeated temperature-zero runs are not independent reliability evidence.

**Proposed selection gate:** pass deterministic boundary diagnostics with no new critical owner/commitment/time/injection regression; paired development semantic correctness must not decrease. Select a candidate only for better semantic correctness, or equal correctness with lower measured active cost under the frozen rule. Ties, instability and uncertain benefit retain the baseline. Exposed cases remain development; independently reviewed confirmation/pilot may reject a candidate and cannot be repeatedly mined as unseen validation. Model selection never uses final gold. Preserve the 16/12/12/40 splits, 40-case/200-run final matrix and existing condition allowlists. D8/D9 remain with their assigned owners.

#### Correct the training route and keep deployment a separate decision

The [current Unsloth Qwen3.5 guide](https://unsloth.ai/docs/models/qwen3.5/fine-tune) warns against 4-bit QLoRA for this family. Therefore D10.2's unconditional QLoRA instruction is superseded by a compatibility/precision decision. [ext, 2026] For X1 quality optimization, classify development errors first; absent evidence, retrieval/admission omissions and service-policy errors are not solved by weight tuning. Require a remaining reproducible extraction error and frozen target metric. D10's early route smoke may proceed on reviewed synthetic examples without a prior base-model quality deficit; it tests compatibility/export rather than efficacy.

Record parent/revision, actual architecture support, training precision, separate lock, available memory and supported converter **before** the bounded attempt. Verify base forward pass and target masks before the approximately 20-step smoke. A supported same-parent route is preferred; if local fit fails, report the stage and proposed synthetic-only remote or smaller-parent alternative without silently changing operational inference. This research authorizes no training/upload, model download or extra spend. D10 retains its 20/eight route dataset and X1 its separate 200/40/60 quality-study proposal.

Require complete JSON/EOS supervision with source/system tokens masked, then distinguish untreated-parent export, tuned training-runtime generation and tuned exported/restarted Ollama generation. Same-parent base/few-shot/tuned comparisons use the same served precision, template, decoding and input allowance. Record adapter/merge/converter/quantizer provenance and serving digest; different 4-bit formats are not assumed equivalent. A saved adapter, declining loss or eight smoke checks proves no general gain. Selection needs independent held-out generated accuracy/abstention and no new critical regression; keep base when evidence is worse or unclear, with a versioned rollback artifact. Procedure learning does not imply weight learning. DPO/RL, online training, multimodal training and automatic weight deployment are outside this bounded revision.

**Sequence and open gates:** Rodrigo's D1 model evidence → D4/D5 role/context behavior → D7 bounded personal procedures; separate D10 route proof as capacity allows. Shared schema/policy changes still need integration-owner review. Andrei's D8/D9 owners freeze the resulting profile before the pilot/final; this plan does not execute their packages. Recalibrate supervision/machine time for any comparison/X1; the existing 25–43-hour forecast is not reduced or silently expanded. Representative stability, alternative-model quality, training fit, export parity and held-out gains remain unverified. **Next module for this request: none — stop after plan/research review and snapshot verification, as requested; no implementation handoff is being executed.**

### 24.12. RAG evidence sufficiency, bounded retrieval and evaluation — 26 October research

**Scope:** proposed plan-only refinement for the current English-source phase; no application, schema, dependency, index or inference change. [[personal-assistant-rag-research-2026-10-26]] records primary papers/docs, eight local encoder/reranker candidates, existing implementation limits and acceptance. Architecture AD-24 and FR-13 match this continuation. It augments 24.9–24.10 without erasing their implementation evidence or changing 24.4's condition access.

**Diagnose the failing stage first.** The retained 141-note diagnostic found all expected-note candidates but only1/8 complete answerable responses. That is not evidence of a dense-discovery failure. For public development questions, independently annotate required answer facets, decisive original spans/qualifiers, valid alternative support bundles and answerability. Trace candidate discovery → source-window selection → hydration → final admission → supported answer. Store identifiers/hashes/spans/counts for provenance; full request captures are synthetic-only and personal logs must not contain source bodies or full prompts. Keep missing evidence, omitted qualifiers, admission loss, reader omissions and genuinely unanswerable cases separate. These evaluator labels never route ordinary runtime retrieval or enter protected final inputs.

**Route before similarity.** Trusted exact IDs and existing typed current/historical selectors take priority. Raw-source search, confirmed typed facts and active owner-tailored procedures retain separate authority and access contracts. Apply owner, selected source/principal/generation, lifecycle/retention, cutoff, history world and condition predicates before any lexical/vector/rerank limit. A semantic hit cannot confirm an identity, temporal value, permission or completion. Code-owned mandatory constraints cannot be ranked away; absence of admitted safety prerequisites blocks preparation/effects.

**Keep scope-safe lexical retrieval as the reference.** Current code uses lexical AND membership/phrase priority plus own-body scoring, not BM25. Optional BM25 must define allowed-corpus statistics: adding another owner's or post-cutoff documents must not alter the request's scores/ranking/admitted evidence. Row filters alone do not give SQLite's shared-table BM25 owner-local statistics. This is a review/test requirement, not an implemented partition scheme. Test ineligible-document perturbation and preserve deterministic ties. A future vector path also needs pre-authorized/scoped candidates; global top-k followed by filtering is insufficient.

**Optional hybrid lane:** admit one embedding configuration only for named lexical/paraphrase discovery misses. Lexical and dense paths use the same eligible original source universe, with exact IDs protected. Proposed initial lane caps are24 each, constrained with exact IDs by the existing 64-event combined cap; deduplicate canonical event/revision/span identities. If used, freeze rank-based RRF and ties rather than adding incomparable score scales. A reranker is a separate conditional enhancement for ordering misses, with a proposed maximum 12 eligible pairs per batch. Neither score is a calibrated truth/sufficiency probability. A lexical-only configuration must never be labelled hybrid. No extra model is authorized by this proposal.

**Hydrate meaning, then pack.** Retain original bounded source windows with actor/antecedent, negation, exception, table header and correction/cancellation context. Group complementary support and remove overlapping duplicates. Current search limits remain: query 256 characters, at most 8 selected source events, 512 characters per excerpt and 4,096 total excerpt bytes; all serialized headers/context still share 6,144 input / 1,024 output / 1,024 headroom. Character, byte, encoder-token and model-token limits are distinct. Future child indexing may start at 256 encoder tokens / 32 overlap as a development hypothesis, not an established optimum.

Do not assume longer parents or multiple windows per event fit today's unique-event/shared records. Improve selection within current shapes first; a named remaining miss may justify a minimal versioned span-aware hydration/record proposal for integration-owner review. Never fabricate a joined quote or silently widen limits. If full support cannot fit, expose partial/insufficient evidence. Permit at most one targeted follow-up read/search for a named missing qualifier as a proposed starting stop rule; unchanged input does not justify a loop. Require source edits, new dependent messages, unsupported-language follow-ups and forget to fence pending output/dispatch; this planning pass does not establish new implementation credit.

**Local model/index admission:** the research screen includes BGE-small-en-v1.5/E5-small-v2, both 512-token English encoders, and longer-window EmbeddingGemma/Nomic alternatives; MiniLM-L6 and Ettin 17M/32M are bounded pair-reranking candidates. Pin actual model/revision, tokenizer/effective window, query/document prefixes, pooling, normalization, dimensions/precision/metric, chunk/span rules, backend and device. Test overlength rejection rather than trusting truncating defaults. Same dimensions do not imply vector compatibility; changed profiles require a new derived-index generation and complete declared coverage before publication. Mixed, partial or stale indexes expose their status rather than false absence. The original source and revision/retention fences remain authoritative.

CPU encoders still add resident weights, dependencies and active inference. Preserve the current Ollama-only/one-resident-model contract until an explicit integration/residency design is reviewed; CPU placement is not an automatic exemption. Charge online encoding, pair scoring, navigation and episode-triggered load/unload under the same eight-call/120-second episode ceiling, with bounded batch item/pair counts; model-call counts measure inference, while switching time counts once as active time. Declared common pre-episode warm-up/loading, prefix preparation, indexing and queues retain separate reporting under 15.1/24.3/D9. Freeze that boundary for all compared configurations, report total cold/warm cost, and never reclassify prior measurements after results. If no compliant route fits, keep lexical retrieval. No inference inside database transactions, hosted fallback, implicit download, hidden judge or unmetered rewrite/HyDE call.

**Evaluate complete support and complete answering.** Report candidate evidence recall, rank quality, admitted complete-support rate, qualifier/header/antecedent retention, supported required-facet recall, complete-answer rate on sufficient packets, supported-claim precision, citation entailment/completeness, correct abstention **with coverage**, unsupported answers and full cost. Empty answers have zero coverage and undefined precision. A supported partial informational answer is labelled partial; a missing safety prerequisite still blocks preparation/effects. For development only, a compact independently reviewed oracle packet of original evidence can separate reader failure from retrieval failure; it contains no expected-answer prose and is not another final condition. A model's own sufficiency claim is not an independent verifier.

**Comparison/selection:** use existing 16 development families and exposed diagnostics as development; no hidden gold or new final data. Compare the frozen lexical reference against one stage-justified challenger at a time under matched evidence/generation limits; changed windows/adapters/models are a retrieval-pipeline comparison. Require tested scope/time/retention/admission boundaries, no newly unsupported answer or critical cancellation/constraint miss, and better complete supported answering or equal correctness at lower active cost without hiding losses in abstention. Freeze tradeoffs before outcomes; tied/unclear evidence retains the reference. This is not a general gain claim.

Keep 16/12/12/40 families and 40-case/200-run final allocation. The adopted raw-evidence retriever is common/frozen across B0–B3; C0 denies history at every stage, and only B1/B3 receive the declared temporal projection/expansion. Apply those rules to query text, metadata, index/vector/cache construction, reranking and hydration. Semantic wiki text/generated context prefixes cannot become covert common-baseline evidence; the initial semantic-wiki exclusion remains. Cache/index identities include owner/source/retention/context/cutoff/world/condition/configuration generations; revalidate canonical support after ranking and before publication.

**Sequence and open gates:** Rodrigo's D4 diagnoses facets/spans and improves bounded selection/admission first; D1/D4 may later scope one compliant encoder/reranker feasibility study. Shared contracts/schema/dependencies/policy remain integration-owner work; Andrei retains D8/D9 custody, freeze and experiment execution. Reforecast any added supervision/machine work; no graph platform or revised capacity guarantee is introduced. Exact runtime fit, scope-safe index behavior and comparative quality remain unverified. **Next module for this request: none — finish the research/plan review and document synchronization only.**

### 24.13. Learned workflows for every action (AD-35) — 30 November 2026

**Scope and status:** Rodrigo adopted the direction on 18 November and the design on 30 November, and set the build before the 6 December delivery. Record: repository `docs/decisions/AD-35-learned-workflows-for-every-action.md` (section 11 updates it for AD-38, H1b, H5a and H6). The evaluated pipeline is untouched: the `workflow` tool is not registered in promotion, pilot or final modes, and B0–B3 and C0 stay unchanged and frozen.

**What a workflow is.** A versioned record per owner and action family: a name, a fenced "use when" line, typed inputs, a closed step list (call one read tool the chat agent has, pick among offered IDs through a quarantined chooser, change through exactly the direct tool path including its holds, use an approved web workflow, stop before an effect that has no capability), an effect class (reads or changes), provenance and a canonical payload hash. Arguments bind only to typed inputs, constants from the source run or typed fields of earlier steps; IDs only through pick.

**How one is made.** Code traces every authenticated owner turn that called a tool (never a `lan` turn). A new action shape makes one draft when the turn was answered, had no tool error or refusal, every change has a confirmed receipt and the owner did not correct or undo it. Only the clean prefix up to the first read of third-party text is learned. Code distils the arguments; a labeller call settles an argument code cannot classify and a namer call writes the name, each tool-free with thinking off, at most two model calls per draft and three drafts a day, in idle time. A dry-run replay against the source run must match before a draft can switch on.

**Switching on and use.** Reads switch on by themselves with an Undo held as a narrowing tap; changes switch on only through a held `workflow_on` item, with the typed app code in the app and the terminal. At most three matching workflows appear in the context pack and the `workflow` tool is offered only then (the chat tool schema budget is full), counted against the 6,144-token input cap. Code runs the steps; a held or failed step ends the run with its typed result and an `unknown` receipt is never retried. Signals, a curator (stale after 30 days, archived after 90, never deleted, pin, at most 40 active), a ledger and erasure through the one reach complete it.

**Evidence.** Development families (find a message, find free time, move an event, add a study block, create a task, flight offers), each A/B tested against the plain tool loop and scored in its own process; a family is enabled only if it does not regress. Failure cases: duplicate turn, tainted turn, replayed or foreign Undo, erased source, stale version, wrong owner, an `unknown` receipt mid-run, DST date input.
