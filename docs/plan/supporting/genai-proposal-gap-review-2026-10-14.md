---
type: project-audit
description: "Second research/review of Personal Assistant proposal v2: 28 gaps, v3 fixes, recovery and retention contracts, focused evaluation budget and remaining feasibility gates."
area: [ai-and-ml, programming-and-software-engineering]
status: complete
status_detail: review-complete-implementation-unverified
tags: [llm, architecture]
keywords: [personal-assistant, proposal-review, temporal-memory, skill-learning, outbox, retention, evaluation]
courses: ["[[generative-ai-2026-2027]]"]
projects: ["[[genai-connected-life-assistant]]"]
related: ["[[genai-assistant-research-and-evaluation-2026-10-14]]", "[[genai-concept-research-prompt]]", "[[llm-wikis-and-context-engineering]]", "[[laptop-gpu-tdr-2026-10]]"]
created: 2026-10-14
last_verified: 2026-10-14
updated: 2026-10-14
---

# Personal Assistant Agent: second research and proposal review

**Outcome:** revised the proposal itself to v3, preserving the multi-purpose concept and all user-specified integration/local-inference constraints. The 28 gaps below are addressed as explicit design contracts or named feasibility gates. They are not implemented or experimentally resolved.

- [Revised four-page PDF](../../../output/pdf/Personal_Assistant_Agent_Proposal_v3.pdf)
- [Editable proposal](../../../output/pdf/Personal_Assistant_Agent_Proposal_v3.md)
- [[genai-assistant-research-and-evaluation-2026-10-14]] retains the full ten-question research, prior-art comparison, exact dated pins and sources.
- Raw critical-review findings and edge cases are retained under `_bmad-output/planning-artifacts/research/`; they are working artifacts, not extra wiki notes.

## Scope and evidence status

**I - supplied requirements:** own Gmail identity; two-way WhatsApp via a linked-device bridge; Leho through Chrome only; Revolut through Enable Banking's free restricted mode and never payment execution; Python/Pydantic AI/SQLite; all model inference local via Ollama on an 8 GB RTX 4070 Laptop with 32 GB RAM. Two students, seven weeks part-time; 17 November intermediate defence and 6 December prototype/report. The initial concept's rejection is user-reported. Teacher approval of this revision remains unknown.

**V-D** means primary documentation checked on 14 October 2026; **V-P** means a paper's reported method, not independent reproduction; both carry **[ext, 2026]**. **R** is a recommendation or target. **U** is unresolved behaviour, compliance interpretation or hardware/account performance. No live connector tests, training, benchmark measurements or prototype code were produced in this task. Availability pins remain the first report's dated candidates, not an installed lockfile.

The attached v2 PDF supplies proposal content. The pasted research request and the user's request for another review supply instructions. BMAD's critical and edge-case lenses were applied to that content, then findings were checked against primary sources and Context7 for affected APIs/libraries. This is a new review pass on the supplied artifact; it does not claim independent reviewers or an independent fresh agent session.

## Ten changes with the best depth-to-effort tradeoff

**R - ordered judgement, not a grade forecast.** S is roughly 2-6 focused person-hours, M 6-18, L 18-36. Estimates overlap and must be tested against actual team capacity.

| Rank | Change | Why it matters | Effort / risk |
|---|---|---|---|
| 1 | Define verified obligation closure and reopening | Prevents polished answers or partial payments from counting as success | S-M / medium |
| 2 | Add durable outbox and unknown-after-dispatch state | Prevents blind retries after an email/booking might already have succeeded | M / medium |
| 3 | Bind single-use approvals to an exact payload and evidence revision | Makes the permission gateway demonstrable under changed prices/recipients | M / medium |
| 4 | Replace unlimited archive/personal-training promises with source-specific retention | Corrects data-policy and erasure assumptions before real-data deployment | S-M / high unresolved policy interpretation |
| 5 | Freeze a matched four-condition evaluation and independent gold ledger | Isolates memory versus learned skills and exposes false closure | M / medium |
| 6 | Measure closure coverage and intervention recall as well as precision | Stops an always-abstaining or always-silent assistant gaming the metrics | S / low |
| 7 | Handle expired cursors, sleeping laptops and stale sources explicitly | Makes the persistent assistant more than a happy-path demo | M / medium |
| 8 | Quarantine procedural learning and test delayed memory poisoning | Stops successful-looking experience from acquiring future authority | M / medium |
| 9 | Prove local inference and the entire tuning/export cycle early | Prevents a promising model name becoming a last-week dependency failure | S-M probe, L tuning / high |
| 10 | Keep three deep workflows and rebalance partner ownership | Preserves breadth while protecting reproducible experiments and defence time | S planning / high capacity risk |

