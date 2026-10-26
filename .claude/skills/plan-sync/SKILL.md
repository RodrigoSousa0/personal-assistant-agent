---
name: plan-sync
description: Bring a plan change from Rodrigo's BigBrain vault (or his uncommitted docs/plan edits) into the repository bundle safely - impact review, manifest checksums, traceability map, decision records - without overwriting his work. Use when Rodrigo says the plan changed or when docs/plan has uncommitted edits you need to build on.
---

# Plan sync

The vault (`C:\Users\rodri\source\BigBrain`, read-only for coding agents) is the design
authority. `docs/plan/` is a synchronized snapshot with checksums in `docs/plan/manifest.toml`.

1. **See what changed.**
   - Run `git status --short docs/plan` and `git diff --stat -- docs/plan`.
   - Uncommitted edits are Rodrigo's: never stage, revert or reformat them unless he asks.
2. **Check the snapshot.** Run `uv run python scripts/verify_plan_snapshot.py`. A checksum
   mismatch means the bundle and manifest are out of step. Report it; do not "fix" it by editing
   checksums alone.
3. **Review the impact.**
   - Spawn `plan-reviewer` on the diff (`git diff -- docs/plan`, or the named sections).
   - Its impact table says which tasks, modules and tests change.
4. **Decide.**
   - Conflicts with `AGENTS.md` or earlier ADs go to Rodrigo, with both sources quoted.
   - Adopted changes that alter code get a record in `docs/decisions/`.
5. **Update the trace.**
   - Add, rename or retire tasks in `docs/delivery/traceability.toml`.
   - `tests/unit/test_traceability.py` must pass against the backlog that will be committed.
     Compare the task IDs in `git show HEAD:docs/plan/implementation-backlog.md` with the working
     copy.
6. **Commit, only when Rodrigo asks.** The plan files and the manifest are committed together,
   in one commit with a message like `D11: synchronize plan bundle (<sections>)`.
7. **Turn the change into slices.** Use the `slice-cycle` skill. Briefs cite the new plan
   sections.
