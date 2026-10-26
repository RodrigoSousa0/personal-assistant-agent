---
name: correct-course
description: Handle a significant mid-stream change - a failed gate, a measured result that contradicts the plan, a new owner requirement or a blocked dependency - by analysing impact, proposing options with a recommendation and recording the decision before work continues. Use when a slice cannot meet its brief as written or Rodrigo changes direction.
---

# Correct course

This is adapted from BMAD's correct-course workflow, for one orchestrator plus subagents.

1. **State the trigger** in one paragraph: what happened, the evidence (commit, test, probe) and
   which brief or plan section it breaks.
2. **Analyse the impact.**
   - Spawn `plan-reviewer` with the trigger and the affected tasks.
   - List what must change: briefs, code, tests, plan text, ledger.
   - List what is unaffected.
3. **Lay out options.** Use two or three, for example:
   - adjust the slice;
   - change the plan;
   - defer behind a gate;
   - drop the scope.

   For each, give the cost, the risk, and what it does to the 17 November defence and the
   6 December delivery. Recommend one.
4. **Decide.**
   - Changes to scope, gates, the experiment, owner-facing behaviour, new dependencies or
     action policy go to Rodrigo. Ask with the options and wait.
   - Changes within one slice's brief are the orchestrator's to make.
5. **Record.**
   - Write a decision record (`docs/decisions/AD-NN-*.md`) when the plan or an invariant changes.
   - Update the brief, `docs/delivery/traceability.toml` and the ledger.
   - Add a line to `docs/agents/lessons.md` when it could recur.
6. **Resume** with the `slice-cycle` skill.