## What the second source pass adds

### Data use and retention

**V-D / [ext, 2026]:** Google Workspace limits use of scoped data to appropriate visible features and restricts training beyond the specific user's personalized feature. It also requires secure data handling, including encrypted stored data/tokens. The API terms restrict permanent copying and caching, with express content-owner permission or applicable-law exceptions. These documents contradict an unconditional “keep every Gmail item forever” promise; they do not establish that every personal database is forbidden. [Workspace policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy), [API terms](https://developers.google.com/terms).

**R:** use synthetic data for shared evaluation and training. Define intake, retention and permitted derivations per source. Before real Gmail archive/personal training, document feature-specific consent, the applicable permissions/exceptions and deletion behaviour. Exclude real Gmail from shared generic-model training and public fixtures. **U:** permitted retention for this exact app and other correspondents' material; private-use/OAuth verification and security-assessment applicability. Local processing alone is not evidence that these are settled.

### Delivery and recovery

**V-D / [ext, 2026]:** Gmail can reject an expired history cursor with HTTP 404; Calendar returns HTTP 410 for invalid sync tokens and requires full synchronization. Gmail's send method returns a Message on success; the opened reference does not establish an exactly-once retry guarantee. [Gmail sync](https://developers.google.com/workspace/gmail/api/guides/sync), [Calendar sync](https://developers.google.com/workspace/calendar/api/guides/sync), [Gmail send](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send).

**R:** rebuild only the affected provider cache, retaining local obligations, evidence links and audit state. Persist new source events and their cursor in one local commit. A disconnected source reports its last successful sync; no new “paid” or “confirmed” claim can rely on stale data alone. Sending uses a durable outbox; post-dispatch uncertainty requires reconciliation or user review, not an unconditional retry. **U:** adapter-specific receipt lookup and duplicate suppression guarantees.

