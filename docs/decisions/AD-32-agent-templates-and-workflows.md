# AD-32: An agent template and a workflow for every model task

- **Status:** proposed 2 November 2026. This is Rodrigo's idea, and the orchestrator worked out the details.
  - Rodrigo, 2 Nov: "the model should have agent templates and workflows in md files for most of its tasks. For example, an agent template to handling WhatsApp messages and context sources with a workflow. An agent template to handle and manage the context database with workflow".
  - The defaults below are the orchestrator's, and Rodrigo may change any of them.
- **Builds on:**
  - AD-30 §3: the `john.agent.md` template;
  - AD-31: chats are input, not memory;
  - the AGENTS.md rule "Guide the model with templates, not with code".
- **Affects:** triage, digest, specialist and orchestrator, labeller, skill author, a new librarian and a new briefer.
- **Evaluation:** the SUT freeze (`pa.evaluation.sut_freeze`) and the owner decision of 2 Nov, "changes to evaluated roles: all before the pilot".

## 1. Problem

**Only the chat agent has a template.** Every other model task keeps its guidance in a Python string, and the order of its steps lives only in the code that calls it:
- the triage prompt is `SYSTEM_PROMPT` in `src/pa/ingest/triage_prompt.py`;
- the specialist's is `SYSTEM_INSTRUCTIONS` in `src/pa/agents/prompt_compiler.py`;
- the labeller's, skill author's and prepare step's prompts are each in their own module.

This causes three problems:
- **Hard to read.** Rodrigo and Andrei cannot read or tune a task without reading Python.
- **Hard to explain.** The report cannot show "what John AI is told to do" in one place.
- **Logic in code.** The AGENTS.md rule to guide the model with templates is kept for one role out of seven.

**Nothing curates the context database.** AD-31 turns every chat into typed digest items (people, preferences, plans, owner facts), next to temporal facts, obligations, memory chunks and owner notes. Nothing tidies these up, so over weeks:
- duplicates pile up ("Ana" and "Ana Lima");
- values contradict each other (two home airports);
- plans go stale after their date.

The chat pack can then only state *coverage*, not *quality*. Rodrigo asked for "enough context that the model doesn't guess", and a store full of near-duplicates and contradictions works against that.

## 2. Decision

### 2.1 Two file kinds, both package data

All of these files are read-only and hashed.

**`templates/<name>.agent.md`: who the model is for one task.**
- The format is the one `john.agent.md` already uses: a provenance comment, then frontmatter (`name`, `version`, `role`, `tools`), then a body that is sent as the system prompt.
  - The body holds one role line, short rules each followed by its "Why:", and the output contract by field name.
  - `tools` lists names that must be a subset of the code allowlist for that role, or `none` for a tool-free role.
- The prompt version is the content hash, and the role card pins it.

**`workflows/<name>.workflow.md`: the ordered steps of one job.**
- Frontmatter:
  - `name` and `version`;
  - `trigger`, which is informational only, because code decides when a workflow starts;
  - `max_calls` and `max_seconds`, its share of the episode budget.
- The body has one `## Step N: <title>` section per step. Each section holds single-line keys:
  - either `agent: <template>` or `code: <registered step>`;
  - `input: <named context sections>`;
  - `output: <typed record>`;
  - `next:` with optional `when <field> = <value>: step M` lines.
- An agent step may add a short `Guidance:` paragraph. It is sent with that step only.

```markdown
---
name: read-source
version: 1
trigger: staged source window (worker)
max_calls: 3
max_seconds: 60
---
## Step 1: Gate
code: dedup_change_gate
next: when changed = false: end
## Step 2: Triage
agent: triage
input: window, earlier_window
output: TriageResult
next: when owner_must_act = true: step 3 / otherwise: step 4
## Step 3: Ledger
code: ledger_upsert
## Step 4: Digest
agent: digest
input: window, known_people
output: DigestItems
Guidance: Keep only what will still matter next week.
## Step 5: Index and mark processed
code: index_and_mark_processed
```

