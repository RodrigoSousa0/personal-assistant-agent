# Deep review, 18 November 2026

Owner request (Rodrigo, 18 Nov 2026), after the teachers' feedback ("project is too simple",
"maybe add multi agents", "what makes it unique from Hermes or Claude Code?", "a better interface
that shows more info like the stored memory, tasks etc. like a dashboard", "the tasks system is too
simple"): "run a deep review and dive of this app, compare it with hermes, the harness, memory,
chat, connectors, everything to the smallest detail. Dont change any code only docs. Look for
improvements, bugs, problems etc. Use graphify to get a review the code better."

**No code, test, schema, policy or setting changed.** No Status or Mode in the package table
changes. Three documents came out of this review:

- this one: what is wrong and what is strong, with evidence;
- [hermes-comparison-2026-11-18.md](hermes-comparison-2026-11-18.md): John against Hermes Agent,
  Claude Code and OpenClaw, area by area;
- [teacher-feedback-proposals-2026-11-18.md](teacher-feedback-proposals-2026-11-18.md): what to build
  to answer each remark, with the decisions Rodrigo must take.

## 1. Scope and method

- **Code:** `main` at `38e2b94` (v1.1.0). The uncommitted AD-35 documents of the same day were read
  for context and not touched.
- **Graph:** graphify built a knowledge graph of `src/pa` from the syntax tree (334 Python files)
  plus the 11 agent templates and fixture pages: 11,947 nodes, 86,740 edges, 229 communities. It ran
  locally; no code left the machine. Section 3 reports what it shows.
- **Five code reviews**, each read-only, each verifying earlier audit items on `main` before
  repeating them: harness and agent runtime; memory, retrieval and ingest; chat, owner channel and
  terminal; connectors, MCP and effects; tasks, obligations, workflows and skills. Some ran throwaway
  reproductions against temporary databases outside the repository.
- **Two research passes:** a source-level inventory of Hermes Agent `v0.23.2`, and a survey of Claude
  Code, OpenClaw, the proactive assistants, multi-agent evidence, task systems and agent dashboards.
- **Integration owner checks:** every high finding below was re-read in the code (marked
  **checked**); two were reproduced again (**repro**). Findings only traced by a reviewer are marked
  **traced**; plausible readings that depend on runtime conditions are **plausible**.
- **Gate on `38e2b94`**, Rodrigo's laptop, 18 Nov: `ruff check` clean, `ruff format --check` 965
  files, `pyright` 0 errors, `pytest tests/unit tests/policy tests/contract tests/recovery`
  **7,984 passed, 153 skipped, 0 failed** (8 min 27 s). The full suite (about two hours) was not run.

## 2. Summary

**Verdict.** The base is sound where it matters most: no effect bypasses the gateway, approvals are
bound to the payload and used once, `unknown` is never retried, owner identity comes from the
transport, every model call is counted before it is sent. Those held up under five independent
reviews, as they did in the 9 November audit.

**The problems are of three kinds:**

1. **Ledger and delivery bugs** that lose or corrupt what the owner relies on: `/forget chat` renames
   every task the owner created to "Source erased" (F1); a new-task notice is lost for good after
   about a minute without network and reported as `failed=0` (F2); every linked message bumps an
   obligation's revision, which cancels pending approvals and re-runs preparations (F4); after 256
   dated windows of one kind, every preparation touching that fact slot fails for good (F22);
   `john update` can migrate the schema under the running assistant (F8).
2. **Features that exist but do nothing.** In the default install most memory machinery is off:
   the retrieval profile is `lexical`, past conversation is never recalled, the chat digest is
   written and never read (F27). A D7 procedure the owner switches on is never used (F12). The
   orchestrator's only decision is forced by code (section 5). Two of seven obligation states and
   `next_action` are never written.
3. **A product surface far thinner than the engine.** The task domain is 2,505 lines, under 2% of
   the code; the owner sees one title and one due date per task, four verbs and a reminder at 08:00.
   No memory is visible anywhere. The terminal cannot chat while `john run` is running. The
   evaluation harness has never produced a number. This, more than missing features, is why the
   teachers read the project as simple.

**Fix first** (details in section 4):

