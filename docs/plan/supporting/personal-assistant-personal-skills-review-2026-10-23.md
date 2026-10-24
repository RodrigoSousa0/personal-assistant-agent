---
type: project-audit
description: "Deeper pinned Hermes/Odysseus skill-learning review: automatic triggers/use, user tailoring, useful reuse, pitfalls and revised D7 acceptance."
area: [ai-and-ml, programming-and-software-engineering]
status: complete
tags: [llm, architecture, python]
keywords: [personal-skills, hermes, odysseus, background-learning, automatic-selection, personalization]
projects: ["[[genai-connected-life-assistant]]"]
related: ["[[personal-assistant-upstream-reuse-2026-10-23]]", "[[assistant-context-memory-and-skills-research-2026-10-summary]]", "[[personal-assistant-agent-development-plan]]"]
created: 2026-10-23
last_verified: 2026-10-23
updated: 2026-10-23
---

# Personal skills: deeper Hermes/Odysseus source review

**User requirement:** every active skill is tailor-made for its user; the assistant creates/adapts and uses matching procedures without a save/use command. Shared generic code/templates can supply technique, but a renamed or merely owner-tagged generic skill is insufficient. This applies to authored controls, imported procedures, fallbacks and learned skills.

**Inspection status:** completed scoped source/caller/test review, not a runtime milestone. Hermes pin `bf0203a794a07aac3ff764972ab9087baa4e4f4e` (MIT); Odysseus pin `01566b158e627748f70ac402571f2f78241fb6f9` (AGPL-3.0-or-later). User permission for selective copying from both remains. No additional application source was copied, no harness/model/installer or upstream test suite run, and no skill quality/development saving measured. Existing R1 remains the actual integrated reuse credit. [ext, 2026]

Detailed source permalinks/call chains and test observations:

- [Hermes personal-skills review](../../../_bmad-output/planning-artifacts/research/hermes-personal-skills-source-review-2026-10-23.md).
- [Odysseus personal-skills review](../../../_bmad-output/planning-artifacts/research/odysseus-personal-skills-source-review-2026-10-23.md).

## What Hermes actually provides

| Mechanism | Pinned source / result |
|---|---|
| Automatic learning trigger | `agent_init.py:1386–1391` defaults creation nudge to10 loop iterations. `turn_iteration_prep.py:166–167` increments; `turn_finalizer.py:763–793` checks threshold and requests review after an uninterrupted final response when skill management is available. No user save request is necessary. |
| Background generation/adaptation | `background_review.py:448–516` explicitly embeds user workflow/style/format corrections into the relevant skill. Prefer updating an existing task-class procedure over creating a one-session duplicate. Settings and finite/safe-worker gates can suppress review. |
| Automatic use | `prompt_builder.py:1362–1387` instructs normal task handling to load relevant skills, including familiar tasks, because they encode the user's preferred approach. Model compliance and usefulness remain unverified here. |
| Review queue and provenance | `review_idle_queue.py` coalesces reviews, keeps original enqueue age and waits for quiet on eligible managed-local runs. `skill_provenance.py` separates origin and attendedness. These are useful patterns, not our durable state/owner authority. |
| Safe adaptation details | Fresh-read-before-write guard, exact run identity/cancellation and topical lesson deduplication. Content patching differs from deletion protection; do not infer that a pin prevents every edit. |

Hermes therefore has the requested **personal learning and automatic selection mechanism**, but it also supports generic bundled/imported skills. Its active prompt urges updates; it does not independently prove that an update is correct or tailored. The project must make personalization and validation explicit. [ext, 2026]

## What Odysseus adds

| Mechanism | Pinned source / result |
|---|---|
| Automatic extraction | `routes/chat_routes.py:4897–4914` and `chat_helpers.py:1772–1818`: default auto_skills, with explicit agent-mode/complexity/privacy gates. Actual caller threshold differs from the extractor's simpler opening description. |
| Candidate before publication | `skill_extractor.py:126–290` saves a learned draft; `task_scheduler.py:260–276,2660–2696` seeds an active daily Skills Audit; `builtin_actions.py:2217–2294` adds owner/model/quiet-window checks. Schedule presence does not prove a run succeeded. |
| Matched audit and publication | `services/skills/audit_workflow.py`, `agent_runner.py` and `publication.py` separate functional behavior, baseline utility and publication. Skill/no-skill arms suppress other skill injection. Independent source/gold/reset requirements remain ours. |
| Unprompted execution context | `agent_loop.py:14927–15076` selects owner-visible matching procedures, injects when/steps/pitfalls/verification, and directs use without announcing or rereading. It primarily selects from the last user request; our proactive trigger must use obligation/event context too. |
| Bounded maintenance/ranking | `skill_lifecycle.py` selects oldest retry-eligible candidates; `skill_index.py` provides content/config-hash caching and ready-only semantic ranking with lexical fallback. Keep ranking under the existing embedding gate. |

Odysseus isolates ordinary skill ownership but retains shared ownerless builtins; that alone does not meet all-personal skills. Its extractor seeks reusable computer procedures, not guaranteed personalized routines. Teacher-generated skills also require interactive approval at this pin, despite broader comments elsewhere. [ext, 2026]

## Build-versus-reuse decisions

