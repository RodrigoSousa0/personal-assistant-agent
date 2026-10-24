---
type: project-audit
description: "Pinned Hermes source inspection for Personal Assistant planning: memory, skills, context limits, monitoring, approvals, delivery, adoption choices and runtime caveats."
area: [ai-and-ml, programming-and-software-engineering]
status: complete
status_detail: source-review-complete-runtime-unverified
tags: [llm, architecture, evaluation]
keywords: [hermes-agent, source-review, procedural-memory, delivery-queue, temporal-memory]
projects: ["[[genai-connected-life-assistant]]"]
courses: ["[[generative-ai-2026-2027]]"]
related: ["[[personal-assistant-agent-development-plan]]", "[[genai-connected-life-assistant-architecture]]"]
created: 2026-10-16
last_verified: 2026-10-16
updated: 2026-10-23
---

# Hermes source review for the Personal Assistant Agent

**Historical snapshot; current follow-up 23 October:** [[personal-assistant-upstream-reuse-2026-10-23]] inspects newer Hermes/Odysseus pins and records actual source adaptations integrated as R1. This note retains what was inspected on 16 October; its proposal-only status does not describe the later code. Its `last_verified` remains the original source-review date.

**Recommendation:** retain the small Pydantic AI application and borrow selected Hermes mechanisms. The inspected implementation provides practical patterns, but not this project's temporal obligation semantics, independent completion verifier or measured learning quality. All adaptations below are proposals; no Hermes code/tests or assistant prototype were executed.

## Snapshot and method

