# John AI (Personal Assistant Agent)

John AI is a local, proactive personal assistant for the Howest Generative AI project
(Rodrigo Eloi De Sousa and Andrei-Rareş Dobrescu). It reads the sources you select (Gmail,
Calendar, chosen WhatsApp chats), notices obligations, prepares the next step and shows it in the
John AI app, on your own Telegram bot or in the `john` terminal. It acts only through approved,
checkable actions. By
default the model runs on your GPU through Ollama and personal data stays on your machine. If you
opt in to the Claude API ([docs/setup.md](docs/setup.md), section 4.1), the prompts, which hold
text from your sources, are sent to api.anthropic.com instead.

**Status: v2.6.2 (9 December 2026).** Complete and runnable, not perfect. 2.6.0 adds the Android
app (installed by QR from the release, see [android-app/README.md](android-app/README.md)), the
Windows desktop app and the redesigned phone screens; 2.6.1 lets the Android app reach John on
Android 17, which asks for a local network permission; 2.6.2 serves the app in personal mode again and
brings the clean-install fixes and rough edges found in the full test. What is new since v2.0.0 (the paired phone, the app doing what the command line does, hold to approve, and the
delivery-day fixes) is in [docs/delivery/release-2.5.0.md](docs/delivery/release-2.5.0.md);
older notes are in [docs/release-v2.md](docs/release-v2.md), [docs/archive/release-v1.1.md](docs/archive/release-v1.1.md)
and [docs/archive/release-v1.md](docs/archive/release-v1.md); the dated evidence is in
[docs/delivery/status.md](docs/delivery/status.md).

## The app

While `john run` runs, `john app` opens the John AI app on this computer (`127.0.0.1` only, in an
Edge app window, signed in with a link that works once). It is one of three interfaces on the same
harness: chat, commands, confirmations and approvals work here as in Telegram and the terminal,
with the same checks.

![Today: what needs you, an approval with its countdown, changes waiting for a yes, the day and the calendar](docs/images/app-today.png)

| | |
|---|---|
| ![A task and its follow-through: why it exists, what John prepared, what it did](docs/images/app-task-trail.png) | ![Chat, with every agent step and its budget in the Activity panel](docs/images/app-chat-agents.png) |
| **Tasks.** Every task shows its follow-through (Noticed → Remembered → Prepared → Acted → Verified), the message it came from, the next step, what John prepared and the reminders. A travel task lists the typed flight options John found and says that nothing is booked. | **Chat and activity.** Ask or tell John anything; the Activity panel shows each agent step (triage, planner, specialist, chat) with its calls, time and tokens. |
| ![Memory: what John knows, where each item came from, and forget](docs/images/app-memory.png) | |
| **Memory.** Notes, facts and sources as a map, a list or a timeline, each with where it came from; people and plans are learned from your email as well as your chats. Forget shows what it will erase before it runs. | |

**The app does what the CLI does** ([AD-40](docs/decisions/AD-40-app-does-what-the-cli-does.md)):
daily commands have buttons, and setup, secrets and sources are set up from the app on this
computer. A few things stay in the CLI on purpose: `uninstall`, `backup restore`, `recovery
release`, `run`, `sync --now` and the developer tools (`probe`, `eval`, `fixture`). The app's About
screen names them. The CLI remains complete on its own.

**Your phone** ([AD-39](docs/decisions/AD-39-paired-phone-with-signed-writes.md)). Pair a phone by
QR code on your home Wi-Fi from More, then Devices. The network listener runs only while a phone is
paired, and only on a private address (never a public one). Every change made from the phone is
signed with a key that never crosses the network, and an approval still needs its one-use code.
Revoke a phone from Devices and it stops working at once. The limit: the connection is plain HTTP,
so anyone on the same Wi-Fi can read what the phone reads. Writes cannot be forged or replayed.
Pair only on a network you trust. There are no push notifications.

The screenshots use the app's built-in sample data. To see it without accounts: `npm ci` and
`npm run dev` in `app/`, then open `http://localhost:5173/?fixtures=all`; `npm run build:demo`
builds the same as one self-contained HTML file.

## What makes John different

Agent frameworks such as Hermes Agent and OpenClaw are general assistants: a scheduler wakes the
agent up, memory is a few Markdown files, and the agent writes its own skills and runs shell
commands, often without asking. John is built around one job, **follow-through on what people ask
of you**, and around the guarantees that job needs:

- **Obligations, not cron jobs.** John reads the messages you select and turns what they ask of you
  into tasks with evidence: the exact line they came from, the facts behind them, and a trail that
  closes only when the outcome is checked (Noticed → Remembered → Prepared → Acted → Verified).
