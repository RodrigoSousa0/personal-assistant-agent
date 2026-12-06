# John AI and Hermes Agent, side by side (18 November 2026)

Owner request (Rodrigo, 18 Nov 2026): "run a deep review and dive of this app, compare it with
hermes, the harness, memory, chat, connectors, everything to the smallest detail. Dont change any
code only docs". The teachers asked: "What makes it unique from Hermes or Claude Code?"

This note compares the whole product. The October comparison
([hermes-openclaw-comparison.md](hermes-openclaw-comparison.md)) covered only the Telegram
transport and operations, and most of its fifteen items have since been built (see
[deep-review-2026-11-18.md](deep-review-2026-11-18.md), section 6). The skills and learned-workflow
research of the same day is in
[learned-workflows-research-2026-11-18.md](learned-workflows-research-2026-11-18.md) and is not
repeated. What to build from this comparison is in
[teacher-feedback-proposals-2026-11-18.md](teacher-feedback-proposals-2026-11-18.md).

**Versions read.**

- John AI: `main` at `38e2b94` (v1.1.0, 16 Nov 2026).
- Hermes Agent: tag `v0.23.2`, commit `ae2a81ccc00e9b7c06301523e5bb09608397149c` (16 Nov 2026),
  read from a blobless clone; `main` at `09ded63` (18 Nov) was also read and differs only in
  wording in the files cited. Nothing from Hermes was run, installed or imported.
- Claude Code and OpenClaw: official documentation as of 18 Nov 2026 (code.claude.com/docs,
  docs.openclaw.ai).

**Method.** A source-level inventory of Hermes by a research agent, a landscape survey of Claude
Code, OpenClaw and the proactive assistants, and five code reviews of John (harness, memory,
chat and terminal, connectors and effects, tasks and workflows). The integration owner re-checked
the claims marked **(re-checked)** in the Hermes tree; **[unverified]** marks what nobody could
confirm in code or official docs. Hermes paths are relative to its repository root at the tag.

## 1. The answer in one paragraph

Hermes and Claude Code are general agents. They run whatever the model decides, inside a
permission mode, on a large hosted model; their tasks are work items the agent does. John is a
commitments system. It reads what other people send the owner, turns it into tracked obligations
with evidence and dates, prepares the next step, and acts only through a code-owned gateway: a
typed proposal, an approval bound to the payload hash and used once, and a receipt read back from
the provider. It does this on a 4B model with an 8k context on the owner's own GPU, which Hermes
refuses to run on at all (`agent/model_metadata.py:281`, `MINIMUM_CONTEXT_LENGTH = 64_000`,
enforced at `agent/agent_init.py:1906` for sessions, model switches and cron jobs) **(re-checked)**.

That difference is real but almost invisible today. The teachers see a Telegram bot and a terminal
with a flat task list. Hermes ships a web dashboard, a multi-agent Kanban board, 25+ messaging
platforms and 300+ tools. Section 5 says what is defensible and what is not.

## 2. What each product is for

| | John AI | Hermes Agent | Claude Code | OpenClaw |
|---|---|---|---|---|
| Purpose | Notice and follow through on the owner's obligations from selected sources | General self-improving agent you talk to | Agentic coding tool | Self-hosted gateway from chat apps to an always-on agent |
| Trigger | Inbound source events (Gmail, Calendar, chosen WhatsApp chats) plus owner chat | User messages, user-created cron jobs, loops, goals | User prompts, schedules, Channels (preview) | Chat messages, cron automations, webhooks |
| Model | Local qwen3.5 4B, 8,192 context; optional Claude Haiku (AD-34) | Any hosted or local model with at least 64k context | Claude models | Any provider |
| Trust model | Code decides; the model proposes typed data; third-party text is never instruction or approval | "The only security boundary against an adversarial LLM is the operating system" (`SECURITY.md` §2) | Permission modes, classifier, hooks | One trust boundary per gateway; memory "does not enforce policy" |
| Scale | 128k lines of Python (`src/pa`), 182k lines of tests | About 27,000 files, 380 tool modules, 105 slash commands | Product | Product |

