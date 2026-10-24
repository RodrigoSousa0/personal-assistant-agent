---
type: project-audit
description: "Pinned Hermes/Odysseus source reuse: copied mechanisms, compact-core decisions, R1 code/provenance, test evidence and remaining memory/skill integration work."
area: [ai-and-ml, programming-and-software-engineering]
status: complete
status_detail: scoped-source-review-and-r1-adaptations-verified
tags: [llm, architecture, evaluation]
keywords: [hermes-agent, odysseus, source-reuse, progressive-skills, context-budget]
projects: ["[[genai-connected-life-assistant]]"]
courses: ["[[generative-ai-2026-2027]]"]
related: ["[[personal-assistant-agent-development-plan]]", "[[genai-connected-life-assistant-architecture]]", "[[personal-assistant-hermes-source-review-2026-10-16]]"]
created: 2026-10-23
last_verified: 2026-10-23
updated: 2026-10-23
---

# Hermes and Odysseus: reviewed source and actual reuse

**User instruction:** review both source repositories and copy what simplifies this project. After the license explanation, Rodrigo explicitly authorized Odysseus copying and said this project will not be distributed. This supersedes his brief earlier preference for Odysseus patterns only. Preserve upstream licenses and provenance with copied/adapted portions.

**Verified result:** R1 is integrated into the application's `main` at `545bde8fcbbe3b90484494e94a9ab8f9ae9bab9d`. It adapts Hermes skill-context mechanisms and Odysseus reserve/window arithmetic, retaining the existing compact application and canonical stores. Final checks on that main commit: **642 offline tests passed, one platform skip, four local-model tests deselected,84.00 seconds**; lint/format/type checks passed. Independent patch review found no remaining material issues. No complete upstream harness, provider or model benchmark was run.

## Exact source snapshots and inspection scope

| Upstream | Snapshot | Actual inspection |
|---|---|---|
| [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/tree/bf0203a794a07aac3ff764972ab9087baa4e4f4e) | `bf0203a794a07aac3ff764972ab9087baa4e4f4e`, commit 22 Oct 19:24:27−07:00 | Memory stores/recall, skills metadata/loader/dedup, context guard/engine and representative tests; MIT license |
| [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus/tree/01566b158e627748f70ac402571f2f78241fb6f9) | `01566b158e627748f70ac402571f2f78241fb6f9`, default `dev`, commit 22 Oct 17:08:05+01:00 | Context/generation budgets, compaction, actual agent-loop callers, memory/skill seams, representative tests and provenance/license; AGPL-3.0-or-later per README |

**Evidence class S / [ext, 2026]:** actual pinned code and selected tests were read. Upstream instructions/installers were treated as source data; neither app was launched. This is scoped reuse analysis, not a whole-repository security audit. The earlier [[personal-assistant-hermes-source-review-2026-10-16]] remains evidence for its older snapshot; current facts below use the new pins.

## Code actually adapted

