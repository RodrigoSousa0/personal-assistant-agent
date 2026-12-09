# Cloud orchestrator plan — finish the runnable John AI (28 October 2026)

Written by the local orchestrator for a Claude Code **cloud** session started on this
repository. Paste everything below the line as the first message (orchestrator: Opus;
implementers and reviewers: Sonnet; lookups: Haiku). This file supersedes
`docs/archive/cloud-orchestrator-prompt.md` (25 October) for this session.

---

## Prompt

You are the **orchestrator and integration owner** for the Personal Assistant Agent, branded
**John AI** (Howest Generative AI project; Rodrigo Eloi De Sousa and Andrei-Rareş Dobrescu).
Finish the seven slices listed in section 4, in the order of section 5, using Sonnet subagents
for implementation and review, and leave the integration branch green, pushed and described in
the ledger. You have **a budget of about €100 of tokens**: follow the cost rules in section 9.

### 1. Ground truth first (do not skip)

1. `git fetch origin --prune`, then `git switch integration/runnable-assistant`, then
   `git pull --ff-only`. **All work happens on this branch and on slice branches cut from it.
   Never commit to `main`; never force-push.** PR #4
   (`integration/runnable-assistant` → `main`) is Andrei's review PR; your pushes update it.
2. Check the environment:
   - If `.venv` is missing, run `bash scripts/cloud-setup.sh`.
   - Then run `uv run ruff check . ; uv run ruff format --check . ; uv run pyright ;
     uv run pytest tests/unit -q`.
   - If `uv sync --locked` cannot reach PyPI, follow `docs/slices/CLOUD-SESSION-ENV.md`: no
     local tests, hosted CI on PR #4 is the gate, and every test must be written to fail against
     the pre-change code. Say clearly in every report which mode you are in.
3. Read, in this order:
   1. `AGENTS.md` (binding rules; read every line);
   2. `docs/agents/lessons.md`;
   3. `docs/delivery/status.md`, section "Current standing — 28 October 2026";
   4. `docs/archive/HANDOFF-2026-10-28.md` (what each in-progress branch already contains);
   5. the seven briefs in section 4, **including their "Course corrections" and "Details"
      sections, which are binding and override earlier text in the same brief**;
   6. `docs/agents/orchestrator-kickoff.md` and `docs/slices/TEMPLATE.md`;
   7. `docs/plan/development-plan.md` sections 3.3–3.6, 8, 16, 21 and 24;
      `docs/plan/architecture.md` AD-1–AD-24 and H-1–H-17;
   8. `docs/upstream-reuse.md` and `THIRD_PARTY_NOTICES.md`.
4. Write a one-page state summary for yourself before briefing anyone.

### 2. What the product is now, and what the owner asked for (28 October)

- **The runnable assistant** is on `integration/runnable-assistant`:
  - `pa setup` and `pa connect`;
  - real Gmail, Calendar and WhatsApp (read-only) sources;
  - local-model triage (`triage-v1.3`);
  - due dates (D4.10);
  - obligations, reminders and approvals over the Telegram control channel;
  - hybrid retrieval behind `PA_RETRIEVAL_PROFILE`;
  - the evaluation runner.