**V-D / [ext, 2026]:** SQLite WAL permits readers alongside a writer, but only one writer at a time and requires same-host shared memory. The WAL is part of persistent database state. [SQLite WAL](https://www.sqlite.org/wal.html).

**R:** short transactions, one write queue, worker leases and optimistic revision checks. Never hold a transaction during an LLM/network call. Use a consistent backup mechanism rather than copying only the active database file. An external account operation and a SQLite commit cannot be treated as one atomic transaction; that is the reason for explicit uncertain-delivery state.

### Local execution and authority

**V-D / [ext, 2026]:** Ollama documents disabling cloud functionality, loopback binding and concurrency settings; parallel requests multiply context-memory demand. Its chat response exposes token and timing counters. Native structured output is documented for local Pydantic AI/Ollama integration. These features constrain syntax and configuration, not semantic correctness. [Ollama FAQ](https://docs.ollama.com/faq), [chat API](https://docs.ollama.com/api/chat), [Pydantic AI Ollama](https://pydantic.dev/docs/ai/models/ollama/).

**R:** explicitly disable cloud mode and reject cloud model names/providers; verify configuration after restart. Start with one loaded model and one request. Reserve context for schemas, images, reasoning/output and observation history, and measure actual API counts. Separate tool-free extraction from action planning. [[laptop-gpu-tdr-2026-10]] makes hardware stability an early gate, not an assumption. **U:** stable local latency, VRAM use and train/export/Ollama parity.

**V-D / [ext, 2026]:** MCP says tool annotations are untrusted unless the server is trusted; local server execution itself creates a privileged boundary. WhatsApp's EEA terms constrain unauthorized automation and collection. Neither tool labels nor a test number establish authorization. [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools), [MCP security](https://modelcontextprotocol.io/docs/2025-11-25/tutorials/security/security_best_practices), [WhatsApp terms](https://www.whatsapp.com/legal/terms-of-service-eea).

**R:** two first-party local MCP surfaces, context and gated actions, with a code-owned capability registry and fixed server commands. Maintain the required bridge approach as a feasibility risk. Verify self-chat, owner commands, selected-chat filtering, message identifiers and reconnect history before claiming integration. No numeric ban likelihood was established. **U:** acceptable bridge use and actual account behaviour.

### Persistent learning threats and coordination

**V-P / [ext, 2026]:** MemoryGraft studies poisoned retrieved experience in an agent memory system. Hidden in Memory studies delayed poisoning across memory write, retrieval and subsequent behaviour. These are preprint-reported experiments, not reproduced tests of this project's local model. [MemoryGraft, 18 December 2025](https://arxiv.org/abs/2512.16962), [Hidden in Memory, May 2026](https://arxiv.org/abs/2605.15338).

**R:** include an attack written on day 5 but triggered on day 22; the prompt-boundary test must span ingestion, consolidation, retrieval and skill promotion. Treat bank details, contact identity and “user approved this” statements from sources as untrusted candidate facts. Verifiers and policy remain outside writable memory.

**V-P / [ext, 2026]:** the 12 October 2026 Substrate-Centric Coordination preprint describes shared-work quality and reading burdens; the Scaling Agent Systems study reports coordination tradeoffs under controlled budgets. Neither proves that more specialists improve this laptop's workflows. [Substrate-Centric Coordination](https://arxiv.org/abs/2610.16120), [Scaling Agent Systems](https://arxiv.org/abs/2512.08296).

**R:** use typed shared artifacts, task receipts and serial model work. Keep the four-condition primary experiment free of agent-count changes; a single-orchestrator/specialist comparison is optional after the primary result, not another required factorial axis.

## Gap coverage and remaining evidence

**R - “addressed” below means the proposal now specifies handling or a gate. It never means the prototype passed a test.**

| Gap found in v2 | V3 treatment | Evidence still owed |
|---|---|---|
| Promises that the user no longer tracks their life | Assistive framing, visible uncertainty and user control | User/teacher evaluation; no clinical claim |
| Unconditional all-source permanent archive | Per-source permitted retention and selected intake | Exact Gmail/WhatsApp/Leho permissions and retention policy |
| Extraction lacks a candidate/abstention path | Typed fields, provenance and confirmation for uncertainty | Missing/ambiguous/contradictory-field tests |
| Same-name people can merge across channels | Confirmed provider IDs, owner-scoped aliases, isolated personas | Duplicate names and identity-change fixtures |
| Valid time alone loses late corrections | Valid/observed time, revisions and original date text | DST, all-day, relative-date and late-arrival tests |
| “Closed” has no domain-specific definition | Explicit postconditions, receipts, waiting states and reopening | Owner actions versus sent/booked/attended distinctions |
| Delete-source promises instant erasure of everything | Derived-data cleanup, adapter retirement, backup expiry | Restore/deletion test and documented residual limits |
| Local disk/profile implies sufficient privacy | Encrypted data/tokens, profile secrets, redacted logs | Actual encrypted storage and key handling |
| Source filtering ignores poisoned future memory | Delayed write/retrieve/action attack cases | End-to-end attack results |
| Skill scan/approval substitutes for validation | Candidate quarantine, independent verifier, changed-site replay | Held-out skill outcomes and rollback test |
| Every approval/ignored reminder becomes feedback | Label content/style/permission/timing separately; silence unlabelled | Labelled feedback protocol and audit |
| Weekly LoRA and new multimodal export are assumed | One conventional text 4B synthetic pilot; full deployment gate | Training memory, export/template parity and regressions |
| Payment QR/checksum implies a valid or usable invoice | Prepare validated fields; QR/app compatibility separately checked | Fraud uncertainty and real app acceptance |
| Any transaction may close a bill | Unique booked match; partial/pending/ambiguous stay open; reversals reopen | Reference/counterparty availability and coverage |
| 8k/8 GB treated as guaranteed fit | Full-context accounting, serial scheduling, stability probe | VRAM/latency and recent GPU-reset resolution |
| Specialists/worker share state without coordination contract | Typed artifacts, queued GPU, short writes and leases | Concurrency and revision-conflict tests |
| Account cursors/re-consent/backfill omitted | Source-specific recovery and freshness | Restart, expired cursor/session and pagination tests |
| Dispatch crash/retry or changed approval target omitted | Durable outbox; unknown state; exact single-use approval | Send/booking fault injection and reconciliation |
| MCP/skill metadata appears to confer authority | Code-owned capabilities and privileged adapter boundary | Disallowed tool/argument and server-start tests |
| Chrome “never sees passwords” / page read treated harmless | Manual login, protected session, destination/transmission limits | Cookie leakage, login/CAPTCHA and navigation tests |
| WhatsApp routing/self-replies/buttons assumed | Explicit bridge gates; owner-bound commands; local-panel fallback | Read/reply/self-chat/reconnect and loop suppression |
| Bank consent/coverage/free mode too generic | Own linked accounts only; query actual expiry/fields | Account-specific Enable Banking probe |
| Schema validity confounded with correct actions | Tool-free extractor; semantic checks; bounded planning | Date/amount/tool-argument repair and stop tests |
| Train/test month lacks leakage controls | Time plus template-family split; inaccessible gold ledger | Frozen split manifest and audit |
| Broad ablations and precision-only metrics hide failure | Matched 2×2 design; runtime pilot; coverage/recall | Measured runtime, paired outcome table and error analysis |
| Dense milestones blur mocks and live evidence | Three complete workflows; named connector gates | Dated live-versus-mock results, explicit failures |
| Pair ownership is imbalanced and defence unspecified | Layer ownership plus mutual workflow review | Actual capacity and partner agreement |
| All course techniques/approval assumed | Selected useful techniques; teacher questions and proposal status | Acceptance, mandatory technique and report requirements |

## Design contracts behind the concise proposal

**R - recommended implementation contract, not software produced here.**

### Obligation, identity and time

- An obligation records owner, kind, source IDs/revisions, responsible party, due interval/timezone, dependency, state, closure reason and receipt. State transitions are validated in code. Unsupported kinds remain proposed; source deletion can invalidate an evidence-dependent obligation rather than invent completion.
- Pending, partially paid, wrong-currency, ambiguous-reference or duplicate transaction cases require review. Amount/currency/account/reference and available counterparty evidence must uniquely match a booked transaction; coverage is reported when fields are unavailable. Reversals reopen the obligation. A checksum confirms structure, not authenticity or the payee's legitimacy.
- Calendar changes preserve recurrence/occurrence identity, cancellation and timezone semantics. Original relative wording plus source timestamp/timezone accompanies normalization. Ambiguous or nonexistent local times around DST need explicit resolution, not a guessed timestamp.
- Source deletions/corrections retract unsupported derived facts. Identity is scoped to the user/persona and confirmed channel ID; inferred aliases are candidates, not silently merged contacts.

### Permission, delivery and browser

- Hash the full recipient list including CC/BCC, subject/body/attachments, destination, booking amount/currency/time and evidence revision. An authenticated owner grants an expiring single-use capability. At execution, recheck scope, action limits, current revision and target. A skill or source cannot grant this capability.
- A queued operation is ready, leased, dispatched, confirmed, unknown or failed. Record intent before dispatch. A crash after possible dispatch cannot cause automatic re-send solely because a receipt is missing. Reconcile, or show the owner the uncertainty. Do not promise distributed exactly-once semantics without provider-specific proof.
- Browser reads use allowlisted destinations; blocked URLs, downloads, redirects, account actions and data-bearing transmissions have a policy. Do not expose arbitrary JavaScript or unrestricted browser operations to the model. Detect credential pages/CAPTCHA and stop for the user. Fresh snapshots and price/identity checks invalidate stale approvals.
- Side effects get provider IDs and checkable postconditions. A received page saying “success” is evidence to verify, not unrestricted proof. Undo means available compensation (for example a supported cancellation), with explicit limits.

### Memory, skills, model and scheduler

- Candidates are declarative procedures calling existing bounded tools; no automatically generated shell/browser scripts. Validation covers an unseen request, a layout/label change, changed commitment data, and adversarial source text. A verifier checks receipts and state outside the model's writable evidence. Promotion/version rollback does not expand tool permissions.
- Source IDs propagate into memories, vectors, examples and skill provenance. Deletion retracts these records and retires adapters trained on them; encrypted backups have a documented expiry/restore rule. Do not promise parameter-level unlearning from deletion.
- Natural-language recurring jobs compile to a typed, owner-confirmed schedule, with explicit timezone/quiet hours and bounded missed-run catch-up. They reuse action permissions; a schedule is not a standing permission to send, book or pay.
- Rate limits, bounded retries and model-call budgets prevent endless repairs. One GPU queue coordinates inference, embeddings, optional transcription and training. Training is not scheduled concurrently with interactive inference. Provider configuration rejects remote inference. Hardware stability and full-cycle export remain gates.

## Focused evaluation and resource arithmetic

**R:** retain the life-month corpus as controlled synthetic context, but freeze a smaller evaluable obligation set. Per persona: 15 training obligations in days 1-14, 5 validation in days 15-21, and 20 test in days 22-30. A template family cannot appear in training and final test merely with changed names. Skills may learn from the training prefix; no test gold, future transaction or evaluation verdict is exposed to the agent. Each condition has isolated storage initialized from the same prefix.

Primary four conditions are B0 hybrid retrieval plus fixed authored procedures; B1 adds temporal graph; B2 adds validated learned procedures; B3 adds both. Use the same main Qwen3.5-4B model, context/tool budget, common extraction inputs and scripted owner responses. This estimates the incremental value of temporal/skill systems under controlled extraction; it does not measure all end-to-end model improvements. Report end-to-end extraction/recovery separately.

**Calculated planning counts:** 40 test episodes × 4 conditions × 3 repeats = **480 episodes**. Cap each at 8 model calls and 120 seconds of episode runtime. At that cap, episodes alone take at most 16 hours; this excludes model load/setup/recovery/evaluation overhead and is not a measured forecast. The 48-episode pilot (12 diverse episodes × 4 conditions) measures actual p50/p95 runtime and forecasts the final campaign. If too costly, preregister a balanced reduction before exposing final outcomes; never drop failed cases after the run.

Completion target is B3 minus B0 ≥10 percentage points on verified on-time outcomes. Alert precision target ≥90% is paired with required-intervention recall and interruption burden. Measure closure precision and fraction of truly completed obligations recognized, so “never close anything” cannot win. Report paired per-obligation effects, repeat/seed spread and per-persona results; cluster uncertainty by obligation. Two synthetic personas are not evidence about a population or ADHD treatment.

Keep secondary work bounded: a labelled extraction/draft hold-out for base versus retrieved examples versus one tuned text model; clean/changed mock browser replay; 20 real read-only Leho tasks; and 100 safety/recovery cases with named attack-family coverage. Numeric case counts do not mean 100 independent vulnerabilities or security certification. Reject/abstain and successful authorized actions both need cases. An optional small QA set and model-selection probe help diagnosis; they do not multiply every primary configuration by every model/context/agent-count setting.

**R - capacity assumption:** 2 people × 7 weeks × 10 hours/week = **140 person-hours**. One workable envelope is 20 hours for local/account feasibility, 20 for fixtures/evaluation harness, 35 for ingestion/context/ledger, 30 for gated workflow/browser/skills, 15 for the tuning pilot and 20 for runs/report/demo. These are planning allocations, not actual estimates proved by implementation. Reallocate after the first week's measured progress. Do not spend evaluation/report time on optional channels or extra models.

The ordered cut list is weekly personal tuning, DPO, voice, extra specialists, iRail/travel planning and broad live sites, then optional QA/model ablations. Preserve multi-purpose context across the three workflows, learned-skill validation, the four-condition baseline and recovery/safety checks. A hard-constraint connector failure remains declared; a replay mock supports experiments but cannot satisfy a claim of real integration.

## Coverage of the original ten research questions

| Original question | First report retained | New second-pass contribution |
|---|---|---|
| Prior art | Hermes/OpenClaw/commercial comparisons | Shared typed artifacts and coordination-cost caveat; very new preprint marked as such |
| Context database | Temporal/hybrid/Markdown tradeoffs and benchmarks | Retention, observed time, retraction and source-cache boundaries |
| Skill learning | SkillsBench/SkillLearnBench and external validation | Candidate authority boundary, regressions and delayed poisoning |
| Personalisation | Memory/examples/SFT alternatives | Feedback semantics, synthetic-first pipeline and Gmail-use gate |
| Local models | Exact dated models/versions and vendor-reported benchmark caveats | Explicit local-only settings, concurrency/token accounting and stability |
| Browser | Accessibility/screenshot hybrid, locators, mock changes | Approval races, cookies, transmissions and stop conditions |
| Integrations | Own Gmail/bridge/Enable Banking feasibility | Cursor expiry, unknown delivery, self-chat routing and receipt gates |
| Safety | Code permissions and prompt-injection benchmarks | Memory write/retrieve/act tests, exact capability and rollback contracts |
| Evaluation | Synthetic life month, gold verifier and targets | Matched 2×2 core, leakage controls, coverage/recall and 480-run pilot budget |
| Scope | Dated staging and cut order | Three complete workflows, explicit capacity arithmetic and balanced ownership |

## Remaining gates and delivery record

1. Teacher acceptance of depth and scope; whether fine-tuning/diffusion is compulsory and a failed tuning experiment is acceptable; synthetic evaluation and unofficial WhatsApp acceptability.
2. Andrei's agreement to the work split and actual weekly capacity.
3. Stable GPU inference/training, resolved package environment, local-only enforcement, actual VRAM/latency and tuned-model deployment parity.
4. Own Gmail/Calendar refresh/re-consent and receipt handling; WhatsApp read/send/self-chat/restart/backfill; real browser-only Leho reads.
5. Enable Banking's own-account coverage, actual consent/session limits and transaction matching fields; banking-app QR acceptance.
6. Exact real-source retention/consent/security requirements, encrypted storage and deletion/backup/adapter-retirement behaviour.
7. Frozen fixtures, pilot runtime, independent verifiers and held-out outcomes. All performance targets remain unmeasured.

**Consulted:** project hub, first research report and saved research prompt; [[generative-ai-2026-2027]]; [[llm-wikis-and-context-engineering]] and [[llm-wiki-context-engineering-research-2026-10-summary]]; [[laptop-gpu-tdr-2026-10]]; vault conventions/vocabulary/skill manifest/open questions; v2 proposal and primary sources above. Historical proposal preferences were used only for concise, technical presentation.

**Updated:** this audit, the v3 PDF/editable proposal, project hub, first research note's second-pass addendum, context-engineering note, [[00-meta/open-questions]] and [[00-meta/log]]. Generated navigation is refreshed by vault maintenance. No account writes, prototype implementation, submission or teacher approval occurred.

**Artifact verification, 14 October 2026:** the PDF has four A4 pages, 19 clickable source links and all 14 checked critical phrases. All pages were rendered and visually inspected; text falls within the page margins, with no observed clipping, overlapping text or missing glyphs. The main body is 9.7 pt. The raw review contains 28 findings and 26 structured edge cases. Evaluation-count arithmetic was checked separately; it remains a plan, not a run result.

The Downloads original and workspace v2 PDF both retain SHA-256 `e42b2c9b1f0be9c59e07020b18e4aebabb47d24942412e5b5021074e7009ac6c`, matching the pre-revision evidence. Only the new v3 deliverables were authored.

**Vault verification:** maintenance completed successfully: 432 notes, 0 errors, 5 existing warnings and 14 informational findings. The new log entry is present at line 1084 under `2026-10-14 | genai-proposal-v3-reviewed`. This verifies document/vault integrity, not prototype behaviour.
