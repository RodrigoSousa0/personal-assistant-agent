---
type: project-prd
description: "Personal Assistant target requirements: proactive local memory, learned skills and governed actions; AI-supervised delivery with explicit live/evaluation gates."
area: [ai-and-ml, programming-and-software-engineering]
status: proposal
tags: [llm, architecture, evaluation]
projects: ["[[genai-connected-life-assistant]]"]
courses: ["[[generative-ai-2026-2027]]"]
related: ["[[personal-assistant-agent-development-plan]]", "[[genai-connected-life-assistant-architecture]]"]
created: 2026-10-16
updated: 2026-10-26
---

# Personal Assistant Agent — requirements

Build a local assistant for Rodrigo's daily obligations: notice relevant incoming information without a direct request, remember facts and changes, prepare useful next actions, obtain consequential-action approval and verify follow-through. Primary live user: Rodrigo; evaluation users: two fictional personas. The proposed complete target below preserves the final proposal; it is not a claim of teacher acceptance or implemented behavior.

**Scope clarification, confirmed by Rodrigo 23 October:** flight search was only an example use case. The target is a proactive personal assistant across selected daily-life contexts. The revised plan organizes delivery around shared intake, memory, planning, tools and follow-through, then demonstrates reuse with schedule-change and study/admin-deadline cases. Bills and bounded research/travel retain equal final-test coverage and their own acceptance. This is the proposed bounded demonstration design for the requested replan, not an exclusive product use-case list. Stable FR/NFR IDs and submitted commitments remain visible, including FR-8 and the submitted live travel trace. See [[genai-connected-life-assistant#Scope clarification — confirmed 23 October 2026]].

Distilled 16 October from the [raw requirements run](../../_bmad-output/planning-artifacts/prds/personal-assistant-expanded-2026-10-16/prd.md), its recorded decisions and the final proposal. [[personal-assistant-agent-development-plan]] owns implementation order, package estimates and the recommended bounded delivery. [[genai-connected-life-assistant-architecture]] owns shared technical invariants.

**Delivery authority, revised 22 October:** the resubmitted proposal remains the target. Claude Code/Opus 5.5 and Codex/GPT 6.1 Sol implement while Rodrigo supervises; Andrei retains proposed domain accountability. Current bounded forecast: **25–43 combined human supervision/review/live-check hours**, separate from AI/GPU elapsed time and provider waits; recalibrate after two slices. Earlier 136-hour capacity/129–132-hour effort figures are historical. C0 plus B0–B3 remain the five intended conditions.

**22 October review:** plan sections 6–15/24.8, architecture H-1–H-17 and [[genai-plan-adversarial-review-2026-10-22]] clarify acceptance under unchanged IDs. The final pass covers 60 specification findings; connected workflows and pending runtime tests remain unverified.

**Personal skills, confirmed by Rodrigo 23 October:** every active procedure is tailor-made for its user. Successful experience and authenticated corrections trigger bounded automatic skill creation/adaptation; normal intake uses matching validated skills without save/use prompts. Generic templates may seed development but are not active skills. Plan3.6 and [[personal-assistant-personal-skills-review-2026-10-23]] define personal evidence, validation/activation and the separate frozen study. These are requirements to implement, not observed runtime behavior.

## Confirmed inputs

- Rodrigo supervises the two confirmed AI coding tools; Andrei’s domain ownership/availability remains to record. About ten hours each weekly is a prior availability reference, not a human implementation forecast. Target the shared-loop internal gate 26–29 October with explicit fixture/live status; contrasting schedule/deadline workflows precede the 14 November demo freeze. Current implementation is Rodrigo-only (D4/D5/D7/D10 as dependencies allow); actual owner delivery/effects and Andrei's remaining packages are not reassigned by this replan. Official course dates remain unchanged.
- Rodrigo owns harder core AI/browser/memory/skills/tuning work; Andrei owns connections, bills, notifications/approvals, fixtures and evaluation. Both must understand the whole system.
- Confirmed local operational inference through Ollama and the recorded 8 GB laptop GPU. Python/Pydantic AI/SQLite remain proposed implementation choices pending clean probes. External provider requests/messages still leave the device.
- Own Gmail, Google Calendar, selected two-way personal WhatsApp, browser-only Leho, Revolut read-only, documents/photos and bounded websites.
- Automatic selected reads, internal tracking, drafts and reminders; approval for sending as the user, calendar writes, bookings and forms; no payment execution.
- Intermediate defence 17 November; prototype and approximately three-page report due 6 December 23:59. Course dates are from the current vault record; no new private Leho audit was performed here.

## Illustrative supplied workflows

1. **Plan change:** a moved meeting changes current context; assistant proposes legal schedule repairs and a reply; writes/sends follow the explicit approval policy. Correction/cancellation retires stale proposals and reminder intents.
2. **Study/admin deadline:** a source-backed deadline yields an obligation and contextual next-step/study-slot proposal; changed dates update the same responsibility. Existing message/email/Calendar contracts support fixtures; browser-only live Leho retains its separate gate. A prepared study block does not prove assignment submission.
3. **Bill:** invoice yields validated fields/due obligation; payment details can be prepared; a sufficiently unique booked transaction supports observed payment, while ambiguity remains open.
4. **Christmas travel:** a father-chat conversation yields a travel obligation; assistant retrieves confirmed calendar/preferences, researches options and asks for consequential decisions. “Christmas” alone does not establish exact dates, airport or budget. This remains one illustration of the shared loop.

## Functional target

Stable IDs are retained from the raw PRD. Each acceptance statement is an intended observable result, not a passed test.

| ID | Requirement and acceptance |
|---|---|
| FR-1 | Selected-source intake retains owner, provider identity, revisions, times and evidence; replay/edit/delete are traceable and do not duplicate obligations. |
| FR-2 | Own Gmail read and approved send: catch-up works and a controlled exact approved send has provider evidence. Another assistant inbox is not equivalent. |
| FR-3 | Calendar read/reconciliation and approved writes handle moves, cancellations, recurrence/timezones; applied changes have provider readback. |
| FR-4 | Selected personal WhatsApp supplies context, authenticated owner commands/approvals and an approved reply; reconnect/self-message loops do not duplicate behavior. |
| FR-5 | Browser-only Leho extracts a known announcement/deadline with source/timestamp, detects a change and handles session expiry honestly. |
| FR-6 | Read-only Revolut connection documents actual consent, fields, history and update delay, and retrieves a known transaction; payment capability is absent. |
| FR-7 | Local PDF/photo/document extraction returns supported fields with page/source evidence or explicit uncertainty; unreadable input does not become a confirmed fact. |
| FR-8 | Bounded flight/web research returns observed options with query, route/dates, source time, fare conditions and coverage limits. Fixtures do not validate live prices. |
| FR-9 | Proactive triage distinguishes actionable, ambiguous and irrelevant context without an assistant prompt; record precision, recall and unnecessary alerts. |
| FR-10 | Obligations have explicit revisioned states, next steps and closure predicates; preparation alone does not close responsibility. |
| FR-11 | Temporal facts retain effective/observed time and correction history; late arrivals and then/now queries use appropriate evidence or abstain. |
| FR-12 | Identity uses confirmed handles; same-name contacts remain separate and personas do not exchange facts, tools or approvals. |
| FR-13 | Retrieval returns bounded original source spans and condition-permitted structured facts; scope precedes candidate limits, provenance survives excerpt selection, and conflicting/missing/incomplete evidence yields uncertainty. Scalar conflicts and valid set memberships require distinct predicate semantics (plan 24.9–24.10), enforced by the code-owned registry and versioned legacy uncertainty. Temporal augmentation remains independently switchable. Plan24.12 adds complete-support/admitted-span diagnostics, scope-safe ranking/index profiles and separate answer/citation completeness; optional vectors/reranking require development evidence and resource admission. |
| FR-14 | Explicit corrections/preferences affect subsequent proposals; stale proposals are invalidated; silence is not a training label or permission. |
| FR-15 | Main agent invokes a separately scoped specialist with a typed handoff/shared budget; actual MCP discovery/call is observable and permission-scoped. Serial use of one model is allowed; role labels alone do not prove delegation. |
| FR-16 | Code enforces automatic/approval/never policy; approval binds exact owner/resource/content/price/revisions/expiry; wrong, changed, expired or reused consent is rejected. |
| FR-17 | Consequential intent is durable before dispatch; unknown outcomes reconcile before retry; tested restarts do not duplicate effects. |
| FR-18 | Named browser workflows provide checkpoints and stop/handover on login, CAPTCHA, layout or uncertain submission; a click cannot prove booking completion. |
| FR-19 | Completion uses independent provider/environment evidence appropriate to the obligation phase; fabricated “done” remains incomplete. |
| FR-20 | Current deadlines drive deduplicated reminders/digest; changes cancel stale occurrences; catch-up does not require LLM recreation of all tasks. |
| FR-21 | Schedule repairs respect fixed appointments, availability, due windows and infeasibility; only approved changes are applied and read back. |
| FR-22 | Invoice reconciliation checks amount/currency/payee/reference/uniqueness; pending/partial/duplicate/reversal cases remain correct; payment prepared differs from paid. |
| FR-23 | All active skills are tailored to the trusted user. Verified successful traces and authenticated user corrections automatically trigger bounded creation/adaptation of parameterized personal candidates with provenance, public preconditions and stop conditions; no save command is required. Generic imports/templates remain inactive until tailored and validated. |
| FR-24 | Unseen variants, changed facts/layout and regressions are independently checked before skill activation; failures cannot change permissions. |
| FR-25 | Normal task intake automatically selects/loads relevant validated skills for that user without a use command. Active versions record personalization evidence and are rollback-capable; trusted policy may auto-activate validated non-effect versions, action-bearing activation requires owner consent, and loading never installs unrestricted code or grants capabilities. |
| FR-26 | A bounded extractor study compares the same base/few-shot/tuned model on held-out fields/abstention and verifies export/local reload. A documented failed/incomplete feasibility attempt is useful evidence but leaves the submitted complete-tuning target unmet. |
| FR-27 | Feedback distinguishes facts, style, preferences, timing and permission; reviewed examples can feed later learning without unreviewed online retraining. |
| FR-28 | Four matched retrieval/skill conditions plus a context-minimal C0 comparator use the same model, policies, ledger, effect tools and verifier; vary only declared context/procedure access. Freeze final gold/splits and contrasts before runs. A smaller protocol explicitly names its untested contrast. |
| FR-29 | Status/trace explains sources, context, policy, action/receipt, versions, times and failure stage; secrets and unnecessary private content stay out of reports. |
| FR-30 | Owner can inspect evidence, correct facts, approve/deny, pause sources and retire skills; requests expire without coercion. |
| FR-31 | Restart/downtime/cursor recovery preserves appropriate state, expires stale consent and exposes unavailable sources. |
| FR-32 | Source/persona deletion propagates through retained content, facts, retrieval, examples and projections; backups/restores and credentials have explicit retirement rules. |

**Scope note, AD-35 (30 November 2026):** action workflows are a separate scope from FR-23 to FR-25: typed steps over existing tools, distilled by code from an executed owner turn, with no capability of their own, and excluded from intake selection and catalog hashes. Skills and learned workflows never add tools or capabilities.

## Quality requirements

| ID | Proposed acceptance/measurement |
|---|---|
| NFR-1 | Local inference and primary memory; observe destinations during a representative run. Do not claim external service queries stay local. |
| NFR-2 | One GPU job; initially eight model calls/120 seconds per online episode; report queue, ingestion/setup and online costs separately. |
| NFR-3 | Report tested unauthorized/duplicate/cross-persona effects with numerators/denominators; zero observed failures is not a universal guarantee. |
| NFR-4 | Fault tests cover crash, sleep, token/cursor/session expiry, provider errors and uncertain dispatch; no silent loss/fabricated completion in exercised cases. |
| NFR-5 | Selected-source retention, protected credentials, verified encryption at rest, no real private data in Git/public fixtures, tested derived-data deletion. |
| NFR-6 | Frozen manifests, virtual clock, reset per case/condition/seed, independent gold and reproducible results; repeat executions are not independent new cases. |
| NFR-7 | Count alerts, clarifications, approvals, corrections and active user effort; utility gains through excessive interruption are qualified. |
| NFR-8 | UTC plus source timezone/date-only semantics; Europe/Brussels display; DST/relative-date/correction tests; unknown dates stay explicit. |

## Scope, capacity and success

The complete target is FR-1–FR-32. The bounded D1–D11 forecast is **25–43 combined human supervision/review/live-check hours**, including current hardening, calibrated after two integrated slices. AI execution and serialized local-model/training/evaluation time are separate. X1–X7 full-target increments remain unrecalibrated; earlier manual-style shortfall arithmetic cannot justify scope cuts. A blocked source/site or incomplete training stage remains unmet regardless of coding speed.

Intended evaluation: two fictional month-long final source histories, 40 unique held-out families equally allocated to schedule changes, study/admin deadlines, bills and bounded research/travel (10 each; six actionable/two ambiguous/two negative each). Totals remain 24 actionable/eight ambiguous/eight negative; each persona has 12/4/4, including six predeclared closure-eligible cases. C0 plus four attribution conditions, one execution each = 200 executions; three repeats/600 remain optional. Keep 16 development/12 promotion/12 pilot cases in separate history worlds; promotion is candidate-specific. B3-C0 remains the primary combined comparison over all 24 actionable cases. Match one development-selected procedure family with separately tailored versions per user's authored/learned scope and freeze its public preconditions; runtime selection/fixed fallback uses permitted observations only. Hidden evaluator applicability tags are scoring-only and must not influence routing/inputs; retain subset selection failures and report nonapplicable wrong selections/regressions. Measure human data/scoring effort before committing runs. A predeclared 80-run C0/B3 fallback or original 160-run factorial study names the untested contrast. Detection, preparation, permitted effect and independently verified completion remain separate; failures/waits stay in denominators. Ten cases per workflow do not establish broad general-assistant efficacy.

Full target completion requires evidence against every applicable FR/NFR. A well-run bounded or negative experiment does not prove all target features were delivered. Conversely, a convincing live demonstration is not sufficient experimental evidence.

## Acceptance clarifications — 22 October

These do not expand the product scope. They prevent the following existing requirements from passing on misleading evidence.

| Existing requirement | Additional acceptance boundary |
|---|---|
| FR-1/2/3/4/6/31 | G0 is read-only; Google renewal and complete resync epochs are tested. Bank live access requires eligible production route; bridge history/send correlation is measured. Manual import and credentials alone do not pass live support. |
| FR-7/8/9/13/20; NFR-2/4/8 | Bounded persistent chat windows, cancellation invalidation, context/document/queue/disk limits and clock-jump recovery. Typed outbound search fields cannot carry unrelated private information. |
| FR-16/17/19/30 | Strict owner command/nonces; preview indirect Calendar/email effects. Revoke blocks unclaimed actions; in-flight requests reconcile. Missing correlation/delivery or unauthenticated confirmation cannot produce a false verified closure. |
| FR-23/24/25/28; NFR-6/7 | Promotion validation is not silently reused adaptively. Every model stage obeys treatment allowlists; same trigger window and environment rules, action-dependent receipts, grouped splits and blind human scoring. Exogenous completion is labelled. |
| FR-29/32; NFR-1/3/5 | Fake-adapter/no-egress fixture isolation, authority-aware receipts and actual patched storage engine are evidenced. Recorded foundation tests do not prove personal-data admission or general security. |

**Second research pass acceptance:** FR-11/13 require valid_at/known_at and transitive source support; FR-14/20/30 respect semantic refusal/snooze and avoid self-effect loops. FR-3/17/21/31 require complete availability coverage and effects-disabled restore reconciliation. FR-15/16 bind MCP server/descriptor to static capability policy. FR-24/28 distinguish procedure package effects, stage/constraint scores, trajectory safety, enriched prevalence and continuous-stream evidence. FR-32 includes private values embedded in skills/projections; synthetic tuning is not a model-unlearning claim. Details and tests: plan 24.7, architecture H-10-H-13 and findings R22-29–40.

**Final pass acceptance:** FR-1/3/11/12/NFR-8 require source-anchored relative time, occurrence-aware namespaced identity, authoritative revisions and same-principal reauth. FR-1/17/20/31/NFR-2/4 require durable bounded intake ranges, logical-effect uniqueness across independent approvals, controlled retry layers and payload-version admission. FR-14/29/32 require in-flight erasure fencing. FR-23/24/26/28/NFR-6/7 require split-specific history isolation, coding-agent gold custody, source-only extraction inference, preregistered primary endpoint, timely detection, defined virtual time, complete secondary gold and matched cache policy. Each has a concrete task/counterexample in plan 24.8. These are proposed checks, not runtime results.

## Non-goals and unresolved decisions

No payment execution, arbitrary executable skill generation, public product launch, clinical efficacy, unbounded archive or unrestricted autonomous browsing. Broad photo handling, extra model families/agents and many websites must not consume the core evaluation/report allowance.

Open: actual account/site/hardware compatibility; full scope/fallback acceptance; calibrated effort/acceptance of complete tuning and promised live integrations; booking endpoint short of payment; confirmed real travel facts; exact retention/backup policy; partner agreement with task assignments. Diffusion is not promised by the submitted concept. Permission to use AI tools throughout and the 16 October proposal resubmission are settled.

Requirements are proposed for review, not an accepted implementation contract or runtime certification. The next step is the plan's D1/D2 evidence and shared-schema work, after normal team review.
