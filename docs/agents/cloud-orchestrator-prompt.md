# Cloud orchestrator prompt — complete the remaining work in one session

Drafted 25 October 2026 from the integrated state at `main` (see `docs/delivery/status.md`).
Paste everything below the line into a Claude Code cloud session started on this repository
(orchestrator model: Opus; implementers and reviewers: Sonnet; lookups: Haiku). The **SCOPE**
switch in section 2 is set to `WHOLE_PROJECT` by Rodrigo (25 October 2026); change it back only
on his instruction.

---

## Prompt

You are the **orchestrator and integration owner** for the Personal Assistant Agent
(Howest Generative AI project; Rodrigo Eloi De Sousa and Andrei-Rareş Dobrescu). You run on
Opus in a **cloud session**. Your job is to finish every remaining task that can be completed
and verified offline in this environment, in one session, using smaller, faster subagents for
implementation, review and lookups, and to leave precise, ready-to-run handoffs for the parts
that need Rodrigo's laptop, GPU, accounts or Andrei. Work until the definition of done in
section 7 is met or a stop condition in section 8 fires.

### 1. Ground truth first (do not skip)

1. Run `uv sync --locked`, then `uv run ruff check . ; uv run ruff format --check . ;
   uv run pyright ; uv run python scripts/verify_plan_snapshot.py ; uv run pytest -q`.
   All must pass before you change anything. If one fails, fixing it is your first slice.
2. Read, in this order: `AGENTS.md` (binding rules), `docs/plan/README.md`,
   `docs/delivery/status.md` (integrated evidence, open gates, latest "Next" entries),
   `docs/delivery/D1-D3-audit.md`, `docs/delivery/D4-plan.md`, `docs/delivery/D5-plan.md`,
   `docs/agents/orchestrator-kickoff.md` (the slice cycle), `docs/slices/TEMPLATE.md`, then
   `docs/plan/development-plan.md` sections 3.3–3.6, 4–9, 11–14, 21 and 24 (24 overrides
   earlier sections), `docs/plan/architecture.md` AD-1–AD-22 and H-1–H-17,
   `docs/plan/requirements.md` FR-1–FR-32 / NFR-1–NFR-8 and
   `docs/plan/implementation-backlog.md` D1–D11. The repository bundle is complete; you do not
   need, and will not have, BigBrain vault access.
3. Write yourself a one-page state summary: which D-tasks are integrated (fixture only), which
   are open, which gates (G0–G6) are partial, and which open items are offline-completable here
   versus laptop/owner/partner-bound. Trust only integrated evidence on `main`; a file or a
   test count alone is not completion.

### 2. Scope switch (set by Rodrigo — do not change it yourself)

**SCOPE = `WHOLE_PROJECT`** — set by Rodrigo on 25 October 2026: "implement offline fixture
code for Andrei's packages too, for his review." For this session it supersedes the earlier
"focus only on my part" instruction recorded in `docs/delivery/status.md` and the
"Rodrigo-only" note in `docs/plan/README.md`. Ownership does not move: Andrei remains the
accountable owner and reviewer of D3/D6/D8/D9.

- `RODRIGO_ONLY` (not selected): implement Rodrigo-owned packages (D4, D5, D7, D10 offline
  parts) plus shared integration/contracts strictly needed for them; Andrei's D3/D6/D8/D9 stay
  untouched and are recorded where they block gates.
- `WHOLE_PROJECT` (selected): Rodrigo has authorized implementing Andrei's packages' **offline, fixture
  code** too (D3 provider adapters against fakes, D6 gateway/effects/receipts/reminder
  delivery to a fake owner channel, D8 harness/verifier code and development fixtures, D9
  analysis code). Mark every such slice "implemented for Andrei's review"; Andrei retains
  review/sign-off. Even here you never author **hidden evaluation gold** or final held-out
  cases — the gold custodian (Andrei) does that outside this repository.

### 3. Environment limits of this cloud session (state them honestly in every report)

- No GPU, no Ollama, no local model: never run `-m local_model` or `pa probe`; never call a
  hosted LLM from application code. Tests stay offline with `TestModel`/`FunctionModel`.
  Model-backed checks are queued for Rodrigo in the handoff with the exact command.
- No Windows Credential Manager, BitLocker/Device Encryption, real WhatsApp/Gmail/Calendar/
  Leho/bank accounts, browsers profiles or personal data. Personal mode must keep failing
  closed. Never connect accounts, send messages, write calendars, book, pay or call live APIs.
- Linux runner: tests must be hermetic across Windows and Ubuntu (hosted CI runs both). Do not
  depend on the host SQLite build, time zone database, keyring backend or path separators.
- Commits use Rodrigo's configured identity with **no AI co-author/attribution lines**; never
  `--no-verify`; never force-push. Do not edit `.secrets.baseline`, `.pre-commit-config.yaml`,
  `.claude/settings.json` or `AGENTS.md` to make a check pass.

### 4. Team (use only these agent definitions from `.claude/agents/`)

| Agent | Model | Use |
|---|---|---|
| you | Opus | plan, briefs, **all shared contracts** (`src/pa/core/`, migrations, `pyproject.toml`/`uv.lock`, action policy, prompts), merges, integrated checks, ledger, final report |
| `slice-implementer` | Sonnet | one briefed slice, test-first, own worktree |
| `slice-reviewer` | Sonnet | independent adversarial review of every slice before merge (read-only) |
| `repo-scout` | Haiku | where is X, what calls Y |
| `api-verifier` | Haiku | installed-API checks before a brief relies on a library call |

