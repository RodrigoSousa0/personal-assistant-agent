# Answering the teachers' feedback: proposals (18 November 2026)

**Status:** proposals only. Nothing here is built or adopted. Every item that touches core types,
the schema, action policy or `uv.lock` is the integration owner's decision (AGENTS.md), and the
items marked **[decision]** also need Rodrigo's answer. Sizes: S under half a day, M one to two
days, L more.

**Inputs:** the deep review of the same day ([deep-review-2026-11-18.md](deep-review-2026-11-18.md)),
the Hermes comparison ([hermes-comparison-2026-11-18.md](hermes-comparison-2026-11-18.md)), and
AD-35 (learned workflows for every action, documents only, waiting on Q1–Q3).

## 0. The feedback, and what is true behind it

| Teachers' remark | What the review found | Proposal |
|---|---|---|
| "The project is too simple" | The project is large (128k lines, about ten model roles, an effects gateway, erasure, an experiment harness) but its depth sits in invariants nobody can see. The owner sees a Telegram bot and a terminal with a flat list. The obligation domain the teachers look at is the thinnest package: `obligations/` is 2,505 lines, under 2% of the code, against 50k lines of install, onboarding, supervisor, terminal and Telegram plumbing. The experiment that would prove value has never produced a number | Sections 1, 3 and 5: show the depth, deepen the task domain, measure |
| "Maybe add multi agents" | It already is a pipeline of single-purpose agents over a shared SQLite blackboard, driven by a deterministic supervisor. But no agent checks another, the one agent-to-agent hop is ceremonial, and none of it is visible | Section 2: name it, make it visible, add the roles that measurably help |
| "What makes it unique from Hermes or Claude Code?" | A defensible answer exists (obligation ledger, payload-bound approvals with receipts, source-aware trust, 8k small-model discipline that Hermes refuses to run on), but it is not demonstrable today | Section 4: one sentence and a five-minute demo that shows it |
| "A better interface that shows more info like the stored memory, tasks etc., like a dashboard" | No memory is shown on any surface; the task timeline exists in code (`ObligationService.history`) but nothing shows it; the terminal cannot even chat while `john run` is running (`cli/lazy_ask.py:59-60`) | Section 1: a dashboard, terminal first, then a loopback web page |
| "The tasks system is too simple" | Correct. One title and one due window, never editable; four verbs; one reminder at 08:00; no steps, dependencies, recurrence, priority or waiting-for; two of seven states unreachable; `next_action` never written | Section 3: tasks v2 on top of the ledger |

## 1. A dashboard that shows what John knows and does

### 1.1 Two surfaces, one view model

1. **`john dashboard` in the terminal (M).** A full-screen Rich `Live` layout, read-only, refreshed
   every 5 s on a background thread as the toolbar already is (`cli/toolbar.py:112`,
   `cli/prompt.py:266-292`). It reads SQLite through WAL readers and the run-status file, so it
   works whether or not `john run` is up. No new dependency, no listening port, no decision record.
   Textual was rejected in design v2 (`john-cli-design-v2.md` §8.1), so stay on Rich.
2. **A loopback web dashboard (L) [decision].** The same view models as JSON, rendered by one
   static page. It is the first listening port in the product, which the Telegram docstring and
   the setup guide say does not exist, so it needs a decision record and a security review first.
   Starlette and uvicorn are already in `uv.lock` as transitive dependencies; the standard library
   `http.server` is enough for a read-only JSON plus static page.

Build the terminal one first. It answers the remark without touching the security model, and the
web page then only renders what the terminal already proves.

### 1.2 Panels, the data behind each, and what is missing