| Mechanism / source evidence | Local application code | Deliberate adaptations and proof |
|---|---|---|
| Hermes compact skill description ([`skill_utils.py:839–856`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/agent/skill_utils.py#L839-L856)) and repeat-content digest ([`skills_tool_dedup.py:28–57`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/tools/skills_tool_dedup.py#L28-L57)) | `src/pa/skills/context.py` | Metadata-first index and selected full body; immutable owner/digest pins; max 32 assets/32 KiB per body; no global task cache. Caller acknowledges only a body actually admitted to the prompt. Context ID/generation rejects cross-instance/stale acknowledgements; prune/rebuild reset returns full content again |
| Odysseus input-plus-response reserve arithmetic ([`context_budget.py:75–106`](https://github.com/odysseus-dev/odysseus/blob/01566b158e627748f70ac402571f2f78241fb6f9/src/context_budget.py#L75-L106)) | `src/pa/agents/context_budget.py`; used by `ingest/triage.py` and `triage_job.py` | One explicit frozen profile: 8192 total = 6144 input + 1024 output + 1024 safety. Strict integer validation, no unknown-window/auto-budget inference; full output reservation must fit. Admission and generation share the profile; existing conservative UTF-8 estimate/repair rendering remain |

Application evidence and full license texts: `docs/upstream-reuse.md`, `docs/upstream-provenance.toml`, `THIRD_PARTY_NOTICES.md`, `licenses/Hermes-MIT.txt`, `licenses/Odysseus-AGPL-3.0.txt`. The TOML records exact Git commits, canonical source-blob hashes, final adaptation hashes and license hashes. Public hashes carry explicit non-secret annotations; no secret baseline/check was weakened. Source code is adapted, not a claim of verbatim full-module imports.

## Architecture decisions grounded in the review

1. **Keep the compact shared core.** Reuse mechanisms behind owned services rather than adding another agent runtime, source database or approval path. Existing source/window/obligation/episode-budget contracts remain authoritative. This avoids rewriting working foundation behavior while giving later packages reusable building blocks.
2. **One context admission policy.** Count the complete rendered request, including system text, tools/schemas, repairs and any selected skill body. Profile arithmetic alone is not tokenization accuracy or proof of model capacity. No context expansion occurs because an upstream/provider default advertises a larger window.
3. **Progressive skills are pure reads.** A trusted future registry supplies owner-checked active-version pins; index metadata precedes selected body. The primitive performs no file scan, installer call, activation, tool registration or model invocation. Prompt admission and reset lifecycle belong to the context builder; candidate quality/promotion remains D7's independent gate.
4. **Reuse before writing new infrastructure.** Every D4/D5/D7 implementation brief first names its inspected source candidate, dependency/license cost, exact retained mechanism and fit with existing shared contracts. Copy/adapt when the resulting component is smaller and compatible; retain original domain code where upstream semantics do not cover it. Do not claim saved hours without calibration.

## What the source says not to transplant

- **Hermes full tool runtime:** [`model_metadata.py:274`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/agent/model_metadata.py#L274) retains `MINIMUM_CONTEXT_LENGTH = 64_000`; [`conversation_loop.py:422–449`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/agent/conversation_loop.py#L422-L449) guards detected tool-enabled Ollama use below it. Removing that guard does not validate the complete harness at 8k. [ext, 2026]
- **Hermes complete skill loader:** [`skills_tool.py:651–674`](https://github.com/NousResearch/hermes-agent/blob/bf0203a794a07aac3ff764972ab9087baa4e4f4e/tools/skills_tool.py#L651-L674) can ensure declared packages during preprocessing. The scanner follows links and collects broadly; the YAML parser has permissive error fallback. Those behaviors were not copied into the pure pinned-content loader. [ext, 2026]
- **Odysseus budget defaults:** auto 85%/default sentinel behavior is not this project's measured policy. Its actual small-window caller applies an additional 40% cap and reserve ([`agent_loop.py:23964–23977`](https://github.com/odysseus-dev/odysseus/blob/01566b158e627748f70ac402571f2f78241fb6f9/src/agent_loop.py#L23964-L23977)); this is upstream policy, not evidence to change our byte-conservative 6144 cap. [ext, 2026]
- **Odysseus whole loop:** optional `max_rounds=None` removes the finite round cap while other progress/resource/cancel guards remain ([`agent_loop.py:25731–25745`](https://github.com/odysseus-dev/odysseus/blob/01566b158e627748f70ac402571f2f78241fb6f9/src/agent_loop.py#L25731-L25745)). Its UI/provider/domain heuristics and model-backed compaction are not imported. Our cumulative eight-call/120-second and one-GPU contracts remain. [ext, 2026]
- **Memory and lifecycle stores:** generic file-backed profiles, session recall and usage counters do not replace bitemporal facts, owner filtering, obligation closure, exact approval/outbox semantics or independently validated learning. Hermes bounded snapshots/original-evidence recall and Odysseus separated budget components remain implementation references, not passed features.

## Evidence limits and next work

R1's skill component is a **tested loading primitive**, not a currently model-visible tool or active learned-skill registry. It does not establish candidate quality, activation/rollback, context usefulness or reduced model calls. D7.1 still needs active-registry/run-snapshot integration; D5's caller must wire full-request admission and reset after every context rebuild/prune. A rejected/over-budget body must never be acknowledged as visible.

Current execution remains Rodrigo-only. Next core work is D4.2 identity/temporal facts and remaining context/corrections/bounded repair, then his dependent D5/D7/D10 slices. Do not rebuild the credited D4.1/D4.6 Christmas regression fixture or start Andrei's remaining source/effects/gold/experiment work.

Remaining live/storage/provider/model and teacher-scope gates remain open. No new dependency, lockfile, schema, provider integration, private data or hidden gold was introduced. No measured productivity/learning improvement or whole-project readiness PASS follows from source reuse.