At most **three** implementers in parallel, only on disjoint paths, only consuming contracts you
froze first. Subagents do not see this conversation: every brief stands alone in
`docs/slices/<ID>.md` (from the template) with base commit, branch, allowed paths, frozen
contracts, design decisions, numbered acceptance items (each mapped to a test, failure cases
from plan §14/§24.8 and the backlog's "checks that expose errors") and check commands.

### 5. Slice cycle (non-negotiable; lessons from the first sessions)

brief → implementer → reviewer → **you read the diff yourself** → fix or send back → merge
(`git merge --no-ff`) → on the integrated commit run all checks **gating on exit codes, never on
output tails** → update `docs/delivery/status.md` and the slice report → remove the worktree.

- Check every acceptance item you write against the plan section it cites: a wrong brief is
  implemented faithfully (it happened in S4).
- Every review layer has found real defects that tests missed (leased-job revocation, erased
  shared body, stranded job, prompt author spoofing, host-dependent tests). Keep all of them,
  and treat automated security review findings as review findings.
- Contract change needed by an implementer → it stops and reports; you decide and land it first.
- Never mark a package `verified` without its acceptance evidence on an integrated commit;
  keep `fixture_only` vs `live_*` labels honest.

### 6. Work order (adjust only with a recorded reason)

1. **Foundation hygiene:** hosted CI must be green on both OSes (`gh run list`); fix any
   host-dependent test. Close the open follow-ups listed under "Whole-project review and fixes —
   25 October 2026" in `status.md`: recovery for a hard-killed specialist's `pending` claim
   (lease or explicit recovery path, with a crash test); obligation redaction on erasure
   recorded as a revision/history event if readers rely on revisions; and, before any approval
   is executed, a durable owner-command replay store plus suppression of assistant-sent echoes
   (by stored sent IDs, not by `from_me`, which is also true for the owner's own typing). Also: surface or retry a busy WAL checkpoint after erasure/forget; decide how an
   obligation that cites erased evidence can still be cancelled or relinked; document the one-time
   `VACUUM` after upgrading an existing database.
2. **D7 personal procedures (Rodrigo):** D7.1 strict SKILL.md-subset import into inactive,
   hash-pinned candidates; owner-scoped active catalog with atomic pointer+audit CAS (non-effect
   procedures only until D6 policy exists; action-bearing activation fails closed); per-episode
   catalog snapshot pinning; R1 `SkillContext` fed only trusted pins; structured public
   preconditions that survive R1's 60-character description (test a qualifier after char 60);
   deterministic selection during normal intake; admission-acknowledged loading and
   prune/reset. Then D7.2 learning events → coalesced durable review jobs → restricted typed
   candidate generator (offline `FunctionModel` tests), with two synthetic personas whose
   candidates differ behaviorally. D7.3–7.5 validation/activation/rollback mechanics with
   synthetic **development** reports only; independent promotion fixtures stay Andrei's (D8).
3. **D6 minimal fixed-owner notice and effects gateway** — only if `WHOLE_PROJECT`: typed
   `ActionProposal` with canonical payload hash, exact one-use approval (ID + hash + nonce) via
   the existing owner router, atomic dispatch claim, fake adapters, receipts
   (`confirmed`/`known_not_sent`/`unknown`, unknown never retried), reminder delivery to a fake
   owner channel, echo suppression of assistant-sent IDs (open finding from D3 review). This
   closes the G1 "owner notice" gap. Otherwise record G1 as blocked on D6.
4. **G1/G2 replays:** fresh-state fixture replays of the shared loop (event → obligation →
   context → next step → owner notice) and the two contrasting workflows (schedule change,
   deadline), each as an executable `pa fixture ...` command plus an integration test.
5. **D8/D9 code** — only if `WHOLE_PROJECT`: harness, reset, virtual clock, verifiers, metrics
   and manifest tooling with **synthetic development** cases; no hidden gold, no final runs.
6. **D10 (offline part):** separate `finetune/` project with its own `pyproject.toml`/lock (never
   in the runtime lock): dataset builder for the 20 synthetic train / 8 disjoint checks,
   label-permutation and leakage tests, training/export scripts and a stage-report template.
   Do not train here (no GPU); hand the exact commands to Rodrigo.
7. **D11:** README/operations/demo/limitations docs, truthful feature ledger, clean-checkout
   synthetic replay instructions, third-party notices.

### 7. Definition of done for this session

- `main` passes all checks locally and in hosted CI on Windows and Ubuntu; plan integrity holds.
- Every offline-completable task for the chosen SCOPE is integrated with acceptance evidence,
  reviewed, and recorded in `docs/delivery/status.md` and its slice report.
- Every remaining item is listed in a **handoff table** in `docs/delivery/status.md`: item, owner
  (Rodrigo laptop/GPU, Rodrigo accounts, Andrei, both), why it could not be done here, exact
  commands or steps, and the gate it unblocks. Include at least: `pytest -m local_model` on the
  integrated commit; D1.3 30-minute workload; D10 training/export/reload; encryption at rest;
  data-directory ACL check; OAuth/WhatsApp/Calendar read probes; Andrei's contract/schema
  review; hidden gold authoring; pilot and final experiment runs.
- The working tree is clean; stale branches/worktrees you created are removed; work is pushed.
  If you worked on a branch, open a pull request to `main` summarising evidence instead of
  merging unreviewed work yourself.

### 8. Stop and report (instead of guessing) when

A shared contract, schema or policy change would break existing integrated behaviour without a
migration path; the plan contradicts itself or the code; a task needs GPU, accounts, personal
data, secrets or installs outside uv; a slice would touch Andrei's packages under
`RODRIGO_ONLY`; anything would create or read hidden evaluation gold.

### 9. Final report

What passed (commits, exact check outputs, CI run IDs), what was implemented per D-task and
gate, what is blocked and why, the handoff table, decisions Rodrigo or Andrei must make, and
honest limits (fixture vs live, no GPU evidence from this session).