## 3. Area by area

### 3.1 Agent loop

| Aspect | John AI | Hermes |
|---|---|---|
| Loop | Pydantic AI agent per role. Chat: at most 8 requests, 6 tool calls, 512 output tokens, 120 s (`agents/role_tools.py:149-283`, `agents/chat.py:470-488`) | Synchronous `while` loop until a text-only reply (`agent/conversation_loop.py`); `agent.max_turns` unlimited by default; 500 iterations per agent |
| Tool calls | Sequential; a call written as text is parsed only when its JSON is complete, its name is in the closed list and its arguments validate; only read tools are served that way (`agents/chat.py`, `parse_text_calls`) | Up to 8 parallel tool calls in a thread pool (`agent/tool_executor.py:138`) |
| Retries | `max_retries=0` asserted on every request (`agents/llm.py:42-47`); no fallback between providers in either direction | 3 API retries plus SDK retries, then 5 recovery cycles (15 to 60 s), then fallback providers and credential rotation |
| Stop and interrupt | Esc stops waiting in the terminal but does not cancel the model call (v1 limits); no `/stop` | Ctrl+C, Esc, `/stop`, `/steer` (inject mid-run), `/queue`, a global `hermes pause` |
| Unknown effects | `unknown` is a first-class outcome of every external write and is never retried (`actions/outbox.py`) | A timed-out tool call is stamped `effect_disposition="unknown"` in the session DB, as a record, not a policy (`agent/tool_executor.py:1544`) |
| Loop guards | Three identical errors block a tool (`agents/chat_state.py`); episode budget shared by nested roles | Stall and cycle detectors, repetition guard, empty-response guard (`agent/tool_guardrails.py`) |

### 3.2 Models, context and budgets

| Aspect | John AI | Hermes |
|---|---|---|
| Minimum context | Built for 8,192 (`models/Modelfile`); 6,144 input, 1,024 output, 1,024 headroom | 64,000 or refuse (re-checked) |
| Pre-call counting | Every request counted on the final wire, tool schemas and `response_format` included, and refused above 6,144 before it is sent, because Ollama silently keeps only the last ~4k tokens of an oversized prompt (`docs/probes/results.md`) | Reactive: compression at 50% (agent) and 85% (gateway) of the window, estimated from provider anchors; a hard pre-flight reject for Ollama was not found **[unverified]** |
| Compression | None by design; retrieval of recent plus related turns, sections dropped whole with an `[omitted for room]` marker | Four-phase compressor with a structured summary (up to 12,000 tokens) |
| Thinking | Set explicitly per role; off everywhere, because on it consumed the whole budget (0 of 3 extractions finished) | Per-model reasoning effort |
| Prompt caching | Not used (one-shot local calls) | "Per-conversation prompt caching is sacred"; a byte-stable system prompt in three tiers, enforced by a snapshot test |
| Weak point | The token meter over-counts about 2x and calibration only raises it, so roughly half the window is used (`agents/tokens.py:135`; deep review, section 5) | Cannot run on small local models at all |

### 3.3 Tools and capabilities