- Repository: [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent), inspected commit [e6899c8090da3bd48c829893e4103ce989d3482d](https://github.com/NousResearch/hermes-agent/tree/e6899c8090da3bd48c829893e4103ce989d3482d), commit time 16 October 2026, 06:35:32 -07:00.
- Retrieved pinned files through GitHub tools; a sparse local research checkout confirmed the same HEAD and key line positions. Its purpose was reading source, not installing dependencies or running the agent. Repository prompts/instructions were treated as research data.
- Read memory stores/tools, session recall, skill manager/loader/ledger/guards/usage, conversation/context code, cron monitors/delivery queue, gateway heartbeat/delivery and selected tests. This is a scoped implementation study, not a security audit of the whole repository.
- **S / [ext, 2026]:** the code/selected tests establish the mechanisms described. They do not establish local-model performance, account behavior, successful learning or universal delivery guarantees.
- Full evidence and proposed acceptance scenarios: [memory/skills research](../../../_bmad-output/planning-artifacts/research/hermes-memory-skills-2026-10-16.md), [runtime research](../../../_bmad-output/planning-artifacts/research/hermes-runtime-2026-10-16.md). The [stack contracts](../../../_bmad-output/planning-artifacts/research/personal-assistant-stack-contracts-2026-10-16.md) and [delivery/evaluation research](../../../_bmad-output/planning-artifacts/research/personal-assistant-delivery-evaluation-2026-10-16.md) ground the integration plan.

## Actual mechanisms and adaptations

| Inspected mechanism | Pinned evidence | Adaptation for this project |
|---|---|---|
| Small global memory | [MemoryStore defaults,175–193](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool_store.py#L175-L193) | Separate compact confirmed profile from evidence/temporal facts/obligations and procedural skills; do not put every task in every prompt. |
| Frozen profile snapshot | [load_from_disk,221–253](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool_store.py#L221-L253), [prompt snapshot,618–621](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool_store.py#L618-L621) | Freeze one bounded run's profile; current source/task revisions remain checked before dispatch. A correction updates canonical state rather than waiting indefinitely for a new session. |
| Bounded repair | [consolidation failure,180–219](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool_store.py#L180-L219) | Bound schema/memory repair inside a total model-call/time cap and return terminal typed failures. |
| Atomic related edits | [apply_batch,539–616](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool_store.py#L539-L616) | Apply fact supersession, affected obligation changes and stale-proposal invalidation atomically with expected revisions. No database transaction spans network/model work. |
| Approval binds reviewed object | [entry pinning,64–81](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool.py#L64-L81), [stale write refusal,353–370](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool.py#L353-L370) | Owner/channel/payload/revision/expiry/nonce bind the exact action. A changed recipient, price or task version requires a fresh preview. |
| Original evidence recall | [session recall contract,1–8](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/session_search_tool.py#L1-L8), [hydration,330–351](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/session_search_tool.py#L330-L351) | Discover compact evidence, then fetch original anchored windows; apply owner/time/retention filters and total token budget on every route. |
| Progressive skill loading | [skills tool](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skills_tool.py) | Metadata first, one relevant immutable active body second; verify manifest/hash and make loading a pure read. |
| Mutation and usage records | [skill ledger](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skill_ledger.py), [usage,493–519](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skill_usage.py#L493-L519) | Record loaded, proposed, verified, activated and rolled-back separately. Success comes from independent outcomes, not reuse counters. |
| Deterministic monitor change gate | [cron scheduler,1577–1612](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/cron/scheduler.py#L1577-L1612) | Hash/revision checks reject unchanged observations before any LLM call; persistent due jobs replace expensive repeated life-archive analysis. |
| Coalesced heartbeats | [heartbeat acceptance,47–78](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/gateway/run_heartbeat_acceptance.py#L47-L78) | One pending check per owner/occurrence; stable dedupe IDs, no model run for unchanged state. |
| Durable dispatch ownership | [cron delivery,165–325](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/cron/delivery_queue.py#L165-L325) | Atomic intent/claim and unknown-after-crash state; explicit reconciliation before repeated consequential effects. |
| Distinct chat-delivery retry rules | [gateway delivery,368–445](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/gateway/delivery_ledger.py#L368-L445) | Do not assume a single exactly-once policy covers every Hermes path. Application action policy must explicitly classify safe retry and uncertainty. |

## Why a small core is the preferred recommendation

**S / [ext, 2026]:** [model_metadata.py,273](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/agent/model_metadata.py#L273) sets a 64,000-token minimum; [conversation_loop.py,422–449](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/agent/conversation_loop.py#L422-L449) refuses tool use below it for the detected Ollama runtime and suggests 65,536. The project's proposed 4k-8k compact context is therefore not a drop-in Hermes configuration at this snapshot.

That guard expresses the Hermes harness's working assumptions, not a proven minimum for every assistant. A narrow tool inventory and deterministic context builder can be tested independently. There is no basis to promise either that 8k is enough for this project or that 64k fits the actual laptop.

| Option | Benefit | Cost/limit | Recommendation |
|---|---|---|---|
| Embed Hermes agent | Existing sessions/tools/gateway/cron | Context guard, broad dependencies, policy/runtime assumptions and limited original control | Do not make this the base plan |
| Maintain a Hermes fork | Can alter guards/add domain modules | Upstream churn, broad testing/defence burden, patched assumptions need their own evidence | Reconsider only after a small measured spike proves a major saving |
| Small Pydantic AI core with selected patterns | Fits existing stack, isolates research variables and action policy | Must implement temporal/task/receipt logic | Preferred proposed direction |

No benchmark comparison between these architectures was performed. This is a capacity/fit recommendation for two students at ten hours each weekly.

## Defaults not to inherit blindly

These observations are context-specific adaptation concerns, not a claim of a validated vulnerability or overall product insecurity.

- [Generated-skill scanning,41–64](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skill_manager_tool.py#L41-L64) is optional and scan failure permits the write. Required candidate validation in this assistant must block activation when it cannot run.
- [Memory approval integration,84–90](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/memory_tool.py#L84-L90) permits a write if optional approval infrastructure cannot import. The project's mandatory consequential-action path must fail closed instead.
- [Ledger recording,501–520](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skill_ledger.py#L501-L520) is best-effort; a [test explicitly preserves mutation on ledger failure](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tests/tools/test_skill_ledger.py#L371-L389). Our activation/action audit must commit with the authoritative state change.
- A [skill-size test,158–174](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tests/tools/test_skill_size_limits.py#L158-L174) demonstrates direct large-file loading outside manager caps. The assistant applies a global budget regardless of entry point.
- [Session scroll,531–574](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/session_search_tool.py#L531-L574) bounds message count but not all content size. A message-window limit is not a prompt budget.
- [skill_view,626–653](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/tools/skills_tool.py#L626-L653) can perform preprocessing/dependency setup. Our loader must not install packages, expand shell templates or collect credentials.
- Cron completion evidence about a final assistant transcript row is not this project's proof of a booked flight, applied calendar update or paid bill. Keep RunOutcome, ActionReceipt and ObligationStatus distinct.

## Bounded skill-learning experiment

Use flight research/presentation as the first learned procedure. A reviewed development trace demonstrates a successful baseline search. A confirmed correction such as “check return-day classes before ranking” may become a reusable procedure; “depart after 09:00” is first a scoped preference fact.

Generate a parameterized immutable candidate, retain trace IDs/parent hash, strip fixture answers/private values, and test paired baseline/candidate behavior on a separate promotion suite. Include changed date/layout, missing airport, conflict, no offers and malicious page text. Activate only with required checks, exact content/report hash, trusted owner approval for action-bearing procedures and an atomic audit record. A failed/no-benefit candidate remains inactive; rollback restores the earlier active pointer. Final evaluation uses separate frozen cases and never trains on them.

Methods are supported by [SkillsBench v4](https://arxiv.org/html/2602.12670v4), [LongMemEval](https://arxiv.org/abs/2410.10813), the distinct [LongMemEval-V2 benchmark](https://arxiv.org/abs/2605.12493), [Tau-bench](https://arxiv.org/abs/2406.12045) and [AgentDojo](https://arxiv.org/abs/2406.13352). These are evidence for design/evaluation, not this prototype's predicted score. [ext, 2026]

## Windows secrets and data protection seed

**D / [ext, 2026]:** Context7 verified Python keyring's explicit Windows Credential Manager backend and CPython's online backup mechanism. Proposed SecretStore uses [WinVaultKeyring](https://github.com/jaraco/keyring/blob/main/keyring/backends/Windows.py), get/set/delete_password, local-machine persistence and no plaintext fallback. A startup probe verifies the selected backend, not merely package installation.

Use standard SQLite/WAL inside a verified encrypted application root, including attachments, browser profile/downloads, temporary files, projections and traces. [Microsoft Device Encryption guidance](https://support.microsoft.com/en-us/windows/security/encryption/device-encryption-in-windows) includes eligible Windows Home devices; neither availability nor enabled protection was checked on this laptop. [Protection-state checks](https://learn.microsoft.com/en-us/windows/security/operating-system-security/data-protection/bitlocker/operations-guide#check-the-bitlocker-status) must establish completed encryption and active protection on the actual volumes. Unknown, suspended or incomplete state means synthetic-only mode.

Create a consistent SQLite online backup into a verified encrypted destination; test restoration and apply deletion tombstones before restored data becomes retrievable. Credentials are not exported with backups. This is an at-rest prototype control, not certification that every Google restricted-scope/security requirement is satisfied. No device settings or account credentials were changed here.

## Reuse attribution and verification state

[LICENSE,1–21](https://github.com/NousResearch/hermes-agent/blob/e6899c8090da3bd48c829893e4103ce989d3482d/LICENSE) is MIT, copyright2025 Nous Research. Copied/substantially adapted code or tests must retain the copyright and permission notice. The future repository should list upstream file, commit, adaptation and notice in THIRD_PARTY_NOTICES.md. Do not claim independently authored implementation for reused source.

Consulted the project hub, existing development plan, feasibility/gap reviews and current course constraints. This review updates planning knowledge only. Next evidence owed: resolved environment, representative local-model results, live connector probes, action/restart/erasure tests and independent evaluation outcomes.