| # | Panel | Existing source | Missing |
|---|---|---|---|
| 1 | **Now**: running or stopped, model (local or Claude), sources OK or failing, quiet hours, approvals waiting | `toolbar_facts`, `build_status_view` / `status_to_json` (`cli/views.py:1146`, `:1260`) | nothing |
| 2 | **Today**: agenda, due today, overdue, waiting on you, source problems | `build_digest` (`channel/briefing.py:331`), `render_digest` (`:442`), `AgendaReader` | nothing (code render, no model call) |
| 3 | **Obligations board**: lanes proposed, active, waiting on me, waiting on others, blocked, done; handle, due, kind, a "prepared" badge, progress when steps exist | `build_tasks_view(show_all=True)` (`views.py:166`), `list_obligations` | kind and preparation state in `TaskItem`; steps (section 3) |
| 4 | **Obligation detail and timeline**: evidence spans with the source they came from, every revision and why, reminders scheduled and sent, preparation draft, proposals, approval, attempts, receipt | `build_why_view` (`views.py:227`), `ObligationService.history` (`obligations/service.py:1012`), `pending_actions` (`channel/status.py:221`) | a view model joining `obligation_events`, actions and reminder `jobs` |
| 5 | **Decisions inbox**: approvals and confirmations waiting, with preview and expiry, and how to approve | `build_inbox_view` (`views.py:326`), `inbox_to_json` (never the nonce) | nothing |
| 6 | **Memory browser**: profile lines and notes with source (owner-stated or derived), last used, history; temporal facts with validity and the message they came from; conversation size; a "forget" button that shows what erasure would reach before it runs | `OwnerNotes.list/history/sources_of` (`memory/notes.py:426`, `:443`, `:467`), `FactRepository.query` (`memory/facts.py:197`), `ConversationLog.count` | a `MemoryView` builder and JSON schema **[decision]**: whether model-derived note text may be shown, since it is written from third-party text |
| 7 | **Agents at work**: each model episode with role, obligation, calls used of 8, seconds of 120, input tokens of 6,144, repairs, local or hosted, outcome category | `EpisodeRepository.list_runs` (`db/runs.py:206`) | an episodes view model; a notice ledger (template, obligation, time, outcome) from `actions` |
| 8 | **Effects ledger**: per action the code-rendered preview, payload hash, who approved and how, attempts, outcome (`unknown` highlighted, with "check by hand"), receipt | `actions`, `action_attempts`, receipts tables | a view model; never a retry button |
| 9 | **Skills and workflows**: on, off, learned when and from which turns, candidates and their validation reports | `SkillRegistry.list_versions` (`skills/registry.py:589`), `WorkflowStore.list_versions` (`workflows/store.py:544`) | a view model |
| 10 | **Sources and tools**: last sync, next due, failures, quarantine, filtered mail counts, MCP servers and their pinned tools | `ToolsOverview` (`ops/tools_catalog.py:124`), `read_status` (`channel/status.py:119`) | nothing |
| 11 | **Usage**: local calls and active seconds per role per day; hosted spend and cap | `month_summary` (`agents/hosted_usage.py:339`), `list_runs` | a daily aggregate |

Panels 4, 7 and 8 are the ones no competitor has. Hermes' dashboard shows sessions, cost and cron,
and only the sizes of its memory files (`hermes_cli/web_routers/ops.py:516-527`). An obligation with
its evidence chain and an effects ledger with three honest outcomes is John's argument made visible.

### 1.3 Rules for the web page (the decision record should say these)

- Bind `127.0.0.1` on a random port; a per-launch token printed by `john dashboard --web` and kept in
  a cookie; check the `Host` header (DNS rebinding); no CORS; `default-src 'self'`; no external
  assets.
- Escape everything: titles, previews, notes and sender handles come from third parties. Text nodes
  only, plus the existing `clean_line` / `strip_controls` rules.
- No secrets: never a token, keyring value, nonce or `Approve:` line. Respect
  `PA_TELEGRAM_MINIMAL_REPLIES`.
- Owner identity from the local trusted configuration (`TrustedChannel.CLI`), never a request field.
- Phase 1 is GET only, read-only connections (`query_only`), no model calls.
- Phase 2 actions (accept, dismiss, done, snooze) build the same slash line through the shared
  router, so the parity test keeps covering them, with a CSRF token.
- Approvals never become one click. Show "approve in Telegram or with `john approve <id>`", or reuse
  the terminal's nonce-suffix check (`cli/session.py:891-908`) with a code issued for that action.

### 1.4 Chat while running

The terminal refuses to answer while `john run` holds the lock. A dashboard that shows everything
but cannot be talked to will feel half done. Two options **[decision]**: (a) the terminal sends the
question to the running supervisor over a local, authenticated pipe and shows the answer (one
writer, one model queue, no second GPU user); or (b) the web dashboard gets a chat box that posts
through the same router. Option (a) is smaller and keeps "no listening port".

## 2. Multi-agent: a role pipeline over the shared ledger

### 2.1 Say what already exists