### 2.2 Code runs the workflow; the model runs one step

BMAD v6 has the model run its own workflow interpreter (`core/tasks/workflow.xml`): it reads every step and executes them in order. A 4B model with 8,192 tokens cannot carry that, and the instructions would compete with the evidence for the 6,144-token input budget. From BMAD we keep the part that fits a small model, its step files with **just-in-time loading**: one call sees one step's guidance and nothing else.

Code owns everything else:
- when a workflow starts;
- the step registry: a `code:` step is a Python function registered by name, so a workflow can only name registered steps;
- validating each typed output;
- branching, on typed fields only;
- budgets, writes, retention, erasure and dispatch.

Progress is stored in the job ledger (`steps_completed`), so a crash resumes at the next step. A finished step is never re-prompted for unchanged input, which the worker rule already requires.

### 2.3 What a file cannot do

These are checked by tests at import and in `john doctor`:
- Every `agent:`, `code:`, `output:` and `input:` name resolves in a registry. A file cannot add a tool, a code step, a capability, a write path or a context section.
- An agent's `tools` is a subset of its role card's allowlist in code.
- The static budget holds: the summed `request_limit` of the agent steps is at most `max_calls`, and that is at most the episode budget (8 calls, 120 s).
- Branches compare a typed field with a literal. Nothing matches the owner's or the model's natural language (AGENTS.md).
- No model-facing capability edits a template or a workflow (AGENTS.md, AD-30). The chat skills the model writes (AD-30) stay text in the database. They can reveal existing tool schemas through progressive disclosure, never add one.
- Templates are in English. Behaviour in any language comes from the rules ("reply in the owner's language", "copy quotes, never translate").

### 2.4 Catalogue

| File | Kind | Replaces or adds | Evaluated |
|---|---|---|---|
| `john.agent.md` | agent | exists (AD-30) | no |
| `triage.agent.md` | agent | `triage_prompt.SYSTEM_PROMPT`, moved byte-identical first | **yes** |
| `digest.agent.md` | agent | new in D3.21 (AD-31) | no (pilot decides) |
| `librarian.agent.md` | agent | **new**, §3 | no |
| `preparer.agent.md` | agent | specialist and orchestrator instructions, byte-identical first; then the planned 5-to-1 call merge | **yes** |
| `briefer.agent.md` | agent | **new**: morning briefing and weekly review text | no |
| `labeller.agent.md`, `skill-author.agent.md` | agent | moved byte-identical | labeller yes |
| `read-source.workflow.md` | workflow | the worker's implicit order for WhatsApp, Gmail and calendar windows: gate, triage, ledger, digest, index, mark processed (AD-31's retention clock starts here) | yes (its triage step) |
| `curate-memory.workflow.md` | workflow | **new**, §3 | no |
| `prepare-obligation.workflow.md` | workflow | the D6 path: pin snapshot, read calendar, preferences and offers, preparer, verify, notify with the one-tap button | yes |
| `morning-briefing.workflow.md`, `weekly-review.workflow.md` | workflow | **new**: the proactive loop, with quiet hours as a code step (D6.5 gap) | no |
| `first-chat.workflow.md` | chat workflow | **new**: "getting to know you" | no |

**A chat workflow** is offered to the chat agent like a skill. Code keeps its `steps_completed` in `chat_state`, and each turn the pack carries the current step's guidance only, at about 100–150 tokens. The template budget of 400 tokens and the tool budget of 2,000 are unchanged.

## 3. The librarian: managing the context database

**What it is for.** It keeps the context database small, consistent and honest, so the chat pack fits 6,144 tokens and says "I don't know" or asks, instead of choosing between two contradicting items.

**When it runs:**
- in idle worker time, under the model lock;
- after `read-source` has produced new items;
- at most once every 6 hours (`PA_CURATE_HOURS`);
- with a budget of 2 calls.