- **It asks for the exact change.** Every effect is a typed proposal with a payload hash; approval is
  one-use and bound to that exact change, owner and channel. A third party writing "approved" is
  just text. Outcomes are `confirmed`, `known_not_sent` or `unknown`, and `unknown` is never
  retried by itself.
- **Forgetting that holds.** Erasing a source erases what was derived from it, and a deletion
  manifest keeps it erased even after a backup is restored.
- **A small local model, measured.** It runs a 4B model with an 8k context on a laptop GPU (Hermes
  needs at least 64k), counts every prompt before the call, and has a frozen evaluation with
  published numbers ([docs/release-v2.md](docs/release-v2.md)).
- **A phone without a cloud.** The phone app is reached on your home network after a QR pairing, and
  each change it makes is signed by that phone. Cloud relays route your assistant through someone
  else's servers, and exposed control panels have been a source of incidents for agent frameworks
  like OpenClaw and Hermes; John does neither.
- **Learning that cannot escalate.** Workflows are learned from turns you confirmed, by code, never
  written by the model, and a workflow that changes things switches on only with your code.

A longer comparison is in [docs/delivery/archive/hermes-openclaw-comparison.md](docs/delivery/archive/hermes-openclaw-comparison.md).

<!-- developer:start -->
## For a reviewer: the project in ten minutes

**One loop, shared by every use case** (a moved meeting, a study deadline, a trip): notice
context in a selected source → retrieve current memory → prepare the next step → apply the action
policy → follow up and verify. The model proposes; code decides, records and checks.

```mermaid
flowchart TD
  S[Selected sources: Gmail, Calendar, WhatsApp] --> A[Source adapters: transport facts, no decisions]
  A --> B[Staged batch, atomic publication, dedup and change gate]
  B --> T[Tool-free triage on the local model, thinking off]
  T --> F[(SQLite: temporal facts and obligation ledger)]
  F --> C[Context builder: scope before rank, counted token budget]
  C --> P[Bounded planner and specialist: 8 model calls, 120 s per episode]
  P --> M[First-party MCP read tools, pinned descriptors]
  P --> G{Permission gateway: code-owned policy}
  O[Owner chat: Telegram or terminal] --> Q[Chat agent with typed tools]
  Q --> G
  O -->|exact one-use approval| G
  G --> X[Outbox: atomic dispatch claim]
  X --> E[Provider adapter]
  E --> R[Receipt verifier: confirmed, known_not_sent, unknown]
  R --> F
```

**Run it without accounts, network or GPU.** After `uv sync --locked`, each command below is a
fixture replay (scripted model, in-memory owner channel and calendar) that exits non-zero if one
of its checks fails and ends with a JSON report of IDs, states and counts, never message text.
All five ran clean on 10 November 2026 (3 to 9 s each).

```powershell
uv run john fixture run    # synthetic chat -> durable events, windows and triage jobs
uv run john fixture d4     # source -> validated facts -> obligation; correction; erasure
uv run john fixture d5     # separate specialist with real in-process MCP reads
uv run john fixture g1     # duplicate delivery, proactive next step, notice with receipt
uv run john fixture g2     # moved meeting -> exact approval -> calendar move -> readback
```

| Replay | Report fields to point at |
|---|---|
| `d4` | `stale_edit_rejected`, `correction_changes_current_answer`, `earlier_known_answer_preserved`, `sole_page_erased`, `replay_no_new_inference` |
| `d5` | `separate_specialist`, `mcp_calls`, `mcp_protocol` (negotiated, not assumed), `correction_purges_output`, `episode_calls` |
| `g1` | `obligations_after_duplicate: 1`, `duplicate_added_runs: 0`, `echo_suppressed`, `sent_after_cancellation: 0` |
| `g2` | `dispatch_before_approval_refused`, `replayed_approval_refused`, `move_dispatches: 1`, `readback_matches`, `meeting_state: closed`, `deadline_state: active` |

The `g2` line is the thesis in one row: nothing is dispatched before the approval, the same
approval cannot be used twice, the calendar change is read back before the meeting closes, and
the study deadline stays honestly open. The walk-through is in [docs/demo.md](docs/demo.md).

**What is measured** (dated; sources: [docs/probes/results.md](docs/probes/results.md) and
[docs/delivery/status.md](docs/delivery/status.md)):

- Ollama silently truncates a prompt above the 8,192-token context (HTTP 200, the start is
  lost), so every request is counted, tool schemas included, and refused above 6,144 input
  tokens before it is sent.
