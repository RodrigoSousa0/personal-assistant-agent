# Slice checklist

Tick each line before moving on; an unticked line is a reason to stop, not to skip.

## Brief

- [ ] Base commit, branch, mode, allowed paths, frozen contracts, forbidden items, check commands
- [ ] Every acceptance item is observable (typed error, rows present/absent, counts)
- [ ] Failure cases from plan 14 / 24.8 and the test-architect list are named
- [ ] Synthetic data only; no personal data or hidden gold in the brief
- [ ] Shared-contract changes already committed by the orchestrator, or none needed

## Review

- [ ] Blind, edge and acceptance layers ran; security layer when relevant
- [ ] Every `blocking`/`patch` finding fixed and re-checked
- [ ] Diff read by the orchestrator, not only the reports

## Integration

- [ ] `--no-ff` merge on `main`
- [ ] `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`, `uv run pytest`
      each exit 0 on the integrated commit (exit codes read, not piped tails)
- [ ] `-m local_model` run if the slice changes prompts, roles or model calls and Rodrigo allows GPU
- [ ] Traceability entry, ledger row and evidence updated; `main` pushed