| Order | ID | What | Severity |
|---|---|---|---|
| 1 | F1 | `/forget chat` wipes the titles of owner-created tasks and cancels their pending actions | high |
| 2 | F8 | `john update` migrates under a running `john run`; no backup before a one-way migration | high |
| 3 | F2 | New-task notices and reminders lost for good after a short outage or a token rejection | high |
| 4 | F4 | One revision counter for evidence and material change: approvals cancelled, preparations re-run, noise | high |
| 5 | F22 | Candidate facts grow without bound; at 256 a slot breaks every preparation that reads it | high (delayed) |
| 6 | F5, F6 | Anyone's "X is cancelled" cancels another open task; an extracted task cannot be dismissed | high |
| 7 | F10 | The reconciler starves once 50 unresolvable `unknown` actions exist | medium |
| 8 | F9 | A token fix does not reach the confirmation cards and the chat agent until a restart | medium |
| 9 | F23, F24 | Erasure triggers blank John's own past replies and cancel unrelated pending answers | medium-high |
| 10 | F7 | The chat agent cannot act on any task that came from a message | high (usability) |

## 3. What the graph shows

| Measure | Value |
|---|---|
| Files, symbols, edges, communities | 345 files (334 Python), 11,947 nodes, 86,740 edges, 229 communities (9 Nov: 10,513 symbols, 41,208 edges, 199 communities, with `scripts/`) |
| God nodes (degree) | `PaError` 2,854, `ErrorCategory` 2,599, `TrustedContext` 1,934, `Store` 1,665, `Clock` 1,646, `ConnectionState` 800, `RuntimeMode` 671, `TrustedChannel` 671 |
| Largest communities | Telegram + inbound (447), evaluation runner + prepare (400), Telegram + onboarding (325), proposals + calendar writer (312), Gmail + retention (283), WhatsApp bridge (276), hosted model + usage (250), learned workflows (216) |
| `core` | fan-in 18 packages, fan-out 0 |
| `ops` | fan-out 16 packages; two-way dependencies with 9 |

**Readings.**

- **The invariants are load-bearing in the structure.** The five most connected symbols are the
  typed failure, its category, the trusted owner context, the single store and the injected clock.
  "Typed failures, never an empty success", "owner identity from trusted context" and "aware UTC from
  one clock" are not conventions here; nearly everything depends on them.
- **`core` is clean**: everything imports it, it imports nothing.
- **`ops` is two packages in one.** It holds low-level infrastructure (`config`, `secrets`, `paths`,
  `file_lock`, `recovery`, `deletion_manifest`) and the top of the application (the supervisor,
  install, onboarding). So `db` imports `ops.recovery` and `ops.deletion_manifest`
  (`db/store.py:21`, `:24`, `:90`; `db/repositories.py:41`), and `channel` and `connectors` import
  `ops.install.owner_command` (`channel/telegram.py:166`, `channel/confirmations.py:82`,
  `connectors/google_auth.py:55`, and three more). `channel` also imports the terminal layer, which
  the README calls presentation only (`channel/commands.py:74`, `channel/bare_commands.py:34`,
  `from pa.cli.voice import source_name`). Low severity, but a split into `ops.infra` and `ops.app`
  and moving two text helpers would make the layering honest (F36).
- **Where the code is** (lines of Python): `ops` 21,991, `cli` 14,325, `channel` 13,970, `agents`
  12,662, `memory` 11,199, `connectors` 8,852, `evaluation` 8,128, `workflows` 7,002, `db` 4,629,
  `web` 3,790, `skills` 3,745, `actions` 3,632, `mcp_client` 3,273, `core` 3,236, `ingest` 2,544,
  **`obligations` 2,505**, `browser` 1,001, `mcp_servers` 313. Tests: 182,104 lines.
- **A false lead, recorded so nobody chases it:** the graph's top "surprising connection" linked a
  `CapabilityId` in `actions/adapters.py` to the one in `core/models.py`, which would break "shared
  records exist once". It is an import (`actions/adapters.py:26`), not a second definition.

## 4. Findings

Severity: critical, high, medium, low. Each row says where an earlier audit already recorded it.
Every audit item named here was re-checked on `main` and is still open.