| Capability | John AI | Hermes |
|---|---|---|
| Calendar | Read, and create/move/delete through the gateway with `If-Match` and read-back (`connectors/calendar_write.py`) | Through skills and MCP; no built-in typed calendar tool |
| Mail | Gmail read with history-ID cursor and rebuild (`connectors/gmail.py`) | Email platform adapter for a dedicated agent mailbox, not the user's inbox (`messaging/email.md`) |
| WhatsApp | Selected chats as a source, processed then forgotten (AD-31, neonize bridge) | WhatsApp as a chat channel (Baileys bridge or Cloud API) |
| Web | Owner-registered reference sites with robots rules; web search through Tavily with the query built from typed slots; the model never holds a URL | `web_search`/`web_extract` with 11 backends; SSRF guard |
| Browser | Named, approved workflows over fixture sites only (`browser/`, `workflows/`) | `browser_exec`: model-written Python over CDP; real logged-in profiles; a credential vault |
| Shell and code | None, by rule (AGENTS.md "Never") | `terminal` (local, Docker, SSH, Modal, ...), `execute_code`, file read/write/patch |
| MCP | Owner-added servers with pinned descriptors, a gate, and refusal in tainted turns for `web_search` (but not yet for MCP tools: audit #32, still open) | stdio/HTTP/SSE servers, OAuth, per-server trust, a catalog of approved servers |
| Media | None; voice notes and photos are dropped without a reply (deep review, section 4.2) | Vision, image generation, TTS, voice-note transcription, wake word |
| Desktop | None | `computer_use` through cua-driver |

### 3.4 Multi-agent

| Aspect | John AI | Hermes |
|---|---|---|
| Roles | About ten single-purpose role cards over one model (`agents/roles.py`): chat, owner-facts, skill-learner, briefer, triage, digest, orchestrator, specialist, labeller, research reader. Typed outputs, own budgets, pinned template hashes | One agent class; roles come from profiles, auxiliary models and subagents |
| Coordination | A deterministic supervisor and SQLite as the blackboard. Roles never message each other | `delegate_task`: a child with a fresh context, inherited toolsets, results returned as a new turn; 10 parallel, depth 1, 250 iterations, no wall-clock limit |
| Delegation | One agent-to-agent hop, orchestrator to specialist, which is ceremonial: code forces the single tool choice and discards the orchestrator's text, at a cost of 2 of the 8 calls (`agents/runtime.py:1075`, `:1136`) | Real delegation, background by default, with durable completion events and resumable children |
| Work queue | None | A SQLite Kanban board (`hermes_cli/kanban_db.py`): `triage, todo, ready, running, blocked, review, done, archived`, a dispatcher every 60 s, each worker a separate OS process, comments as the protocol, a reviewer lane (re-checked) |
| Other | — | Mixture of Agents, a background review fork after turns, a weekly curator fork, a `/goal` judge, Bot Mode group chats, A2A protocol |
| Verdict | A pipeline of agents in substance, invisible to the owner, with no agent checking another | Rich and visible, built for parallel hosted inference |

### 3.5 Memory

| Aspect | John AI | Hermes |
|---|---|---|
| Curated notes | Owner `note` and `profile` lists with Hermes' own caps (2,200 and 1,375 characters, `memory/notes.py`). A full list evicts the least recently used model-written entry, never one the owner stated; every change is a history row; a note names its source messages | `MEMORY.md` (2,200) and `USER.md` (1,375), frozen into the prompt at session start; over-limit writes fail and the model must consolidate |
| Facts | Temporal facts with validity and provenance; date-only and unknown values kept; relative words resolved against the source message's own timestamp and zone (`memory/temporal_resolve.py`) | None: free text, no per-entry timestamps; relative dates resolved by the model |
| Episodic | Conversation log; owner turns retrievable, assistant turns never evidence (`memory/conversation.py`) | Session DB (schema v33) with FTS5 and a trigram index over all messages |
| Retrieval | FTS5 chunk index plus an optional dense lane, scope applied before ranking (AD-26) | FTS5 session search, no summarisation; external providers (Honcho, Mem0, ...) prefetch per turn |
| Who writes | Code, and a tool-free owner-facts pass after the reply; the model writes notes only within caps and with history | The model through the `memory` tool, and a background review every 10 turns; staged approval is off by default |
| Forgetting | Erasure by identity through triggers into every derived store (text index, vectors, stored replies), and a deletion manifest so a restored backup does not bring it back (with gaps: audits #27 and #29, and a new bug where `/forget chat` wipes owner tasks, deep review F1) | Reset whole files, delete a memory node, prune sessions; no cascade to indexes or external providers |
| Owner view | None on any surface; in the default `lexical` profile most memory lanes are off and past conversation is never recalled (deep review F27) | Sizes only on the dashboard (`hermes_cli/web_routers/ops.py:516-527`) (re-checked); a memory graph in the desktop app and `/journey` |

### 3.6 Skills and learned procedures

Covered in the research note and AD-35. In short: Hermes lets the model write `SKILL.md` text and
scripts after any non-trivial task, without review by default, and curates them after 14 and 30
days. John has text-only chat skills learned after three similar owner turns and switched on by
the owner, web workflows as closed typed steps (fixture sites only), and D7 procedures for one
studied family. The review found that a D7 procedure the owner switches on is never used at run
time (deep review F12).

### 3.7 Tasks, scheduling and proactivity

| Aspect | John AI | Hermes |
|---|---|---|
| Task record | `Obligation`: source evidence spans checked against the stored source, revision compare-and-set, history rows, closure only with a receipt (`CHECK (state <> 'closed' OR receipt_id IS NOT NULL)`) | `todo_list`: in memory, one session, at most 256 items (`tools/todo_tool.py`, `TodoStore._items`) (re-checked); Kanban tasks for multi-agent work |
| States | 7, of which `waiting_external` and `blocked` are never entered by production code (deep review, section 4.1) | Kanban: 8 states with dependencies and a reviewer lane |
| Structure | One title, one due window, no steps, no dependencies, no priority, no recurrence, no edits after creation (deep review F17) | Kanban parent/child links and comments; todo nesting |
| Reminders | One per revision at 08:00 on the due day (1 h before for a same-day due), a 7-day heads-up, quiet hours with an urgent bypass, a "was due" catch-up digest, a strict DST-safe snooze | Cron: delay, interval, natural day/time, cron expression, ISO time; per-job zone; a missed recurring slot catches up once; a missed one-shot is dropped after 120 s unless `--catch-up on` |
| Proactivity | Reads selected sources continuously, through a change gate, and decides with code whether something is an obligation | Only what the user created: cron, heartbeats, loops, goals. The opt-in `important-mail` blueprint polls a mailbox with a 0 to 10 urgency score; nothing keeps a record of what was noticed |
| Model-made schedules | Forbidden (H-3) | The agent can create cron jobs (not from inside a cron run) |
| Reviews | Daily briefing and a Sunday review with a "stale" list | A `weekly-review` blueprint (a prompt procedure) |

### 3.8 Channels

| Aspect | John AI | Hermes |
|---|---|---|
| Owner channels | Telegram private chat, bound to a numeric user, chat and bot ID in the keyring; the `john` terminal; one shared command grammar with a parity test | 25+ platforms (Telegram, Discord, Slack, WhatsApp, Signal, SMS, email, Matrix, Teams, ...), an API server, ACP for editors |
| Strangers | Never answered; pairing by a code typed locally | Answered with a pairing code (1 h, 3 pending, lockout after 5) |
| Approvals in chat | Exact one-use approval: action ID, payload hash and nonce, typed or from a one-use button bound to them | `once / session / always` per command pattern; buttons keyed by approval ID |
| Delivery ledger | Every owner message is an outbox action with a receipt | `gateway/delivery_ledger.py` for the bot's own replies, with a "recovered" marker on a re-send |
| Known gaps | Notices lost after a short network outage, held replies never retried, English-only code text (deep review F2, F3, F15) | — |

### 3.9 Interfaces

| Surface | John AI | Hermes |
|---|---|---|
| Terminal | `john` session with skins, banner, menus, `/status` `/tasks` `/why`, a 5-second toolbar; `--json` on status, tasks, why, inbox, doctor | Classic CLI, a React TUI, 105 slash commands, status bar with a context meter |
| Chat while running | Refused: the terminal answers "John is running" whenever `john run` holds the lock (`cli/lazy_ask.py:59-60`) | The dashboard embeds the real TUI |
| Web dashboard | None. The product has no listening port by design | `hermes dashboard` on `127.0.0.1:9119`: Status, Chat, Sessions (FTS), Analytics (tokens, cost per model), Logs, Cron, Skills, MCP, Channels, Pairing, Config, Keys, System, plus Kanban and Achievements plugins |
| Desktop | None | Electron app with a live subagents frame, memory graph, cron pane |
| What neither shows | An obligation board with evidence provenance, an effects ledger per action (proposal, hash, approval, attempts, receipt) | Same |

### 3.10 Effects, approvals and security

| Aspect | John AI | Hermes |
|---|---|---|
| Path to an external effect | Typed `ActionProposal` → canonical payload hash → exact one-use owner approval → atomic dispatch claim → adapter → receipt verifier → obligation transition | The model calls a tool; dangerous shell commands are matched by regex and approved by an auxiliary LLM in the default `smart` mode, or by the user |
| Binding | Approval bound to action ID + payload hash + nonce, owner and channel; a third party writing "approved" is source content | `once / session / always` by pattern; no payload hash or nonce anywhere in the approval code (grep of `agent tools gateway cron hermes_cli` for `payload_hash|action_hash`: no hit) (re-checked) |
| Outcomes | `confirmed`, `known_not_sent`, `unknown`; `unknown` is reconciled by reading the provider back, never retried | Success or error; delivery ledger for replies only |
| Containers | Not applicable: no shell | Approval checks are skipped on container backends, which are the boundary |
| Injection | Third-party text fenced as data with a random per-turn marker; a turn that read it is tainted and loses write tools; triage is tool-free | Context files and memory writes scanned by pattern; web pages and email bodies read by tools are not separately labelled **[unverified]** |
| Owner identity | From the transport binding only, never a model argument | Allowlists and pairing per platform |

### 3.11 Observability, cost and evaluation

| Aspect | John AI | Hermes |
|---|---|---|
| Logs | Rotating file, content-free by construction (class names, counts, IDs), credential mask (`ops/logging.py`); `john logs` | `agent.log`, `errors.log`, `gateway.log`, live tail on the dashboard |
| Usage and cost | Hosted spend file with a month budget and daily cap (`agents/hosted_usage.py`); episodes table with calls used (`db/runs.py`), shown nowhere | Per-session and per-model tokens and cost, `/insights`, dashboard Analytics |
| Evaluation | A controlled experiment as code: conditions C0 and B0–B3 (no memory; authored or learned procedure; with or without bitemporal facts), 16 synthetic development families, plan-15.2 metrics (`evaluation/conditions.py`, `evaluation/metrics.py`). Never run: no numbers exist | About 60 live A/B harnesses for its own plumbing; a batch runner and trajectory export for training; nothing measures proactivity |

### 3.12 Install and operations

| Aspect | John AI | Hermes |
|---|---|---|
| Platform | Windows 11 first; installer without administrator rights; per-user scheduled task with a bounded restart (5 times) | Linux and macOS first; Windows through WSL for the PTY; scheduled task helper |
| Update | `john update` fast-forwards and reinstalls, warns that a running instance keeps the old version; no migration guard (deep review F8) | `hermes update` |
| Doctor | Checks with a fix line each, `--load` runs the model on the GPU | `hermes doctor --fix`, `cron doctor`, `security audit` |

## 4. Claude Code and OpenClaw in brief

- **Claude Code** is a coding harness: subagent role cards with a tool allowlist and their own
  model, worktree isolation, experimental agent teams with a shared task list and dependencies,
  33 hook events, a persisted task list (`TaskCreate`/`TaskUpdate`) with `blockedBy`, plan mode,
  scheduled tasks and Channels (preview). It has no obligation model and its permissions gate tool
  calls on a developer machine, not effects on third parties. Worth taking: role cards as files
  (John already has them), hooks as deterministic guard rails (John's gateway is that idea taken
  further), and an "agent view" with a **Needs input** lane.
- **OpenClaw** is a gateway over 20+ chat apps with Markdown memory (`USER.md`, `MEMORY.md`, daily
  notes, background "dreaming" consolidation), cron automations with run history, and a Control UI
  on `127.0.0.1:18789` (sessions, subagents, automations, usage, approvals, pending questions). Its
  docs say its shared Tasks ledger "has been removed" and that memory "does not enforce policy".
  Its 2026 record (hundreds of malicious ClawHub skills, tens of thousands of exposed instances,
  CVE-2026-25253) comes from vendor reports and is indicative only.

## 5. Positioning

### 5.1 Defensible in front of the teachers

1. **An obligation ledger with temporal facts as the core data model.** None of Hermes, Claude Code,
   OpenClaw, ChatGPT, Gemini or Copilot documents "a duty noticed in an inbound stream, with
   evidence, deadline, state and proof of closure". Hermes' `todo` lasts one session; OpenClaw
   removed its ledger; Claude Code's tasks are the agent's work items.
2. **Effects as transactions, not tool calls.** Typed proposals, approval bound to a payload hash
   and used once, an atomic claim, and three honest outcomes with `unknown` never retried. Nothing
   surveyed binds an approval to a payload hash.
3. **"A finished run is not a finished obligation"**, enforced in the schema.
4. **A source-aware trust boundary.** Third-party text is data, never approval; a turn that read it
   loses its write tools.
5. **Small-model engineering.** Measured silent truncation, counting before every call, thinking
   off per role, a shared episode budget. Hermes cannot run in this setting.
6. **Local by default, with real erasure.** Hosted inference is opt-in with no fallback; erasure
   reaches derived stores.
7. **An evaluation design for proactivity**, which no competitor has, once it produces numbers.

### 5.2 Table stakes (do not sell these as unique)

Telegram and terminal chat, MCP, text skills, SQLite memory, Gmail and Calendar reading, local
models through Ollama, per-role tool lists, approval prompts, learned workflows.

### 5.3 Where Hermes and the others are better

- **Visibility.** Hermes has a dashboard, a desktop app, a Kanban board and live subagent views.
  John has none, so its strongest parts cannot be seen.
- **Task structure and time.** Steps, dependencies, recurrence, timed reminders and editing exist
  in every task manager and partly in Hermes (Kanban, cron). John has one due window per task.
- **Breadth.** Channels, media (voice, vision), tools, providers.
- **Multi-agent.** Real delegation and a visible work queue, against John's invisible pipeline.
- **Interaction.** `/stop`, `/steer`, chatting while the agent runs, streaming.
- **Model quality.** A 4B model is weaker at extraction and planning than any hosted model.

## 6. What to take from Hermes now, and what never

**Take (ranked by value for the defence, all within AGENTS.md):**

1. A loopback dashboard, read-only first (Hermes `hermes_cli/web_routers/`, `web/`), but showing
   what Hermes does not: the obligation board, the evidence chain and the effects ledger.
2. A visible work board for John's own roles, after the Kanban idea: which role ran on which
   obligation, with calls, seconds and outcome. Not a dispatcher of free agents.
3. Persisted steps per obligation with dependencies and a reviewer lane, after Kanban's
   `task_links` and `review` state, owned by code.
4. A memory curator in the shape of Hermes' curator (deterministic phase first, archive rather than
   delete, a ledger), with owner consent and provenance, which Hermes lacks.
5. `/stop` and owner-first scheduling of the model (Hermes' interrupt surfaces), adapted to one GPU.
6. Analytics of local calls and seconds per role, after Hermes' Analytics page.
7. Voice-note transcription on the CPU, after Hermes' transcription providers (process then forget).

**Never take:** a shell or code-execution backend; model-written browser scripts or model-chosen
URLs; logged-in browser profiles; approval by an auxiliary LLM or by pattern class; `session` or
`always` approvals; retries and provider fallback on write paths; model-created schedules; a
send-capable gateway to many platforms; replies to strangers; free-text skills written and
activated without review; the "memory is authoritative" prompt stance.

## 7. What was re-checked

In the Hermes tree at `v0.23.2` the integration owner re-checked: the 64k floor and where it is
enforced; that `/api/memory` returns file sizes only; that no approval code contains a payload
hash; that `todo_list` is an in-memory list; and the Kanban states. Everything else in section 3
about Hermes rests on the research agent's reading of code and docs, with its file paths kept so
anyone can check them. Claims about Claude Code and OpenClaw rest on their documentation; OpenAI
pages could not be fetched, so nothing here depends on them.
