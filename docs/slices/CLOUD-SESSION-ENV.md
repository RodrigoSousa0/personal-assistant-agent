# Cloud session environment (25 October 2026) — read before any slice

This orchestration session runs in a Linux cloud container that **cannot reach PyPI**: the
egress proxy denies `files.pythonhosted.org`/`pypi.org` and direct DNS fails. `uv sync --locked`
therefore cannot complete, there is no `.venv`, and **no test can run locally**. Do not try to
install packages, change indexes, use another Python or work around the network policy.

What you can run:

| Check | Command | Notes |
|---|---|---|
| Lint | `/root/.local/bin/ruff check <paths>` | ruff 0.16.9 here; CI uses the locked 0.17.1 |
| Format | `/root/.local/bin/ruff format <paths>` | run it on every file you touch |
| Syntax | `python3.12 -m py_compile <file.py>` | stdlib only; catches syntax errors |
| SQL | `python3.12 /tmp/claude-0/scripts/migcheck.py src/pa/db/migrations` | applies 001–012 to an in-memory stdlib SQLite 3.45.1 and runs a small erasure scenario; copy and extend it in your scratch dir to check your own SQL against the real schema |

`pyright` exists at `/root/.local/bin/pyright` but has no third-party packages, so its import
errors are expected; do not "fix" them. Reason about types carefully instead.

**The verification gate is hosted CI** (Windows and Ubuntu: ruff, format, pyright, full pytest,
pre-commit hygiene) on the orchestrator's pull request. The orchestrator merges your branch and
pushes; CI results come back to you as send-back findings. Because you cannot run tests:

- Write each test so it would fail against the pre-change code (say which line would fail).
- Read the existing tests next to your module and copy their fixtures and helpers exactly;
  do not guess at helper signatures — open the file.
- Prefer small, explicit code over clever code. Every `import` must exist in the locked
  versions (Python 3.12, pydantic 2, Pydantic AI 2.59); check by reading existing imports.
- Tests must be hermetic on Windows and Ubuntu: `tmp_path`, no host SQLite features beyond
  JSON1/FTS5 already used, no time-zone database assumptions beyond `tzdata`, `pathlib` only.
- Never call a real model: `TestModel`/`FunctionModel` only; never `-m local_model`.

Commit on your worktree branch with `<task-id>: <imperative summary>`, Rodrigo's identity is
already configured in the repository. No AI co-author or attribution lines, never
`--no-verify`, never push. Report the exact commands you ran and their real output.
