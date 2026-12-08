---
name: integrated-verify
description: Verify the integrated commit on main with real exit codes - lint, format, types, the offline suite and, only when Rodrigo allows GPU use, the local-model suite - and report exact counts. Use after every merge and before any claim that something is done.
---

# Integrated verification

Run from the repository root on the commit you are about to report. Read each exit code; never
infer success from a piped tail.

```bash
uv sync --locked; echo "sync=$?"
uv run ruff check .; echo "ruff=$?"
uv run ruff format --check .; echo "format=$?"
uv run pyright; echo "pyright=$?"
uv run pytest -q -p no:cacheprovider; echo "pytest=$?"
```

The offline suite takes about an hour on one core (62 minutes on a cloud machine in December
2026); run it in the background when other work can continue.

**Local model** (orchestrator only, only when Rodrigo has allowed GPU use in this session, and only
when the change touches prompts, roles, retrieval admission or model calls):

```bash
uv run john doctor --load; echo "doctor=$?"
uv run pytest -m local_model -q; echo "local=$?"
```

Stop at once if Rodrigo asks for the GPU back: stop the task and run
`ollama stop pa-qwen3.5-4b:8k`.

**Hosted CI**: after pushing, check the run for that commit (`gh run list --branch main -L 3`) and
record its ID and per-OS counts. A red hosted run blocks "done" even when local checks passed.

## Report shape

`<commit>`: ruff 0 · format 0 · pyright 0 errors · pytest N passed / M skipped / K deselected ·
local-model P passed (or "not run: <reason>") · CI run <id> (Windows N / Ubuntu N).