**What code does first.** Code selects at most 12 candidates. Every rule below is structural; none reads language:
- items about the same entity or key with the same predicate (exact match, or dense similarity above a threshold);
- conflicting values for one predicate;
- plans whose date has passed;
- person records that share a handle under different names.

**What the model returns.** At most 5 typed operations:
- `merge(ids, text)`;
- `supersede(old_id, new_id)`;
- `expire(id, reason)`, where `reason` is one of `past`, `replaced` or `duplicate`;
- `alias(person_id, person_id)`;
- `ask_owner(ids, question)`.

**What code then checks and enforces:**
- Every ID comes from this run's candidate set, as a short alias such as `M1`, so provenance is structural.
- The text keeps within the existing caps.
- A merged item carries the **union of the sources** and the **lowest trust** of its inputs. Erasing any one source still removes it (AD-31 erasure).
- `owner_stated` notes and profile lines are **never** changed by the librarian. It can only `ask_owner` about a conflict with one.
- Obligations, actions and calendar data are out of its reach. It has no tools.
- Every operation writes history, the same way owner notes do (migration 029). Nothing deletes provenance.
- `ask_owner` becomes one question with buttons, under the existing open-question budget. It is never a silent pick.

**Untrusted input.** The candidate text is third-party data. It is fenced, and Qwen special tokens are stripped from it, as for triage.

**What the owner sees.** The coverage line in the chat pack gains "memory tidied <date>", and `john status` shows the last run.

**Where it comes from.** Adapted from Hermes's background review and curator (`agent/background_review.py`, `agent/curator.py`, MIT). Hermes's curator archives and never deletes, and so does this one. Hermes lets the model edit freely; here every change is a typed operation validated by code.

## 4. Evaluation and freezing

- **Byte-identical first.** Moving an evaluated role (triage, preparer, labeller) into a file must not change the text sent to the model.
  - A test renders the old string and the new template body and compares the sent bytes.
  - The SUT freeze hashes the sent text, so its hash stays the same.
- **Wording changes.** Any later change is a new version, measured on the laptop and recorded in `docs/probes/`. The order is the one Rodrigo set on 2 Nov: "all before the pilot".
- **The freeze covers workflows.** For an evaluated workflow, the file, its registry names and its static budget join the SUT freeze.

## 5. What does not change

These stay in code:
- the dedup and change gate;
- the permission gateway and the action path;
- approvals and confirmation tokens;
- token counting and budgets;
- retention and erasure;
- dispatch and the receipt verifier;
- owner identity.

Templates and workflows only guide the model and order the steps; code still decides whether anything happens.

## 6. Order of work

Each slice starts after D3.21 and D4.17c+d have merged, because those slices own the same files.

1. **TPL-1: runtime.**
   - The workflow parser, step and section registries, runner, static checks, and a `john doctor` line listing the templates and workflows with their hashes.
   - `tools: none` support.
   - The byte-identical moves of triage, labeller and skill author.
   - `read-source.workflow.md` driving the existing worker order. No behaviour change, which is proved by the existing worker and recovery tests.
2. **TPL-2: the librarian** and `curate-memory`.
3. **TPL-3: `preparer.agent.md`** and `prepare-obligation`. The byte-identical move comes first, then the specialist merge with a laptop measurement.
4. **TPL-4: the briefer**, with the morning briefing, the weekly review and quiet hours.
5. **TPL-5: `first-chat`**, the chat workflow.

## 7. Provenance

All MIT; recorded in `THIRD_PARTY_NOTICES.md` and `docs/upstream-reuse.md` when the files land:
- **BMAD-METHOD v6:** step-file workflows, just-in-time step loading, and `stepsCompleted` progress (`src/bmm/workflows/2-plan-workflows/create-prd/workflow.md`), plus the agent file shape.
- **Hermes Agent:** the background memory review and the curator.
- **OpenClaw:** bootstrap files as data, not instructions.
