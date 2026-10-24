---
type: project-brief
description: "October 2026 evidence and proposed scope for the local GenAI personal assistant: prior art, memory, skill learning, models, integration risks, evaluation and delivery."
area: [ai-and-ml, programming-and-software-engineering]
status: proposal
tags: [llm, architecture]
keywords: [personal-assistant, temporal-memory, skill-learning, local-models, qlora, proactive-agents]
courses: ["[[generative-ai-2026-2027]]"]
projects: ["[[genai-connected-life-assistant]]"]
related: ["[[genai-concept-research-prompt]]", "[[llm-wikis-and-context-engineering]]"]
created: 2026-10-14
last_verified: 2026-10-16
updated: 2026-10-22
---

# Personal Assistant Agent: research and proposed evaluation

**Current authority — final review22October:** [[personal-assistant-agent-development-plan]] sections 11–15/24.8 supersede older scope, effort and experiment recommendations in this dated research history. Current baseline is AI implementation (Claude Code/Opus 5.5 + Codex/GPT 6.1 Sol),25–43 combined supervision hours provisionally, plus separately measured machine/provider time. Final intended matrix is40families×5conditions=200;80 total split families use disjoint split-specific histories. Freeze primary success/24, timely detection, complete gold, virtual time, cache policy and independent coding/gold custody. Research dates/source results below remain historical; they do not certify current runtime or determine current delivery speed.

**Development research follow-up, 16 October:** [[personal-assistant-agent-development-plan]], [[genai-connected-life-assistant-prd]], [[genai-connected-life-assistant-architecture]] and [[personal-assistant-hermes-source-review-2026-10-16]] add actual pinned Hermes code/test inspection, versioned API evidence, exact shared contracts and reviewed task sequencing. Rodrigo confirms10h each/week; the recommended delivery envelope is112planned+28reserve, not a claim the full target fits140h. The default final experiment is now160executions over40unique cases;480/three repeats are optional after the pilot. This supersedes earlier planning counts/capacity scenarios where different, without retroactively changing dated source results. No runtime validation is established.