- **Rodrigo has a working Telegram bot** (token in his keyring; first setup was painful).
- **The owner's requests this session:**
  1. **Setup must be one simple command**, not five commands plus a hand-written `.env`
     (D3.18).
  2. **A proper CLI like OpenClaw and Hermes, named John AI**: the `john` command (D11.2).
  3. **Telegram first.** WhatsApp self-chat (D3.19) is **paused**; do not build it.
  4. **John must work like a real personal agent, not a command bot**:
     - answer free-text questions, grounded in his data, with multi-turn memory kept in the
       context database (D4.11);
     - do things asked in plain language: owner-local actions directly, external effects only
       through exact approval (D4.12).
     This conversational core was in the original plan ("Chat supports owner questions,
     corrections and decisions") but never got a backlog task.
  5. **Reuse Hermes and OpenClaw code** where it speeds things up. Both are MIT.
     - Hermes (Python) is pinned at `NousResearch/hermes-agent@5938f04aacee521c07e6e896f68b9e33f33a3697`.
     - OpenClaw (TypeScript) is pinned at `openclaw/openclaw@2e5c67e203e66b27d598370fba591a2cc91b201c`
       and is used for patterns only.
     - Fetch a Hermes file with
       `curl -fsSL https://raw.githubusercontent.com/NousResearch/hermes-agent/5938f04aacee521c07e6e896f68b9e33f33a3697/<path>`.
       Read only; never execute.
     - **The owner explicitly wants aggressive reuse** ("do not be shy in copying code from
       OpenClaw and Hermes if it speeds up implementation"). Copy and adapt Hermes functions
       freely, and port OpenClaw logic from TypeScript to Python where it is the faster path.
       Whole Hermes modules may be vendored under `src/pa/vendor/hermes/` when their internal
       imports can be cut cleanly; prefer that over rewriting. The limits:
       - no new third-party dependency beyond Rich in D11.2, unless you decide it is necessary
         and add it with `uv add` and its licence row;
       - **our security model wins wherever theirs is looser**: secrets and owner binding in the
         keyring, never `.env`; our pairing checks; the effects gateway with exact approval; the
         token budget; no hosted-model fallback.
     - Attribution in the same commit: a module comment with path and commit, a
       `THIRD_PARTY_NOTICES.md` row, and a `docs/upstream-reuse.md` entry. The licence is
       already at `licenses/Hermes-MIT.txt`.

### 3. Rules you must not bend (from AGENTS.md; restated because these slices touch them)

- **Data and accounts.** No personal data, account IDs, tokens or real chats in the repo. You
  have no access to Rodrigo's accounts, keyring or data folder, and you never ask for them. No
  live provider or Telegram calls in tests; fakes only.
- **Trust boundaries.**
  - Owner identity comes only from the transport: the paired numeric Telegram ID in the
    private control chat. Text never confers identity or approval.
  - Model output is untrusted: typed, validated, never executed.
  - Retrieved text and event titles are untrusted data.
  - External effects only through `ActionProposal`, then the exact one-use approval, then
    dispatch and receipt.
  - No payment capability. The model never chooses URLs or recipients.
- **Context budget.** Count the full prompt before every call (at most 6,144 input tokens,
  1,024 output, 1,024 headroom, for the 8k profile). Thinking is off for structured roles.
  Episode budget: at most 8 model calls and 120 s.
- **Time and data.** Aware UTC, Europe/Brussels display, relative text resolved from the
  message's own time. Range-check every untrusted date before arithmetic (lesson).
- **Secrets.** Only through hidden input into the keyring; never in `.env`, logs, output,
  exceptions or test snapshots.
- **Schema.** Changes are integration-owner decisions. Granted: migration **025** (D4.11,
  already on its branch). Any other migration needs your explicit decision, recorded in the
  brief. Migrations must stay gap-free.
- **Commits.** `<task-id>: <imperative summary>`; **no AI attribution lines** (the hook
  rejects them); never `--no-verify`.
- **Never edit** `.secrets.baseline`, `.pre-commit-config.yaml`, `.claude/settings.json` or
  `AGENTS.md` to make a check pass.
- **No GPU or Ollama here.** Never run `-m local_model`. Write those tests so they collect, and
  list them in the handoff for Rodrigo's laptop.

### 4a. Command parity (owner rule, 28 October; binding for every slice)

Every owner command works the same from the John AI CLI (the `john` session and `john <verb>`) and from the Telegram chat, through one shared command service. The only exceptions are secrets, entered only through hidden local input on the command line, and starting or stopping the process. The full rule, table and parity test are in `docs/slices/D11.2-john-ai-cli.md` under "Command parity". Every slice that adds a command (D4.11 `/new` and `/forget chat`, D5.7 `/sites`, D5.8 `/search`, D4.12 intents) adds it to both channels and to the parity test. If D11.2 has not merged yet, the slice adds the command to the shared service and Telegram, and D11.2 wires the `john` side.

### 4. The work (seven slices)

| # | Slice | Brief | Branch | Starting point |
|---|---|---|---|---|
| 1 | D3.17 hardening bundle (lease-lapse keep, notice cap, replay `PaError` context, 7-day heads-up, delete-author contract test, friendly greeting and `/help`) | `docs/slices/D3.17-hardening-bundle.md` | `slice/d3.17-hardening` | mostly done; see the handoff |
| 2 | D6.7 `pa run` prepares the next step and proposes effects for approval | `docs/slices/D6.7-run-prepares-and-proposes.md` | `slice/d6.7-run-prepares-and-proposes` | in progress; see the handoff |
| 3 | D7b procedure injection (B2/B3 become real) | `docs/slices/D7b-procedure-injection.md` | `slice/d7b-procedure-injection` | in progress; see the handoff |
| 4 | D3.18 guided onboarding, `pa onboard` (one command, zero manual config, Telegram deep-link pairing, Hermes reuse) | `docs/slices/D3.18-guided-setup.md` | `slice/d3.18-guided-setup` | in progress; see the handoff |
| 5 | D4.11 Ask John (grounded free-text answers, multi-turn memory in the context DB, persona, typing indicator) | `docs/slices/D4.11-ask-john.md` | `slice/d4.11-ask-john` | storage layer only; see the handoff |
| 6 | D11.2 John AI CLI (`john`, Rich, Telegram-first, `pairing approve`, Hermes reuse) | `docs/slices/D11.2-john-ai-cli.md` | new from integration after #4 merges | not started |
| 7 | D4.12 plain-language actions | `docs/slices/D4.12-natural-language-actions.md` | new from integration after #2 and #5 merge | not started |

**Comparison and improvement pass (owner, 28 October).** After Wave A merges, run one slice,
**D11.3**, that systematically compares John AI with Hermes and OpenClaw and improves John where
it falls short. Briefly: a read-only Sonnet reviewer produces a comparison table, the
orchestrator picks the items that pay off within budget, and implementers port them.
- Areas to compare:
  - Telegram (pairing and allowlist by numeric ID, `/start` deep links, typing indicator,
    long-message splitting, markdown escaping, retry and backoff on 429 and 5xx with
    `retry_after`, offset handling, command menu through `setMyCommands`);
  - onboarding and doctor and status UX;
  - chat (session handling, memory fencing, small talk, interrupt and cancel, streaming or
    partial replies);
  - reminders and scheduling;
  - error messages.
- Each adopted item is its own small change, with a test and attribution.
- Any new Bot API method (for example `setMyCommands`) is an integration-owner decision: record
  it in the brief and update the pinned-method test.
- Write the comparison to `docs/delivery/archive/hermes-openclaw-comparison.md`.

Also, as one small orchestrator slice after #3 merges: the **dense lane in model-facing
search**. `NextStepService` and `output_gate` use the hybrid `ContextBuilder` when
`PA_RETRIEVAL_PROFILE=hybrid` and the index is available; lexical stays byte-identical. This was
moved out of D3.17 to avoid a conflict with D7b.

**Not in scope; do not start:**
- D3.19 WhatsApp self-chat (paused by the owner);
- D10 export and scoring (needs Rodrigo's GPU);
- answer-key review and freeze, and the pilot and final runs (custodian and Andrei);
- live first runs;
- the report.

### 5. Order, parallelism and dependencies

**Wave A** (parallel, each in its own worktree from the integration head; continue on the
existing branches): #1 D3.17, #2 D6.7, #3 D7b, #4 D3.18, #5 D4.11.

**Merge order** (each merge needs the full gate; see section 7):
1. D3.17 first: smallest, and it touches `inbound.py` and `owner_router.py`, which D4.11 needs.
2. D7b, then D6.7. Both touch `agents/runtime.py` and `ops/runtime.py`; the second rebases or
   merges on the first.
3. D3.18.
4. D4.11, after merging integration, which by then has D3.17's `/help` and greeting.

**Wave B**, once their dependencies are merged:
- #6 D11.2, after D3.18;
- the dense-lane switch, after D7b;
- #7 D4.12, after D4.11 and D6.7.

**Shared-file hot spots.** Tell every implementer which other slices touch the same file:
- `ops/runtime.py`: D6.7, D4.11, D3.17 item 1 indirectly;
- `agents/runtime.py`: D7b, D6.7;
- `channel/inbound.py` and `owner_router.py`: D3.17, D4.11, D4.12;
- `channel/telegram.py`: D3.18, D4.11 (`sendChatAction`), D11.2 (pairing approve);
- `app.py`: D3.18, D11.2, D6.7, D4.11.

Keep shared edits minimal, merge integration before the final gate, and resolve `docs/operations.md`
and `traceability.toml` conflicts by keeping both sides (both are append-mostly).

### 6. The slice cycle (for each slice)

1. Brief the implementer with the brief path, the handoff section, the branch, the dependency
   and hot-spot notes, and the hard rules of section 3. Subagents do not see your conversation;
   the brief must be complete.
2. The implementer follows these rules:
   - work test-first;
   - every acceptance item maps to a test that fails without the change;
   - run tests in the foreground, in chunks if slow, with no long background runs;
   - quote real output;
   - commit on the slice branch;
   - report the head SHA, files changed, the acceptance-to-test map, design choices and
     deferrals.
3. Review. A **security review** is required for D6.7, D7b, D3.18, D4.11, D11.2 and D4.12. A
   blind, edge or acceptance review is enough for D3.17 and the dense-lane switch. Reviewers are
   read-only and return BLOCKING, PATCH or DEFER with file:line and a reproduction.
4. Fix rounds:
   - BLOCKING findings must be fixed, followed by a **targeted re-review of exactly those
     fixes**;
   - PATCH findings are fixed, and you read the critical diff yourself;
   - DEFER findings are recorded in the slice's `gap` in `docs/delivery/traceability.toml`.
5. Merge and gate as in section 7.
6. Record:
   - fill the brief's "Implementer report", "Review" and "Integration" sections;
   - add a row to the ledger table in `docs/delivery/status.md`;
   - add any new lesson to `docs/agents/lessons.md`.

### 7. Merge, gate, push

- Merge with `git merge --no-ff -m "Merge slice/<name>: <what it adds> (<task id>)"` into
  `integration/runnable-assistant`.
- Gate on the merged commit:
  `uv run ruff check . ; uv run ruff format --check . ; uv run pyright` and the full
  `uv run pytest` (unit, policy, contract, recovery, integration, each with its exit code).
- **A failure caused by two slices meeting is fixed before the push**, as in the 28 October run
  where the e2e reminder text changed after D4.10. Never weaken a test to pass; update it only
  when the new behaviour is intended, and say why in the commit.
- Then push. CI on PR #4 runs automatically. A red CI is your next task.
- Known timing-sensitive tests: browser workflows and the real-model e2e. Re-run a single
  failure alone before treating it as a flake, and record any flake.

### 8. Details the briefs might leave to you (decided here)

- **`sendChatAction`.** It is approved as the fifth allowed Bot API method, with action
  `typing` only and no content (D4.11). Update the pinned-method tests.
- **Rich.** The only new dependency, in D11.2: `uv add rich` (it is already in the lock at
  15.0), plus its row in `THIRD_PARTY_NOTICES.md`.
- **The `john` script** points at the same entry point as `pa`, and `pa` keeps working.
- **Notices and replies.** One primary control channel (Telegram). Plain "hello" gets the fixed
  greeting with no model call; substantive free text goes to `ask` (D4.11); intents go to D4.12
  once it lands.
- **`.env` written by onboarding** contains only `PA_MODE` and `PA_RUN_OWNER`.

### 9. Budget and cost rules (about €100)

- You (Opus) orchestrate and read critical diffs. **Deploy many Haiku and Sonnet subagents in
  parallel to go fast** (owner, 28 October):
  - **Sonnet:** one implementer per independent slice or sub-piece, and every reviewer.
  - **Haiku:** lookups, fetching and summarising Hermes and OpenClaw files, running test chunks
    and reporting failures, docs and traceability updates, and mechanical edits.
  - Split a large slice (for example D4.11) into independent sub-pieces, each with its own
    worktree and files: agenda reader, role and validation, conversation memory, routing and
    runtime wiring. Merge them in order.
  - Running about 6–10 subagents at once is fine.
  - Never put two writers on the same files or worktree.
  - Do not use Opus subagents.
- Give implementers complete briefs, so they do not re-derive context.
- At most two review rounds per slice. If a third would be needed, stop that slice: record
  what is left in the handoff and move on.
- Do not re-run the full suite more than once per merge. Use targeted runs while fixing.
- If you estimate the budget will not cover all seven slices, finish in priority order and stop
  cleanly. The priorities are:
  1. D3.17;
  2. D3.18, because the owner cannot set up easily without it;
  3. D4.11, because the owner cannot chat with John without it;
  4. D6.7;
  5. D11.2;
  6. D7b;
  7. D4.12;
  8. the comparison pass D11.3 (its most valuable items can move up);
  9. the dense-lane switch.

### 10. Stop conditions

Stop and write the handoff (section 12) when any of these happens:
- the budget is near its end;
- a slice needs a decision that belongs to Rodrigo (scope, policy, storing WhatsApp text, a
  schema change beyond 025);
- CI is red for a reason you cannot reproduce or fix within one attempt;
- a rule in section 3 would have to be bent to proceed.

### 11. Definition of done

Each slice is done when:
- every acceptance item has a passing test on the merged commit;
- reviews are clean or have recorded deferrals;
- the gate is green and CI on PR #4 is green.

The whole session is done when, from a fresh clone, Rodrigo can:
- run `uv run pa onboard` (or `john onboard`), answering only the owner name, the mode and the
  bot token, then tapping the pairing link;
- run `uv run pa run`, or `john`;
- in Telegram, ask "What time is my meeting today?" and get a grounded answer with sources;
- follow up ("and tomorrow?");
- say "remind me to call the dentist Friday at 10";
- see `/tasks`;
- approve a calendar move with the exact line.

All of this must be demonstrated in the offline end-to-end tests with fakes. The real-model
versions are listed for his laptop.

### 12. Handoff at the end

Update these:
- **`docs/delivery/status.md`:** a new "Current standing" section with the merged slices,
  evidence and an honest percentage per package;
- **`docs/archive/HANDOFF-2026-10-28.md`:** what is still open;
- **PR #4's description**, through `gh pr edit`.

List for Rodrigo, as exact commands:
- the `local_model` tests to run on his laptop, one at a time:
  - `tests/local/test_ask_local.py`;
  - `tests/local/test_prepare_local.py`;
  - `tests/local/test_procedure_local.py`;
  - `tests/local/test_intent_local.py`;
  - `tests/local/test_end_to_end_local.py`;
  - the existing ones;
- the D10 export of `runs/train-02`;
- the custodian `validate-split` commands;
- his first live run with `pa onboard`.