- Thinking costs the whole budget on this model: on, 0 of 3 extractions finished within 1,024
  tokens; off, 3 of 3 were valid in about 1 s (rerun 8 November). Every role sets it explicitly.
- 30-minute workload on the local model (26 October): 1,070 of 1,070 structured outputs valid,
  0 errors, p95 2.6 s, fully on the GPU.
- Real-model chat cases on the laptop (8 November): 20 of 21 in each of three runs.
- The offline suite collects 17,325 tests (6 December; the 46 real-model tests and the 5,000-seed
  `slow` simulation are left out by default), the app has 573 more (vitest). The offline suite
  takes about an hour on the laptop; the fast part
  (`tests/unit tests/policy tests/contract tests/recovery`) takes about seven minutes.

**What is not claimed.** Fixture replays are not live evidence. The controlled experiment
(harness, verifiers, metrics) exists as code with development cases only: no pilot or final run.
The steps only an owner can run on real accounts (WhatsApp pairing, a live calendar write, the
flagship on real sources) are listed in [docs/delivery/release-2.5.0.md](docs/delivery/release-2.5.0.md)
and checked by [docs/delivery/final-acceptance.md](docs/delivery/final-acceptance.md).

**Decisions worth asking about:**

| Question | Short answer | Where |
|---|---|---|
| Why trust a 4B local model with actions? | It is not trusted. Its output is data that code validates: types, ranges, ID provenance, budgets. It never holds a token, a URL or a policy. | [AGENTS.md](AGENTS.md), [AD-30](docs/decisions/AD-30-john-ai-chat-agent.md) |
| What stops a message that says "approved"? | Approval is an exact one-use owner decision bound to the action ID, payload hash and nonce, from the authenticated owner channel. Source text is never approval. | [operations](docs/operations.md), "Effects and owner decisions" |
| What happens when a write may or may not have landed? | The outcome is `unknown` and is never retried automatically; it is reconciled by reading the provider back. | same |
| How is "forget" real? | Erasure is by identity and reaches every derived store (text index, vectors, stored replies) through triggers; a deletion manifest keeps a restored backup from bringing it back. | [operations](docs/operations.md), "Erasure and forget" |
| Why SQLite and no vector database? | One owner on one machine: one writer, short transactions, FTS5, and an optional dense lane scoped before ranking. | [AD-26](docs/decisions/AD-26-retrieval-and-workflow-memory.md) |
<!-- developer:end -->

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
uv run pytest tests/unit tests/policy tests/contract tests/recovery   # the fast suites, about 7 minutes
uv run pytest                    # the whole offline suite, about an hour; no model calls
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
  contract tests in one job, and the integration tests in three shards balanced by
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
no booking; notification, approval and readback are shown by the `fixture g1` and `fixture g2`
replays ([docs/demo.md](docs/demo.md)).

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
  db/             migrations 001-046, single writer, repositories, retention
  connectors/     source adapters: Gmail, Calendar, the WhatsApp bridge, Google sign-in, fakes
  channel/        owner channel: Telegram transport, command router, confirmations, briefing
  cli/            the terminal: session, screens, themes (presentation only)
  ingest/         windows, tool-free triage, chat digest, publication
  memory/         identity, temporal facts, notes, conversation log, chunk index, dense lane
  obligations/    obligation service, preparations, schedule repair, reminders
  agents/         chat agent and its tools, context builder, token meter, role settings, templates
  mcp_servers/    first-party in-process context server
  mcp_client/     owner-added MCP servers: registry with pinned descriptors, gate, runner
  actions/        policy, proposals, approvals, outbox, receipts, adapters
  skills/         R1 skill context, SKILL.md import, registry, selection, learning, validation
  workflows/      learned workflows as data: a closed step vocabulary and a model-free interpreter
  web/            owner-registered reference sites: fetch, robots rules, index
  browser/        named browser workflows (fixtures for flights and Leho)
  evaluation/     harness, manifests, verifiers, metrics (development cases only)
  ops/            settings, doctor, storage gate, the run supervisor, install, onboarding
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
- **Model-created persistence is narrow:** no model-facing capability creates jobs or
  schedules, or edits policy, capability specs, agent templates or code. Within size caps and
  with history, the chat agent may keep owner notes, profile lines and text-only chat skills
  (AD-30).
- **Library and API claims** are checked against current documentation before
  they are relied on; versions are frozen in `uv.lock`.

## Licence

No licence has been chosen yet; all rights reserved by the authors.
Third-party licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
<!-- developer:end -->