| Useful mechanism | Project action / adaptation |
|---|---|
| Hermes correction-to-lesson prompts and task-class updates | Adapt the distinction between enduring user instructions, successful method and transient incident. Generate typed inactive personal candidates; permit a no-change result. Do not copy prompts that pressure a write on every review. |
| Hermes exact-read guard | Read immutable current version and require expected parent hash; write a new candidate/version. Do not overwrite the active procedure in place. |
| Hermes coalesced idle work and cancellation identity | Use existing durable worker/model queue, preserve every unprocessed lesson ID and checkpoint, and compare generation at publication. Do not copy best-effort daemon persistence, forced aged-out GPU competition or broad parent tool schemas. |
| Odysseus bounded retry selector | A small possible future source adaptation. Keep trusted owner/version jobs, validate timestamps and permit a zero-work budget; upstream `max(1, limit)` is unsuitable when no review is allowed. Recheck successful skills when dependencies change; upstream skips pass/skipped candidates indefinitely. |
| Odysseus owner-local dedup and trigger narrowing | Use as candidate discovery hints; compare applicability and user-specific behavior. Do not merge opposite preferences or equate a duplicate/surfaced body with verified use. |
| Odysseus same-task audit arms | Reuse the experimental structure with independent owner-specific fixtures, clean states, frozen source/body hashes and deterministic outcome checks. Model-generated self-tests/confidence are not the independent validator. |
| Ready-only semantic ranking | Optional after development evidence. Avoid a cold extra model load; filter owner/retention/capabilities first, and use lexical/public-precondition fallback. |

**Two concrete upstream gaps to avoid:** Odysseus passes session_id into skill creation but the inspected add_skill/Skill construction does not persist that lineage; record our exact trace/feedback references. Both simple usage counts and self-confidence are weaker than separately logged selection, admission, execution and independent outcome. These are scoped observations, not general security verdicts. [ext, 2026]

No additional helper is copied merely to accumulate reused code. Most mechanisms depend on upstream files/routes/provider state, while our queue/CAS/registry already have owned contracts. Copy the bounded selector or small pure logic during its actual slice only if that reduces implementation, with existing license/provenance requirements.

## Revised personal learning loop

**Verified experience or authenticated correction → trusted finite learning event → coalesced bounded idle review → owner-tailored inactive candidate → independent checks → policy-controlled activation → automatic later selection/use → verified feedback or rollback.**

Every active manifest records personalization goal/rationale, relevant preferences and their revisions, public preconditions, retained owner-specific evidence/trace IDs, immutable body/resources, required existing capabilities/risk and exact validation report. Changing task facts are parameters retrieved at use time. A generic imported template stays inactive until adapted; mandatory safety/tool code stays shared infrastructure, outside the procedure catalog.

The model cannot create an arbitrary recurring automation, grant capabilities, activate itself or bypass effects approval. Trusted services derive bounded learning work from validated events using existing jobs. A standing learning policy may activate validated **non-effect** versions without a new prompt; action-bearing activation retains explicit consent. Normal use of a compatible active version needs no save/load confirmation. Personal data admission/storage/erasure gates still apply.

## Implementation and study changes

Plan3.6, FR-23/25, AD-21 and the D7 task card now require:

1. Creation/adaptation after verified work and authentic user correction, including proactive episodes with no latest human request.
2. Observable behavioral tailoring, tested with synthetic users whose evidenced preferences produce different appropriate decisions/output. Owner tags alone fail.
3. Automatic catalog selection and exact R1 load/admission/reset during a later ordinary trigger.
4. No-churn/no-lesson, cross-user, malicious feedback, rejected candidate, changed preference/tool, duplicate/restart, preemption and in-flight erasure cases.
5. Independent validation and exact activation/report hashes; active version rollback and owner inspect/disable remain.

Study **one procedure family**, with separate personal learned versions and personalized authored controls for the two synthetic personas. Use six of the existing12 promotion cases per persona, each run once with its own authored/learned pair: still24 initial promotion executions. No cross-owner trace derivation. Freeze owner-specific catalog/body/report hashes. A missing qualifying version is unready evidence, not permission to borrow the other persona's procedure.

The same two conceptual users persist across separate counterfactual task-history worlds. Keep stable trusted user identity but fresh isolated per-case DB/runtime state and world-namespaced source/contact/resource IDs. Only preregistered frozen personal profile/preference and condition-permitted procedure/report/lineage-hash priors cross splits; no development trace bodies, worked examples, task facts or receipts. C0 still denies profile/skills. Plan15.1 explicitly supersedes the earlier different-person-across-splits rule: this tests held-out tasks for the same users, not new-user transfer. Independent review caught and resolved this necessary distinction.

Learning writes and activation are disabled/fenced during promotion, pilot and final runs; drain or generation-fence pre-existing jobs before freeze. Runtime selection of frozen personal versions remains automatic. Existing40 final cases/200 executions and temporal/procedure contrasts remain. Additional generation/review effort is unrecalibrated; no skill library breadth or second platform is authorized by this replan. Current Rodrigo-only implementation and independent Andrei-owned validation/effect dependencies remain.

**Remaining:** implement the automatic event/worker/generator/catalog path, personal registry constraints, policy activation, independent validation and the acceptance checks. This source review does not complete them.
