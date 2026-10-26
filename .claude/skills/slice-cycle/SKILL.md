---
name: slice-cycle
description: Run one implementation slice end to end in this repository - brief, test design, implement in a worktree, three-layer review, integrate with exit-code gates, record. Use when the orchestrator starts any briefed code change (a backlog task or part of one).
---

# Slice cycle

The orchestrator (main session) owns every step except implementation. Do the steps in order;
each produces the named output before the next starts. Checklist: [checklist.md](checklist.md).

## 1. Brief

- Copy `docs/slices/TEMPLATE.md` to `docs/slices/<ID>-<name>.md`. Fill in:
  - base commit (`git rev-parse HEAD`);
  - branch `slice/<id>-<name>`;
  - mode;
  - allowed paths;
  - the frozen contracts it consumes;
  - forbidden items;
  - the check commands.
- Check the task's entry in `docs/delivery/traceability.toml` and its plan sections.
- Shared contracts (`src/pa/core/`, migrations, `uv.lock`, action policy) change *before* the
  slice, in an orchestrator commit. The slice consumes them frozen.
- **Output:** a draft brief.

## 2. Test design

- When the slice touches persistence, time, owner identity, effects, retrieval or model output,
  spawn `test-architect` with the brief path.
- Fold its ranked cases into the brief's acceptance list. Move the items that need an owner gate
  to "Out of scope".
- **Output:** a final brief, committed on `main`.

## 3. Readiness (only when the plan changed since the last slice)

- Spawn `plan-reviewer` on the plan diff, the decision record or the brief.
- Resolve every conflict before implementing.

## 4. Implement

- Spawn `slice-implementer` with the brief path. It uses its own worktree.
- Independent slices run in parallel, one worktree each, with no shared paths.
- **Output:** the implementer report, appended to the brief.

## 5. Review

- Spawn three `slice-reviewer`s in parallel, with layers `blind`, `edge` and `acceptance`.
- Add `security-reviewer` when the slice touches ingestion, retrieval, prompts, browser,
  skills, connectors or actions.
- Read the diff yourself as well.
- Triage the merged findings:
  - `blocking` and `patch` go back to the implementer (SendMessage), or the orchestrator fixes
    small ones;
  - `defer` becomes a named follow-up in the brief;
  - `dismissed` keeps its reason.
- **Output:** the review section of the brief.

## 6. Integrate

- `git merge --no-ff slice/<id>-<name>` into `main`.
- On the integrated commit, run the `integrated-verify` skill. A non-zero exit code anywhere
  means revert or fix before anything else.

## 7. Record

- Update `docs/delivery/status.md` (ledger row, evidence with commit and counts) and the
  traceability entry.
- Commit `<task-id>: ...` with no attribution lines. Push `main`.
- When a finding could recur, add one line to `docs/agents/lessons.md`. This is the
  retrospective step.