### 4.1 Tasks and the obligation ledger

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F1 | high | **`/forget chat` renames every owner-created task to "Source erased"** and cancels its pending actions, while the task's own text stays stored. Owner tasks are stored with the control chat as `connection_id`/`resource_id`, which chat messages share, and the erasure trigger redacts every obligation of the chat. The docstring promises the opposite (`obligations/service.py:614-616`) | `obligations/service.py:710`; migration `010_erasure_derivatives.sql` (`erase_obligation_and_run_text`); `011_actions_gateway.sql:174-217` | **repro** (temporary database): title `Source erased`, the `evt_ownertask_…` event still `retained` with the text. New |
| F4 | high | **Every linked message bumps the revision**, even a pure evidence append (`plan_link`). Every consumer pins it: a pending approval becomes `stale_revision` (`actions/proposals.py:245-246`), the reminder is re-derived, a new preparation runs with model calls and sends a new "prepared" notice, and a receipt can no longer close the obligation (`service.py:982`). Root cause of the open `todo.md` noise item | `obligations/service.py:280-288` | **checked**. New |
| F5 | high | **Anyone's "X is cancelled" cancels another open task.** A cancel needs no owner authorship; when the named obligation is already closed, `decide()` falls through to "the one open candidate" (Christmas cancelled twice cancels Easter) | `ingest/triage.py:328-336`; `obligations/service.py:149-156` | repro by the reviewer. Audit #4, sharper case |
| F6 | high | **An extracted task cannot be dismissed**; `/done` records a false completion, and the next message with the same key reopens it | `channel/commands.py:612-629`; `service.py:157-166` | traced. Audit #16 |
| F7 | high (UX) | **The chat agent cannot act on tasks that came from messages.** They are only counted in the context pack; reading them taints the turn; task tools refuse in a tainted turn; the tainted reply taints the next three turns. "What are my tasks?" then "accept the Christmas one" ends in "say `/new` and ask again" | `agents/chat_context.py:739-774`, `:966-970`; `agents/chat_tools.py:958`, `:1099`, `:1136-1142` | traced. New; the rule is intentional, its cost was not recorded |
| F17 | medium | **Title and due can never change.** `update` does not write them, the owner has no reschedule or rename, and a source message that moves a date creates a second task while the old one keeps reminding | `db/obligations.py:258-263`; `chat_tools.py:1089-1095` | traced. Root cause of audit #15 |
| F18 | medium | **A timed due on a later day is reminded only at 08:00 that day**, never near the time (a Friday 15:00 due pings at 08:00 and never again) | `obligations/reminders.py:85-115` | computed by the reviewer. New |
| — | medium | Active extracted tasks never retire; "Overdue" grows without bound | `obligations/staleness.py:164` | Audit #14 (owner decision B) |
| — | low | An undated mention links into a dated task; a contact's invite flips the owner's confirmed task to tentative; CANCELLED → PROPOSED bypasses the transition table; `waiting_external` and `blocked` are never entered; `waiting_user` has no exit but `/done`; quiet hours hold a snooze; snooze and Later can move a reminder past the due silently; `next_action` is never written; date-only tasks sort by creation time in chat; chat snooze makes the model write ISO dates | `service.py:167-171`, `:278`, `:398-411`; `channel/quiet_hours.py:93-104`; `reminders.py:381-430`; `chat_tools.py:926`, `:1030` | traced. Audits #5, #6, #19; the rest new |

