# AGENTS.md — Personal Assistant Agent

Project context for AI coding agents (Claude Code, Codex). Read it before changing code. It lists
the rules an agent would otherwise miss; the complete shared plan is checked in under
[`docs/plan/`](docs/plan/README.md) (see [Sources of truth](#sources-of-truth)). If a task brief
conflicts with this file, stop and ask the integration owner instead of choosing.

## What this is

A local, proactive personal assistant for the Howest Generative AI project (Rodrigo Eloi De Sousa
and Andrei-Rareş Dobrescu). It notices obligations in selected incoming sources, keeps temporal
facts and an obligation ledger, prepares the next step, asks before consequential actions and
verifies follow-through. Flagship: a WhatsApp chat about Christmas becomes a travel obligation,
the assistant checks calendar and preferences, finds typed flight options and notifies the owner;
the booking stays open.

## Technology stack and versions (exact versions in `uv.lock`)

- **Python 3.12 only** (`>=3.12,<3.13`), managed by uv. Target: Windows 11; CI also runs Ubuntu.
- **Pydantic AI 2.59** (`pydantic-ai-slim[anthropic,mcp,openai]`). `OllamaModel` talks to Ollama's
  OpenAI-compatible `/v1`. MCP goes through `pydantic_ai.mcp.MCPToolset` (v2). Older examples
  with `MCPServerStdio` or `FastMCPToolset` are v1 and wrong here.
- **Optional hosted model (AD-34)**: `AnthropicModel` on the `anthropic` SDK, default
  `claude-haiku-5-5`. Off unless the owner sets `PA_MODEL_PROVIDER=anthropic` and stores a key.
  The SDK is held below 2: Pydantic AI 2.59 raises `TypeError` on every request with SDK 2.
- **FastMCP 4.1** for first-party MCP servers. Record the negotiated protocol
  (`client.protocol_version`), never assume it.
- **Ollama 0.40** on loopback only. Agent model `pa-qwen3.5-4b:8k`, built from `models/Modelfile`
  (`num_ctx 8192`). One resident model, one GPU job at a time.
- **SQLite** through stdlib `sqlite3` (Windows build 3.53.1: FTS5, WAL-reset fix). `pydantic-settings`
  for `PA_*` settings; `tzdata` because Windows has no IANA time-zone database.
- Tooling: ruff (lint and format, line length 100), pyright (standard), pytest with anyio,
  pre-commit (detect-secrets, personal-data block, commit-message check).
- Before relying on a library API, check it against the installed version (`inspect.signature`
  in `uv run python`) or current docs (context7). The plan cites Pydantic AI 2.0.0 docs; 2.59 differs.

## Commands

```powershell
uv sync --locked                         # install exactly the lockfile
uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pytest
uv run john doctor --load                # environment and model gate
uv run pytest -m local_model             # real local model (integration owner only, one at a time)
uv run john probe tokens|tools|runtime|context|thinking --out docs/probes
uv run john eval validate sim/development     # evaluation commands (developer)
```

## Critical implementation rules

### Architecture boundaries

- Flow: source adapter → staged source events → deterministic dedup/change gate → tool-free
  triage/extraction → temporal facts + obligation ledger → context builder → bounded planner →
  code-owned permission gateway → adapter dispatch → receipt verifier → obligation transition.
- Shared records exist once, in `src/pa/core/` (models, clock, ids, results). Import them; never
  define a private variant. **Only the integration owner** changes core types, DB schema and
  migrations, `uv.lock` and action policy, one change at a time. Need a change? Report it.
- Connectors never decide obligations; ingest never executes tools; agents never hold secrets,
  change policy or write to providers; `actions` is the only path to an external effect; skills
  and learned workflows never add tools or capabilities or run generated code (a learned workflow
  only composes tools the owner's chat agent already has, and each step passes the same checks as
  a direct call, AD-35); the worker never re-prompts the model for unchanged input.
- Owner identity comes from trusted runtime or transport, never from a model argument or source
  text. A third party writing "approved" is source content, not approval.
- Model output is untrusted data. Code validates it and never executes it. No model-facing
  capability creates jobs or schedules, edits policy, capability specs, agent templates or code,
  or grants a capability. Within size caps and with history, the chat agent may write owner
  notes, profile lines and text-only chat skills (AD-30, amending architecture H-3). Learned
  action workflows are data run by a code-owned runner; code distils them from an executed owner
  turn, never from model-written steps (AD-35).
- Guide the model with templates (`src/pa/agents/templates/`, `SKILL.md`), not with code. Never
  route or check the owner's or the model's natural language with regexes, keyword lists or phrase
  lists; code checks structure (types, ranges, ID provenance, limits, budget). The chat agent
  answers in the owner's language; code-rendered text is language-neutral (AD-30).
- External effects: typed `ActionProposal` with a canonical payload hash → approval → atomic
  dispatch claim → receipt check. Approval is the exact one-use owner approval (action ID +
  payload hash + nonce), typed or given by the one-use button token bound to that action, payload
  hash, owner and channel (AD-30 12.2); a message from a third party is never either. The
  exception: a calendar create, move or delete asked for in an authenticated owner chat turn runs
  directly; a turn that read third-party text, or a delete of
  an event with guests, needs a one-use code-issued confirmation first (AD-30). Outcomes are
  `confirmed`, `known_not_sent` or `unknown`; `unknown` never retries automatically. Turn off
  hidden retries in model, framework, MCP and HTTP write paths. There is no payment capability.
- A finished run is not a finished obligation. Keep `RunOutcome`, `ActionReceipt` and obligation
  state separate.

### Time, money, storage, errors

- Aware UTC datetimes only (ruff `DTZ` enforces it). Keep the source zone and date-only or unknown
  values. Display in Europe/Brussels. Resolve relative text ("amanhã", "next Friday") against the
  source message's timestamp and zone, never the processing time. Test 25 Oct 2026 (03:00 → 02:00).
- Money is integer minor units plus an ISO currency, never a float.
- Hashes use canonical JSON: sorted keys, UTF-8, fixed-precision UTC RFC 3339, explicit nulls.
- SQLite: `PRAGMA foreign_keys=ON` on every connection; short transactions through one writer; no
  network, model or browser I/O inside a transaction. WAL is not encryption.
- Failures use typed categories (`invalid_input`, `ambiguous`, `stale_revision`,
  `permission_denied`, `approval_expired`, `source_unavailable`, `rate_limited`,
  `budget_exhausted`, `known_not_sent`, `unknown_after_dispatch`, `verifier_failed`), never an
  empty success.

### Local model (measured, see `docs/probes/results.md`)

- **Ollama truncates silently.** A prompt above 8,192 tokens comes back HTTP 200 with only the
  last ~4,098 tokens kept, so the start (instructions, evidence) is lost. It also accepts prompt +
  `num_predict` above the context. Count the full rendered prompt and tool schemas and reject or
  rebuild an oversized context **before** calling the model. Budget for the 8k profile: at most
  6,144 input tokens, 1,024 output, 1,024 headroom.
- Thinking is on by default in qwen3.5. With thinking on, a 1,024-token budget ran out before any
  JSON in 3 of 3 extraction runs (17 s each); off, 3 of 3 were valid in about 1 s. Set
  `ModelSettings(thinking=...)` explicitly per role; triage and extraction use `False`.
- Episode budget: at most 8 model calls and 120 s active time per episode, shared by nested roles,
  repairs and approval resumes; at most two structured-output repairs.
- Operational inference is local by default. The owner may opt in to the Claude API (AD-34):
  one admitted hosted model class behind its own final-wire guard (`api.anthropic.com` only),
  the key in the keyring, the same input cap and episode budget, retries off. There is no
  fallback in either direction: a failed call is a typed failure, never a call to the other
  provider. Evaluation, probes and `-m local_model` runs refuse the hosted provider. Tests never
  call the real API.

### Testing

- Unit tests run offline: `models.ALLOW_MODEL_REQUESTS = False`, `TestModel` or `FunctionModel`
  via `agent.override(...)`. `tests/conftest.py` blocks non-loopback network and proxies; do not
  work around it.
- Real-model tests carry `@pytest.mark.local_model`, live in `tests/local/` and run only from the
  integration owner's session (single GPU queue).
- Test the failure paths the plan names (duplicate delivery, crash before or after dispatch,
  stale revision, DST, wrong owner, injected instructions), not only the happy path. A test that
  restates the implementation is not evidence.
- `tests/unit` pure logic · `tests/contract` cross-module contracts and MCP · `tests/integration`
  database and fixtures · `tests/local` real model. Fixtures are synthetic: no real names, numbers,
  addresses, emails or chats.

### Code quality

- ruff and pyright clean. No `# type: ignore` or `# noqa` without a reason in the comment.
- `from __future__ import annotations`, `pathlib`, `StrEnum` for states, frozen dataclasses or
  Pydantic models for records.
- Create a module when its task needs it; no empty scaffolding.
- Docstrings and comments explain why, not what changed.

### Workflow

- One branch per slice, `slice/<task-id>-<name>` (e.g. `slice/d2.3-event-job-store`). Parallel
  slices run in separate worktrees; never two agents on one checkout or one database. Tests use
  `tmp_path`; a manual fixture run in a worktree sets
  `PA_DATA_DIR=%LOCALAPPDATA%\personal-assistant-agent\dev\<branch>`.
- Commit message: `<task-id>: <imperative summary>` (e.g. `D2.3: add event and job repositories`).
  **No AI co-author, "Generated with" or session lines**; the commit-msg hook rejects them. Never
  use `--no-verify`.
- Before reporting: `uv run ruff check . ; uv run ruff format --check . ; uv run pyright ;
  uv run pytest`, and quote the real output. Never report a check you did not run.
- New dependency: `uv add`, plus its licence row in `THIRD_PARTY_NOTICES.md` in the same commit
  (integration owner only, since it changes `uv.lock`).
- A slice is done when its acceptance evidence passes on the integrated commit. A green branch or
  an agent saying "done" is not evidence.

### Never

- Read or write personal runtime data: `%LOCALAPPDATA%\personal-assistant-agent\` (except a
  `dev\<branch>` folder you created), WhatsApp sessions, browser profiles, `.env`, credentials,
  tokens. Never log tokens, message bodies, IBANs or full prompts.
- Read, request or reconstruct hidden evaluation gold. It lives outside this repository with the
  gold custodian.
- Connect real accounts, pair WhatsApp, send messages, write calendars, book, pay or call live
  provider APIs. Owner-dependent steps go to Rodrigo.
- Edit `.secrets.baseline`, `.pre-commit-config.yaml`, `.claude/settings.json` or this file to make
  a check pass.
- Give an agent a generic HTTP, shell or browser-eval tool, or let the model choose URLs,
  recipients or launch commands.

## Sources of truth

- Shared plan: start at [`docs/plan/README.md`](docs/plan/README.md). Read
  `docs/plan/development-plan.md` sections 3.3–3.6, 4–9, 11–14, 21 and 24
  (24 overrides earlier sections; 24.9–24.10 cover context quality and predicate contracts);
  `docs/plan/architecture.md` AD-1–AD-22 and H-1–H-17; `docs/plan/requirements.md`
  FR-1–FR-32 and NFR-1–NFR-8; and `docs/plan/implementation-backlog.md` D1–D11.
  The complete 13-document inventory and provenance are in `docs/plan/source-index.md` and
  `docs/plan/manifest.toml`; verify with `uv run python scripts/verify_plan_snapshot.py`.
- Rodrigo's BigBrain vault is the authored design authority (read-only for coding agents):
  `30-projects/genai-connected-life-assistant/`, plus
  `_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md`.
  The repository bundle is synchronized from those sources and is sufficient without vault
  access. If an available source has changed, report the difference and synchronize the agreed
  documents and manifest together; do not silently choose conflicting requirements.
- In this repository: `docs/probes/` (measured runtime evidence), `docs/delivery/status.md`
  (package and slice ledger), `docs/slices/` (briefs and reports),
  `docs/agents/orchestrator-kickoff.md` (how implementation sessions run).