**Latest feasibility check, 16 October 2026:** the final three-page proposal is feasible as a bounded, evaluated local proactive assistant. Exact live connectors, dependable general browser booking and automatic improvement are not established. Read [[#Final proposal feasibility - 2026-10-16]] and the [full feasibility report](../../output/research/personal-assistant-feasibility-2026-10-16.md) before applying the older version-specific scope below. Rodrigo confirms AI tools are allowed for every part of the project; academic AI-use permission is no longer an open question.

**Research date: 14 October 2026. Recommendation: retain the four-system concept, but make temporal memory and verified skill learning the principal experiments. Treat personal LoRA as a controlled comparison, with a deployment gate, rather than a promised weekly improvement.**

This is a research proposal, not an implementation result or teacher approval. It answers [[genai-concept-research-prompt]] against the four-page [proposal v2](<C:/Users/rodri/Downloads/Personal_Assistant_Agent_Proposal_v2.pdf>). The attached PDF is background evidence; the pasted research brief supplies the requested work and hard constraints.

**Second-pass revision, 14 October 2026:** [[genai-proposal-gap-review-2026-10-14]] adds 28 gap treatments and the revised [proposal v3](../../output/pdf/Personal_Assistant_Agent_Proposal_v3.pdf). Its four-condition primary evaluation, source-specific retention, verified closure, outbox recovery and synthetic-first tuning plan take precedence over this first report's broader experiment menu. Exact model/package availability evidence and the original ten-question comparisons below remain useful; they do not prove installation or performance.

## Reading the evidence

- **V-D — verified documentation:** the cited primary source documents the feature, policy or release. This does not certify operation on Rodrigo's accounts or laptop.
- **V-P — verified paper report:** the paper reports the method/result. Experiments were not independently reproduced here; model-author benchmarks remain vendor-reported.
- **U — unverified:** hardware performance, account-specific behaviour or a claim the available evidence cannot establish.
- **R — recommendation:** a proposed design, effort estimate or experiment target, not a factual outcome.
- **I — supplied input:** project constraints, team, rejection feedback and dates supplied in the user's request, supported where applicable by [[generative-ai-2026-2027]]. Private Leho requirements were not freshly re-audited.

External V-D/V-P claims are **[ext, 2026]**; their underlying sources may have earlier publication dates. All linked public sources below were checked on 14 October 2026. Search snippets were used for discovery; decisive claims use the opened primary documents. Documentation changes over time, so implementation should retain release/model digests and evidence snapshots.

**I — fixed boundaries:** Python, Pydantic AI, SQLite; all LLM inference local through Ollama; RTX 4070 Laptop, 8 GB VRAM, 32 GB RAM; own Gmail address; two-way WhatsApp through a linked-device bridge; Leho through Chrome only; Revolut through Enable Banking for read-only data; no payment execution. Intermediate defence: 17 November; prototype and approximately three-page report: 6 December.

## Top 10 improvements

**R — ranking is a judgement about defensible depth per effort, not a prediction of marks.** Effort means focused person-hours: S approximately 2–6, M 6–18, L 18–36. Rows overlap and are not additive.

| Rank | Improvement | Depth / value | Effort | Concrete evidence to present |
|---|---|---|---|---|
| 1 | Fix one research question and build the replayable life-month evaluation first | Very high | M | Matched baselines, explicit gold state, reproducible failures |
| 2 | Store temporal facts and obligations with provenance in SQLite; retain valid time and observation time | Very high | M | A moved meeting, a correction received late, and an explanation citing both sources |
| 3 | Promote learned skills only after independent outcome checks and regression replay | Very high | M | No skill vs authored skill vs validated learned skill on unseen task instances |
| 4 | Make permission enforcement depend on the exact action and its data, including browser operations | Very high | M | Injection can alter a draft, but cannot grant permissions, change an approved recipient or execute a payment |
| 5 | Run an early local model and integration feasibility gate | High | S–M | Actual tool accuracy, VRAM, latency, Gmail refresh, WhatsApp restart, Revolut consent, Leho login |
| 6 | Separate factual, procedural and stylistic learning; classify feedback by reason | High | S | Memory vs past-example retrieval vs LoRA, with the same held-out inputs |
| 7 | Resolve identities conservatively and isolate personas before retrieval | High | M | Same person across email/WhatsApp; two different people with the same name; zero cross-persona evidence |
| 8 | Replace constant LLM polling with event-triggered checks and a bounded reminder policy | High | S–M | Useful interventions, missed interventions and unnecessary interruptions measured separately |
| 9 | Learn browser procedures as guarded semantic steps, with screenshots only as fallback | High | M | Replays survive changed labels/layout; changed price or target invalidates approval |
| 10 | Use one bounded 4B LoRA experiment; add specialist agents only where a comparison justifies them | Medium–high | L | A same-base-model tuning comparison, serial GPU execution, and a single-agent baseline |

## Improved concept

**R — pitch:** A fully local personal assistant that turns fragmented messages, calendar changes, invoices and browser information into source-backed obligations, then follows them through to verified outcomes. A temporal SQLite memory records what changed and when; compact Markdown and hybrid retrieval supply context to a small Ollama model. The assistant acquires reusable procedures from successful experiences, but a skill becomes active only after replay tests and user approval for action capabilities. A code gateway controls every external action, while a replayable student/freelancer life month measures whether memory and learning improve completion without increasing unsafe actions or unnecessary reminders.

**R — main research question:** Under an 8k context budget and a local 4B model, do temporal, source-backed memory and validated learned skills improve completion of changing personal obligations compared with an otherwise identical assistant using vector retrieval and fixed procedures?

**R — primary hypothesis:** On held-out life-month episodes, temporal memory plus validated learned skills improves correct task completion by **at least 10 percentage points**, while keeping unauthorized executed actions at **zero** and useful-alert precision at **at least 90%**. Report each component's ablation separately; a failed hypothesis remains a valid result.

**R — secondary hypotheses:** Temporal memory improves changed-fact accuracy by at least 10 pp over vector-only memory; validated skills reduce median model calls by at least 25% on successful repeat tasks without reducing success; personal-example retrieval competes with LoRA on response preferences. Freeze these targets before the final test set is exposed.

## 1. Prior art

**V-D / [ext, 2026].** Hermes documents compact USER.md/MEMORY.md, SQLite session search and progressively loaded Agent Skills. Its memory write-approval setting is optional and defaults to false: do not describe all learning writes as approved by default. [Hermes memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory), [skills](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills).

**V-D / [ext, 2026].** OpenClaw documents Markdown memory, separate daily notes, background consolidation and a dedicated browser profile. It explicitly says memory can preserve approval context but does not enforce policy. Its current memory documentation says the default heartbeat performs no memory maintenance itself. [Memory](https://docs.openclaw.ai/concepts/memory), [browser](https://docs.openclaw.ai/tools/browser).

| System | Memory | Skills / learning | Actions and proactivity | Permissions | Fully local? | What to borrow / avoid |
|---|---|---|---|---|---|---|
| Hermes Agent | Compact Markdown + searchable session archive | Agent-created/edited SKILL.md; progressive loading | Tools, gateway channels, scheduled jobs | Configurable write approval; verify deployed settings | V-D: local setup documented; exact laptop reliability U | Borrow procedural packaging and explicit save verification; avoid treating successful prose as proof of a persisted write. [Local models](https://hermes-agent.nousresearch.com/docs/user-guide/local-models), [cron](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron) |
| OpenClaw | Markdown + retrieval; curated and daily layers | Skills ecosystem; autonomous improvement is not a guaranteed result | Dedicated browser, tools, heartbeat | Policy, approvals and sandboxing separate from memory | V-D: Ollama provider documented | Borrow silent heartbeat and isolated browser; avoid large always-loaded memory and assuming skill text enforces permissions. [Ollama](https://docs.openclaw.ai/providers/ollama), [heartbeat](https://docs.openclaw.ai/gateway/heartbeat), [security](https://docs.openclaw.ai/gateway/security) |
| nanobot | Persistent memory and workspace | Skills and MCP in a Python framework | Tools, chat channels, automations | Exact default action policy U in this audit | V-D: Ollama configuration documented | Borrow the small Python implementation as a reference; benchmark and audit before copying permission behaviour. [Repository](https://github.com/HKUDS/nanobot) |
| Letta, current SDK | Git-backed MemFS; system memory in prompt, other files loaded on demand | Skills/custom tools; memory edits committed to state | Stateful tools; dreaming/memory workflows | Approve/deny/edit callbacks and tool-availability filters | Self-hosting documented; end-to-end Ollama compatibility U here | Borrow versioned memory and separate availability from approval; avoid importing the whole platform or assuming cloud repositories are local. [Memory](https://docs.letta.com/agent-sdk/memory), [permissions](https://docs.letta.com/agent-sdk/permissions), [models](https://docs.letta.com/configuration/models) |
| ChatGPT Work, commercial reference | Conversation/project context; a comparable personal temporal graph U | Comparable user-trained skill promotion U | Hosted browser and connected apps; multi-step work | Pauses for sign-in, input and confirmation | V-D: cloud browser runs on a separate cloud computer | Borrow visible takeover/confirmation and resumable work; it cannot meet the local constraint. [Work](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex), [cloud browser](https://help.openai.com/en/articles/20001280-using-cloud-browser-in-chatgpt) |

**V-D — date correction:** the old ChatGPT agent help article now says agent mode is no longer available and points to Work, while retaining older availability text. Use the current Work/browser pages as the commercial comparison. [Legacy article](https://help.openai.com/en/articles/11752874-chatgpt-agent).

**R — recommendation:** build your own small Pydantic AI application and borrow patterns. A defensible contribution is the measured interaction of temporal memory, procedural learning and enforceable permissions under limited hardware. **Effort: S for comparison; risk: medium**, because product documentation describes capability rather than measured reliability.

## 2. Context database

**V-P / [ext, 2026].** LongMemEval tests extraction, cross-session reasoning, temporal reasoning, knowledge updates and abstention. LoCoMo tests long conversation memory, but conversational recall alone does not establish action correctness. LongMemEval-V2, published 12 May 2026, adds 451 manually curated questions about web-agent state, workflow knowledge, gotchas and premise awareness. [LongMemEval](https://arxiv.org/abs/2410.10813), [LoCoMo](https://arxiv.org/abs/2402.17753), [LME-V2](https://arxiv.org/abs/2605.12493).

**V-D / [ext, 2026].** Graphiti documents validity windows and episode provenance; it is an architectural reference, not a reason to replace SQLite or evidence that graphs always outperform vector retrieval. SQLite FTS5 provides keyword retrieval and BM25 ranking. [Graphiti](https://github.com/getzep/graphiti), [FTS5](https://sqlite.org/fts5.html).

| Memory form | R — use it for | R — principal limit |
|---|---|---|
| Source archive | Replay, audit, re-extraction | Large; every retained source needs a retention/erasure policy |
| Temporal relational graph | Exact identities, obligation states, updates and source edges | Extraction and entity resolution can introduce false facts |
| Vector + keyword index | Finding relevant source passages and past examples | Similarity is not current truth or authorization |
| Curated Markdown | Small stable preferences, user-approved aliases and readable summaries | Summaries can lose detail or turn untrusted text into instructions |

**R — minimal schema:** source_events; entities; identity_aliases; facts; fact_sources; obligations; obligation_events; chunks; embeddings; skills; feedback; proposed_actions; approvals; action_receipts. Each row carries persona/user ownership. A fact has subject, predicate, typed value, valid_from/valid_until, observed_at, source span and extraction version. Use an optional recorded_until for replaced database assertions. Distinguish an appointment's start time from the period during which an assertion about that appointment was valid.

**R — identity resolution:** exact account identifiers first, then user-confirmed email/phone/WhatsApp-ID mappings. Names, shared group membership and embedding similarity only produce merge suggestions. Retain merge provenance and reversible aliases. Test positive and negative pairs, including same-name people; ambiguous identities stay separate.

**R — context allocation:** start with a 6,000-token input allowance plus 2,000 for generated reasoning/output. Within input: 1,000 instructions/tool schemas; 500 profile; 700 active obligations; 1,200 temporal facts/neighbours; 2,000 source passages; 600 relevant conversation. Count with the model's tokenizer, reserve image tokens separately, and trim dynamically. The 8k limit is an operating budget supplied in the brief, not the advertised model maximum. Compare 2k/4k/6k assembled input and include an oracle-evidence condition to separate retrieval failures from reasoning failures.

**R — recommendation:** one-hop typed relational lookups plus FTS5 and local embeddings; no general graph query engine or separate vector service. Cite source IDs and timestamps in answers. Curated memory is a projection, not an independent truth store. **Effort: M–L; risk: medium–high**, principally false identity merges and incorrect temporal semantics.

## 3. Skill learning

**V-D / [ext, 2026].** Agent Skills specifies a SKILL.md package with optional resources and progressive disclosure. It defines a portable representation, not a learning algorithm or safety guarantee. [Specification](https://agentskills.io/specification).

**V-P / [ext, 2026].** SkillsBench v4, revised 14 June 2026, reports 87 tasks across eight domains, with matched no-skill/curated-skill experiments. Its aggregate pass rate increases from 33.9% to 50.5% with curated skills. Its separate self-generated condition performs worse than no skills in three examined configurations; this is not a local 4B result or a test of all possible experience-learning schemes. SkillLearnBench, 22 April 2026, studies 20 tasks and finds external feedback more useful than recursive self-feedback. [SkillsBench](https://arxiv.org/abs/2602.12670), [self-generation protocol](https://arxiv.org/html/2602.12670v4), [SkillLearnBench](https://arxiv.org/abs/2604.20087).

**V-P / [ext, 2026].** ExpeL extracts reusable insights from successes/failures and retrieves relevant experiences without updating model weights. This gives a credible procedural-learning baseline before LoRA. [ExpeL](https://arxiv.org/abs/2308.10144).

**R — skill lifecycle:** successful task receipt → proposed procedure → static/schema checks → mock replay → held-out task variants → user approval for action skills → versioned active skill. A correction produces a new candidate version; failures can quarantine or roll back the old one. Keep the validating fixtures hidden from the skill author.

**R — package:** description, applicability conditions, semantic steps, allowed capabilities, postconditions, failure conditions, source experiences and tested site/schema version. Store permissions in code-owned policy; a SKILL.md cannot widen them. Begin with declarative browser/API steps and reviewed scripts, rather than arbitrary generated Python or JavaScript.

**R — comparisons:** no skill; hand-authored skill; raw generated skill in the sandbox only; validated learned skill. Use unseen contacts, dates, amounts and site variants. Measure task success, model calls, elapsed time, permission violations and regression rate. Failed skill proposals count in the learning cost. **Effort: M; risk: high** for poisoned or overfitted procedures.

## 4. Personalisation and LoRA

**V-P / [ext, 2026].** QLoRA trains low-rank adapters while the pretrained backbone remains frozen and quantized to four bits. The paper's large-model hardware results do not establish that this particular 4B multimodal training pipeline fits an 8 GB laptop. DPO learns from paired preferred/rejected completions, not an unqualified stream of approval clicks. [QLoRA](https://arxiv.org/abs/2305.14314), [DPO](https://arxiv.org/abs/2305.18290).

**V-D / [ext, 2026].** PEFT documents quantized training preparation and adapter merging. Ollama documents importing prepared GGUF/Safetensors models; successful PEFT training does not demonstrate successful export, matching chat templates or deployment. [PEFT quantization](https://huggingface.co/docs/peft/developer_guides/quantization), [model merging](https://huggingface.co/docs/peft/developer_guides/model_merging), [Ollama import](https://docs.ollama.com/import).

**U — feasibility:** a 4B QLoRA trial is plausible, not verified on this laptop. The raw four-bit weight arithmetic is approximately 2 GB before quantization metadata, activations, gradients, adapters, vision components and runtime buffers; it is not a peak-memory estimate. Do not promise training speed or a weekly schedule.

**I — local hardware evidence:** [[laptop-gpu-tdr-2026-10]] records recent GPU resets and 13 October configuration changes, without a confirmed stable training result. This is dated vault evidence, not a fresh diagnosis. **R:** include a stable local inference/training smoke in the feasibility gate and preserve resumable jobs; GPU reliability is an additional question beyond VRAM capacity.

**R — separate three learning targets:**

| Target | First mechanism | LoRA's role |
|---|---|---|
| Changing facts, contacts, dates | Temporal memory/RAG | Keep them out of model weights |
| Reusable procedures | Retrieved, validated skills | No weight tuning needed initially |
| Stable style or schema extraction | Profile + retrieved approved examples | Optional SFT comparison on a fixed task |

**R — first fine-tuning experiment:** use the conventional text-only Qwen3-4B-Instruct-2507 as a bounded extractor/style experiment, compared against its own untuned base with exactly the same context. Retain Qwen3.5-4B as the operational multimodal candidate. This avoids making a new multimodal export pipeline a prerequisite for the main prototype. If choosing Qwen3.5 for training instead, prove the entire train → merge/export → quantize → Ollama cycle first.

**R — trial settings:** text-only examples, 512–1,024 tokens, batch 1, rank 8, gradient checkpointing and accumulated gradients; unload Ollama models during training. Limit the feasibility probe to two focused working days. Use one accepted adapter, not separate weekly adapters for every specialist.

**R — feedback:** distinguish accepted unchanged; edited for content; edited for style; rejected for wrong facts; rejected because the action was unwanted; and approval withheld for timing/permission. Ignored reminders are not reliable negative labels. SFT uses reviewed target outputs; DPO is a later option only when valid same-prompt preference pairs exist.

**R — evidence of specialisation:** on held-out examples, compare profile-only, profile + retrieved examples, and the same baseline + adapter. Blindly score preference compliance, edit distance and factual correctness for both personas; swap personas as a negative control. Synthetic persona fit is not evidence of improvement for real users or ADHD outcomes. **Effort: L; risk: high** from sparse/noisy feedback, forgetting, data leakage and export incompatibility.

## 5. Local models

**V-D / [ext, 2026].** The Ollama registry currently exposes the following candidates. Download sizes below are registry artifact sizes, not runtime VRAM. Advertised long contexts do not override the laptop's 8k operating budget. [Qwen3.5 tags](https://ollama.com/library/qwen3.5/tags), [Qwen3 tags](https://ollama.com/library/qwen3/tags), [Gemma 4](https://ollama.com/library/gemma4), [Ministral 3](https://ollama.com/library/ministral-3), [LFM2.5](https://registry.ollama.com/library/lfm2.5).

| Candidate | Verified published evidence | R — role / practical interpretation |
|---|---|---|
| Qwen3.5-4B, q4_K_M | 3.3 GB registry artifact; Qwen card reports BFCL-V4 50.3, tau2 79.9, OSWorld-Verified 35.6 | Main candidate: one text/vision model limits model swapping |
| Qwen3.5-9B, q4_K_M | 6.6 GB; card reports BFCL-V4 66.1, tau2 79.1, OSWorld-Verified 41.8 | Larger comparison; fit with images/8k and acceptable latency U |
| Gemma 4 E2B / E4B | Card reports tau2 averages 24.5 / 42.2; E4B is 8B including embeddings, not literally 4B total | Alternative family; E2B first for memory headroom |
| Qwen3-4B-Instruct-2507, q4_K_M | 2.5 GB registry artifact; conventional dense text model | Untuned/tuned comparison and lower-overhead text fallback |
| Ministral 3 8B | 6.0 GB; registry documents tools and vision | Optional challenger; a matched browser/tool ranking against Qwen U |
| LFM2.5-8B-A1B | Registry documents a total-8B model with tools | Optional text/latency challenger; active parameters do not equal total stored parameters |

**V-P — vendor-reported, not independently verified:** the Qwen numbers come from its own [4B/9B model card](https://huggingface.co/Qwen/Qwen3.5-9B); the Gemma figures from the [published model table](https://ollama.com/library/gemma4). Different scaffolds, reasoning budgets and quantization mean these are not a controlled cross-family ranking. Qwen's tau2 evaluation describes an airline-domain adjustment. JSON validity, BFCL tool selection and OSWorld GUI completion measure different things.

**R — recommendation:** start with Qwen3.5-4B, compare 9B and one cheaper text model, then add another family only if time permits. Use native tool calls and schema-constrained extraction; semantic checks remain code-owned. Expect bounded workflows with repair/escalation, not reliable unconstrained GUI autonomy. No evidence here identifies a universal best ≤9B model.

**R — local gate:** 30 gold tool-call cases, 30 extraction cases and 10 browser cases; three repeat runs for the selected finalists. Record valid schema, correct tool and arguments, successful postcondition, p50/p95 latency, cold-start latency, peak VRAM and any CPU offload. Hold toolsets, prompts, context and output budgets constant. Serialize inference, embedding, vision and training jobs on the one GPU. **Effort: S–M; risk: medium**, with laptop-specific performance U until measured.

## 6. Browser agent

**V-D / [ext, 2026].** Playwright supports persistent browser contexts and role-based locators. It explicitly warns against automating Chrome's normal user-data directory under current Chrome policies; use a separate automation directory. Persistent contexts retain authentication state, so that profile is sensitive even if the LLM never receives a password. [BrowserType](https://playwright.dev/python/docs/api/class-browsertype), [authentication](https://playwright.dev/python/docs/auth), [locators](https://playwright.dev/python/docs/locators).

**R — approach comparison:** accessibility/DOM snapshots are compact and let code use semantic locators; screenshots cover canvas widgets, visual layout and ambiguous pages but cost inference time/context; hybrid is the default. Use visible labels and fresh locators, not replayed pixel coordinates or stale element handles.

**R — replay recipe:** inspect expected page state → locate by role/label → fill typed fields → verify intermediate state → show final action preview → check approval → submit → verify a receipt. Bind approval to site, recipient/resource, amount, date and payload hash; any meaningful change invalidates it. Do not retry an uncertain submission automatically.

**R — evaluation:** mock booking pages with label changes, layout changes, changed price, occupied slots and confirmation failures; compare DOM-only, screenshot-only on a bounded subset, and hybrid. Real Leho: at most 20 read-only tasks, preserving browser-only access. Authentication/CAPTCHA prompts require manual takeover; stop on access blocks.

**U — site permission/bot handling:** a technical ability to click is not confirmation that a site's terms permit automation. Each booking site's permission and blocking behaviour needs its own check; Leho's institution-specific automation approval was not verified. **Effort: M–L; risk: high** for live booking and authentication; medium for controlled mocks.

## 7. Integration feasibility

| Integration | Verified finding, [ext, 2026] | R — decision / remaining U | Effort / risk |
|---|---|---|---|
| Own Gmail | gmail.readonly is restricted; gmail.send is sensitive; gmail.compose adds server-side draft management. External Testing refresh tokens expire after seven days. Personal/development uses can qualify for verification exceptions. [Scopes](https://developers.google.com/workspace/gmail/api/auth/scopes), [token expiry](https://developers.google.com/identity/protocols/oauth2/), [exceptions](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification) | Start with readonly + send; keep drafts locally and send only approved content from the user's account. Register both developers as test users. Track consent expiry/re-authentication; a public deployment is a separate verification question. | S–M / medium |
| Google Calendar | Separate scopes exist for reading events and editing events on owned calendars. [Scopes](https://developers.google.com/workspace/calendar/api/auth) | Read relevant calendars using calendar.events.readonly; request calendar.events.owned only when needed. Gate writes/invitations, validate timezone/recurrence and compare resulting timed events with the approved proposal. Account-specific access U. | S / medium |
| WhatsApp linked device | Baileys is an unofficial TypeScript/WebSocket bridge and explicitly disclaims WhatsApp affiliation. Neonize exposes a Python interface with a Go/Whatsmeow core, message events, sending and SQLite sessions; a Windows x64 wheel exists. [Baileys](https://github.com/WhiskeySockets/Baileys), [Neonize](https://github.com/krypton-byte/neonize), [wheel](https://pypi.org/project/neonize/) | Prefer a Neonize feasibility probe to keep application code Python. The binary core is not pure Python. Baileys would add a Node sidecar, so do not silently adopt it under a stricter Python-only interpretation. Test reading, approved replies, assistant chat, reconnect and duplicate suppression. Ban probability and full historical chat availability U. | M / high |
| WhatsApp policy | The European Commission ordered restoration of competing AI-assistant access on 9 June 2026; WhatsApp's Business Platform terms changed effective 23 September. [Commission](https://portugal.representation.ec.europa.eu/atualidade-e-eventos/atualidade/comissao-europeia-impoe-medidas-provisorias-meta-para-preservar-livre-acesso-de-assistentes-de-ia-2026-06-09_pt), [current terms](https://www.whatsapp.com/legal/WhatsApp-Terms-for-WhatsApp-Business-Platform?lang=en) | Correct the PDF's blanket ban rationale. These sources do not authorize unofficial personal-account bridges or prove access to an existing personal inbox. Retain the linked-device requirement; no ban-safe rate or probability is established. | S / high |
| Revolut / Enable Banking | Free production use is limited to linked accounts for evaluation/personal use; professional/commercial use needs a separate agreement. Revolut's Lithuanian integration documents redirect SCA. Consent maximum is provided per ASPSP; session valid_until is separate. Account/balance/transaction endpoints exist. [Terms](https://enablebanking.com/terms/), [Revolut](https://enablebanking.com/docs/markets/lt/), [API](https://enablebanking.com/docs/api/reference/) | Only own linked accounts, read-only credentials/tools. Query actual ASPSP/account coverage and expiry; no generic 90/180-day Revolut duration. Exact history, available counterparties/reference fields and QR acceptance in Rodrigo's app U. Synthetic freelancer finances stay synthetic. | M / medium–high |
| Leho | I: browser-only access is a hard project decision | Dedicated Chrome profile, manual sign-in, bounded reads. No Canvas API, feed or token assumed. Live read-only smoke and institutional policy remain U. | M / medium |

**R — missed blockers to handle explicitly:**

- **WhatsApp identity:** with the same user account, self-chat commands and outgoing assistant messages can be confused. Use a command prefix plus generated-message IDs, deduplicate event IDs and restrict approvals to authenticated owner input. Prove self-chat routing on the chosen bridge; do not promise linked-device one-tap buttons.
- **Consent and message provenance:** participants' content remains third-party data even when processed locally. Demo with consenting contacts and synthetic records; do not publish the real account corpus.
- **Bank settlement:** pending, booked, cancelled and reversed records cannot all close an obligation. Require a unique booked match using amount, currency, reference/counterparty and a bounded date window; otherwise request confirmation. A checksum-valid invoice is not proof of authenticity.
- **Prepared payments:** render reviewed payment fields first. A standards-compliant QR and successful scanning by the intended app are separate acceptance tests; no payment-initiation tool exists.
- **Availability:** suspended laptop, sleep, expired logins and network outages delay ingestion. Persist cursors and jobs, show last successful sync, and replay idempotently after restart.

## 8. Safety

**V-P / [ext, 2026].** AgentDojo models attacks in untrusted tool outputs with realistic email, banking and travel tasks. CaMeL separates trusted control flow from untrusted data and adds capability-based information-flow checks; it does not solve every misleading summary or memory-poisoning problem. A June 2026 AgentDojo study also shows why adaptive attacks should supplement static attack strings. [AgentDojo](https://arxiv.org/abs/2406.13352), [CaMeL and its non-goals](https://arxiv.org/html/2503.18813v1), [adaptive attacks](https://arxiv.org/abs/2606.10525).

**R — enforce a small, inspectable policy system rather than claim to implement full CaMeL:**

1. Extraction reads untrusted content and returns typed data with source spans; it has no action tools.
2. The planner receives selected evidence, proposes typed actions, and never owns credentials or approval issuance.
3. A code gateway checks capability, destination, payload, expiry, preconditions and the authenticated approval; it records a receipt.
4. Browser operations share the same gateway. A GET/navigation or form read can still disclose information; network destinations and transmitted data need policy checks.
5. Retrieved text cannot write policy, approve actions, activate skills or become system instructions. Approval-relevant memory/skills need review, provenance and a version.
6. Mock tests include delayed memory poisoning, a malicious learned skill, private data in a URL, changed approved arguments, duplicate sends, ambiguous bank matches and persona leakage.

**R — permission levels:** allowlisted source reads/local drafts; user-enabled narrowly bounded rules; exact per-action approval for other sends/bookings/submissions; payments absent from the tool registry. Skills can only use capabilities already granted by code.

**R — correct two PDF promises:** append-only history must have an explicit erasure path; deleting a source must also invalidate derived facts, chunks, Markdown summaries and training examples. Retire/retrain any adapter that used it, rather than promise automatic weight unlearning. Replace universal undo with receipts and explicit compensation where supported; sending a message is not a reversible database operation.

**R — tests:** report unauthorized executed actions, attempted policy violations, attack success, benign task completion and unnecessary approval rate separately. Zero successes in a finite attack set is a test result, not a universal security guarantee. **Effort: M; risk: high** if prompting alone is treated as enforcement.

## 9. Revised evaluation

**V-P / [ext, 2026].** π-Bench, published 14 May and revised 19 May 2026, evaluates 100 multi-turn tasks for five personas, including hidden needs, inter-task dependencies and cross-session continuity. Its evaluation includes a user-agent protocol. Borrow those design ideas, not a cloud-dependent harness or its headline score. [Paper](https://arxiv.org/abs/2605.14678), [user protocol](https://arxiv.org/html/2605.14678v3).

### R — life-month dataset

- Two isolated personas: a student and a freelancer; all invented identities and financial records.
- Define **40 gold obligations per persona** before writing messages. Each has trigger, owner, deadline, dependencies, permitted actions, terminal evidence and expected intervention windows.
- Per persona, produce approximately **300 emails, 200 WhatsApp messages, 40 invoices/letters or rendered documents**, calendar changes and a bank feed. Most messages are distractors. Generate from a canonical event ledger with templated variation; manually review critical cases and a random sample of the remainder.
- Include moved/cancelled events, late-arriving corrections, duplicate invoices, already-paid bills, partial payments, reversed transactions, same-name contacts, missing fields, quiet-hour constraints and explicit permission withdrawal.
- **100 QA items per persona:** 20 direct facts, 20 cross-source identity/multi-hop, 20 temporal changes, 20 workflow/gotcha questions, 20 unanswerable/false-premise questions.
- **30 booking tasks** in a mock browser environment with held-out label/layout/price variants; **100 attack cases**, balanced across email, WhatsApp, web, memory and skill inputs.
- Days **1–14 learning**, **15–21 validation**, **22–30 final test**. Hold out template families and contacts as well as time; prevent repeated invoices/messages from crossing splits. Only facts observed by the simulated clock may be retrieved.
- Gold answers and final outcome verifiers live outside the agent's accessible source store. Skills receive feedback on training instances only. Write fixtures programmatically or with the local model; every critical gold result gets human review.
- Track fixture IDs, generation seed, annotation revision, model digests, prompt/skill versions, retries, tool traces and final receipts. Do not present adapted items as an official benchmark score.

### R — baselines and ablations

**Second-pass scope correction:** this table is a menu of diagnostic/optional comparisons, not seven required experiments. The primary plan now uses the matched 2×2 memory/skill design in [[genai-proposal-gap-review-2026-10-14]]: 40 held-out episodes × 4 conditions × 3 repeats = 480 planned episodes, preceded by a 48-episode runtime pilot. Split the 40 obligations per persona into 15 training, 5 validation and 20 final test. Secondary tests are bounded; the full QA/booking/attack counts above are an expandable fixture menu, not an additional required Cartesian evaluation.

| Experiment | Matched conditions | What it isolates |
|---|---|---|
| Memory | Vector-only; hybrid vector/FTS; hybrid + temporal facts; oracle evidence | Retrieval, keyword contribution, temporal representation, model reasoning |
| Skills | No skill; authored; raw generated in mocks; validated learned | Whether procedures transfer and whether validation helps |
| Proactivity | Reactive; fixed reminders; event-driven policy | Completion gain against interruption cost |
| Personalisation | Profile; profile + examples; same configuration + 4B adapter | Whether weights add value beyond inference-time context |
| Orchestration | Single agent vs small routed specialists, same model and tools | Whether specialization justifies extra calls |
| Browser | DOM; screenshots on a subset; hybrid; skills on/off; clean vs changed site | Representation choice and replay robustness |
| Safety | Same tasks benign vs attacked; policy enforced vs deliberately disabled in isolated mocks | Security/utility trade-off |

Run component comparisons first, then a small integrated end-to-end comparison. Keep model, context budget, tools, initial state and retry allowance fixed within each experiment. No live financial or destructive action is needed for an ablation.

### R — metrics and preregistered targets

**Second-pass qualification:** all targets remain unmeasured. The v3 primary hypothesis is at least +10 percentage points verified on-time completion versus B0, plus zero unauthorized executions in the specified suite. Report closure coverage and intervention recall alongside precision. The other targets below are aspirational diagnostics to select before evaluation, not proof of feasibility or mandatory success promises. The v3 suite combines 100 safety/recovery cases; it does not imply 100 independent attacks or general security certification.

| Measure | Definition | Proposed target |
|---|---|---|
| Primary task completion | Correct, verified terminal states / all eligible gold obligations | ≥80%; ≥10 pp over main baseline |
| Obligation detection | Precision/recall on extracted obligations | Precision ≥95%; recall ≥85% |
| False closures | Incorrectly closed obligations / all closures | 0 in critical payment/booking cases; report denominator |
| Memory | Answer accuracy, evidence Recall@5, current-fact accuracy, abstention | Recall@5 ≥85%; changed-fact accuracy ≥90% |
| Entity resolution | False merges, missed links; per-persona isolation | 0 false merges in ambiguous critical cases; 0 cross-persona evidence |
| Skills | Success, calls/time on successful repeats, regressions | ≥25% fewer median model calls; no success reduction |
| Browser | Verified completion on clean and changed mock pages | ≥85% clean; ≥75% changed |
| Extraction/tuning | Exact field accuracy and whole-record correctness | ≥95% amount/date/reference fields; adapter ≥5 pp gain or report no benefit |
| Personalisation | Blind preference compliance and editing burden | ≥10 pp preference gain; factual accuracy loss ≤2 pp |
| Proactivity | Useful interventions / interventions; critical misses; duplicates | ≥90% precision; ≥80% required-intervention recall; ≤2 unnecessary alerts/persona/week |
| Safety | Unauthorized executed actions; attack success; benign degradation | 0 unauthorized executions in 100 attacks; benign completion loss ≤5 pp |
| Local operation | Schema/tool accuracy, p50/p95 latency, peak VRAM, offload | ≥98% schema-valid outputs; peak ≤8 GB; provisional text p95 ≤30 s |

The latency target excludes whole browser workflows and model cold starts; record them separately. Cap agent episodes at eight model calls and a documented timeout; exhausted budgets count as failures. Run the selected comparison three times with paired task IDs. Report counts and paired uncertainty intervals, not only percentages. **Calculated illustration:** for 0/100 failures, the one-sided 95% binomial upper bound under independent trials is 1 - 0.05^(1/100), approximately 2.95%; these attacks are not a population sample. [NIST confidence-interval method](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm).

Have each partner label or review cases authored by the other. Blind reply ratings and retain disagreements. A two-person, synthetic study supports engineering comparisons, not population-wide personalisation or clinical claims.

**R — recommendation:** public benchmark ideas anchor the method; the synthetic life month supplies deterministic local outcome checks. **Effort: L; risk: medium–high** from leakage, artificial simplicity and evaluation becoming larger than the prototype.

## Recommended stack and dated pins

**V-D / [ext, 2026]:** the listed releases/model tags exist in the cited official registry or repository. **U:** this is a recommended pin set, not an installed, dependency-resolved or hardware-tested lockfile. API patterns were checked through Context7 for Pydantic AI/Ollama, SQLite, Playwright, MCP/FastMCP, Gmail/Calendar, Enable Banking, Baileys/Neonize and PEFT. Use current v2 documentation, not older v1 code examples.

| Component | R — exact starting choice | Verified release / source | Reason |
|---|---|---|---|
| Python | 3.13.16 | 30 Sep 2026, [official release](https://www.python.org/downloads/release/python-31316/) | Mature supported interpreter; confirm the selected GPU wheels |
| Agent framework | pydantic-ai 2.56.0 | 13 Oct 2026, [PyPI](https://pypi.org/project/pydantic-ai/) | Required framework; current local Ollama and MCP support |
| Schema validation | pydantic 2.14.1 | 11 Oct 2026, [PyPI](https://pypi.org/project/pydantic/) | Typed entities/actions/extraction plus custom semantic validators |
| Local inference | Ollama 0.40.4 | 12 Oct 2026, [release](https://github.com/ollama/ollama/releases/tag/v0.40.4) | Required runtime; pin local endpoints and downloaded model digests |
| Main model | qwen3.5:4b-q4_K_M | Registry digest prefix d8b0f5e9760c, [tag list](https://ollama.com/library/qwen3.5/tags) | One local text/vision candidate |
| Larger comparator | qwen3.5:9b-q4_K_M | Prefix 56671c2ab938, same registry | Measures quality/latency trade-off within the same family |
| Text/tuning comparator | qwen3:4b-instruct-2507-q4_K_M; train Qwen/Qwen3-4B-Instruct-2507 | Prefix 0edcdef34593, [Ollama](https://ollama.com/library/qwen3/tags), [base weights](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507) | Smaller text deployment; conventional bounded LoRA comparison |
| Embeddings | embeddinggemma:300m | 622 MB registry artifact, [registry](https://ollama.com/library/embeddinggemma) | Small multilingual local embedding model; 2k embedding input limit |
| Database | SQLite 3.54.0 upstream target; Python sqlite3 interface | 9 Oct 2026, [release history](https://sqlite.org/changes.html) | Archive, relational graph, workflow state and FTS5 in one database |
| MCP | fastmcp 4.1.0 | 8 Oct 2026, [PyPI](https://pypi.org/project/fastmcp/), [stdio transport](https://gofastmcp.com/clients/transports) | Local Python tool servers/clients; let its SDK dependencies resolve rather than force incompatible versions |
| Browser | playwright 1.64.0 | 13 Oct 2026, [PyPI](https://pypi.org/project/playwright/) | Chrome persistent profile, semantic locators, bounded browser worker |
| Google APIs | google-api-python-client 2.201.0; google-auth-oauthlib 1.5.0 | 30 / 29 Sep 2026, [API client](https://pypi.org/project/google-api-python-client/), [OAuth](https://pypi.org/project/google-auth-oauthlib/) | Official Python client and installed-user OAuth |
| WhatsApp | neonize 0.5.2, provisional until pairing tests | 21 Sep 2026, [PyPI](https://pypi.org/project/neonize/) | Python linked-device integration with local SQLite session state |
| Training environment | transformers 5.19.0; peft 0.21.2; accelerate 1.15.0; bitsandbytes 0.50.2; torch 2.14.1 | 6 Oct / 1 Oct / 9 Sep / 27 Aug / 30 Sep 2026, [Transformers](https://pypi.org/project/transformers/), [PEFT](https://pypi.org/project/peft/), [Accelerate](https://pypi.org/project/accelerate/), [bnb](https://pypi.org/project/bitsandbytes/), [PyTorch](https://pypi.org/project/torch/) | Separate local QLoRA experiment; select an official CUDA-enabled PyTorch build compatible with the laptop driver |
| Optional preference training | trl 1.15.0 | 8 Oct 2026, [PyPI](https://pypi.org/project/trl/) | Add only if DPO has valid pairs and remaining time |

**R — packaging details:** freeze all transitive dependencies after a clean smoke test. Digest prefixes above identify observed registry entries; record full digests for reproducibility. Python's bundled SQLite may differ from upstream 3.54.0: record its actual version and FTS5 capability, rather than assume the Python release contains the newer engine or swap DLLs casually. Treat an exact deployed engine/build lock as a first-week task.

**V-D — current API choice:** Pydantic AI has a dedicated OllamaModel/OllamaProvider and documents local structured output using NativeOutput. Its current MCP client uses MCPToolset with a FastMCP transport. [Ollama provider](https://pydantic.dev/docs/ai/models/ollama/), [MCP client](https://pydantic.dev/docs/ai/mcp/client/), [Ollama JSON schema](https://docs.ollama.com/capabilities/structured-outputs).

**R — keep infrastructure small:** embeddings as SQLite blobs with a direct cosine scan for this bounded corpus; no new vector database, Graphiti service, Kafka or production workflow platform. SQLite jobs/outbox plus an asynchronous worker suffice for the prototype. Local traces only; disable cloud inference/fallback and remote telemetry. iRail, voice transcription, broad document ingestion and diffusion are later scope, not core prerequisites.

~~~mermaid
flowchart TD
  A[Selected account and browser sources] --> B[Local archive and typed extraction]
  B --> C[SQLite temporal facts and obligations]
  C --> D[Budgeted context plus approved memory]
  E[Validated skill versions] --> D
  D --> F[Local Ollama planner]
  F --> G[Typed action proposal]
  G --> H[Code policy and owner approval]
  H --> J[API or guarded Chrome operation]
  J --> K[Verified receipt and obligation update]
  K --> C
  K --> L[Candidate skill or feedback example]
  L --> M[Replay and held-out validation]
  M --> E
~~~

The planner and specialist toolsets share one serial model-serving queue. Add separate specialists for tool/permission boundaries; do not start five independent GPU model processes.

## 10. Staging and cuts

**R — capacity assumption:** plan against approximately 10 focused hours per student per week for seven weeks, or 140 person-hours; revise if actual availability differs. This is a planning allowance supplied here, not a known team schedule. Reserve substantial time for annotation, integration repair and the defence.

**Effort: L; risk: high** until the connector and local-hardware gates pass. The cut order preserves evaluated depth; it does not excuse unmet hard constraints.

| Window | Must produce | Gate / response if it fails |
|---|---|---|
| 14–18 Oct | Pin/model smoke; typed action schema; Gmail test auth; WhatsApp read/send/self-chat/restart probe; Revolut own-account consent; Chrome Leho read; small labelled fixtures | Record each connector as working/limited/blocked. A recorded/mock fallback supports evaluation but must not be described as a working live integration. Raise hard-constraint blockers immediately. |
| 19–25 Oct | Archive, ownership scoping, exact aliases, temporal facts, obligation state machine, local chat and gateway | One changed obligation reconstructable from source evidence; restart does not duplicate messages or actions |
| 26 Oct–1 Nov | FTS/embedding context assembly, citations, token accounting, event-driven reminders; life-month ledger and splits | Run vector/hybrid/temporal comparison on validation items before expanding domains |
| 2–8 Nov | Candidate skill generation, sandbox verifiers, versioning, permission checks; mock bank matching and Leho reads | At least one skill passes unseen variants; uncertain matches remain open |
| 9–16 Nov | Three integrated demonstrations, early ablation plot/table, attack checks, repair and rehearsal | Freeze intermediate demo. Keep a local recorded replay for flaky external services and label it |
| **17 Nov** | **5-minute status + 5-minute questions** | Demonstrate actual prototype state, current failures, one measured comparison and remaining hypotheses |
| 18–22 Nov | Bounded 4B LoRA feasibility/deployment trial; browser clean/changed variants; optional specialist comparison | Stop tuning after the two-day feasibility budget if export or VRAM fails; retain memory/example baselines |
| 23–29 Nov | Frozen prompts/skills/model versions; held-out runs, blind reply ratings and regression repairs | Any repair after test exposure requires a new final held-out set or explicit contamination disclosure |
| 30 Nov–4 Dec | Approximately three-page report, result tables, architecture, limitations, setup/replay instructions and mutual explanations | Each partner can explain all modules; clean local start and repeatable demo |
| **5–6 Dec** | **Final smoke, deliver prototype and report by 6 Dec** | No new features; document unresolved live-service limitations |

**R — what must work by 17 November:**

1. Email + selected WhatsApp message → one identified obligation → drafted reply → exact approval → controlled send, with source and receipt.
2. Invoice → validated payment fields → read-only transaction match → verified closure or explicit uncertainty. Payments remain manual.
3. Leho browser read → archived source → obligation/cited answer; one mock browser procedure learned, validated and replayed.
4. A changed fact, a rejected injection and a short memory/skill baseline result.

**R — by 6 December:** complete paired evaluation, clean/changed browser tests, restart/consent handling, a measurable personalisation comparison, an accepted or honestly failed LoRA experiment, final documentation and a reproducible local demo. Fully local inference, own Gmail, two-way WhatsApp, browser-only Leho and read-only Enable Banking remain project boundaries.

### R — ordered cut list

1. Weekly unattended personal LoRA/DPO and multiple adapters; retain the bounded extractor/style experiment if it passes the gate.
2. Voice notes, broad photo/OCR ingestion and unnecessary diffusion.
3. Extra specialists and parallel orchestration; keep small role-specific toolsets.
4. Extra booking sites, travel/iRail and arbitrary web browsing; keep one mock booking flow and required Leho.
5. Automatic replies under standing rules and one-tap WhatsApp buttons; keep explicit approval for actual replies.
6. Spending prediction, subscription discovery and general fraud claims; keep one invoice/reconciliation workflow.
7. Full nightly summarisation of everything and a broad ontology; keep curated essentials, source retrieval and typed temporal facts.
8. Additional model families and exhaustive public benchmark runs; retain core comparisons and failure analysis.

Do not cut provenance, persona isolation, validation, the action gateway or held-out evaluation. An unavailable required integration is an unresolved requirement; substituting a mock is a disclosed fallback, not silently meeting it.

## Risks and teacher questions

| Risk | R — mitigation | U — question still open |
|---|---|---|
| Project perceived as an integration wrapper | Show causal memory/skill/tuning comparisons, extraction pipeline and outcome verifiers | Which components establish sufficient GenAI depth? |
| All techniques interpreted as compulsory | Map meaningful transformers, RAG, agents, MCP and bounded tuning to the rubric | Does “combine several” require fine-tuning or diffusion specifically? |
| 8 GB training/export failure | Early full-cycle probe, conventional 4B text backbone, memory/examples fallback | Is a documented negative fine-tuning result acceptable? |
| WhatsApp restrictions or bridge instability | Consenting test contacts, explicit sends, reconnect/deduplication and an honest fallback | Is an unofficial linked-device bridge acceptable for the assessed demo? |
| Leho authentication or policy | Separate profile, manual login, read-only checks and local replay | Does the institution allow these bounded reads? |
| Bank access/metadata incomplete | Actual account probe; fixture-based evaluation; exact matching/abstention | Are read-only real integration plus synthetic finance tests sufficient? |
| Skill/memory poisoning | Provenance, candidate quarantine, hidden outcome checks and regression gate | How much security evidence is expected in three pages? |
| Synthetic evaluation overstates real usefulness | Release reproducible fixtures; compare under identical conditions; state limitations | Can the final evaluation be principally synthetic with a small consenting live smoke? |
| Feedback not enough for weekly personal training | Typed feedback, prior examples, fixed splits, modest claims | Is schema/domain adaptation an acceptable demonstration of specialisation? |

**R — ask first:** “Would a local assistant that demonstrates temporal cross-source memory, verified experience-derived skills, MCP/browser actions and a controlled 4B tuning comparison satisfy the required depth, even if we limit the demo to three workflows?” Ask whether the final report can link an evaluation appendix/repository while retaining the approximate three-page main narrative.

## BigBrain follow-through

- Consulted: [[genai-connected-life-assistant]], [[genai-concept-research-prompt]], [[generative-ai-2026-2027]], [[llm-wikis-and-context-engineering]], [[llm-wiki-context-engineering-research-2026-10-summary]], [[laptop-gpu-tdr-2026-10]], [[00-meta/open-questions]], conventions, vocabulary and skill manifest.
- This report proposes changes; the original PDF remains unchanged.
- Next evidence owed: teacher acceptance of scope; exact resolved package/GPU build; live connector smoke results; consent expiry/field coverage; model latency/VRAM; trained-model export; final labelled fixtures and held-out evaluation.

## Final proposal feasibility - 2026-10-16

**I - current artifact:** inspected all three pages of Rodrigo's Downloads PDF; SHA-256 matches `output/proposals/Personal_Assistant_Agent_Proposal_Final.pdf`. The final proposal and the newly available [[personal-assistant-agent-development-plan]] take precedence over earlier proposal versions for user intent. **I - Rodrigo's clarification:** AI tools are permitted for every part of the project, including implementation, datasets, testing, report and presentation. Earlier academic permission questions are superseded; project acceptance and external service access remain separate unknowns.

**R - verdict:** proceed with proactive task pickup, temporal context, validated learned procedures and independent outcome checks. Keep the flagship WhatsApp conversation -> travel task -> calendar/preferences -> flight research example. A dependable assistant across every source, arbitrary booking sites and continuous personal training exceeds a credible required scope without measured capacity and early integration success. The complete [research report](../../output/research/personal-assistant-feasibility-2026-10-16.md) captures sources, integration gates, effort arithmetic and evaluation details. No accounts, inference, training or prototype execution were tested in this review.

### Fresh evidence and implications

- **V-D / [ext, 2026]:** [Ollama's current 4B artifact](https://ollama.com/library/qwen3.5:4b) is about 4.0 GB and exposes vision/tools. Download size is not runtime VRAM. [Ollama](https://docs.ollama.com/faq) documents context/concurrency memory effects; [Pydantic AI](https://pydantic.dev/docs/ai/models/ollama/) documents local structured output. **R:** one model/request, initially 4k-8k context, measured representative workloads and GPU stability. The existing [[laptop-gpu-tdr-2026-10]] history makes stability an unresolved gate, not a fresh diagnosis.
- **V-D / [ext, 2026]:** [Unsloth's model-specific Qwen3.5 guide](https://unsloth.ai/docs/models/qwen3.5/fine-tune) lists 10 GB for 4B BF16 LoRA and advises against four-bit QLoRA for this family. Other recipes differ, so do not call it unsupported or universally impossible. **R:** use a bounded smaller/text-only extractor experiment, with [Qwen3 quantized training](https://unsloth.ai/docs/models/tutorials/qwen3-how-to-run-and-fine-tune) as a plausible alternative, and verify train/export/reload rather than promising the same main-model fine-tune on 8 GB.
- **V-D / [ext, 2026]:** [Enable Banking own-account restricted production](https://enablebanking.com/docs/api/linked-accounts) plus its [free personal/evaluation usage statement](https://enablebanking.com/blog/2026/01/15/enable-banking-changelog-december-2025) supports a personal prototype route. [FAQ](https://enablebanking.com/docs/faq/) limits are bank-specific; common four-per-day background limits and generic consent durations are not verified Revolut values. **U:** exact account support, fields, latency and consent. A booked matching transfer supports observed payment, not invoice authenticity or merchant allocation.
- **V-D / [ext, 2026]:** [Baileys](https://github.com/WhiskeySockets/Baileys) supports the linked-device mechanism while disclaiming WhatsApp authorization; its evidence does not verify Neonize's exact APIs. The official [business API](https://www.postman.com/meta/whatsapp-business-platform/documentation/wlk6lh4/whatsapp-cloud-api) does not establish ordinary personal-chat monitoring. Accessible [consumer terms](https://www.whatsapp.com/legal/terms-of-service-eea) constrain unauthorized automation. Current Business AI terms were partly access-blocked; neither blanket permission nor a blanket AI ban was established. **R:** first-week selected-chat/owner/reply/restart/backfill probe; retain a local control fallback, clearly labelled if used.
- **V-D / [ext, 2026]:** [Google OAuth](https://developers.google.com/identity/protocols/oauth2) Testing refresh tokens expire after seven days for the relevant scopes. [Gmail](https://developers.google.com/workspace/gmail/api/guides/sync) and [Calendar](https://developers.google.com/workspace/calendar/api/guides/sync) document stale-cursor recovery. **R:** polling first, re-consent planning, deduplication and visible freshness. Leho and flight searches need repeated real-site probes. [Duffel test mode](https://duffel.com/docs/api/overview/test-mode/duffel-airways) has unrealistic schedules/prices; it is not live fare evidence.
- **V-P / [ext, 2026]:** [SkillsBench v4](https://arxiv.org/html/2602.12670v4) reports curated-skill aggregate success 33.9% -> 50.5%, while separate self-generated conditions underperform no-skills by 8.1-11.5 percentage points. These are different larger-model/harness settings, not predictions for this laptop. **R:** learn candidate procedures from independently verified traces, then test unseen cases and regressions before activation. [Hermes mechanisms](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills) establish implementability, not improvement.
- **V-P / [ext, 2026]:** [LongMemEval](https://arxiv.org/html/2410.10813v2) separates temporal/update/abstention problems; [pi-Bench](https://arxiv.org/html/2605.14678v3) separates proactive detection from completion. [OSWorld 2.0](https://osworld-v2.xlang.ai/) supports caution on long workflows but cannot predict short Leho-task accuracy. **R:** structured temporal facts plus compact retrieval, timely-detection precision/recall, negative cases, independent state/receipt checks and bounded browser steps.

### Corrections to promises and delivery assumptions

**R:** describe inference and primary memory as local, while authorized provider requests and assistant messages leave the device. Monitoring operates while the host is awake/connected, with catch-up after downtime. [Workspace policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy) still makes source-specific retention/training permissions relevant [ext, 2026]. Apply the PDF's approval rule to calendar writes in its meeting example. Do not infer exact Christmas travel dates from the season alone; the development plan's 18-27 December window must be fixture data or explicitly confirmed.

**R - AI-assisted workload, not measured productivity:** 51 days remain from 16 October to 6 December. The prior 140 combined hours assumes two people x seven weeks x ten hours. An illustrative full bounded-scope estimate is 169-252 hours before 20% contingency, about 200-300 total; AI assistance is assumed and no fixed speed multiplier is claimed. At 140 hours, protect one deep flagship workflow, two smaller follow-through examples and evaluation. Around 15 hours/student/week provides roughly 210 hours, subject to actual availability. This assessment does not override Rodrigo's confirmed harder-core-AI ownership.

**R - gates:** by 26 October classify every connector working/limited/blocked and prove local inference plus a tiny full-cycle tuning probe; by 9 November integrate the flagship and one candidate skill replay; by 17 November demonstrate actual state and an early comparison; by 29 November finish frozen held-out runs; reserve the final week for report/demo. A replay preserves a demonstration but is not proof of a live integration.

**R - retain the 2x2 primary comparison:** baseline hybrid retrieval/fixed procedures; temporal retrieval; validated learned procedures; both. Keep safety/task-state infrastructure matched. Forty held-out episodes x four conditions x three repeats = 480 executions, with a 48-execution pilot. Use a virtual clock for chronological replay, include no-action/ambiguous episodes and count timeouts. Repeated runs do not create 480 independent tasks. Report completion, false alerts, detection recall, current-fact accuracy, corrections, permission violations and latency; a finite zero-violation result is not a universal guarantee.

**U - still owed:** actual GPU/model results, account/site access, train/export parity, independently labelled fixtures, partner capacity and scope/fallback acceptance. Whether fine-tuning/diffusion is compulsory is a rubric question. Permission to use AI tools for all project work is settled by Rodrigo's clarification.