### 4.2 Owner channel, delivery and terminal

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F2 | high | **New-task notices and reminders are lost for good after about 60–90 s without network, or after a token rejection.** Only a blocked bot and a 429 are a hold (`_note_refusal`); a connection error or a 401 uses one of the 3 attempts with no delay. A notice out of attempts drops out of the notice query, the report says `failed=0` and health stays ok | `channel/telegram.py:1666-1677`; `actions/outbox.py:120-128`; `channel/new_task_notices.py:75-76`; `ops/runtime.py:2658` | **checked**; reviewer's scratch test passed. Reminder half is audit #9 |
| F3 | medium | Command replies and chat answers that meet a flood wait or a blocked bot are dropped and never retried | `channel/inbound.py:623-626`, `:818`; `ops/runtime.py:2383-2387` | traced. Audit #8 |
| F9 | medium | **A token fix does not reach the real caches.** `_reopen_channel` resets `self._nl` and `self._chat`, which nothing reads since D4.17c; `_confirmations` and `_chat_agent` keep the old adapter, so confirmation cards fail with 401 until a restart. The apparent fix is a no-op | `ops/runtime.py:1201-1202` (only assignments of those names); caches at `:889`, `:894`, `:2343-2346`, `:2454-2468` | **checked**; found by two reviewers independently. Audit #21 |
| F15 | medium-low | Code-written text is English even for a Portuguese owner although a PT label table exists, and the terminal regex-parses those English lines (`cli/voice.py:498`), which blocks translating them; Telegram `/tasks` stops at 10 open tasks with no `/tasks all` | `channel/commands.py:131`; `channel/new_task_notices.py:258`; `channel/notifications.py:368` | traced. New |
| F19 | medium | "Skill learned" and "workflow offer" notices ignore quiet hours, and their one-use buttons expire after 10 minutes: a 3 am ping with a dead Undo | `ops/runtime.py:2155`, `:2212` | traced. New |
| F20 | medium-low | The morning briefing re-sends the "Suggested task" notice for every proposal, so a held notice and its briefing copy arrive a minute apart; the per-obligation daily budget in `todo.md` is implemented nowhere | `channel/briefing.py:766-800` | traced. `todo.md` item |
| F33 | low-medium | Owner questions queue first-in-first-out behind background work already waiting for the model lock | `ops/runtime.py:909`, `:2013` | traced. October item 6, partly done |
| — | design | **The terminal cannot chat while `john run` is running**: `LazyAsk.answer` returns `RUNNING_LINE` whenever the instance lock is held, so all proactive messages and all conversation go through Telegram | `cli/lazy_ask.py:59-60` | **checked** |
| — | low | `setup.md:346` overclaims what minimal-replies mode hides; `/why` shows contacts' sender handles even then (`commands.py:798`); the typing indicator can stop for good (`telegram.py:1764-1772`); voice notes and photos are dropped with no reply; a terminal turn and a starting `john run` can both use the GPU (`cli/ask.py:132-138`) | as listed | traced. New |

