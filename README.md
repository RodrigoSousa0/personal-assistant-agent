# John AI (Personal Assistant Agent)

John AI is a local, proactive personal assistant for the Howest Generative AI project
(Rodrigo Eloi De Sousa and Andrei-Rareş Dobrescu). It reads the sources you select (Gmail,
Calendar, chosen WhatsApp chats), notices obligations, prepares the next step and tells you on your
own Telegram bot or in the `john` terminal. It acts only through approved, checkable actions. The
model runs on your GPU through Ollama; personal data stays on your machine.

**Status: v1.0.0 (9 November 2026).** Complete and runnable, not perfect. What works, what is new,
the steps only the owner can run and the known limitations are in
[docs/release-v1.md](docs/release-v1.md); the dated evidence is in
[docs/delivery/status.md](docs/delivery/status.md).

### Quickstart (a fresh Windows 11 machine)

You need an NVIDIA GPU with 8 GB of VRAM, [Git](https://git-scm.com/) and
[Ollama](https://ollama.com/) 0.40.x.

```powershell
git clone <repo-url> personal-assistant-agent
cd personal-assistant-agent
ollama pull qwen3.5:4b
ollama create pa-qwen3.5-4b:8k -f models/Modelfile
scripts\install.ps1
john doctor --load
john
```

The installer needs no administrator rights and starts `john onboard` by itself (Telegram first,
then Google, WhatsApp and the web as you choose). `john run` starts the assistant. The full guide
is [docs/setup.md](docs/setup.md).

For the full shared plan, requirements, architecture and D1–D11 backlog, start at
[docs/plan/README.md](docs/plan/README.md). These checked-in snapshots and the
[D4 handoff](docs/delivery/D4-plan.md) and [D5 handoff](docs/delivery/D5-plan.md) let a teammate
continue without BigBrain or this chat.

## Quick start, step by step

You need Windows 11 (x64), [Git](https://git-scm.com/), [Ollama](https://ollama.com/) and an
NVIDIA GPU with 8 GB of VRAM. Python 3.12 is installed for you if it is missing (the installer
asks first). Everything John AI installs stays in your own Windows account: no administrator
rights, nothing shared with other users.

1. **Clone** the repository.

   ```powershell
   git clone <repo-url> personal-assistant-agent
   cd personal-assistant-agent
   ```

2. **Install.** One script sets up John AI's private environment from the locked requirements,
   puts the `john` command on your PATH and opens the setup by itself.

   ```powershell
   scripts\install.ps1
   ```

   If Windows refuses to run scripts, use
   `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`.

3. **From then on, type `john`.** Open a new terminal window if `john` is not found yet.

   ```powershell
   john                  # the John AI session (the setup starts by itself the first time)
   john doctor           # check this computer, each problem with its fix
   john update           # the newest version (John AI follows the main branch)
   john uninstall        # remove John AI; your data stays unless you ask
   ```

The local model is pulled once; `john doctor --load` then checks it runs fully on the GPU:

```powershell
ollama pull qwen3.5:4b
ollama create pa-qwen3.5-4b:8k -f models/Modelfile
```

<!-- developer:start -->
Developers use `uv sync --locked`; owners never need uv. See [Developer setup](#developer-setup).
<!-- developer:end -->

**Running your own assistant** (your own Google, Telegram and optional WhatsApp
accounts, `john onboard`, `john connect`, `john run`, testing from Telegram) is a separate
step-by-step guide: [docs/setup.md](docs/setup.md). `john onboard` is the guided,
resumable path to a paired Telegram bot. Everything personal stays in your
data directory and keyring; the repository holds no account values.


## The `john` command

The assistant is **John AI** and its command is `john`. Every command is `john <verb>`.

```powershell
john                  # the John AI session: /status, /tasks, /accept <id>, or ask in words
john onboard          # guided, resumable setup (--flow advanced adds Google)
john status           # a dashboard: run state, model, sources, Telegram, tasks
john doctor           # the environment checks, each failure with its fix
john logs --follow    # what ran and what changed, with IDs and counts only
john pairing list     # accounts that asked to pair; approve one with a code
john run              # start the assistant
john update           # update to the newest version (--check only looks)
john uninstall        # remove John AI from this computer (your data stays)
```

Every owner command works the same from the Telegram chat and from the `john` command line
(`john tasks`, `john accept <id>`, `john pause gmail`, `john new`, `john forget chat`, ...),
because both run one command router; secrets are only typed at a hidden local prompt.
Output is plain text when piped or when `NO_COLOR` is set. `john help` and `john help <command>`
work before anything is set up.

<!-- developer:start -->
## Developer setup

Everything below is for people who change John AI. The installer (`scripts/install.ps1`,
`scripts/install.sh`) runs from a clone and needs neither uv nor a dev environment; a
developer works in the checkout with uv, which `uv.lock` pins. After a `uv add` or `uv lock`,
regenerate `requirements/john.lock.txt` (the command is in its first lines); a test fails when
it drifts from `uv.lock`.

### Requirements

| Tool | Version | Check |
|---|---|---|
| Windows 10/11 x64 | — | the target platform; CI also runs Ubuntu |
| [uv](https://docs.astral.sh/uv/) | 0.11 or later | `uv --version` |
| Python | 3.12 (installed by uv) | `uv run python --version` |
| Git | 2.40 or later | `git --version` |
| [Ollama](https://ollama.com/) | 0.40.x | `ollama --version` |
| NVIDIA GPU | 8 GB VRAM | `nvidia-smi` |

### Setup

```powershell
git clone <repo-url> personal-assistant-agent
cd personal-assistant-agent

uv python install 3.12
uv sync                      # creates .venv from uv.lock
uv run pre-commit install    # pre-commit and commit-msg hooks

ollama pull qwen3.5:4b
ollama create pa-qwen3.5-4b:8k -f models/Modelfile

uv run john doctor --load    # must end with "Everything checks out."
```

`john doctor` checks Python, the Europe/Brussels time-zone data (Windows needs the
`tzdata` package), the SQLite engine Python loaded (FTS5, WAL, foreign keys, the
WAL-reset fix), the data directory, that Ollama listens on loopback, that the
agent model exists with `num_ctx 8192` and, with `--load`, that it actually runs
with an 8192-token context fully on the GPU. Ollama falls back to a 4k context on
GPUs under 24 GB unless the Modelfile sets it, and the OpenAI-compatible API
cannot change that per request.

`john probe runtime|context|thinking --out docs/probes` records versions, context
fit and the cost of thinking as JSON evidence; the findings are summarised in
[docs/probes/results.md](docs/probes/results.md). Most important: Ollama
silently truncates prompts above the context size, so the application counts
tokens before every model call.

Optional settings go in `.env` (copy `.env.example`). Tokens and passwords never
go in `.env`: they go in the Windows Credential Manager through `keyring`.

## Daily commands

```powershell
uv run ruff check . --fix        # lint
uv run ruff format .             # format
uv run pyright                   # type-check
uv run pytest                    # unit tests, no model calls
uv run pytest -m local_model     # checks against the real local model
uv run pre-commit run --all-files
uv add <package>                 # new dependency: also update THIRD_PARTY_NOTICES.md
```

CI (GitHub Actions, Windows and Ubuntu) runs ruff, pyright and pytest with
Pydantic AI's `ALLOW_MODEL_REQUESTS = False`, plus the pre-commit hooks. Tests
use `TestModel`/`FunctionModel` and cannot reach the network beyond loopback;
anything that needs the GPU is marked `local_model` and runs only on a
developer machine.

- **Jobs.** Ubuntu runs everything in one job. Windows runs unit, policy and
  contract tests in one job, and the integration tests in two shards balanced by
  `tests/ci_durations.json` (`scripts/ci.py`). Each job writes its counts, its
  failing tests and its slowest files to the run summary.
- **Docs-only changes** (`docs/`, top-level Markdown) skip the Windows jobs,
  since Windows minutes cost double.
- **Branch protection.** Require the single check `ci-ok`.
- **Refreshing the shard timings.** After adding slow tests, run:
  `uv run pytest tests/integration --junitxml=junit.xml`, then
  `uv run python scripts/ci.py durations junit.xml`.
- **Releases.** Pushing a tag `v<version>` that matches `pyproject.toml` reruns
  the CI gate on that commit. It then attaches the wheel, the sdist, the locked
  requirements and `SHA256SUMS` to a GitHub release. Nothing is published to
  PyPI.
- **Dependency updates.** Dependabot proposes grouped updates for Actions
  (weekly) and uv (monthly), each at least 14 days old. The integration owner
  reviews and merges them.

## Synthetic fixture replay

```powershell
uv run john fixture run --db "$env:TEMP\pa-christmas-demo.db"
uv run john doctor --load
uv run john fixture run --triage --db "$env:TEMP\pa-christmas-demo.db"
uv run john fixture run --triage --cancel --db "$env:TEMP\pa-christmas-demo.db"
```

The first command stays offline. `--triage` explicitly selects the local Ollama model and
uses the same event, window, budget and obligation services as the offline tests. Fixture
commands do not read `.env`; model settings may come from `PA_*` environment variables, and
the model endpoint must be loopback. The known fixture's wall time follows its source
timestamps; inference spends real monotonic time.

The Christmas reply creates one tentative travel obligation with an uncertain `Natal` label
and a pending reminder job. The cancellation retires that obligation and its reminder.
Replaying the same database does not prompt the model again for completed windows. A model
failure produces a nonzero exit and persisted failure metadata. Output contains IDs, states
and usage counters rather than message bodies. These commands send no notification and make
no booking; typed flight research and owner notification remain later slices.

Model-backed replay holds an OS lock beside the fixture database. After an interrupted replay,
the next invocation can recover its abandoned jobs and reuse saved output. An attempt without
a saved answer stops with a recovery failure; it does not start another model attempt. Leave
the `.replay.lock` sidecar in place, and use a separate database for each concurrent fixture run.

## AI-assisted implementation

Coding agents read [AGENTS.md](AGENTS.md) (Codex directly, Claude Code through
`CLAUDE.md`). Claude Code sessions run as one Opus orchestrator with Sonnet and
Haiku subagents defined in `.claude/agents/`; start one with
[docs/agents/orchestrator-kickoff.md](docs/agents/orchestrator-kickoff.md).
Slices are briefed and reported in `docs/slices/` and run in separate git
worktrees under `.claude/worktrees/`. `.claude/settings.json` denies agent reads
of the runtime data folder, `.env` and credentials, and turns off commit
attribution.

Setting up the harness on a new machine:

1. Do the [Setup](#setup) above, including `uv run pre-commit install`. The
   commit-msg hook rejects AI attribution lines.
2. Install [Claude Code](https://docs.anthropic.com/en/docs/claude-code) and open it
   in the repository. The committed parts load automatically: `CLAUDE.md` and
   `AGENTS.md`, the subagents in `.claude/agents/`, the procedures in
   `.claude/skills/` (`slice-cycle`, `integrated-verify`, `plan-sync`,
   `correct-course`), the shared permissions in `.claude/settings.json`, and the
   context7 documentation server in `.mcp.json`.
3. Start a session with the prompt in
   [docs/agents/orchestrator-kickoff.md](docs/agents/orchestrator-kickoff.md). Each
   slice follows a brief from `docs/slices/` (template: `docs/slices/TEMPLATE.md`).
   Agents read [docs/agents/lessons.md](docs/agents/lessons.md) first.
4. Personal pieces stay local and are not committed: `.claude/settings.local.json`
   (your own permission overrides), Claude Code's per-user memory, any skills you
   write for your own accounts or habits, `.env`, and the data directory. Add your
   own there; do not commit them.
5. Only one session runs `-m local_model` or `john probe` at a time, since the GPU is
   shared.

## Layout

```
src/pa/
  app.py          command-line entry point (the module is named `pa`)
  core/           shared records, ids, clocks, canonical hashing, typed failures
  db/             migrations 001-034, single writer, repositories, retention
  connectors/     synthetic chat adapter (live adapters are later D3 work)
  channel/        owner router, previews, reminder delivery, approve/deny commands
  ingest/         windows, tool-free triage, publication
  memory/         identity, temporal facts, retrieval, feedback, linked Markdown
  obligations/    obligation service, preparations, schedule repair, reminders
  agents/         context builder, prompt admission, specialist runtime, model guard
  mcp_servers/    first-party in-process context server
  actions/        policy, proposals, approvals, outbox, receipts, fake adapters
  skills/         R1 skill context, SKILL.md import, registry, selection, learning, validation
  browser/        named synthetic browser workflows (flights, Leho)
  evaluation/     harness, manifests, verifiers, metrics (development cases only)
  ops/            settings, doctor, storage gate, probes, fixture demonstrations
finetune/         separate training-route project (own pyproject, not in uv.lock)
sim/              synthetic fixtures (chat, browser pages, skills, development cases)
docs/             plan, delivery ledger, slice briefs, probes, operations, demo, limitations
tests/            unit, contract, integration, policy, local (real model)
```

More: [operations](docs/operations.md) (start-up recovery, erasure, the one-time VACUUM after
upgrading an older database), [demonstration and clean-checkout replay](docs/demo.md),
[limitations and feature ledger](docs/limitations.md).

## Rules

- **Personal data never enters the repository.** The database, WhatsApp
  session, browser profile, tokens, logs and traces live in `PA_DATA_DIR`
  (default `%LOCALAPPDATA%\personal-assistant-agent`). Fixtures are synthetic.
  `.gitignore`, a secret scan and a personal-data hook back this up.
- **One branch per slice** (`slice/d2.3-event-job-store`, …), merged into `main`
  only after review and checks on the integrated commit. `main` must always pass
  CI; the other partner reviews shared contracts and can explain every change.
- **Commit messages** are short and imperative, prefixed with the task
  (`D2.3: add event and job repositories`). No AI co-author or attribution lines;
  the commit-msg hook rejects them.
- **Every external write** follows the architecture's action rules (typed
  proposal, owner approval where required, provider correlation key, readback).
- **No model-created persistence:** model-facing tools never create schedules
  or edit policy, profile or instruction files.
- **Library and API claims** are checked against current documentation before
  they are relied on; versions are frozen in `uv.lock`.

## Licence

No licence has been chosen yet; all rights reserved by the authors.
Third-party licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
<!-- developer:end -->
