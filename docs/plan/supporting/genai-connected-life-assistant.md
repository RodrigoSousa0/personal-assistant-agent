---
type: project
description: "Hub for the local proactive Personal Assistant Agent: source monitoring, temporal memory, validated skills, verified actions, research, development plan and team delivery."
area:
  - ai-and-ml
status: proposal
status_detail: proposal-resubmitted-2026-10-16
tags:
  - llm
keywords:
  - genai
  - personal-assistant
  - adhd
  - procrastination
  - agents
  - rag
  - mcp
  - feasibility
courses:
  - "[[generative-ai-2026-2027]]"
use_cases:
  - cognitive-load
  - ecosystem-integration
  - adaptive-scheduling
  - evaluation
updated: 2026-10-25
---

A proposed **local proactive personal assistant**: it monitors selected context sources, notices obligations without a direct request, remembers changes, prepares useful next steps and verifies follow-through. Owner chat supports questions, corrections and exact approvals. Flight research following a WhatsApp conversation is one illustrative use case alongside schedule changes, bills and school obligations. The complete target remains proposed; a synthetic source-to-obligation implementation is verified below. Connected workflows and usefulness remain unverified.

# GenAI connected life assistant

## Open this note when

**Latest feasibility research (16 Oct):** [[genai-assistant-research-and-evaluation-2026-10-14#Final proposal feasibility - 2026-10-16]] and the [full source-backed assessment](../../output/research/personal-assistant-feasibility-2026-10-16.md). A bounded proactive prototype is feasible; personal WhatsApp, account/site access, local-model performance and training/export remain measured gates. Rodrigo confirms AI tools are allowed for every part of the project.

**Current development plan — rebalanced 23 Oct:** [[personal-assistant-agent-development-plan]] now prioritizes shared monitoring→memory→next-step→governed action→follow-through capabilities, with schedule/deadline demonstrations and balanced bill/travel coverage. All 32 FR/eight NFR and the 60 reviewed controls remain traceable. Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol implement while Rodrigo supervises; carry the earlier **25–43 combined human supervision/review/live-check hours** provisionally until revised-slice calibration, machine/provider time separate. Target the shared-loop internal gate **26–29 Oct**, then contrasting cases before 14 Nov; defence 17 Nov/hand-in 6 Dec unchanged. Immediate execution stays Rodrigo-only; see the synthetic milestone below. Recorded foundation/triage credits do not establish live workflows or final results. Companions: [[genai-connected-life-assistant-prd]], [[genai-connected-life-assistant-architecture]], [[genai-plan-adversarial-review-2026-10-22]].

**Actual source reuse — 23 Oct:** [[personal-assistant-upstream-reuse-2026-10-23]] reviews pinned Hermes/Odysseus code and records R1 integrated at `545bde8`: shared explicit context budgeting is wired into triage; metadata-first pinned skill loading/dedup is a tested primitive for later registry/planner integration. Main checks: 642 offline tests passed, one platform skip, four local-model tests deselected; lint/format/types clean. Licenses and source/modification hashes are retained. Neither full harness nor a live integration was imported or verified by this slice.

**Technical concept:** [two-page explanation](../../output/pdf/personal-assistant-two-page-concept.pdf) and [editable source](../../output/pdf/personal-assistant-two-page-concept.md). Revised at Rodrigo's request to explain component roles, the agent workflow, persistent state, RAG/MCP integrations, scheduling, course relevance and the final prototype in plain technical language. This is earlier supporting context; proposal v3 and the confirmed constraints below take precedence where designs differ.

Use for Rodrigo's 2026-2027 GenAI project concept, teacher-fit questions, architecture, ADHD/procrastination evidence and semester scope. The final [minimalist product proposal PDF](../../output/pdf/genai-personal-assistant-product-proposal.pdf) has six short content pages and two source pages; its [editable version](../../output/pdf/genai-personal-assistant-product-proposal.md) is alongside it. The [longer research background](../../output/pdf/adhd-assistant-feasibility-2026-09-29.md) preserves the detailed technical options, evaluation design and 29 labeled sources without crowding the product proposal.

## Scope clarification — confirmed 23 October 2026

**Rodrigo's clarification:** flight searches and the Christmas-travel conversation were only an example use case. The intended project is the broader proactive personal assistant across selected parts of daily life.

The reusable capability loop is **notice relevant context → retrieve current memory/preferences → prepare or coordinate useful next steps → apply the action policy → follow up and verify the outcome**. Travel, a changed meeting, a bill and a course deadline illustrate different uses of this shared loop. Earlier references to a travel “flagship” describe a demonstration choice; they must not turn travel into the product definition or make its specialist the mandatory domain for the core.

**Assessment and filed replan:** the requirements already cover several domains, but the delivery narrative overweighted flight search. At Rodrigo's request to improve the plan, the 23 October revision changes the critical path/gates, D5 specialist, D7 candidate selection and D8 allocation. The proposed main demo uses schedule change plus a study/admin deadline through existing contracts; the final 40 cases are equally split across schedule/deadline/bill/research-travel. These are bounded engineering choices for the requested revision, not a user-selected exclusive use-case list. The submitted live travel demonstration/FR-8 remains separately tracked. No integration promise, requirement waiver, revised productivity estimate or teacher acceptance follows from this replan.

## Context, wiki and skill-library research — 23 October 2026

**Registry acceptance — 25 October:** application code `b704c74` is on local main. Clean-commit checks passed lint/format/types, the full 13-document handoff and **1,175 offline tests, one platform skip, six local-model tests deselected (206.78 s)**. The migration was exercised only on synthetic databases. Independent reviews cleared typed cardinality, owner/source admission, replay, legacy quarantine and bounded traversal. Human partner review and existing whole-project/live/privacy/study gates remain separate.

**Remaining context work — 25 October continuation:** plan24.10 records the implemented predicate registry, confirmed entity kinds, scalar/set/scope rules, versioned legacy quarantine and bounded traversal gating. A fresh independent ten-question local diagnostic and all failed/retuned attempts are preserved in [[knowledge-graphs-bigbrain-review-2026-10-summary]]. It found grounded but frequently incomplete answers; no general answer-quality gain is claimed. The application D4.2c slice/delivery ledger owns exact integrated checks. This adds no private source, external effect or change to the five-condition study.

**Context-quality continuation — 25 October:** plan section 24.9, architecture AD-22 and FR-13 now specify bounded original-span selection, scalar-versus-set relationship contracts and evidence-sufficiency/cost measurement. D4.4c implements phrase priority before the fixed candidate cap and better contiguous excerpt windows in the existing SQLite evidence reader; integration/check evidence belongs to the application delivery ledger. This does not implement the proposed predicate registry or establish model-token savings. The research remains [[knowledge-graphs-bigbrain-review-2026-10-summary]]; five-condition inputs and Rodrigo/Andrei ownership are preserved.

**Verified local integration — 25 October:** D4.4c is on application `main` at `349471e`. A clean-commit offline run passed **1,153 tests, one Windows/POSIX permission skip and six real-model tests deselected (247.87 s)**; lint, formatting (185 files), types and portable-plan integrity also passed. This verifies the bounded retrieval slice and existing exercised fixtures, not whole-package/live acceptance or measured answer/token performance. No model/GPU/provider call or push was made.

**Graph-focused follow-up — 24 October:**
[[knowledge-graphs-bigbrain-review-2026-10-summary]] reviews the vault and
current application source. The assistant already has temporal assertions,
evidence/supersession links and bounded one-hop entity traversal in SQLite.
Proposed improvements are predicate cardinality, measured retrieval-miss
diagnostics, explainable support paths and dependency views. Branch source,
reported integrated evidence and proposed work remain distinct; no graph
platform or runtime change was introduced by this review.

Repository publication and initial hosted CI results are recorded separately
in [[personal-assistant-github-repository]]. This dated record supersedes
earlier current-summary wording that no remote exists; historical entries
remain unchanged.

At Rodrigo's request, [[assistant-context-memory-and-skills-research-2026-10-summary]] reviews current context-store alternatives, LLM-wiki compilation, skill-library design and further pinned Hermes mechanisms. The proposed architecture keeps **canonical SQLite facts/responsibilities → bounded evidence retrieval → linked knowledge projections → separately validated procedures**. Graphiti/OpenViking/Letta supply useful patterns; no new memory platform or marketplace is required. Existing R1 remains the actual code-reuse credit; this research adds no new application code or runtime claim. [ext, 2026]

The development plan 3.3–3.5 and current backlog now sequence D4.2 lineage/time, D4.4 exact/FTS/context accounting, D4.5 corrections/wiki projection, D5 preparation and D7 registry/selection/validation. Embeddings require a development-only benefit/resource check and a frozen common retrieval method before the pilot. Semantic wiki text remains outside all five initial final-study model inputs to preserve the experiment. Required checks include stale/mixed-support summaries, forget propagation, full prompt admission and skill qualifiers lost by compact descriptions. Current execution stays Rodrigo-only; independent promotion and effects retain their assigned owners. Full readiness remains **CONCERNS** and the human-hour forecast is unrecalibrated.

## Personal skills and automatic learning — confirmed 23 October 2026

Rodrigo requires **all active skills to be tailor-made for their user**, with automatic creation/adaptation from useful experience and authenticated corrections, and automatic selection/use during normal tasks. Generic code/templates may be reused, but owner-tagged generic skills do not satisfy this requirement. This includes authored controls and fallbacks.

[[personal-assistant-personal-skills-review-2026-10-23]] traces Hermes background review/user-preference lessons and Odysseus draft/audit/publication/automatic-use paths at the existing source pins. Both provide useful mechanisms, while ownership alone does not prove tailoring. Plan3.6, FR-23/25, AD-21 and D7 now specify behavioral personalization evidence, bounded durable learning work, restricted candidate generation, independent validation, trusted activation and unprompted later use. One studied family has separate personal versions/control procedures for each synthetic persona; existing promotion/final counts remain, with added generation/review effort to recalibrate. Frozen evaluation denies learning publication; a development demonstration proves the automatic learning/use loop separately. No additional application source or runtime feature was delivered by this inspection. Existing R1 and Rodrigo-only implementation boundaries remain. [ext, 2026]

## User intent — confirmed 29 September 2026

- The purpose is **less to remember, decide and maintain** for people with ADHD or strong procrastination.
- **Deliverable preference:** a two-page, minimalist, ADHD-friendly technical concept PDF, not a marketing brochure. Explain how the system works, the methods, course fit and final prototype; keep full implementation detail in supporting research.
- This is a personal assistant across the user's ecosystem, not merely an isolated chatbot, task planner or goal coach.
- The user controls the agent. Standing permissions should let it handle ordinary coordination without giving the bookkeeping burden back through excessive questions, approvals or notifications.
- **Example A:** “New meeting Thursday at 9 am” triggers reconciliation of affected calendar, study, work, hobbies, chores, notes and reminders.
- **Example B:** “I want a more active and physical lifestyle” becomes a user-agreed plan, coordinated actions, follow-up and adaptation. Goals are one use case; tasks and events need not belong to goals.
- “Entire life” describes the long-term coordination ambition. It is not blanket permission to make purchases, communicate with other people, change healthcare or overrule the user.

## Relevant BigBrain context

- [[generative-ai-2026-2027]] — live brief and assessment rules.
- [[semester-5-schedule-2026-2027]] — competing semester commitments.
- [[ai-product-stack]] — evaluate the whole product, including data, serving and honest UI state.
- [[study-focus-assistant]] — prior small assistive-product context; distinct physical/computer-vision project, not this GenAI system.
- [[pretrained-model-adaptation-and-evaluation-workflow]] — evaluate original contributions separately from inherited model functionality.

## Course fit — live Leho check on 29 September

The [Project Assignment](https://leho-howest.instructure.com/courses/32815/pages/project-assignment) requires a pair, a working prototype combining several techniques, a dataset or pipeline, motivated design, evaluation and both partners understanding all components. Its own examples combine chatbots, RAG and MCP. **Inference: strong structural fit; individual teacher acceptance remains unconfirmed.** Fine-tuning and diffusion are not stated as mandatory for every project.

The live [syllabus](https://leho-howest.instructure.com/courses/32815/assignments/syllabus) confirms:

- Proposal: **4 October 2026, 23:59**.
- Intermediate defence: **17 November**, 5 minutes progress + 5 minutes questions; 10% of total course grade, included within the project component.
- Prototype and approximately three-page final report: **6 December, 23:59**.
- Course weighting: theory 40%, exercises 10%, project 50%. Final demo/presentation at most 10 minutes + 10 minutes questions.

**Historical AI-authorship question - resolved 16 October:** the September syllabus/upload-page reading raised a question about assessed AI assistance. Rodrigo now confirms AI tools are allowed for **every part of the project**, including proposal/report writing, coding, research, datasets, testing and presentation. This clarification supersedes the earlier request to clarify permission. Research/report production here did not contact teachers or submit anything.

## Evidence: what supports the idea, and what does not

- [NIMH adult ADHD overview](https://www.nimh.nih.gov/health/publications/adhd-what-you-need-to-know): planning, organization, daily-task memory and procrastination can be difficulties in adult ADHD. Symptoms vary; procrastination alone is not diagnostic. The assistant should support daily functioning without diagnosing or promising treatment.
- [Rozental et al., 2018](https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2018.01588/full): 12 randomized procrastination-treatment studies, 718 participants; overall standardized effect **g=0.34**, 95% CI 0.11-0.56, substantial heterogeneity. A three-study CBT subgroup reached g=0.55 after exclusion of another study; the exclusion and study quality limit confidence. Effect sizes are not percentage reductions and cannot forecast app efficacy.
- [Safren et al., 2010](https://pubmed.ncbi.nlm.nih.gov/20736471/): 86 adults already taking medication, 12 therapy sessions; ADHD-rating-scale response 67% with CBT vs 33% with relaxation/education. Evidence for clinician-delivered treatment, not for a chatbot replacement.
- [Chen, Meng and Nie, 2026](https://arxiv.org/abs/2603.17258): 22 interviews plus 20 additional ADHD-identifying adults assessing 13 speculative AI concepts. The abstract emphasizes emotional/social context and reports CSCW 2026 acceptance. Design evidence, not a deployed-system efficacy trial; abstract-level review here.
- [Harkin et al., 2016](https://pubmed.ncbi.nlm.nih.gov/26479070/): 138 randomized studies, 19,951 participants; progress monitoring improved goal attainment on average. Supports investigating feedback loops generally, not covert monitoring or a claim of ADHD-specific benefit.

**Design hypotheses, not clinical prescriptions:** rapid capture, explicit next actions, realistic buffers, easy recovery, low notification burden, user choice and shared state across apps. A seven-day student pilot cannot establish long-term adherence or clinical effectiveness.

## Similar products — official descriptions, no hands-on trial

| Product | Relevant overlap |
| --- | --- |
| [Tiimo](https://www.tiimoapp.com/) | Very close: AI input, breakdown, estimates, visual schedule and focus timer. |
| [Motion](https://www.usemotion.com/) | Prioritization, dependencies, deadlines and adaptive time blocking. |
| [Reclaim](https://reclaim.ai/features/tasks) | Calendar tasks, deadline-aware planning and conflict rescheduling. |
| [Goblin Tools](https://goblin.tools/) | Focused everyday AI tools, decomposition and estimation; not evidence for broad coordination reliability. |
| [Structured](https://structured.app/planning-assistance) | Visual/AI planning and unfinished-task review. Replan [help](https://help.structured.app/en/articles/4511874) had Pro/platform restrictions. |
| [Focusmate](https://www.focusmate.com/) | Human body doubling, an adjacent accountability format rather than whole-life planning. |

Do not claim novelty for “AI ADHD planner.” The proposed value is reduced coordination burden and a good recovery flow. A defensible course contribution can be a reproducible comparison; market uniqueness is unproven. No pricing or feature-absence claims were established.

## Proposed architecture — not yet adopted or implemented

1. **Interface:** chat plus Today view and short notification actions.
2. **Shared state:** tasks, events, projects, routines, optional goals, explicit preferences, observations, source provenance and permissions.
3. **Bounded agent:** intent routing, extraction, clarification, decomposition and explanations. Cap tool rounds and cost.
4. **RAG:** selected user notes and reviewed routine documents. Exact deadlines remain structured database facts.
5. **Tools/MCP:** calendar reads, notes retrieval, plan proposals and authorized changes; application code enforces identity, resource scopes and approval.
6. **Deterministic scheduler:** hard commitments, dependencies, availability and user priorities; minimize unnecessary changes and surface infeasibility.
7. **Persistent worker:** synchronize providers, handle reminders/reviews, retries, cancellation and partial failures.
8. **Audit and recovery:** versioned plans, deduplication keys, authorization bound to the exact diff, visible execution status and feasible undo/compensation.

Borrow persistent sessions, tools, adapters and background triggers from [Hermes Agent architecture](https://hermes-agent.nousresearch.com/docs/developer-guide/architecture) and [OpenClaw gateway design](https://docs.openclaw.ai/concepts/architecture). Do not inherit general shell access, unrestricted plugins or broad browsing merely because those frameworks offer them. “Hermes” here means Nous Research's Hermes Agent.

The semester recommendation is a Python service, small web UI, relational state store, retrieval index and worker from one codebase. This is not a pinned stack or tested deployment. Multi-user storage must enforce user isolation. A persistent host is necessary for reminders when the development laptop is asleep.

## Integration and autonomy details

- **MVP:** one calendar provider and one notes provider/selected Markdown source; internal canonical task state and one reminder channel. Calendar and notes are central integrations, not future-only extras.
- External appointments remain owned by the calendar. The app owns its flexible blocks, tasks and managed plan note. Do not rewrite arbitrary source notes or let two systems compete as the source of truth.
- [Notion capabilities](https://developers.notion.com/reference/capabilities) separate read/update/insert access; page access still matters. [Drive change logs](https://developers.google.com/workspace/drive/api/guides/about-changes) support tracking authorized changes. MCP does not bypass provider permissions.
- [Calendar synchronization](https://developers.google.com/workspace/calendar/api/guides/sync) needs invalid-token recovery; [push channels](https://developers.google.com/workspace/calendar/api/guides/push) expire. Provider calendar-change notifications are distinct from user reminders.
- [WebKit web push](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/) documents iOS/iPadOS Home Screen requirements. Test real devices, permission revocation, offline behaviour and sleeping/restarted workers.
- Standing permission may cover moving app-owned study/work/hobby blocks within agreed windows. Fixed external appointments, hard deadlines, communication and purchases require appropriate separate handling.
- Read imported text as data, not instructions. Tools must validate auth server-side; a model-supplied `approved=true` is not permission.

## Evaluation and feasibility estimate

**Primary question:** does the assistant reduce active user time, decisions, corrections and app switching needed to maintain a valid plan after a change?

Compare (A) structured forms + rules-only scheduling, (B) prompt-only planning, and (C) bounded agent + retrieval + constraints. Add a no-RAG ablation on note-dependent cases. Proposed 120 scenarios: 30 development and 90 held-out, with distinct templates/personas. Include both user examples, ambiguity, overload, privacy, stale state, revoked access and partial multi-app writes.

Measure extraction accuracy, violations, grounded retrieval, valid task/goal handling, latency, cost, retry behaviour and user effort. Targets such as zero accepted unauthorized writes, zero hard-constraint violations and Recall@5 >=0.85 are **proposed**, not achieved results. Small test suites cannot prove absence of real-world failure.

An exploratory 6-10-adult usability study can test perceived burden and controls after any required Howest participant/privacy approval. Use fictional data first; no diagnosis collection or clinical efficacy claim.

Estimate: **180 combined person-hours**, including 27 hours contingency; about 10 hours per student per week for nine weeks. This assumes minimal UI and tightly bounded integrations; validate actual availability. Preserve evaluation, notes/calendar coordination and both examples before adding voice, wearables, more providers or fine-tuning.

Illustrative cost only: at hypothetical $1/M input and $4/M output token rates, 20 calls/day of 900 input +150 output tokens for 30 days = **$0.90/user/month**; 100 calls/day of 8,000 +1,000 = **$36**. Neither is a vendor quote. Hosting, audio, retries and other charges are additional; routine reminders should use templates without inference calls.

## Privacy and claims

Minimize personal data; use synthetic benchmarks; provide clear provider/data-flow information, access revocation, retention and deletion including derived indexes. Health data may require an Article 9 condition in addition to an Article 6 basis. Medical-device status depends on intended purpose, not a disclaimer. An ADHD audience does not automatically make the application prohibited under the AI Act, but exploitative pressure creates serious concerns. These are research considerations, not a compliance certification; source-access limits are recorded in the PDF.

## Open questions / TODO

- Teacher acceptance of the expanded local proactive scope and any disclosed integration fallbacks. **Resolved 16 Oct:** Rodrigo confirms AI tools are allowed for every part of the project.
- Which notes provider and reminder channel best fit the pair's actual devices and experience?
- Partner identity, availability, ownership and shared defence preparation.
- Participant/privacy requirements for a small usability study.
- Whether a simulation fallback is acceptable for any blocked provider integration.
- Product benefit, long-term adoption and commercial differentiation remain untested.

## Delivery status

Implementation has reached a verified synthetic triage/obligation milestone (23 October), with live access, protected personal storage and broader memory/research/evaluation gates still open. The expanded concept was resubmitted on 16 October; teacher acceptance remains unknown. The full development plan remains a target, not evidence of complete delivery, successful training or a participant study. See [[#Synthetic triage milestone - 2026-10-23]] and the application repository's delivery ledger. Pending distillation: (none).

## Proposal review — 2026-09-29 (Claude, text review of both PDFs' markdown sources; layout not visually checked)

**Findings**
- The 8-page product proposal reads as a feasibility memo to Rodrigo ("Is it worth pursuing?", "Recommendation: proceed to teacher discussion", "no teacher has been contacted"), not a proposal from a student pair. The 2-page technical concept is closer to what the course brief asks for.
- Neither document names the partner, roles, dataset/pipeline, model choice, milestones or concrete evaluation (baselines, scenario count, metrics). The 120-scenario A/B/C evaluation design above is not in either PDF.
- Neither states what is original versus inherited from Hermes Agent/OpenClaw or existing MCP servers.

**TODO before 4 Oct 23:59 submission**
- Decide which document is the submission; strip meta/status text and BigBrain references from it.
- Add: partner + roles, data/scenario pipeline, model (hosted vs local), evaluation plan with baselines, milestones (17 Nov defence, 6 Dec final), RAG justification vs plain prompting, original contribution.
- **Resolved (Rodrigo, 4 Oct; extended 16 Oct):** AI assistance is allowed for every part of the project; the earlier permission/disclosure TODO is superseded.

## Revised short proposal — 2026-09-29

[Two-page proposal PDF](../../output/pdf/genai-life-assistant-proposal.pdf) written to fix the review gaps above: problem, idea + meeting example, pipeline (LLM agent → RAG → deterministic scheduler → MCP tools), technique table, ~120-scenario synthetic evaluation (A rules-only / B LLM-only / C agent+RAG+scheduler), milestones to 17 Nov and 6 Dec, scope, risks, AI-assistance disclosure line.

**Research used (abstract/leaderboard level, corrected 2026-09-29):** the first draft cited 2024 models (Natural Plan, original τ-bench with GPT-4/GPT-4o); Rodrigo flagged them as outdated and they were removed. Current basis: SCHEDBench (arXiv 2608.00991, Aug 2026): 13 current models (GPT 5.5, Claude Opus 4.6, Gemini 3.1 etc.), best 55.9% feasibility, drops under constraint reordering/rewording, but on large job-shop/timetabling/nurse-rostering problems, so personal-scale calendars should be easier; τ²-bench leaderboard (BenchLM, refreshed 28 Sep 2026): top models ~98-99%, mixed sources, tool calling no longer the main risk; RAG (Lewis 2020); MCP spec 2025-11-25. Design consequence: LLM proposes, deterministic scheduler validates; whether the scheduler is needed at personal scale is tested by baseline B (LLM-only). Rule: cite current-generation models only; check model dates against today's date.

**Still open:** partner name/roles (placeholder in PDF), milestone dates are proposed, teacher approval, AI-use permission (disclosure line in the PDF footer; remove only if permission is confirmed).

## Proposal v3 — 2026-09-29 (after Rodrigo's feedback)

`genai-life-assistant-proposal.pdf` rewritten (still 2 pages). Rodrigo's feedback and resulting decisions:
- **Apps are MCP connections:** Calendar (e.g. Google Calendar), Notes (Markdown folder/Notion), Tasks (own small MCP server), Reminders (own server, stretch). Host app enforces which tools each server may use; MCP does not grant permissions itself.
- **Scope developed:** capability table (capture, replan, break down, goals to actions, remember and learn, follow up, explain/undo), autonomy modes (Suggest / Assist / Automatic within rules), never-without-approval list, must-have / if-time / out-of-scope.
- **Memory library (new requirement):** agent records interactions and learns from them, like Hermes Agent and Odysseus. Design: profile + lessons + searchable interaction history, background step proposes entries, user can view/edit/delete and require approval, retrieved via RAG. Evaluation adds learning over time (corrections per session over a simulated two-week user, with vs without memory). Sources: Hermes memory docs (MEMORY.md 2,200 chars / USER.md 1,375 chars, SQLite FTS5 session_search, background learning loop) and Odysseus site ("persistent memory", "skills self-evolving").
- **Open:** memory privacy/sensitivity handling, partner, teacher approval, AI-use permission.

## Proposal v4 — 2026-09-30 (layout and clarity pass)

Same content decisions as v3; redesigned for scannability (still 2 pages):
- Added **research question**: does an agent with MCP tools, RAG and a memory library need fewer user corrections than a rule-based planner or an LLM alone?
- Added **We build vs we reuse** (build: agent host, Tasks/Reminders MCP servers, memory library, scheduler, Today view, 120-scenario set; reuse: LLM, existing Calendar/Notes MCP servers or APIs, embedding model).
- Architecture is now a diagram (User ↔ agent host ↔ memory; plan → scheduler → writes to MCP servers; reads go directly).
- Evaluation is a question/metric/target table; added ablation "C without memory". Plan is a timeline.

## Proposal v5 — 2026-10-03

Re-checked live Leho (Project Assignment page; upload page has no extra rules, file upload, due 4 Oct 23:59). Proposal must contain: problem + AI approach, techniques, high-level technical plan, work split. Wrote `output/proposals/genai-life-assistant-proposal-v5.md` / `.docx` (editable, maps 1:1 to those four items; v4 content condensed). **Open:** partner name and role split are placeholders; AI-assistance permission still unconfirmed (disclosure line kept); not submitted.

## Proposal v6 — 2026-10-03 (from scratch, submission candidate)

- **Partner confirmed:** Andrei-Rareş Dobrescu.
- New 8-page designed PDF `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (HTML source `genai-life-assistant-proposal-v6.html`, rendered with Chromium). Covers all four Leho proposal items plus: two scenarios, capability table, autonomy modes, technique-motivation table, architecture diagram + 8-step request lifecycle, proposed stack (hosted model vs local Qwen3.5-4B, FastAPI, MCP Python SDK, SQLite), MCP server/permission table, memory library, scenario pipeline, A/B/C + 3 ablations, metrics/targets, timeline 5 Oct–6 Dec, risks, ethics.
- **Proposed work split (to confirm with Andrei):** Rodrigo leads agent host, MCP integration, RAG + memory; Andrei leads scheduler, Tasks/Reminders MCP server, scenarios + evaluation; UI, report and defence shared.
- **Open:** Andrei's agreement on the split; teacher confirmation of scope, hosted API use and AI-assistance permission (disclosure line kept). Not submitted.

## Proposal v7 — 2026-10-03 (design pass)

- Rodrigo disliked the v6 look; asked for simpler, minimalist, warmer, professional. Same content, restyled: warm off-white paper `#fcfaf6`, warm charcoal ink `#2b2622`, one terracotta accent `#a 8502e` used sparingly (~10%), Lora serif headings + Inter body, no badges/chips/filled cards, thin rules instead of boxes, outline-only architecture diagram.
- Same filename `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (overwritten; 8 pages); source `genai-life-assistant-proposal-v7.html`. Design preference worth reusing: warm minimal, one accent colour, serif headings.

## Proposal v8 — 2026-10-03 (cut to essentials, submission version)

- Rodrigo: v7 had too much useless info; wants it straight to the point. Cut from 8 to 3 pages, same warm minimalist design. Kept only: problem, solution + one example flow, research question, techniques table (agent, MCP, RAG, memory, scheduler), technical plan + diagram, 3-line evaluation, work split, 5-milestone timeline, 5 refs, AI disclosure.
- Dropped: capability table, autonomy-mode cards, MCP permissions table, request lifecycle, memory deep-dive, metrics table, risk table, ethics section, Reminders server. Detail still exists in v6/v7 HTML for the report.
- Preference worth reusing: for course deliverables, map only to what the brief asks; keep it short.
- File: `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (overwritten); source `genai-life-assistant-proposal-v8.html`.

## Proposal v9 — 2026-10-03 (research-backed, submission version)

Tech research (Claude advanced research, 3 Oct 2026; secondary/vendor claims flagged) folded into the 3-page proposal. **Decisions adopted in the proposal:**
- MCP spec **2026-07-28** (stateless core; sampling deprecated), Python `mcp` 2.x; build **three own MCP servers**: Calendar gateway (writes only to a dedicated "Life Assistant" calendar, change log for undo), Tasks (SQLite), Notes (Markdown folder). Google's official Calendar MCP server is Developer Preview → related work only.
- Agent: **Pydantic AI** (approval-required tools / deferred tool requests = autonomy levels; OTel tracing).
- LLM role = parse intent + pick preferences + explain; **validator + OR-Tools CP-SAT** places blocks (learned preferences = soft constraints). Evidence: SCHEDBench arXiv 2608.00991 (13 LLMs not invariant to rewordings; preprint), Hao et al. NAACL 2025 (LLM + solver), MCPMark best pass@1 52.56%.
- RAG: SQLite FTS5 + sqlite-vec hybrid, EmbeddingGemma (or Qwen3-Embedding-0.6B).
- Memory: Hermes-style bounded profile + lessons from corrections; preference applied after seen twice. PrefEval (ICLR 2025) justifies explicit memory.
- Model: hosted primary; Qwen3.5-4B local = condition D experiment.
- Eval: mocked calendar, rule-based simulated user with hidden preferences, conditions A/B/C/C−RAG/C−Mem/D × 3 seeds, code-scored metrics, pass^3, corrections/day over 14 days, 95% CIs.
- Risks: Google OAuth refresh tokens expire after 7 days in Testing status → eval on mock, re-auth weekly; Notion dropped (hosted MCP needs interactive OAuth); fine-tuning stretch.
- Work split updated: Rodrigo = agent/approval, MCP servers, RAG, memory; Andrei = validator + CP-SAT, scenarios, simulated user, evaluation.
- Unverified (do not cite without checking): Calendar API quotas, model prices, GDPR/AI Act notes, non-Pydantic framework comparison.
- File: `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (overwritten, 3 pages); source `genai-life-assistant-proposal-v9.html`.

## Interface brainstorm — 2026-10-03 (not yet decided)

- **Pattern to copy:** a messaging *gateway* (Hermes Agent `gateway/`, Python, MIT; OpenClaw, TypeScript, MIT): one long-running process with per-channel adapters → normalised message → per-user agent session → reply rendered per channel; cron for proactive messages; allowlist / DM pairing; dangerous actions need `/approve`.
- **WhatsApp options:** (1) Baileys/WhatsApp Web (what Hermes and OpenClaw use): QR pairing, free, unofficial, ban risk → dedicated prepaid number + allowlist only. (2) Official WhatsApp Cloud API: since 15 Jan 2026 Meta's Business Solution policy bans general-purpose AI assistants where AI is the core product; plus Meta dev account and templates for proactive messages. (3) **Telegram bot**: official, free, inline buttons for Apply/Undo, proactive messages allowed.
- **Proposed (pending Rodrigo/Andrei):** channel-adapter interface; Telegram first; WhatsApp via Baileys as an optional demo channel; web page kept for Today view, diff history and memory editing.
- **Open:** pick channels; whether to build on Hermes directly vs copy the gateway pattern (course needs clear built-vs-reused split); update proposal?

## Proposal v10 — 2026-10-04 (dev plan + gateway, submission version)

- **Interface decided in proposal:** Telegram chat is the main channel (inline Apply/Edit/Undo buttons, proactive morning plan via JobQueue); small FastAPI web page for Today view, change history, memory. Gateway pattern copied from Hermes Agent (adapters → standard message → agent). WhatsApp = stretch adapter via WhatsApp Web bridge on a separate test number.
- **Verified via Context7 (2026-10-04):** Pydantic AI v2 `MCPToolset` + `approval_required()` / `DeferredToolRequests`; MCP Python SDK v2 `MCPServer` (stdio); python-telegram-bot `InlineKeyboardMarkup`, `CallbackQueryHandler`, `JobQueue`; sqlite-vec `vec0` + FTS5 RRF hybrid example; OR-Tools CP-SAT `new_optional_fixed_size_interval_var`, `add_no_overlap`, `minimize`.
- **Ownership:** Rodrigo = assistant (gateway/Telegram, Pydantic AI agent, Calendar/Tasks/Notes MCP servers, memory + learning loop, safety tests, condition D). Andrei = planner and evidence (validator, baselines A/B, CP-SAT, hybrid RAG + Recall@5 set, scenario generator, simulated user, eval harness, web Today view, full runs + CIs). Shared: data types (`Event`, `Task`, `ChangeSet`, `Scenario`), Friday merges, cross-review, defence rehearsal, report split (system/method vs evaluation/results).
- **Weekly milestones:** 5 Oct setup + model test · 12 Oct servers/baseline A/scenarios · 19 Oct agent + CP-SAT · 26 Oct Telegram + eval harness (1 Nov end-to-end) · 2 Nov memory + RAG · 9 Nov learning loop + simulator · 17 Nov defence · 23 Nov full runs (29 Nov results final) · 30 Nov report → 6 Dec submit.
- File: `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (4 pages); source `genai-life-assistant-proposal-v10.html`.
- **Open:** Andrei's agreement on the split; submit on Leho before 4 Oct 23:59.

## Project definition (Rodrigo, 2026-10-04) — supersedes earlier framing

Rodrigo's own summary: a personal assistant agent that manages the user's entire life (events, needs, calendars). It **monitors emails, notes and calendars** and makes changes and adapts **in real time**; manages the day-to-day; keeps track of everything important (deadlines, appointments, meetings); adapts schedule when a new event is added; **all calendar events are categorised by importance and type**; it is **not a prompt-driven bot** but a proactive assistant managing the user's life. He rejected the v10 problem/solution text (too "user tells it what changed", reactive).

## Proposal v11 — 2026-10-04 (proactive reframe, submission version)

- New problem: commitments scattered across inbox/calendar/notes; assistants are reactive; auto-schedulers only plan what you enter.
- Solution: watcher (polls Gmail history IDs + Calendar sync tokens every few minutes; Gmail Pub/Sub push = later, watch renewal ≤7 days) triggers the agent; example flow = deadline email → categorise (deadline/high) → solver adds work blocks → Telegram notice with Undo.
- Categories: type (deadline, exam, class, meeting, appointment, social, personal, chore) × importance (critical, high, normal, low); importance drives what may move and what notifies. LLM structured-output classifier, macro-F1 vs hand-labelled set; fine-tuned small classifier = stretch.
- Research question: can a proactive agent monitoring email/notes/calendar keep the plan complete and conflict-free with less user effort than a reactive chat assistant (baseline B) or a rule-based planner (A)?
- Four MCP servers: Email (Gmail read-only; never sends), Calendar gateway, Notes, Tasks. gmail.readonly is a Google *restricted* scope → stay unverified test app, own accounts only, fictional inboxes for eval.
- Ownership changed: Rodrigo = watcher, gateway/Telegram, agent, MCP servers (incl. Email), RAG, memory. Andrei = categorisation, validator, CP-SAT, baselines, scenarios (fictional inboxes), simulated user, eval harness, web Today view. 1 Nov checkpoint = new deadline email → plan updated automatically.
- File: `output/proposals/GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` (4 pages); source `genai-life-assistant-proposal-v11.html`.

## Name — 2026-10-04

- Rodrigo: do not call it "Life Assistant"; the project name is **Personal Assistant Agent**. Proposal v12 renamed (title, footer, body; dedicated calendar now called "Assistant").
- Current submission file: `output/proposals/GenAI_Proposal_PersonalAssistantAgent_Sousa_Dobrescu.pdf` (source `genai-personal-assistant-agent-proposal-v12.html`). The older `GenAI_Proposal_LifeAssistant_Sousa_Dobrescu.pdf` is superseded; do not upload it.
- 2026-10-04: Rodrigo clarified it is **both** a conversational agent (user can talk to it: ask what's next, plan, add goals, ask why) **and** proactive (watches email/notes/calendar and acts on its own). Don't take his summaries too literally. Proposal v12 updated: subtitle, solution, research question ("conversational agent that also monitors… on its own"), techniques row.

## Concise proposal revision - 2026-10-04

Reviewed the Downloads copy of `GenAI_Proposal_PersonalAssistantAgent_Sousa_Dobrescu.pdf` and v12 HTML, then rewrote the content, architecture and work split. Rodrigo ultimately requested a **simple, short proposal containing only the assignment essentials**. The final candidate is **one visually verified page**, about 420 words excluding the footer. The original Downloads PDF and vault v12 files are unchanged. No implementation, empirical evaluation or Leho submission was performed.

**Final candidate:** `C:\Users\rodri\Documents\Codex\2026-10-04\rev\outputs\Personal_Assistant_Agent_Revised.pdf`. Matching editable source: `Personal_Assistant_Agent_Revised.md` in the same folder. The earlier four-page revision was an intermediate draft and is not the final deliverable.

### Confirmed direction

- Keep the name **Personal Assistant Agent** and both authors, Rodrigo Sousa and Andrei-Rareş Dobrescu.
- The central concept is an ongoing assistant that monitors email, notes and calendars, tracks deadlines/appointments/tasks/routines, categorises events by type and importance, adapts the user's day and follows up. Conversation is also supported. Do not reduce the concept to a reactive bot or isolated scheduling tool.
- Rodrigo's "manages the user's entire life" paragraph is conceptual guidance, not literal unrestricted scope. The short proposal translates it into a feasible connected-source prototype.
- Prioritise clear writing. Include problem and AI approach, planned techniques, high-level technical plan and division of work. Remove extended risks, references, evaluation methodology and weekly scheduling from this deadline's proposal.
- Rodrigo confirmed unrestricted AI assistance is permitted and explicitly requested **no AI disclosure** because the teachers expect its use. The previous proposal-specific permission question is resolved by this user instruction; do not ask again or restore a disclosure.

### Architecture and work split proposed in the final candidate

- One Python application with Pydantic AI, a hosted language model, a background worker and SQLite. Poll Gmail, Google Calendar and selected Markdown notes every few minutes. One MCP server exposes Email, Calendar, Notes and Tasks tool groups, reducing the earlier four-server implementation burden.
- Both chat and source changes start the same workflow: retrieve context -> identify what needs attention -> propose adjustment -> validate -> apply permitted changes. RAG, classification, editable persistent memory and OR-Tools scheduling have distinct roles. The prototype logs actions and changes only its own flexible blocks, protecting fixed appointments.
- Telegram handles conversation, reminders and updates; a small FastAPI web view shows the plan and preferences. Fictional daily-life scenarios measure missed commitments, conflicts and corrections without a detailed experimental commitment in the short proposal.
- Rodrigo: agent, monitoring, MCP integrations, Telegram and memory. Andrei: classification, scheduling, retrieval pipeline, web view and scenarios. Joint integration, tests, report and presentation, with mutual review and shared understanding. Pair agreement on this proposed split remains to be confirmed.

### Review findings retained for implementation and final report

- Live [Project Assignment](https://leho-howest.instructure.com/courses/32815/pages/project-assignment) and [upload page](https://leho-howest.instructure.com/courses/32815/assignments/305527) checked 4 October: proposal due 23:59 on 4 October, intermediate defence 17 November, prototype/report due 6 December. No proposal page limit was shown; approximately three pages applies to the final report.
- [MCP specification 2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28) is verified, but no dependency combination was executed or tested. Pin compatible versions during implementation.
- [MCPMark](https://arxiv.org/abs/2509.24002) reports 52.56% pass@1 for its tested gpt-5-medium setup in the September 2025 paper. It is not the current best-model ceiling. [SCHEDBench v2](https://arxiv.org/abs/2608.00991v2) concerns combinatorial scheduling, not personal-calendar performance. Removed sweeping competitor and benchmark claims from the proposal.
- [Pydantic AI approval](https://pydantic.dev/docs/ai/tools-toolsets/deferred-tools/) does not replace application authorisation. Keep flexibility, priority, ownership and permission separate. Notes need actual change detection; retries, stale state and partial writes need explicit recovery.
- [OR-Tools](https://developers.google.com/optimization/cp/cp_solver) distinguishes feasible/optimal outcomes from unknown/infeasible ones. A solver timeout does not establish infeasibility, and logged changes alone do not guarantee safe undo.
- For later evaluation, compare reactive and proactive versions with the same model, retrieval, memory, scheduler and permissions. Keep scenario duration consistent, split template/persona families, reset memory between episodes, and aggregate repeats by scenario. Simulated actions are effort proxies rather than evidence of reduced real-user burden.
- [Gmail readonly](https://developers.google.com/workspace/gmail/api/auth/scopes) is restricted. [Google's seven-day rule](https://developers.google.com/identity/protocols/oauth2#expiration) concerns refresh tokens for external apps in Testing, with basic-profile-only exceptions. These details are supporting implementation notes, not required text in the short proposal.

**Open implementation choices:** hosted/embedding model, operating budget and host, precise label guide, pair agreement on work split and later evaluation design. These are not prerequisites for producing the requested short proposal.


## Markdown memory clarification - 2026-10-04

Rodrigo explicitly reiterated that the personal assistant must have a memory system using Markdown (.md) files. Updated the one-page Generative AI proposal accordingly: editable files store the user profile, preferences, routines and learned lessons across sessions; the agent retrieves relevant memories before acting and updates them after feedback. RAG includes memory retrieval. SQLite is for structured tasks and action logs, while the separate Markdown folder is the durable memory source. Selected source notes and agent-maintained memory are distinct. The revised PDF remains one visually checked page; the editable Markdown source was updated too. This is a proposal change, not an implemented memory system.


## Conversational core clarification - 2026-10-04

**Rodrigo corrected the proposal's problem and approach:** the product's core is a conversational personal assistant whose sole focus is managing the user's life. Monitoring email, notes and calendars is a supporting capability, not the main problem statement or product identity. His references to other conversational bots illustrate the chat interaction; do not make unverified claims about those products. This clarification supersedes the earlier monitoring-first framing, while preserving proactive follow-up.

- Lead with balancing responsibilities, goals and routines and helping the user manage them over time. Users talk to the assistant to discuss goals, plan, ask for help and change priorities.
- Memory supplies continuity; scheduling, tool use, connected sources and background checks support the ongoing assistant. Not every conversation needs a calendar change: the agent can respond, develop a plan or act.
- Retain editable Markdown (.md) memory for preferences, routines and lessons across sessions; SQLite holds tasks and action logs.
- Updated both `Personal_Assistant_Agent_Revised.md` and `.pdf` in `C:\Users\rodri\Documents\Codex\2026-10-04\rev\outputs`. The final PDF remains one visually verified page for MTS5 Generative AI, with only the required problem/approach, techniques, high-level plan and work split. No disclosure or added research section.
- Example now starts from a conversation about balancing exercise with coursework. Evaluation includes fictional conversations, task completion and preference recall, alongside scheduling errors and user corrections.

No new open question or implementation commitment was introduced. No submission performed.

## Researched conversational architecture - 2026-10-04

Rodrigo accepted the conversational direction but found the architecture and technical plan unclear, and requested research on similar products. Revised the existing one-page proposal after reading primary product and architecture documentation. This section supersedes the earlier proposed mandatory solver, separate web view and all-tools-through-one-MCP-server design. These are researched proposal choices, not an implemented or benchmarked system.

### Source observations

- [Hermes architecture](https://hermes-agent.nousresearch.com/docs/developer-guide/architecture): channel adapters call a shared agent loop, with separate session persistence and tool dispatch. [Hermes memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory) distinguishes bounded Markdown core memory from searchable conversation history.
- [OpenClaw memory](https://docs.openclaw.ai/concepts/memory) documents editable Markdown memory and selective recall. Its [heartbeat](https://docs.openclaw.ai/gateway/heartbeat) supports periodic proactive turns and suppressing empty updates.
- [Ohai](https://www.ohai.ai/how-it-works/) presents conversational life organisation through tasks, events, reminders and plans. This supports an interaction pattern; its public page does not reveal its internal architecture.
- [Pydantic AI MCP client](https://pydantic.dev/docs/ai/mcp/client/) supports importing external tools into the agent. MCP is an integration boundary, not a requirement to turn every internal function into a server.

### Recommended architecture in the revised proposal

- One Python application with Pydantic AI, a hosted language model and a Telegram channel. A central runtime assembles context, manages the conversation/tool loop and records actual outcomes. Chat remains the core interface for a personal assistant focused on managing daily life.
- Load compact USER.md and MEMORY.md context on each run. Keep longer selected notes and older context searchable through keyword/embedding retrieval. Dedicated memory tools update durable preferences, routines, decisions and corrections; the user can inspect/edit/delete them. These files are the authoritative personal memory, not a second task database.
- SQLite stores conversations, tasks, persistent reminder jobs, external identifiers and action results. Indexes are derived and rebuildable.
- Local tasks, memory and reminders use typed Python tools. External email/calendar connectors use MCP, with application checks around write operations. Calendar checks protect fixed appointments and enforce availability and permissions. Retain source identifiers so retries update the intended records.
- A continuously running worker delivers scheduled reminders directly, checks source changes and queues relevant events or planning reviews for the same assistant. Ordinary unchanged polling does not require model calls. Process work in order per user and record outcomes to reduce duplicates.
- Start with simple scheduling and conflict checks. OR-Tools is a possible later addition if measured requirements justify optimisation, not the compulsory centre of the assistant. A separate FastAPI web dashboard is deferred; Telegram and editable files support the initial experience.

### Delivery and ownership

Build chat plus memory first, then task/calendar tools, then email context and proactive follow-up. Validate complete fictional scenarios: task completion, memory across restarts, corrections, calendar conflicts and duplicate reminders.

Proposed split: Rodrigo owns conversational runtime, Telegram, Markdown memory and retrieval; Andrei owns task/calendar tools, email integration, reminders and background work. Both review shared schemas and own integration, scenario evaluation, report and presentation. Agreement within the pair remains an implementation TODO.

Deliverables in `C:\Users\rodri\Documents\Codex\2026-10-04\rev\outputs`:
- `Personal_Assistant_Agent_Revised.pdf` and matching `.md`: one page, approximately 405 extracted words including headings/footer; rendered page visually checked.
- `Architecture_Research.md`: source comparisons, architecture diagram, storage responsibilities, rationale and development order. Supporting notes are separate from the concise submission proposal.

Open choices: hosted model, concrete connector implementation, always-on host/budget and pair agreement on ownership. No implementation, hands-on product comparison or Leho submission was performed. The Downloads original is unchanged.

## Brief evaluation and permissions - 2026-10-04

Rodrigo requested four concise additions from his colleague: evaluation, permission/safety boundaries, limitations/risks, and the distinction between memory and RAG. The revised proposal remains one visually checked page (408 extracted words including headings/footer), at the same text size. Removed repetition to make space; retained the conversational core, Markdown memory, architecture and staged build order.

- **Evaluation proposed:** scripted daily-life scenarios with expected outcomes, including changed appointments, preference corrections, restarts and API failures. Measure task success, preference recall, user corrections, calendar conflicts and duplicate reminders; verify that approval rules hold. These are planned checks, not measured results.
- **Permission policy proposed:** connected Gmail is read-only, with no sending or deletion. Calendar reads and agreed reminders can run automatically. Calendar writes need approval by default, with optional user authorisation for automatic changes to assistant-created flexible blocks. Calendar deletions, invitations and changes to fixed appointments always require approval. Application code enforces these rules and checks conflicts. This is the prototype design, not authorisation to access or change Rodrigo's actual accounts.
- **Limitations stated:** wrong tool selection, poor retrieval, stale memory and API failures. Validate tool results, record actions and report failures; do not imply that these measures eliminate errors.
- **Memory versus RAG:** memory is the user knowledge retained across sessions in editable USER.md and MEMORY.md files; RAG is how relevant stored memories, notes and past context are retrieved to inform responses.

Updated `Personal_Assistant_Agent_Revised.pdf`, its editable `.md` and supporting `Architecture_Research.md` in `C:\Users\rodri\Documents\Codex\2026-10-04\rev\outputs`. The proposal now has six short sections: problem/approach, techniques, technical plan, evaluation, permissions/limitations and work division. No implementation or submission performed. Existing implementation choices (model, hosting, connector selection, pair ownership agreement) remain open; no new blocker.

## Teacher feedback and depth review - 2026-10-14

**Fact (Rodrigo, corrected 2026-10-14):** the teachers judged the **concept** too simple, not the document: reading emails and building a schedule is not enough; the project needs more depth. The concept itself must gain a harder GenAI problem. A rewritten one-page `Personal_Assistant_Agent_Proposal.pdf` (dated 14 Oct, same six sections) was reviewed.

**Review verdict:** the rewrite is plainer, not deeper. It lists techniques without design choices, has no research question, baselines, dataset sizes or metrics targets, and leaves the hosted model, Leho access method and planning method unspecified. Most of the depth it lacks existed in v9/v11 (research question, baselines, ablations, categorisation macro-F1, simulated user, LLM + solver) and was cut for brevity.

**Suggested depth additions (proposal, not decided):**
- Research question + hypothesis with baselines (rule-based / prompt-only / full agent) and ablations (no memory, no RAG).
- A fine-tuning component: LoRA/QLoRA a small local model (e.g. Qwen3.5-4B, fits the 8 GB RTX 4070) for deadline/appointment extraction, compared with the prompted hosted model on a labelled set (F1, date-normalisation accuracy, latency, cost, privacy).
- Concrete extraction schema, synthetic + hand-labelled dataset with sizes, and NL/EN handling if sources are mixed.
- Justify RAG (what is retrieved, Recall@k) or demote it.
- Prompt-injection test set with attack-success rate; approval violations target = 0.
- Name the model(s), Leho access via the Canvas API, an architecture diagram and dated milestones (defence 17 Nov, submit 6 Dec). No page limit, so 2-3 pages is acceptable.

**Open:** whether to add fine-tuning; teacher re-review date.

## Expanded concept, proposal v2 - 2026-10-14

**Decision (Rodrigo):** answer the "too simple" feedback by adding functionality, not by narrowing to one research problem. Core idea: the user should not have to keep track of their own life; the assistant manages communication, booking, bills and similar life admin. Pull inspiration from Hermes Agent and OpenClaw. WhatsApp is both a context source (chats inform scheduling and reminders) and a two-way channel: the assistant answers WhatsApp messages for the user and the user can talk to the assistant on WhatsApp.

**Proposal v2 (3 pages, same ReportLab style):** `output/proposals/Personal_Assistant_Agent_Proposal_v2.pdf` + editable `.md`. Not submitted.
- Central concept: every obligation becomes an **open loop** (what, by when, who acts) in a SQLite ledger, tracked until closed.
- Areas: communication (inbox triage, style-matched drafts, chasing; sends from the user's own Gmail, **no separate assistant email address**, per Rodrigo 2026-10-14), WhatsApp (plans and promises from chats become loops or calendar proposals, approved or rule-based replies, chat with the assistant), scheduling and booking (browser agent on a mock booking site, iRail train times), bills (invoice extraction incl. IBAN and structured communication, anomaly checks, EPC payment QR, bank-statement matching, never pays), documents and admin (renewal and expiry dates, RAG with sources), planning and study (Leho), routines (natural-language scheduled jobs + 30-min heartbeat that stays silent), learning (Markdown memory + agent-written skills).
- Techniques: multi-agent (orchestrator + specialists), local language models (Ollama), tool calling/MCP, multimodal extraction (local VLM + Whisper), LoRA fine-tuned Qwen3.5-4B extractor vs base and larger local model, RAG, Markdown memory with daily notes + nightly consolidation, skills.
- Borrowed patterns: Hermes (gateway with channel adapters, agent-created skills that improve with use, built-in cron, FTS5 session recall, subagents); OpenClaw (USER.md / MEMORY.md / daily notes / consolidation, heartbeat, approvals). Own Python implementation.
- Action gateway in code: rules, preview, log, undo; payments only prepared.
- Evaluation: fictional test month (~300 emails, ~200 WhatsApp messages, 40 invoices/letters, 30 bookings); loop precision/recall, extraction field accuracy (rule-based vs hosted vs fine-tuned), booking success, draft acceptance, RAG Recall@5, learning with/without skills and memory, interruptions per day, safety (0 out-of-policy actions, injection success rate, fake-invoice detection).
- Split: Rodrigo = gateway (WhatsApp/Telegram) + Gmail connection, orchestrator, memory + skills, communication agent, action gateway. Andrei = worker/heartbeat/cron, intake + extraction + fine-tuning, bills, booking, document RAG, mock site and bank feed.

**Decision (Rodrigo, 2026-10-14): the assistant must be local.** It runs on the user's own computer with open models served by Ollama (agents: 4-9B instruction model such as Qwen3.5 or Gemma 4; local VLM such as Qwen3-VL-4B; Whisper; small local embedding model). No hosted LLM. Data (SQLite, Markdown memory, search index) stays on the machine; only Gmail/Calendar/Leho/WhatsApp connections use the internet. Proposal updated: new "Local language models" technique row, fine-tuning compared with the same model without fine-tuning and with a larger local model, a new "Models" evaluation metric (tool-call success, latency, GPU memory by model size), and limitations (small models weaker at multi-step tool use; runs only while the PC is on). Pydantic AI supports local Ollama via `OllamaModel` / `OllamaProvider(base_url='http://localhost:11434/v1')` (checked in Context7, 2026-10-14). Hardware reference: see the 2026-10-14 `ollama-model-pick` log entry (RTX 4070 Laptop 8 GB; gemma4:e4b, qwen3.5:9b, qwen3.5:4b).

**Risks recorded in the proposal:** WhatsApp has no official API for personal chats and Meta's Business API policy excludes general-purpose AI assistants, so a linked-device bridge (as Hermes/OpenClaw) on a test number is used; unofficial, ban risk, chat partners have not consented, so chats are processed by the local model and only extracted items are stored. PSD2 means payments are prepared, not executed.

**Open:** Andrei's agreement on the expanded scope and split; teacher re-review of the concept; whether the scope is feasible by 6 Dec (fallback: cut booking or document RAG first).

## Revolut connection research - 2026-10-14

Question (Rodrigo): can the assistant connect to Revolut to manage the user's finances?

**Findings (web research, 2026-10-14):**
- Revolut has **no API for personal accounts**. The [Revolut Business API](https://developer.revolut.com/) covers business accounts only; community MCP servers such as [jeff-nasseri/revolut-mcp](https://github.com/jeff-nasseri/revolut-mcp) wrap the Business API and state they do not support personal accounts. Revolut X API = crypto exchange only.
- The [Revolut Open Banking API](https://developer.revolut.com/docs/guides/build-banking-apps/introduction-to-the-open-banking-api/who-can-access-the-api) (accounts, transactions, payment initiation) is only for regulated PSD2 AISPs/PISPs with an eIDAS or OBIE certificate. Not feasible for a student project.
- **Viable route: [Enable Banking](https://enablebanking.com/terms) restricted mode.** Production API is free when limited to accounts linked by the user, "solely for evaluation purposes or for the personal use of private individuals"; no commercial use. Revolut is listed as an ASPSP (under [Lithuania](https://enablebanking.com/docs/markets/lt/), Revolut's EU bank); SCA happens in the Revolut app. Setup: production app + PEM key, link own accounts first ([Firefly III guide](https://docs.firefly-iii.org/tutorials/data-importer/eb/)). Used by self-hosted budgeting tools such as [Actual Budget](https://actualbudget.org/docs/advanced/bank-sync/).
- GoCardless Bank Account Data (ex-Nordigen) is **not accepting new accounts** (Actual Budget docs).
- Payment initiation through Enable Banking restricted mode is not confirmed; keep payments prepared, not executed.
- Offline fallback: import Revolut statement exports (CSV/PDF from the app).

**Proposed use (not yet in the proposal):** read-only balances and transactions via Enable Banking; close bill loops automatically when the payment appears, categorise spending, detect subscriptions and price changes, warn about low balance before a due bill, match WhatsApp IOUs to incoming transfers. Evaluation stays on the mock bank feed; real Revolut only for the demo with own account.

**Open:** consent re-authorisation period for Revolut via Enable Banking (not documented on the pages read); whether Rodrigo wants it added to the proposal.

## Core systems and specialisation, proposal v2 (4 pages) - 2026-10-14

**Decisions (Rodrigo):**
- The agent needs a **very deep context database** fed by every possible source (web, WhatsApp, email, etc.) and a **skill system similar to Hermes**.
- It must complete **online operations in the browser**: booking, going through Leho in Chrome, etc.
- It is a **multi-purpose tool that learns and specialises** to its specific user's needs.

**Proposal changes** (`output/proposals/Personal_Assistant_Agent_Proposal_v2.pdf`, now 4 pages, 8 sections):
- Four systems: context database, skill system, action layer, learning loop. Section 02 renamed "What it starts with" (areas are a starting point, not a fixed feature list).
- Context database: append-only archive -> temporal knowledge graph (facts with valid-from/valid-until, linked to source) -> curated Markdown memory. Sources: Gmail, WhatsApp, Calendar, Leho, Revolut, documents/photos, voice notes, assistant conversations, web (shared pages + own searches). **Context assembly** to a token budget (~8k tokens on 8 GB GPU) evaluated separately.
- Skill system per Hermes docs (checked 2026-10-14): SKILL.md folders (agentskills.io-compatible), progressive disclosure (names/descriptions in prompt, full skill on demand), agent creates/patches skills after multi-step tasks, dead ends or corrections; write approval for action skills; scanning.
- Action layer: APIs first (Gmail, Calendar, Canvas, iRail, Enable Banking for read-only Revolut), else Playwright-controlled dedicated Chrome profile (accessibility tree + screenshots); never handles passwords or card numbers.
- Learning: feedback -> memory (habits, durations, style), new skills, **weekly personal LoRA adapter** trained locally on approved/corrected outputs, kept only if it beats the previous one on held-out data.
- Revolut via Enable Banking (read-only) added to Bills and money.
- Evaluation: two fictional users (student, freelancer); new metrics for specialisation (learning on vs frozen), context QA (100 questions per user, Recall@5, changed facts), browser + skills (first run vs replay, site change; 20 read-only real Leho tasks).

**Correction (Rodrigo, 2026-10-14): Leho is not a connected source.** There is no API/connection; Leho, like other websites and platforms, can only be used by opening it in a browser (Rodrigo uses it through Claude's Chrome extension). Proposal updated: Leho removed from API/MCP lists, Sources and the ingestion worker; scheduled browser skills open Leho in Chrome and store what they read in the archive; read-only browser agent (Leho) moved to the 9 Nov milestone, booking actions stay 29 Nov. Earlier notes mentioning "Leho API" or "Canvas API / calendar feed" for this project are superseded.

**Research prompt (2026-10-14):** [[genai-concept-research-prompt]] is a reusable deep-research prompt to research and improve this concept (prior art, context database, skills, personalisation, local models, browser agent, integrations, safety, evaluation, scope).

**Open:** 4 pages may be long for the re-review; scope is large for two people by 6 Dec (cut order suggestion: personal adapter, booking, document RAG).

## Evidence and proposed evaluation - 2026-10-14

- **Teacher feedback, user-reported:** the first email/schedule concept was rejected as too simple. This does not establish acceptance of proposal v2 or the revised research scope.
- **Research:** [[genai-assistant-research-and-evaluation-2026-10-14]] contains ranked improvements, answers to all ten research questions, dated prior art and package/model pins, a synthetic life-month evaluation, milestones and teacher questions.
- **Recommended focus, pending acceptance:** temporal cross-source obligations plus verified skill learning under an 8k context budget. Keep a bounded 4B LoRA comparison; defer automatic weekly tuning and broad live booking. Prototype depth should be demonstrated with matched baselines and hidden outcome verifiers.
- **Integration corrections [ext, 2026]:** Gmail Testing refresh tokens expire after seven days. Enable Banking's actual ASPSP maximum and session expiry must be checked rather than assume a Revolut consent duration. The blanket WhatsApp AI ban rationale needs revision after the 9 June European Commission action and 23 September terms update; none of that authorizes unofficial bridges. Sources and evidence status are recorded in the research note.
- **Local risk:** [[laptop-gpu-tdr-2026-10]] records recent GPU resets; stable training/inference has not been demonstrated in this research.
- **Outstanding:** teacher depth/scope acceptance; connector read/send/reconnect tests; Revolut coverage and consent; exact resolved package/GPU environment; model VRAM/latency; train/export/Ollama deployment; held-out results.
- **Artifact state:** the original PDF remains unchanged. Research recommendations are proposals; no live account writes, prototype implementation, training or measured benchmark results were produced by this research task.

## Reviewed proposal v3 - 2026-10-14

**Request (Rodrigo):** run another research/review pass, cover missing content and improve the proposal itself. Created the four-page v3 PDF and editable Markdown linked above. The original v2 files remain unchanged.

**Proposed revision, pending acceptance:**
- Preserve context database, learned skills, action layer and learning loop across communication, planning, bills, study, documents and booking. Evaluate three complete workflows rather than promise every area is equally implemented.
- Define obligation state and domain-specific closure evidence; ambiguous/partial payments stay open and reversals reopen bills. A sent reply, received response, booking and attendance are distinct outcomes.
- Add a durable outbox with unknown-after-dispatch state and exact owner-bound, expiring, single-use approval. Changes to recipient, content, price or source revision invalidate the preview.
- Add source-specific permitted retention, retraction and backup/adapter retirement. Google Workspace policy and API terms require review of real-data copying/training permissions; local processing alone does not resolve them [ext, 2026]. Sources and uncertainty are in [[genai-proposal-gap-review-2026-10-14]].
- Keep skills declarative and quarantined until independent outcome checks, unseen task replay and action-skill approval. Test delayed memory poisoning. Distinguish permission from quality feedback; ignored reminders remain unlabelled.
- Keep local Ollama, Python/Pydantic AI/SQLite, own Gmail, two-way linked-device WhatsApp, browser-only Leho and read-only Enable Banking. Dated package pins do not establish deployment; first-week gates include GPU stability, credentials/consent, routing, backfill and receipts.
- Replace the broad required evaluation matrix with a matched 2×2 primary comparison: hybrid/fixed baseline; temporal graph; validated learned skills; both. Forty held-out episodes across two personas, three repeats per condition, produce 480 planned episodes. Use a pilot to validate runtime and report closure coverage/intervention recall as well as precision.
- One synthetic-first conventional text 4B tuning pilot; full train/export/Ollama parity gate. Weekly personal tuning, DPO, voice, extra specialists, iRail and broad live websites are extensions. Rebalance layer ownership and require mutual workflow review.

**Evidence and limits:** [[genai-proposal-gap-review-2026-10-14]] contains ranked second-pass improvements, primary-source additions, all 28 gap treatments, recovery/retention contracts, test-budget arithmetic and unresolved gates. Document layout/file checks do not constitute prototype testing. Teacher acceptance, partner capacity, actual account behaviour, GPU/model performance, real-data permissions and held-out outcomes remain unresolved.

## Final proposal - 2026-10-15

Rodrigo asked for a review of the existing proposal documents and a final, improved PDF. Built from v3's content in the warm minimalist v12 style (Lora + Inter, terracotta accent), rendered with Chromium: **5 A4 pages**, visually checked. Files: `output/proposals/Personal_Assistant_Agent_Proposal_Final.pdf` and `personal-assistant-agent-proposal-final.html` (editable source). Not submitted.

**Review findings on v3 that drove the changes**
- Read like an internal audit: hedges in most paragraphs ("not a resolved or tested installation", "Proposal status"). Caveats now live in one risks list and the integrations table.
- No architecture diagram (one-line flow only) → added an SVG pipeline diagram: sources → extraction → context database + obligation ledger → orchestrator/skills → permission gateway → adapters → receipts, with learning loop and user.
- No mapping to course techniques → added a technique table (local LLMs, agents, RAG, MCP, multimodal, fine-tuning) with each technique's role and how it is evaluated; diffusion explicitly left out.
- Did not answer the "too simple" feedback head-on → added a "What changed since the first proposal" table (context database, learned skills, action layer, learning loop).
- No built-vs-reused split → added one (Hermes/OpenClaw are patterns, own Python implementation).
- Inference model (Qwen3.5-4B) and tuned model (Qwen3-4B-Instruct-2507) differed without explanation → explained (simpler train → export → Ollama path for a text-only model).
- Exact package patch versions removed from the proposal (pins belong in the repo); research question rewritten in plain language.
- Added: Colab fallback for QLoRA training (synthetic data only, so no personal data leaves the laptop).

**Kept from v3:** three end-to-end workflows, obligation lifecycle with evidence-based closure, permission levels and outbox, integration limits, two synthetic personas, 2×2 evaluation (480 runs, 48-run pilot), milestones 26 Oct / 9 Nov / 17 Nov / 29 Nov / 6 Dec, ownership split, 140 person-hour budget and cut order, teacher questions.

**Open:** Andrei's agreement on scope and split; teacher re-review of the concept; whether fine-tuning/diffusion are compulsory.

## Final proposal simplified - 2026-10-16

**Rodrigo's feedback:** no "what changed" section; a final proposal with less information that just explains the core concept. Rewrote `Personal_Assistant_Agent_Proposal_Final.pdf` (same path, overwritten) to **3 pages** in plain language: the idea, three practical examples, how it works (simplified diagram + four systems: context database, skills, actions, learning), a three-level permission table, GenAI techniques, research question + short evaluation, milestones and work split.

Removed from the final PDF (still in the 2026-10-15 version notes above and in v3): "what changed" table, built-vs-reused, detailed integration limits, outbox/approval mechanics, 2×2 evaluation design and metrics, risks, teacher questions, references.

**Preference worth reusing:** for submitted proposals, explain the core concept simply; keep technical depth for the report and defence.

**Proactive monitoring + flagship example (Rodrigo, 2026-10-16):** the agent must monitor the context sources for new information and act on it by itself, not only respond to chat. Example Rodrigo gave the teachers, which they liked: *he starts chatting with his father on WhatsApp about going home for Christmas and needing to book a flight → the agent notes it, adds a reminder to book the flight, and starts looking for the best flights based on his calendar and the context database.* Final PDF updated: subtitle, idea, this example as the featured callout, "How it works" intro, research question ("pick up and complete tasks without being asked"), evaluation adds tasks picked up on its own, 17 Nov demo = WhatsApp chat → flight task and options. Booking still requires the user's approval. Still 3 pages.

**Work split (Rodrigo, 2026-10-16): Rodrigo takes the harder parts.** Final PDF now says: Rodrigo = main + specialist agents, proactive monitoring (task detection), context database and RAG, skill system and learning, browser agent for search/booking, fine-tuning. Andrei = Gmail/Calendar/WhatsApp/bank connections, invoice reading and bill tracking, reminders/notifications/approvals in WhatsApp, test data for the two personas and evaluation runs. Together = integration, report, presentation. Supersedes earlier proposed splits; Andrei's agreement still to confirm.

## Development plan - 2026-10-16

Rodrigo asked for a highly detailed development plan based on all BigBrain context, with extra research. Created [[personal-assistant-agent-development-plan]].

**New research findings folded in (16 Oct):**
- Flight search: Amadeus Self-Service reportedly shut down 17 July 2026 (competitor source only); Duffel test mode is free but returns mostly fake "Duffel Airways" offers. **Decision proposed:** flight search as a browser skill (mock flight site for evaluation, real search site read-only for the demo); booking ends at a hand-over before payment.
- Fine-tuning: Unsloth lists Qwen3.5-4B bf16 LoRA at 10 GB and does not recommend QLoRA for Qwen3.5 → fine-tune Qwen3-4B-Instruct-2507 with QLoRA (Unsloth, GGUF export to Ollama), locally if it fits, else Colab L4 with synthetic data.
- Pydantic AI v2 APIs checked (OllamaModel + NativeOutput, deferred-tool approvals, MCPToolset); Neonize pairing/MessageEv/send APIs checked.

**Historical first-plan capacity flag:** approximately213 h against the earlier140 h assumption. Superseded for delivery planning by the confirmed10 h each/week and the expanded plan below; the wider target is retained as costed uncommitted work.

## Expanded plan and Hermes source research - 2026-10-16

Rodrigo requested major research and a complete, more detailed development plan, explicitly permitting inspection of Hermes source. He confirmed **about10 hours each per week**. AI tools are allowed throughout. [[personal-assistant-agent-development-plan]] now proposes112planned+28reserved hours, balanced56+14each, with an explicit per-person capacity-block allocation. The17 November demonstration focuses on the actual proactive flight-options slice; validated skill promotion and the full controlled experiment follow afterward.

**New source-backed decisions proposed:** inspect Hermes commit e6899c8090da3bd48c829893e4103ce989d3482d, borrow small-memory/progressive-skill/change-gate/durable-delivery patterns, retain a compact Pydantic AI core. Hermes's inspected tool harness has a 64k-context minimum, so it is not a drop-in 8k harness [ext, 2026]. Exact code/test evidence and limits live in [[personal-assistant-hermes-source-review-2026-10-16]]. No Hermes code/tests were executed.

The plan adds canonical typed records/enums, lifecycle generation and cursor publication CAS, cross-source responsibility IDs, financial receipt allocation, remote Calendar ETag/If-Match handling, exact approval/outbox/reconciliation, episode-wide budgets, pinned skill/tool snapshots, deletion/restore authority and concrete protected-storage prerequisites. Candidate Windows runtime and separate training locks are documentation profiles pending clean smokes, not working installations.

**Evaluation recommendation after capacity confirmation:**40unique held-out cases ×4conditions ×1execution =160;480executions/three repeats remain stretch. Full tuning is distinct from the four-hour feasibility spike. Independent architecture/whole-plan review produced concrete fixes; application/account/model/training checks remain unrun. Readiness recommendation: **CONCERNS**, not a full implementation-readiness PASS. Full target integrations are not silently satisfied by fixtures or omitted from the PRD.

## Proposal resubmitted - 2026-10-16

- **Leho:** attempt 2 of "Submit project proposal" submitted 16 Oct 18:34 (Rodrigo uploaded it himself): `Personal_Assistant_Agent_Proposal_Final.pdf`, 266,586 bytes. Attempt 1 (4 Oct) was `GenAI_Proposal_Rodrigo-Andrei.pdf`.
- **Teacher feedback on attempt 1** (Dieter De Preester, Leho comment 7 Oct): "This project needs more depth. Maybe a personal assistant for marketing or sales, but a simple general-purpose assistant isn't enough."
- **Teachers:** Dieter De Preester (Dieter.DE.PREESTER@howest.be, from the Howest directory) and Gilles Depypere (gilles.depypere@howest.be, resolves in the directory).
- **Email, 16 Oct:** a short "proposal resubmitted" note was sent from Rodrigo's personal Gmail by mistake (he wanted his school email). The copy to the guessed dieter.depreester@howest.be bounced; Gilles likely received it. Rodrigo then sent the same note himself from his Howest Outlook to both teachers (16 Oct, ~18:40).
- **Preference:** emails to teachers go from Rodrigo's Howest school account, not his personal Gmail.
- **Open:** teacher response to the resubmission.

## Development plan reconciled with current concept - 2026-10-19

Rodrigo asked for a detailed update based on the GenAI concept changes. [[personal-assistant-agent-development-plan]] now includes current source precedence, submitted-milestone deviations, D1-D11 execution cards with per-subtask ownership/hours, every FR/NFR's delivery coverage, live-source acceptance records, X1-X7 full-target extensions, owner-visible states, review/rollback and final evidence. The plan preserves proactive monitoring, temporal memory/RAG, learned skills, governed actions, local inference and the Christmas-flight flagship.

**Remaining capacity:** from 20 October, eight hours each in the shortened first block plus six weeks at ten each gives **136 combined hours: 112 planned +24 reserve, 56+12 each**. Earlier 140-hour/28-reserve figures above describe the 16 October baseline. Full-target extensions add an estimated 44-71 planned hours; with reserve protected the illustrative full target is 180-207 hours. A proposed reduction is not an accepted scope change.

**Evaluation correction:** the previous B0-B3 baseline already used historical retrieval. Add a context-minimal C0 comparator for the submitted full-versus-no-memory/no-skills question; retain B0-B3 for attribution. Intended final matrix: **40 unique families ×5 conditions =200 executions**; a separate 12-case pilot and paired promotion validation precede it. Two fictional month-long histories, hidden gold, observation-time prefixes, matched owner scripts and phase-specific completion remain required. Measure human authoring/review effort before committing the larger protocol; any smaller matrix names the untested contrast.

**Immediate work:** D1 measured runtime/source/storage report, D2 minimum fixture-to-task path and D10's bounded training/export route in the first block. Protect the 17 November unprompted WhatsApp-to-flight-options demonstration; a fixture is never live-integration evidence. A four-hour training investigation may finish while the submitted completed-fine-tuning target remains unmet. No accounts, application code, training or submissions were performed in this planning update.

## Development plan hardening - 2026-10-21

Rodrigo asked for a bulletproof, production-ready development plan with deeper architecture research. A first pass ran while his computer was offline and rewrote the 16 Oct plan from the GitHub copy; once the vault was reachable, the 16–19 Oct revisions turned out to cover most of it, so only verified gaps were merged. Details: [[personal-assistant-agent-development-plan#23. Historical hardening and recorded environment]] and the new H-1–H-4 rules in [[genai-connected-life-assistant-architecture]]. No FR/NFR, package total, capacity figure or ownership changed.

**Main findings [ext, 2026]:**
- Ollama runs a 4k context below 24 GiB VRAM, and the OpenAI-compatible route used by Pydantic AI's `OllamaModel` cannot change it per request: the agent model needs a Modelfile with `num_ctx`, checked with `ollama ps`. Qwen3.5-4B thinks by default (third-party source), so thinking is measured and switched off where it does not help.
- Concrete reconciliation keys: Calendar client event IDs + private extended properties; a Gmail marker header (a custom Message-ID may be replaced, tentative); WhatsApp send IDs + delivery receipts.
- Conversation-window triage and cancellation fixtures, backed by ProEvent (Jul 2026: proactive agents overact and miss cancellations).
- No model-created schedules or instruction-file edits (OpenClaw persistence cases); Playwright downloads off and service workers blocked; AI Act Article 50 default for third-party messages.
- Personal WhatsApp: develop and fault-test on a second number; link the personal one only after fixture gates (unlink/ban risk).
- Amadeus Self-Service closure confirmed (17 Jul 2026); SerpApi Google Flights is a structured read-only candidate.
- Calendar collision: block 4 (9–15 Nov, demo freeze) overlaps four I&R project days and the 13 Nov contract deadlines. Andrei has the same calendar (Rodrigo, 22 Oct), so both shift about 4 hours into the autumn break (Rodrigo D5:3 + D4:1; Andrei D3:2 + D6:2), pending a team decision.

Extra effort ≈3 combined hours, taken from reserve. The offline draft and its 50-finding audit are raw material in `_bmad-output/planning-artifacts/personal-assistant-hardening-2026-10-21/`.

## Development environment - 2026-10-22

Rodrigo asked for the development environment and Git repository, without Claude as a contributor. Repository: `C:\Users\rodri\source\howest\26-27\genai\personal-assistant-agent` (local Git, `main`; first commit authored by Rodrigo, and a commit-msg hook rejects AI co-author or attribution lines). It holds a uv/Python 3.12 project with the `pa doctor` environment check, the agent-model factory, a Modelfile fixing `num_ctx 8192`, unit tests on `TestModel`, a `local_model` suite, pre-commit guards (secret scan, personal-data block) and Windows/Ubuntu CI. The H-1 context check passes on Rodrigo's laptop: 8192 context at 100% GPU. The lock resolved Pydantic AI 2.59.0, newer than the plan's 2.0.0 evidence profile. Measurements: [[personal-assistant-agent-development-plan#23.6. Development environment — 22 October 2026]].

**Second pass (22 Oct, commit `9f8d08c`):** `pa doctor` also checks time-zone data and the loaded SQLite engine; `pa probe runtime|context|thinking` records G0 evidence; tests block non-loopback network; an MCP list/call passes through Pydantic AI's v2 `MCPToolset` and FastMCP 4. Measured: Windows Python had no IANA time zones until `tzdata` was added; SQLite 3.53.1 includes the WAL-reset fix; Ollama silently keeps only the last 4,098 tokens of a prompt above 8,192; with thinking on, every extraction run exhausted its 1,024-token budget, while thinking off took about 1 s. Implementation runs as one Claude Code Opus orchestrator with Sonnet implementer/reviewer and Haiku scout/verifier subagents; the kickoff prompt is `docs/agents/orchestrator-kickoff.md` in the repository. Details: [[personal-assistant-agent-development-plan#23.7. G0 runtime probes and implementation setup — 22 October 2026]].

**Open:** GitHub remote (an automated permission check blocked creating it; Rodrigo runs it) and Andrei's access; Andrei's machine; update Claude Code (2.1.222 on the laptop) before the first orchestrator session — the kickoff prompt now includes a `claude update` step and the delivery ledger records slice S0 as `e4ed7ab` → `9f8d08c` (repo commit `1759a01`, 22 Oct).

## Development plan review — 2026-10-22

Reconciled the current concept, environment, PRD, architecture, execution backlog and capacity/evaluation contract. [[genai-plan-adversarial-review-2026-10-22]] records **40 concrete gaps (28 initial +12 follow-up)**, primary documentation and acceptance checks; [[personal-assistant-agent-development-plan#24. Current execution contracts — 22 October 2026]] is current execution authority. The proactive travel flagship/local memory/skills/action concept is preserved.

Main corrections: read-only early probes; OAuth renewal and bank eligibility; honest Gmail/WhatsApp uncertainty; dispatch-versus-revocation boundary; strict owner commands; bounded windows and service-derived reminders; typed egress/HTTP-WebSocket controls; actual patched SQLite engine; overload/clock/fixture isolation; treatment leakage, action-caused receipts and correlated evaluation cases. Blanket AI-disclosure and categorical prompt-injection claims are removed from current guidance.

**Historical second-pass forecast:** the 129–132/4–7 allocation and full-scope shortfall below are superseded by Rodrigo’s confirmed AI-implementation model. Current estimate and gate sequence are plan 11–13/24.5. No runtime evidence or teacher acceptance is implied. **Readiness: CONCERNS** until actual implementation gates pass.

## Further research and plan strengthening — 2026-10-22

[[personal-assistant-agent-development-plan#24.7. Follow-up research: recovery, memory and experiment validity]] adds effects-disabled backup restore, honest cross-calendar concurrency, valid_at/known_at memory, transitive erasure, semantic refusal/snooze, cross-source self-effect suppression and MCP descriptor trust. [[genai-plan-adversarial-review-2026-10-22#Follow-up primary research]] pins LongMemEval/LoCoMo-Plus/SkillsBench/τ-bench plus primary MCP/Google/SQLite evidence. The study now distinguishes retrieval/reader failures, latent-constraint use, authored-versus-learned package confounds, unsafe intermediate effects and enriched-suite versus everyday alert burden. Existing 40 final families/five conditions are retained; one small development stream replay remains separately labelled.

The earlier 4–7-hour control/reserve estimate is historical. Current AI supervision forecast includes current hardening; full-target X1–X7 remains unrecalibrated. Source/account eligibility, local runtime and experiment outcomes still need evidence.

## First implementation session — 2026-10-22

The first Claude Code orchestrator session (Opus orchestrator, Sonnet implementer and reviewer subagents) built the safe fixture foundation in the application repository; `main` is at `cb9948a`, 441 offline tests pass, and nothing touched real accounts or personal data. Delivered, fixture only: shared core contracts v1.3 (pending Andrei's review), the SQLite event and job store with dedupe, connection generations and a bounded queue, fixture versus personal modes with a Windows Credential Manager secret store and a fail-closed personal-storage gate, and a synthetic chat adapter, strict owner command router and trigger windows runnable as `pa fixture run`. Personal mode is refused on Rodrigo's laptop because volume encryption is not verified (Windows 11 Home).

**Lessons:** every implementer slice needed fixes before merge, and each review layer (independent reviewer, automated security review, orchestrator diff read) caught at least one real defect the tests missed, such as a revoked connection's running job still committing and an erased message staying readable. A wrong acceptance item in a brief was implemented faithfully, so briefs need the same scrutiny as code. One merge went in red because a pipeline hid pytest's exit code; merges now gate on exit status. A scratch probe showed that asking the 4B model to copy exact words ("Natal") fixes the time-window miss, while cancellations need the open obligations in context.

**Open before triage (S5):** whether triage sees a bounded lead-in from the chat's previous window (a reply three minutes after the question lands in its own window under the 60 s quiet default); encryption at rest for the data directory; Andrei's contract and schema review; Rodrigo's supervision minutes for the calibration note. Ledger and calibration: `docs/delivery/status.md` in the repository.

## Project contents (generated)

Everything in this project folder plus notes elsewhere that list this
project in `projects:`.

## Final boundary and AI delivery review — 2026-10-22

The final pass added 20 concrete controls (60 total findings): source-relative time, recurring occurrence/domain identity, revision/principal authority, queue-capacity-safe resync, duplicate logical effects, retry/version/erasure fencing, timely/preregistered scoring, virtual time, serving-cache policy and hidden-data custody. [[personal-assistant-agent-development-plan#24.8. Final pass: executable boundary contracts]] carries tests; task cards are updated locally. The split plan now uses separate history worlds rather than contradictory shared-month/disjoint-group assumptions. The plan is ready to guide the next bounded implementation slice; application safety/usefulness is unproved until its tests/live evidence pass.

## Synthetic triage milestone - 2026-10-23

**Verified in the application repository:** reviewed D4.1 triage/recovery is integrated at `563e81b`; D4.6 fixture replay/recovery is integrated at `d3dad7d`. On the latter implementation commit, 612 offline tests passed (one Windows-specific skip), four separately selected local-model tests passed, and lint/format/type checks were clean. This is synthetic functional evidence, not live integration, a full D4 completion or an experiment result.

The Christmas fixture creates one tentative travel obligation with uncertain `Natal` timing, no invented travel dates and no booking receipt. A later cancellation retires that same obligation and its reminder; repeated replay makes no additional model calls. Local model `pa-qwen3.5-4b:8k` used 365/382/387 input tokens against conservative 3292/3341/3366 estimates, charging 4095 ms active time over three calls. The doctor observed Ollama 0.40.8, context 8192, full GPU placement and no second resident model. Earlier 0.40.6 measurements remain historical; truncation and a representative 30-minute workload were not re-probed.

**Durable lesson:** a successful replay did not prove restart recovery. Independent review found that resetting a historical fixture clock stranded saved output behind a never-expiring abandoned lease. The fixture CLI now holds an OS lock across processing before advancing only abandoned fixture-worker leases. Completed output is reused; an interrupted attempt without saved output stops without another model call. Cross-process exclusion and release after process exit were independently exercised on Windows. The POSIX branch and hosted CI remain unverified. No normal-worker policy or shared schema changed in that repair.

**Scope decision from Rodrigo:** "Focus only on my part for now." Continue Rodrigo-owned D4, D5, D7 and D10 work, with shared contracts/integration only as necessary. Do not start Andrei's remaining source/effects/data/experiment packages or the combined S6 notification/effects slice. Next: D4.2 identity/temporal facts, then remaining D4 context/correction/repair and D5 bounded specialist preparation/research as dependencies permit. The separate23 October clarification is preserved: travel is only a worked example. The subsequent requested replan now proposes a bounded schedule/deadline demonstration and four-workflow evaluation; it does not expand this current execution authorization.

**Calibration:** Rodrigo reported zero active human supervision minutes for D4 and estimated roughly six hours of agent work, give or take. These are user reports, not independent timing, per-slice allocations or a basis for a productivity multiplier.

**Still open:** Andrei's shared-contract/schema review (including the additive fixture replay clock); protected personal storage; live sources; remaining D4 temporal memory/retrieval/corrections/schedule repair; flight-search fixture and full G1/G2 acceptance; learned procedures, training and frozen evaluation. There is no Git remote or hosted CI result. The plan/backlog were consulted read-only; repository briefs and the ledger hold detailed acceptance evidence. Related authority: [[personal-assistant-agent-development-plan]], [[genai-connected-life-assistant-architecture]], [[genai-connected-life-assistant-prd]].

## Plan rebalance — 2026-10-23

Changed the actual development sequence and [execution backlog](../../_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md), not just the introductory wording. Shared capability gates precede domain adapters; a blocked flight site cannot block unrelated core work. D5 first demonstrates a genuinely scoped context/planning specialist; D7 selects one experience-derived candidate from verified development work and freezes its applicable subset. D8 keeps 40 final families/200 executions but allocates10 cases each to schedule changes, deadlines, bills and bounded research/travel. Primary success still uses all 24 actionable cases; domain/subset results are descriptive and do not establish universal transfer.

The [course-correction record](../../_bmad-output/planning-artifacts/sprint-change-proposal-2026-10-23.md) records impact, before/after edits, ownership and remaining risks. Existing Christmas regression evidence and all technical/safety controls are preserved. Remaining decisions: teacher acceptance of any substituted submitted live travel trace; actual source/storage access; revised-slice effort calibration and Andrei's resumption/ownership confirmation. No application code or live account operation was performed in this revision.

## Hermes/Odysseus source reuse — 2026-10-23

Rodrigo requested real source inspection and useful code reuse to simplify development. After discussing MIT versus AGPL, his latest instruction explicitly permits Odysseus copying and states that the project will not be distributed. R1 was implemented/reviewed in an isolated branch, then fast-forwarded into the clean application `main` at `545bde8fcbbe3b90484494e94a9ab8f9ae9bab9d`. Final integrated checks: 642 passed/one Windows platform skip/four local-model tests deselected in 84.00s, with clean lint/format/types and normal commit checks.

**Adapted source:** Hermes compact skill summaries/content-digest dedup → bounded owner/episode skill context, post-admission acknowledgement and context-generation reset; Odysseus input-plus-response reserve arithmetic → shared explicit 8192/6144/1024/1024 prompt profile used by triage admission and generation. The working source/obligation core was retained. Actual modules, exact source pins/lines, licenses and proof are in [[personal-assistant-upstream-reuse-2026-10-23]]. Plan section 3 now gives a concrete build-versus-reuse ledger; architecture AD-18 and execution task cards require checking reuse before writing equivalent infrastructure.

**Limits/next work:** the skill component is not yet a model-visible tool, active registry or learned procedure; D7 activation/promotion/rollback and D5 lifecycle wiring remain open. No full upstream runtime, empirical speedup, live-source result or whole-project completion is claimed. Continue Rodrigo's D4.2/remaining memory/context work without starting Andrei's remaining packages/S6.

## Temporal memory fixture milestone - 2026-10-23

Rodrigo's D4.2 identity/temporal-fact slice is integrated in the application at 688fc25; evidence and handoff are recorded at cadb99a in docs/delivery/status.md and docs/slices/D4.2-temporal-facts.md. These are offline services: confirmed provider-handle identities, source-revision/span lineage, typed values, effective/observed/recorded times, revision-checked apply/retract/supersede and explicit valid-at/known-at queries. Earlier known-at answers survive later corrections; contradictions/unknown timing remain explicit. No triage/context/model entry point or live provider was added.

On the integrated commit: 716 offline tests passed, one Windows platform skip, four local-model tests deselected; the separate local suite passed all four. Lint, formatting and type checks passed. Independent review found a concrete forget/reactivate gap; a failing public-lifecycle regression preceded the fix that atomically purges these new memory payloads and aliases while preserving minimal receipts/edges and independent support. The reviewer confirmed the fix. This is logical erasure of the new memory records, not complete source-body deletion, restoration safety, personal admission or measured assistant utility.

Keep D4/G1/G2 incomplete and Andrei's joint contract/schema review pending. Current ownership stays Rodrigo-only. Next is D4.4a exact/FTS retrieval and condition-aware context, then remaining correction/projection and schedule-repair work under [[personal-assistant-agent-development-plan]]. Preserve the existing source-body forget/reconnect limitation, conservative abstention after erased supersession, private-storage gate and final in-flight output fencing as open integration work. The latest personal autonomous skill-learning requirements remain later D7 work; R1 helpers and D4.2 do not complete them.

## Retrieval and condition-aware context milestone - 2026-10-23

Rodrigo's D4.4a increment is locally integrated in the application at bdb8c6e; evidence is in docs/slices/D4.4a-retrieval-context.md and docs/delivery/status.md. Exact/FTS lookup returns original source spans with owner, selected-source, cutoff, retention and current-connection gates before the candidate cap. Migration 005 maintains a disposable FTS projection transactionally and backfills existing sources. Ranking uses only the bounded owned candidates, without global BM25 statistics; this is lexical retrieval, not a hybrid or measured recall improvement.

The context selector follows the five-condition allowlist: C0 excludes history/profile/temporal facts; B0/B2 use the same retrieval and pinned profile without temporal projection; B1/B3 add valid/known-time facts and bounded one-hop relations. Selection caps are 64 candidates, 8 history excerpts, 512 characters per excerpt, 4,096 total excerpt bytes and 6,144 canonical selection bytes. Mandatory triggering text must fit completely; larger triggers fail closed. This cap is not complete rendered-request admission. Per-owner construction epochs reject concurrent source/fact changes; atomic final output/derivative release remains later work.

Independent review found three P2 defects and confirmed their fixes: temporal support was hydrated before scope/size checks; over-normalized Unicode queries missed Greek/Indic self-matches; and an initial target slot suppressed another requested relation predicate. Regressions failed before correction. Scoped temporal queries now guard supporting sources before Python body hydration and preserve visible omissions; unscoped D4.2 historical semantics remain intact. Re-review at ae6a3da found no remaining findings.

On integrated main bdb8c6e: 819 offline tests passed, 1 platform skip, 4 local-model tests deselected in 168.03s; lint, format (122 files) and types passed. Rodrigo requested no GPU use while gaming: the in-progress local-model run was interrupted, the assistant model unloaded and all remaining verification stayed offline/CPU. No passing model result is claimed from that interrupted run. No personal/runtime database, real account, provider effect or hidden gold was used; no remote is configured.

Next: D4.4b complete request admission/provenance and final output fencing, then D4.5 correction/linked projections and D4.7 repair. D4/G1/G2 remain incomplete; embeddings need a development comparison before the pilot, and existing source-body forget/reconnect, protected storage, live integration and joint contract/schema review gates remain open. Andrei's paused packages stay outside this execution. Authority remains [[personal-assistant-agent-development-plan]], [[genai-connected-life-assistant-architecture]], [[genai-connected-life-assistant-prd]] and the execution backlog.

## Complete request admission and local output milestone - 2026-10-24

Rodrigo's D4.4b increment is locally integrated at application main `6659aae`. The compiler budgets the complete prompt, native schema, pinned catalog/procedure/tool/repair data and controls; the final installed SDK request is checked before transport. The fixed local 8k profile reserves 6,144 input tokens, 1,024 output tokens and 1,024 headroom tokens. UTF-8 bytes plus 256 framing are a conservative admission estimate, not a measured Qwen token count. Candidate, selected and actually admitted origins remain distinct; traces persist IDs, hashes and byte costs rather than prompts.

The local draft gate verifies canonical source/fact/operational-ledger support, binds one prepared prompt/schema to one request, buffers typed output and consumes it once. Source/fact/connection/ledger epoch changes invalidate pending or ready buffers and clear their output in the same transaction. Tests cover erasure during inference, rollback, actual database reopen, forged sources/facts/tickets, owner isolation and unsupported citations. The five-condition allowlist is preserved; procedure pins add no capabilities or activation authority.

Independent review of `cc0d19b` found no P0-P2 defects and independently passed 202 focused checks. On integrated `6659aae`: 980 offline tests passed, 1 Windows-specific platform skip, 5 local-model tests deselected in 150.13 s; lint/format (132 files)/types passed. The separate serialized local suite passed all 5 checks in 16.64 s after Rodrigo restored GPU permission. Earlier failures exposed HTTP client cleanup after loop shutdown and installed-provider schema annotation changes; each was repaired and rechecked. Exact API behavior was inspected in the installed versions and covered by offline/native-model contracts; Context7 cross-checked the documented NativeOutput/Ollama pattern.

This is a synthetic local boundary, not a new autonomous planner loop, physical external-channel draining, citation entailment proof, personalized skill activation or measured retrieval improvement. Existing source-body lifecycle/protected-storage/live-source gates and Andrei's joint contract/schema review remain open; D4/G1/G2 remain incomplete. Next is Rodrigo-owned D4.5 correction/preference paths and deterministic linked projections, then D4.7/D5 as dependencies permit. Authored planning edits are preserved; authority stays [[personal-assistant-agent-development-plan]], [[genai-connected-life-assistant-architecture]], [[genai-connected-life-assistant-prd]] and the execution backlog. Detailed proof and rollback live in application docs/slices/D4.4b-prompt-admission.md and docs/delivery/status.md.

<!-- bigbrain:generated:project-notes:start -->
**Project notes (6)**

- [[genai-assistant-research-and-evaluation-2026-10-14]] — October 2026 evidence and proposed scope for the local GenAI personal assistant: prior art, memory, skill learning, models, integration risks, evaluation and delivery.
- [[genai-concept-research-prompt]] — Reusable deep-research prompt to research and improve the Personal Assistant Agent concept (GenAI project): context database, skills, browser actions, personalisation, local models, evaluation, scope.
- [[genai-connected-life-assistant-architecture]] — Personal Assistant architecture: owner-scoped modular core, temporal state, sync generations, bounded local agents, exact approvals, durable effects and validated skills.
- [[genai-connected-life-assistant-prd]] — Personal Assistant target requirements: proactive local memory, learned skills and governed actions; AI-supervised delivery with explicit live/evaluation gates.
- [[personal-assistant-agent-development-plan]] — GenAI AI-built delivery plan: proactive local assistant, precise safety contracts, supervised timeline, source gates and reproducible evaluation.
- [[personal-assistant-github-repository]] — Dated record of the private assistant repository publication, remote setup, local checks and initial hosted CI failures.

**Working notes, newest first (5)**

- [[personal-assistant-upstream-reuse-2026-10-23]] — Pinned Hermes/Odysseus source reuse: copied mechanisms, compact-core decisions, R1 code/provenance, test evidence and remaining memory/skill integration work.
- [[personal-assistant-personal-skills-review-2026-10-23]] — Deeper pinned Hermes/Odysseus skill-learning review: automatic triggers/use, user tailoring, useful reuse, pitfalls and revised D7 acceptance.
- [[genai-plan-adversarial-review-2026-10-22]] — GenAI final review:60 planning findings, primary research, AI-supervised delivery, executable source/effect/study contracts and pending runtime evidence.
- [[personal-assistant-hermes-source-review-2026-10-16]] — Pinned Hermes source inspection for Personal Assistant planning: memory, skills, context limits, monitoring, approvals, delivery, adoption choices and runtime caveats.
- [[genai-proposal-gap-review-2026-10-14]] — Second research/review of Personal Assistant proposal v2: 28 gaps, v3 fixes, recovery and retention contracts, focused evaluation budget and remaining feasibility gates.

**Notes elsewhere that list this project (3)**

- [[knowledge-graphs-and-graph-retrieval]] — Knowledge-graph layers, typed relations, temporal provenance and graph-guided retrieval; when a lightweight derived graph helps a wiki or assistant.
- [[assistant-context-memory-and-skills-research-2026-10-summary]] — Primary-source comparison of assistant context stores, linked wikis and skill libraries; ownership, temporal lineage, retrieval, reuse choices and concrete development gates.
- [[knowledge-graphs-bigbrain-review-2026-10-summary]] — Knowledge-graph research, BigBrain/assistant review and implemented budgeted wiki retrieval; reference token measurements, evidence limits and graph adoption gates.
<!-- bigbrain:generated:project-notes:end -->