### 4.3 Harness and agent runtime

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F12 | medium | **A D7 procedure the owner switches on is never used.** `_skill_work_step` drafts and validates it and `_workflow_offer_step` offers "Switch on", but the specialist is built without `procedures=`, production runs condition B1, and `PinnedProcedures` is never constructed in `src/` | `ops/prepare.py:823-834`, `:172`; `ops/runtime.py:2173-2190` | **checked** (`grep "PinnedProcedures(" src/pa`: no hit). Audit #40 recorded the dead code; it now has an owner-facing button |
| F13 | medium | **The chat budget ignores the owner message's length.** The pack has a fixed 2,250-token share and the message is cut by characters, not tokens: a 2,000-character Portuguese message plus a full pack is estimated at 6,093 tokens, leaving 51 for tool results; about 1,500 Chinese characters fail before any call. The test that promises 1,000 tokens for tool results leaves the message out | `agents/chat_context.py:92`; `agents/chat.py:76`, `:447`; `tests/unit/test_chat_budgets.py:75` | computed with the project's meter by the reviewer. New |
| F16 | medium | **A direct chat calendar write can be dispatched later, silently.** `dispatch_approved` sends every READY owner-approval action, including a direct chat write its own turn did not send; the turn said "Not done", the event appears minutes later, and asking again creates it twice | `ops/prepare.py:1009-1042`; `actions/proposals.py:464-466`; `actions/outbox.py:186-189`; `agents/chat_tools.py:680-688`, `:738-739` | traced by two reviewers. New |
| F34 | medium | The specialist must call `calendar_busy` with a window it writes, with no retry; a date without an offset fails that revision's preparation for good | `agents/handoff.py:79`; `mcp_servers/context.py:120-127`; `ops/prepare.py:835-861` | plausible. New |
| F32 | low-medium | `_skill_work_step` and `_honing_step` skip the hosted-wait check, so a wait closes a leased learning review for good, against the v1.1 release notes | `ops/runtime.py:2173`, `:2722`; `skills/learning.py:430-447` | traced. New |
| — | low-medium | An effect call written as text twice is dropped with no "Not done" line, so the model's prose can claim the effect (`agents/chat.py:330-349`); a graceful stop during a preparation ends that revision's preparation for good (`agents/runtime.py:993-1007`) | as listed | traced. New |
| — | medium | Still open from 9 November: the silent-cut tripwire refuses any reply reporting 4,090–4,106 prompt tokens (#11); a chat calendar delete cannot be asked again (#34); edit tools have `max_retries=0`, so one invalid argument ends the turn (#36); smaller model-layer items (#37) | `agents/request_guard.py`; `chat_tools.py:862` | re-checked by the reviewer |

### 4.4 Memory, retrieval and ingest

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F22 | high (delayed) | **Candidate facts grow without bound and then break preparations.** Triage publishes one candidate `obligation.<kind>.when` fact about the owner per dated window, keyed per window, never superseding. `FactService.query` raises `budget_exhausted` once a slot has more than 256 mutation rows (`MAX_KNOWN_MUTATIONS`), and the main context path does not catch it, so every preparation whose fact queries include that slot fails, the flagship travel one included, with no repair. The same growth pushes real facts out of memory search (`memory_index.py:181-197`, `LIMIT 3000` before filtering candidates) | `ingest/publication.py:211-224`, `:275`; `memory/facts.py:32`, `:225-247`; `agents/context_builder.py:410` (uncaught; only the secondary path at `:494-497` catches) | **checked** (cap and uncaught path); growth traced, not run end to end. New |
| F23 | medium-high | **Pushing out a note blanks John's own past replies.** Every reply cites every note shown in its context; when a full list evicts a note, trigger 030 blanks every reply that showed it | `agents/chat_context.py:604-607`; `agents/chat_state.py:270-282`; `memory/notes.py:703-708`; migration 030 lines 46-60 | confirmed by the reviewer's run. New |
| F24 | medium | The reply-erasure triggers cancel and blank **all** pending owner answers whenever any old reply cited the erased item; their condition never refers to the action row | migration 025 lines 86-148; 030 | traced. New |
| F25 | medium | In the default profile, the context and `search` report "none matched (complete)" even when the search failed or every word was a stop word | `agents/chat_context.py:242`, `:258`, `:872`; `agents/chat_tools.py:1173` | traced. New |
| F26 | medium | An edited WhatsApp message stays searchable in both versions: retrieval never checks the current revision | `memory/chunk_index.py:149-153`; `memory/retrieval.py:286` | traced. Related to audit #15 |
| F27 | medium (design) | **Most memory machinery is off in the default install.** The default profile is `lexical` (`ops/config.py:250-251`): no typed-memory recall, no `search(memory)`, no dense lane, no neighbouring messages. `ConversationLog.related` has no caller, so John sees only the last three exchanges. The chat digest costs a model call per WhatsApp window and retention waits for it, but its reader `digest_items` has no caller, though after 7 days it is the only trace of what was said. The time-range filter of migration 026 is never given a range | `memory/conversation.py`; `memory/digest.py:306`; `ingest/digest.py:377` (writer only) | **checked** (default and missing callers). New |
| F28 | medium | Nothing writes owner-stated notes, so the travel preparation never receives the owner's notes (`ops/notes_profile.py:36-51`) and every note can be evicted; `OwnerNotes.touch` is never called, so "least recently used" is really oldest-written; the 3,575-character caps are about four times what the 480-token context share can show, and notes that do not fit are reachable by no tool | `memory/notes.py` | traced. New |
| F29 | medium | Model control tokens such as `<|im_start|>` pass through hybrid search results (`ask_memory.py:270` uses `ask_text.quote`) and the triage prompt (`triage_prompt.py:90-97`); the lexical path strips them | as listed | traced. Audit #31 |
| F30 | low-medium | The owner-facts pass stores model text with no check that it is grounded in the message; single-valued keys are overwritten ("my sister moved to Porto" can become `home_city: Porto`) | `agents/owner_facts.py:164-216` | plausible (model-dependent). New |
| — | medium | Still open: Gmail search text kept after its body is dropped (#28); the deletion manifest skips forgotten notes (#29); backups keep erased text (#27); slow `/forget chat` (#30) | | re-checked by the reviewer |

### 4.5 Connectors, MCP and effects

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F10 | medium | **The reconciler starves.** It takes the 50 oldest `unknown` actions by `updated_at`; a still-unknown reconcile writes nothing, so the same rows stay oldest. Telegram notices and deletes (payload erased) can never be resolved, so once 50 exist, a lost calendar create is never confirmed and `/status` counts unknowns for ever | `ops/runtime.py:2794-2799`; `actions/outbox.py:410-422`; `channel/telegram.py:1740-1742`; `actions/outbox.py:562-571`; `channel/status.py:172-183` | **checked**. New |
| F11 | medium | **All-day events cannot be moved or deleted from chat, and the owner is told the event is gone.** `_event_from` reads only `dateTime`, so an event with `date` parses as missing | `connectors/calendar_write.py:343-359`; `actions/calendar_events.py:402-403`; `agents/chat_tools.py:812-814` | **checked**; confirmed by the reviewer's offline run. New |
| F14 | medium | An owner-added MCP tool still runs in a tainted turn with arguments that may come from third-party text; `web_search` refuses in that case | `agents/chat_mcp.py:272-308`; compare `agents/chat_web.py:108` | traced. Audit #32 |
| F21 | medium | Disconnecting or pausing WhatsApp leaves the live bridge logging new text, and the scrub follows a stale cursor | `ops/runtime.py:1897-1910`; `connectors/neonize_bridge.py` | traced. Audit #7 |
| F31 | low-medium | Gmail's HTML-to-text keeps hidden text (`display:none`) that the web extractor drops, so the injection scan's hidden-text and comment flags can never fire for mail | `connectors/gmail_http.py:118-150`; `web/extract.py:95-103` | confirmed by the reviewer's offline run. New |
| — | low | A move confirmed later by reconcile never closes its obligation (`ops/runtime.py:2811-2817`); the live WhatsApp bridge is not rebuilt after a connect failure (`neonize_bridge.py:1494-1499`, `:1753-1756`, plausible); the MCP server name `nul` passes validation and then crashes `john mcp add` on Windows (confirmed on the laptop); `write_private` has no lock between the bridge and `john sources` (`whatsapp.py:291-301`); confirmation tokens sit in clear in the notice payload until a sweep, while the docs say only the hash is stored | as listed | traced. New |
| — | medium | Still open: Gmail archive counts as a delete (#13, owner decision A); a Gmail rebuild keeps deleted mail live (#17); owner lines misread at bridge start (#18); smaller pipeline items (#20); boundary items (#33); flights are synthetic only (#38) | | re-checked by the reviewer |

### 4.6 Operations, tests and structure

| ID | Sev. | What goes wrong | Where | Evidence |
|---|---|---|---|---|
| F8 | high | **`john update` can break the running assistant.** `Database.__init__` migrates unconditionally, with no instance-lock check, so the first newer `john` command after an update upgrades the schema under the running old `john run`, whose next connection hits `_refuse_newer`; `john update` only prints a warning. No backup is taken before a migration, although migration 035 is documented as one-way | `db/connection.py:145-152`, `:100`, `:113-131`; `cli/lifecycle.py:201-205` | **checked**. Audit #3 and part of #30 |
| F35 | low | The 10 contract tests against the real WhatsApp library never run: `neonize` is the optional `whatsapp` extra, and neither the local gate nor CI (`uv sync --locked`, `.github/workflows/ci.yml:97`) installs it, so they skip with "No module named 'neonize'" | `pyproject.toml:35-37`; `tests/contract/test_neonize_bridge.py` | **checked** (gate output). New |
| F36 | low | Layering: `ops` is both infrastructure and application top; `channel` imports the terminal layer (section 3) | as in section 3 | graph plus grep. New |
| — | low | `docs/limitations.md` is still the 25 October ledger (audit #39); hosted CI has not run tests since 3 November (billing) | | |

## 5. Design problems behind the findings

1. **One revision for everything.** F4, the notice noise, cancelled approvals and the closure race
   all come from one counter used for evidence appends and material changes.
2. **Erasure triggers select too widely.** F1, F23 and F24 are the same pattern: a conservative
   chat-wide or citation-wide selection reaches records the owner did not mean to forget. A forget
   preview (what will be touched) would have shown all three.
3. **Built, then not wired.** The memory lanes (F27), D7 procedures (F12), `next_action`, two
   obligation states, the time-range filter. Each is tested in isolation and absent at run time.
   A small "wiring test" per feature (the production builder passes it, the run uses it) would catch
   this class.
4. **The orchestrator is ceremony.** Code forces `ask_specialist` and discards the orchestrator's
   text (`agents/runtime.py:1075`, `:1136`): 2 of 8 calls per preparation. The pipeline is
   multi-agent in substance, but no agent checks another (proposals, section 2).
5. **The token meter over-counts about 2x** (2 November laptop probe) and calibration only raises
   it (`agents/tokens.py:135`). Roles use about half the 8k window; the specialist sees about 3 KB of
   context. That limits every quality improvement.
6. **Taint is right but blunt for tasks.** It protects writes after third-party reads, but it also
   makes the flagship's own obligations impossible to manage in conversation (F7).
7. **Holds are too narrow.** Only 429 and a blocked bot pause delivery; every other transient error
   spends attempts (F2, F3, audit #9).

## 6. Status of the earlier reviews

**October comparison** ([hermes-openclaw-comparison.md](hermes-openclaw-comparison.md), 15 items):
10 done, 3 partly done (4 cooldown: holds still too narrow, F2; 6 typing and priority: no `/stop`,
no owner-first lock, F33; 7 catch-up: digest and "was due" done, backoff schedule not), item 11
superseded by AD-30, item 15 done without raising the 1,500-character cap.

**9 November audit** ([audit-2026-11-09.md](archive/audit-2026-11-09.md), 41 items): the 10 November round
fixed findings 1 and 2 and others outside that list (performance, hermeticity, the agenda taint
rule). Re-checked and still open on `main`: #3 (F8), #4 (F5), #5, #6, #7 (F21), #8 (F3), #9 (F2),
#11, #13, #14, #15 (F17, F26), #16 (F6), #17, #18, #19, #20, #21 (F9), #27, #28, #29, #30, #31 (F29),
#32 (F14), #33, #34, #36, #37, #38, #39, #40 (F12). Owner decisions A to D are still open.

## 7. Strengths (keep them, and show them)

- **Effects are transactions, not tool calls.** A code-rendered preview covered by the payload hash,
  approval bound to action, hash, nonce, owner and channel, one atomic claim, three honest outcomes,
  `unknown` reconciled by reading the provider back, idempotent creates at the provider, consent
  that dies when the connection changes.
- **The obligation ledger.** Evidence spans checked against the stored source inside the write
  transaction; per-window idempotent links; revision compare-and-set; full history;
  `CHECK (state <> 'closed' OR receipt_id IS NOT NULL)`; an owner "done" labelled as such, never
  passed off as a provider receipt.
- **Reminder engineering.** DST-correct wall-clock arithmetic (25 Oct 2026 tested), per-revision
  suppression, a catch-up digest with "was due" labels, no double send across crashes, a strict
  snooze parser that asks instead of guessing.
- **Small-model discipline.** Counting on the final wire before every call, thinking off per role,
  a shared episode budget, typed outputs with at most two repairs, no hidden retries anywhere.
- **Owner identity before text.** Telegram routing checks chat, sender, forward, quote, edit and
  replay fields against the keyring-held binding before any text is read; strangers get no reply.
- **Erasure by identity** into derived stores, with a deletion manifest for restores (gaps listed).
- **Content-free logs** by construction, with a credential mask as a second layer.
- **One grammar for Telegram and the terminal**, held by a parity test; formatting built by code,
  so the model cannot fake a result line.
- **An experiment design** for proactivity with explicit denominators, which no competitor has.

## 8. What was not verified

- Nothing ran on the GPU, the real Claude API or a live account; all live behaviour is inferred
  from code and earlier probes.
- The full offline suite was not run; the fast suites were.
- F22's growth to 256 rows was traced, not driven end to end; F34 and the WhatsApp reconnect are
  plausible readings.
- Whether Google honours `If-Match` on `events.delete`, whether Gmail history paging can skip
  records, and whether whatsmeow reconnects by itself after a connect failure remain open questions.
- Hermes facts rest on its code at `v0.23.2`; five of them were re-checked by the integration owner
  (comparison, section 7).