About ten role cards share one model (`agents/roles.py`), each with its own template hash, typed
output, budget and trust level: chat, owner-facts, skill-learner, briefer, triage, digest,
orchestrator, specialist, labeller and the research reader. They never message each other. Code
routes between them and SQLite is the blackboard: source events, windows, facts, obligations,
preparations, proposals, receipts. That is the "blackboard" architecture and the "prompt chaining
plus routing" workflow from Anthropic's *Building effective agents*, chosen on purpose:

- One GPU means no parallelism, so the main benefit of multi-agent systems (breadth at the cost of
  about 15x tokens, Anthropic's research system) is not available.
- Sequential reasoning tasks lost 39 to 70% with multi-agent variants in the 2025 scaling study
  (arXiv 2512.08296, partly **[unverified]**), and MAST lists 14 multi-agent failure modes.
- What remains valuable at 8k is context hygiene (each role sees only what it needs) and separation
  of duties (a reader that cannot act, an actor that cannot read third-party text).

The teachers should hear it called "a role pipeline over a shared ledger", with that reasoning, and
see it in the dashboard (panel 7).

### 2.2 Fix first (not agents, but they make room for agents)

| # | Change | Why | Size |
|---|---|---|---|
| P0.1 | Owner-first model lock | Owner questions queue first-in-first-out behind background work (`ops/runtime.py:909`, `:2013`); every new role makes that worse | S-M |
| P0.2 | Exact tokenizer, or a meter calibrated downwards with a floor | The meter over-counts about 2x and calibration only raises it (`agents/tokens.py:135`), so roles get half the window | M |
| P0.3 | Replace the ceremonial orchestrator with code routing | Code forces its only decision and discards its text (`agents/runtime.py:1075`, `:1136`): 2 of 8 calls per preparation for nothing | S |

### 2.3 Roles worth adding, each with a measure

| # | Role | Input → output | What it fixes | Cost | Measured by |
|---|---|---|---|---|---|
| P1 | **Task planner** | obligation fields, code-labelled facts, preparation status → `TaskPlan{steps ≤ 6: kind enum, slot enum, due offset}`, no free text | "Tasks too simple": every obligation gets a typed, dated plan with progress (section 3) | 1 call per revision, paid by P0.3 | share of development cases with an actionable dated plan |
| P2 | **Triage critic** (risky windows only) | the triage candidate plus cited spans → `keep | drop | needs_owner` with span IDs | false cancels and wrong links (audit #4 and #5, still open) | 1 call per risky window (non-owner author, group chat, uncertain date, cancel intent) | precision and recall on the evaluation conditions, before and after |
| P3 | **Memory curator** (daily, idle) | owner notes, profile lines, digest items → `MERGE / CONFLICT / STALE` operations | memory only grows today; duplicates and contradictions are never found | 1-2 calls a day | duplicate and conflict counts on a synthetic memory set |
| P4 | **Verifier** (before asking the owner) | proposed action + source evidence → "does the evidence support this?" | a wrong proposal reaching the owner | 1 call per proposal | wrong-proposal rate |
| P5 | **Research agent** (hosted only, opt-in) | one task's question → typed findings with references | the 4B model cannot do multi-step research in 8k | hosted tokens, needs an AD-34 amendment for a larger input cap **[decision]** | task success on research-travel cases |

Rules for every role: typed input pinned from the blackboard, typed output into a proposal row, code
validates and promotes, no free text between agents, one role card with a pinned hash, off the
owner's critical path unless it measurably improves the reply. When the hosted provider is on, run
P2 and P4 on Claude: a different model avoids the correlated errors of a 4B model judging its own
output.

### 2.4 Where more agents would hurt

- Splitting the owner's chat turn across agents: more calls, more latency, more failure points, for
  answers capped near 600 characters.
- Debate between peer agents, dynamic spawning, a model "supervisor" that routes in prose.
- The 4B model critiquing itself with no measured gain. Every role in 2.3 ships with its measure or
  not at all.

## 3. Tasks v2, on top of the obligation ledger

Keep the distinction that makes John different: competitors track **work items the agent does**;
John tracks **obligations the owner has**, with evidence, counterparties and proof. Tasks v2 adds
the structure and time every task manager has, without giving the model any new authority.

### 3.1 Model

| # | Addition | Detail | Decision |
|---|---|---|---|
| T1 | **Material revision vs evidence** | Today every linked message bumps `revision` (`obligations/service.py:280-288`), which cancels pending approvals (`actions/proposals.py:245`), re-arms reminders, starts a new preparation with model calls and a new notice, and blocks receipt closure. Keep `revision` for state, due, title and steps; count evidence separately | [decision] core type + migration |
| T2 | **Editable title and due** | `ObligationRepository.update` cannot write them (`db/obligations.py:258-263`). Owner `/due` and `/rename`; a source message that moves a date becomes a proposed change the owner confirms, instead of a second task | core path |
| T3 | **Steps** (`obligation_steps`) | `kind` from a closed list (check calendar, research, decide, book, pay, submit, confirm, custom), state `todo/doing/done/skipped/blocked`, per-step evidence and receipt, `depends_on`. Steps come from a code template per kind, plus at most 8 typed steps proposed by the planner (P1) that the owner accepts in one tap. A step closes on its own evidence. Progress = done / total | [decision] migration |
| T4 | **Waiting for** | Use the dead `waiting_external` state with `waiting_on` and `follow_up_at`; enter it on the owner's word; leave it when that chat answers or the follow-up reminder fires | — |
| T5 | **Dependencies** | `blocked_by` between obligations ("renew passport" blocks "book flight"); code keeps the dead `blocked` state in sync | [decision] migration |
| T6 | **Defer date** | `defer_until` hides a task until a day; a snooze only moves the reminder | — |
| T7 | **Timed reminders** | `remind_at` from the owner's words through the resolver, never model arithmetic; fixes the 08:00-only rule for a due later in the day | — |
| T8 | **Recurrence** | A closed RRULE subset, set only by a typed owner command or a code-issued one-use confirmation; closing instance N creates N+1 with its own finite reminder, so no standing job exists | [decision] H-3 |
| T9 | **Priority and urgency** | optional owner p1-p3; a code-derived urgency sort (due, kind, amount, waiting on the owner) with an explanation line; never model-set | — |
| T10 | **Areas and projects** | `area` from a closed list the owner can change; `project_id` groups obligations ("Christmas trip": flights, gifts, time off) | migration |
| T11 | **Estimates and time blocks** | `estimate_minutes`; the existing `repair_schedule` and calendar projection (`obligations/planning.py`) propose a calendar block before the due, as a normal calendar proposal. Motion-like, on code that exists and is tested | — |

### 3.2 Commands, tools and views

- Commands: `/due #h <when>`, `/rename #h <text>`, `/dismiss #h` (any open task, fixes audit #16),
  `/wait #h [until <when>]`, `/step #h <n> done`, `/plan #h`, `/repeat #h weekly mon` (typed).
- Chat tools: `task_update(action=reschedule|wait|step_done|…)` and a read tool `task_plan(T#)` with
  code-rendered lines.
- Tainted turns **[decision, AD-30 amendment]**: a task decision in a turn that read third-party
  text becomes a one-use confirmation card, as calendar writes already do, instead of "say `/new`
  and ask again" (deep review F7).
- Views: `/tasks` grouped by state with filters (`waiting`, `area:study`, `week`, `all`); `/plan #h`
  with a progress bar; the board and detail panels of section 1; a weekly review that adds "waiting
  on others", "no next step" and "overdue more than 7 days, close?".

### 3.3 Order

| # | Item | Value | Size |
|---|---|---|---|
| 1 | Fix the task bugs first: `/forget chat` wiping owner tasks (F1), dismiss any task (F6), revision split (T1) | high | S, S, M |
| 2 | Editable due and title, "date moved" proposals (T2) | high | S-M |
| 3 | Steps with per-step evidence, `/plan`, progress (T3) plus the planner role (P1) | high, answers the remark directly | M |
| 4 | Board and detail panels, read-only | high for the defence | S-M |
| 5 | Waiting for, timed reminders, defer (T4, T7, T6) | medium-high | S each |
| 6 | Time blocks from estimates (T11) | medium-high, distinctive | M |
| 7 | Recurrence, dependencies, areas, urgency (T8, T5, T10, T9) | medium | M |

## 4. What makes John unique: one sentence and a demo

**Sentence.** "Hermes and Claude Code are general agents that run whatever the model decides inside
a permission mode, on large hosted models. John is a commitments system: it turns what other people
ask of you into tracked obligations with evidence, prepares the next step, and acts only through a
code-enforced approval bound to the exact payload and a receipt read back from the provider,
locally, on a 4B model with an 8k context that Hermes refuses to run on."

**Five-minute demo** (every step exists or is in sections 1 to 3):

1. A synthetic WhatsApp chat about Christmas arrives (`john fixture run`). The dashboard's board
   shows a new proposed travel obligation; its detail shows the quoted span, the source message and
   the resolved date with its zone.
2. The agents panel shows which roles ran (triage, digest, specialist), with calls and tokens used
   of the budget.
3. The planner's steps appear: check calendar ✓, research options ✓, owner decides, owner books,
   confirmation seen. Progress 2/5.
4. A moved meeting (`john fixture g2`): the decisions inbox shows the proposal with its hash; a
   replayed or third-party "approved" is refused; the approved move is dispatched once and read back;
   the meeting closes on the receipt while the study deadline stays open.
5. The effects ledger shows an `unknown` outcome that is reconciled by reading the provider back,
   never retried.
6. "Forget this chat": the memory browser shows what erasure will reach (index, vectors, stored
   replies), then shows it gone.

## 5. Evidence instead of architecture: run the experiment

The evaluation harness already encodes the right ablation: C0 (no history, no learned profile, no
procedure) against B0–B3 (authored or learned procedure, with or without bitemporal facts), over 16
synthetic development families with plan-15.2 metrics (detection precision, primary recall, timely
recall, closure recognition and precision, on-time closure). It has never run.

1. Run the development split on the laptop's local model for C0, B1 and B3 (integration owner only,
   one GPU job at a time, hosted provider refused by design). Report it as development evidence, not
   a result: the cases are visible to everyone.
2. Add one condition for the role pipeline (P1 planner, P2 critic) and report the difference with
   its denominators.
3. Put the numbers on the dashboard's evaluation line and in the defence.

This is the cheapest way to answer "too simple" with a measurement no competitor publishes.

## 6. Connectors that add visible value

From the connectors review, ranked for the defence (each through the existing gateway):

1. **Two-way Google Tasks (or Microsoft To Do) sync**: obligations become provider tasks with a
   read-back receipt; completion in the provider closes the obligation. Shows the receipt machinery
   on a second provider. Needs the `tasks` write scope **[decision, H-7]**.
2. **Voice notes, transcribed on the CPU** (faster-whisper int8), processed then forgotten (AD-31).
   Today voice notes and photos are dropped without a reply.
3. **Outlook and Microsoft 365** through Graph delta queries, same adapter shape as Gmail.
4. **A real flight data source** behind the typed `FlightOption` (today the only site is
   synthetic, audit #38).
5. **Home Assistant through the planned `MCP_EFFECT_MAP`**: one or two reviewed effects with exact
   approval and a state read-back receipt, an "acts in the world" demo without a generic tool.

## 7. A plan to the 6 December milestone

AD-35 Q3 names 6 December. A realistic order for two people, smallest risk first:

| Week | Work | Proves |
|---|---|---|
| 18–22 Nov | Fix-first bugs from the deep review (F1, F8, F2, F4, F22, F5, F6, F10, F9); P0.3 orchestrator to code | the base is reliable |
| 23–27 Nov | `john dashboard` (terminal), panels 1–5 and 8 read-only; memory view model (panel 6) | "better interface", "stored memory" |
| 28 Nov–2 Dec | T1, T2, T3 steps plus P1 planner; panels 3–4 show progress | "tasks too simple", "multi agents" |
| 3–5 Dec | Development-split evaluation run (C0, B1, B3, plus the role-pipeline condition); demo rehearsal | evidence, uniqueness |
| after | web dashboard (needs its AD), P2 critic, recurrence, Google Tasks sync, AD-35 phase 1 | |

## 8. Decisions needed from Rodrigo

1. Split material revision from evidence appends (T1): which consumers pin which counter.
2. `obligation_steps` migration and the step kinds (T3); planner role card (P1).
3. A loopback web dashboard as the first listening port (1.1, 1.3), or terminal only.
4. Whether model-derived note text may appear in the memory browser (panel 6).
5. Chat while `john run` runs: local pipe to the supervisor, or a web chat box (1.4).
6. Tainted-turn task decisions as one-use confirmation cards (AD-30 amendment, 3.2).
7. Recurrence by typed confirmation under H-3 (T8).
8. Hosted research agent with a larger input cap (P5, AD-34 amendment).
9. Google Tasks write scope (section 6, H-7).
10. The evaluation run on the laptop GPU before the defence (section 5).
