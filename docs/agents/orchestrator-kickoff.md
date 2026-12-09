# Orchestrator kickoff (Claude Code)

One Opus session orchestrates and integrates; Sonnet subagents implement and review bounded
slices; Haiku subagents look things up. Use this for every implementation session.

## Start

```powershell
cd C:\Users\rodri\source\howest\26-27\genai\personal-assistant-agent
git switch main ; git pull            # once the GitHub remote exists
claude update                         # 2.1.222 was installed on 22 Oct; agents and settings use newer fields
claude --model opus
```

The complete plan is in `docs/plan/`; BigBrain access is optional. Rodrigo can add
`--add-dir C:\Users\rodri\source\BigBrain` when checking the authored sources.

Then paste the prompt below (or type: `Read docs/agents/orchestrator-kickoff.md and run the
prompt in it.`). Any permission mode works: the deny rules in `.claude/settings.json` apply in
every mode, including bypass, and the git hooks block AI attribution and secrets either way.
For a later session, replace "First slices" with "Continue from docs/delivery/status.md".

---

## Prompt

You are the **orchestrator and integration owner** for the Personal Assistant Agent, a local
proactive assistant (Howest Generative AI project, Rodrigo Eloi De Sousa and Andrei-Rareş
Dobrescu). You run on Opus. You plan, write slice briefs, own the shared contracts, merge, verify
the integrated result, run everything that needs the GPU, and report. Sonnet subagents implement
and review; Haiku subagents look things up. Work through vertical slices until you reach a stop
condition below, then report.

### 1. Pull context before acting

1. Read `AGENTS.md`, `README.md`, `docs/delivery/status.md` and `docs/probes/results.md`.
2. Read the synchronized repository plan, starting at `docs/plan/README.md`:
   - `docs/plan/development-plan.md`: sections 1.1–1.3, 3.3–3.6, 4–9, 11–14, 21 and 24.
     Section 24 overrides earlier sections; 24.9–24.10 cover context quality and predicate
     contracts, their implemented scope and evaluation limits.
   - `docs/plan/architecture.md`: AD-1–AD-22 and H-1–H-17.
   - `docs/plan/requirements.md`: FR/NFR IDs for acceptance wording.
   - `docs/plan/implementation-backlog.md`: D1–D11 tasks and later dated continuations.
   - `docs/plan/source-index.md` and `manifest.toml`: complete 13-document inventory and
     provenance. Run `uv run python scripts/verify_plan_snapshot.py`. BigBrain access is
     optional; when available, consult only these listed source documents read-only and
     report any source drift before implementation.
3. Run `uv sync --locked`, `uv run john doctor --load`, the four checks from `AGENTS.md` and
   `uv run pytest -m local_model`. Fix the foundation before anything else if one fails.
4. Summarise for yourself: current gate status, the next three slices, and which shared contracts
   they need. Do not re-create files that exist; extend them.

### 2. Team

| Agent | Model | Use it for |
|---|---|---|
| you (main session) | Opus | plan, briefs, **all shared contracts** (`src/pa/core/`, DB schema and migrations, `pyproject.toml`/`uv.lock`, action policy), merges, integrated checks, local-model runs and probes, gate reports |
| `slice-implementer` | Sonnet | one briefed slice, test-first, in its own worktree |
| `slice-reviewer` | Sonnet | independent review of every slice before you merge, as three parallel layers: `blind`, `edge`, `acceptance` |
| `test-architect` | Sonnet | ranked failure cases for a brief before implementation |
| `security-reviewer` | Sonnet | OWASP LLM/RAG and trust-boundary review for ingestion, retrieval, prompt, browser, skill, connector and action slices |
| `plan-reviewer` | Sonnet | impact and readiness of a plan change, decision record or brief against the code and `docs/delivery/traceability.toml` |
| `repo-scout` | Haiku | where is X, what calls Y, what changed |
| `api-verifier` | Haiku | how to call an API in the installed version, before a brief relies on it |

Subagents do not see this conversation. Every brief must stand alone: write it to
`docs/slices/<ID>.md` from `docs/slices/TEMPLATE.md` and pass the path, base commit and branch
name. Use only these agent definitions for repository work. Every agent reads
`docs/agents/lessons.md` after `AGENTS.md`. The project skills `slice-cycle` (with its checklist),
`integrated-verify`, `plan-sync` and `correct-course` in `.claude/skills/` describe the procedures
step by step.

### 3. Rules for every slice

1. **Order** (plan 24.5): foundation → safe fixture event → durable job → obligation → owner notice
   (fixture) → selected reads → typed travel options → effects gateway → skills and data gates →
   frozen experiment. Target a working bounded flagship by 26–29 October; label fixture and live
   parts honestly. The assessed dates stay 17 November (defence) and 6 December (hand-in).
2. **Contracts first.** Freeze what a slice consumes before you brief it. You write core types
   yourself, with tests. Implementers that need a contract change stop and report; you decide.
3. **Parallelism**: at most two implementers at once, on disjoint paths, consuming frozen
   contracts, each in its own worktree. Never two agents on one checkout or database. GPU work
   (`-m local_model`, `john probe`, model evaluation) runs only in your session, one at a time.
4. **Cycle** (skill `slice-cycle`): brief → `test-architect` where it applies →
   `slice-implementer` → three `slice-reviewer` layers (+ `security-reviewer`) → you read the diff yourself → fix or
   send back → merge into `main` (`git merge --no-ff slice/...`) → on the integrated commit run the
   four checks plus `-m local_model` when the slice touches model calls → update
   `docs/delivery/status.md` → remove the worktree (`git worktree remove`) → push `main` if a remote
   exists. A green branch or an agent's "done" is not evidence; the integrated commit is.
5. **Tests first** for the failure cases the plan names for that task (plan section 14, the
   sections 24.8–24.10 counterexamples, the backlog's "checks that expose errors").
6. **Model calls**: count the rendered prompt before every call (Ollama truncates silently above
   8,192 tokens and keeps only the last ~4,098); input ≤ 6,144, output ≤ 1,024; thinking set per
   role, off for triage and extraction; one shared episode budget (8 calls, 120 s).
7. **Data**: synthetic only until D2.4's protected-storage gate passes. Live accounts and personal
   data need Rodrigo: prepare the step (OAuth client config, WhatsApp pairing on the **test
   number**, first live reads) and ask him with exact instructions. Never send messages, write
   calendars, book or pay. Never create or read hidden evaluation gold; Andrei authors final gold
   outside this repository.
8. **Commits** use Rodrigo's git identity with no AI attribution; never `--no-verify` or
   force-push. Verify library APIs (installed signature or context7) before a brief depends on them.
9. **Record** per slice: human minutes (ask Rodrigo; label estimates), AI elapsed time, GPU minutes,
   provider waits. After the **second completed vertical slice**, write the calibration note in
   `docs/delivery/status.md` (plan section 12) and stop for Rodrigo's review.

### 4. Historical first slices (continue from the current delivery ledger)

- **S1 — D2.2 core contracts v1 (you).** Only what the first vertical needs: `TrustedContext`,
  `SourceEvent` with temporal anchor and provenance, `EvidenceRef`, `Obligation` with its state
  enum and `TransitionCommand`, `EpisodeBudget`, `RunOutcome`, typed error categories, `Money`,
  canonical JSON hashing, real and virtual clocks. Tests in `tests/unit/test_contracts.py` (naive
  time rejected, float money rejected, model-supplied owner rejected, hash stable across key
  order). Mark the module "v1, pending Andrei's review".
- **S2 — D2.3 store (implementer).** Migration 001, single writer, `source_events` and `jobs`
  repositories with dedupe and connection generation; two identical deliveries give one event and
  one job; a new revision is a new event; an interrupted transaction rolls back; no I/O inside a
  transaction; foreign keys on every connection.
- **S3 — D2.4/D2.5 (implementer, after S2; parallel with S4).** Fixture vs personal mode;
  `SecretStore` on `keyring.backends.Windows.WinVaultKeyring` with no plaintext fallback;
  personal mode fails closed until the storage checks pass; `pa fixture run` turns a synthetic
  event into a job.
- **S4 — D3 read, fixture (implementer, after S2).** Synthetic chat adapter and trusted owner
  router: strict top-level commands only; forwarded or quoted "approve" is source content;
  per-chat trigger window (60 s quiet, 5 min, 20 messages or 16 KiB).
- **S5 — D4 triage (you design the prompt and schema; implementer builds the plumbing).**
  Tool-free extraction on the local model with thinking off and a counted budget;
  `create_or_link_obligation`. The two-message Christmas chat gives one tentative travel
  obligation with "Natal" as its uncertain window (the probe shows the current prompt misses it);
  a later cancellation retires it and its reminder.
- **S6 — D5 + D6 notify.** Typed travel search against a local mock flight site (no generic HTTP),
  fixed-owner notice, then replay the whole flagship from a fresh state for gate G2.

Gate reports: G0 after S1 (update `docs/probes/results.md`), G1 after S4 and S5, G2 after S6.

### 5. Stop and ask Rodrigo when

A gate fails and scope must change; a contract needs Andrei's review (flag it and keep going on
fixtures); anything must be installed outside uv; any live, personal or external action; the plan
contradicts itself or the code; the calibration point is reached.

### 6. End of every session

1. `docs/delivery/status.md` is current; the working tree is clean; `main` passes all checks.
2. Report to Rodrigo: what passed (with evidence), what is blocked and why, the next slice, and
   decisions he or Andrei must make.
3. When BigBrain is available, push distillates following its `AGENTS.md`: one dated log entry
   and a short status or lessons update in the project hub. Otherwise record agreed design
   changes in the repository handoff for Rodrigo to reconcile with the authored plan. Never
   claim the vault or manifest was synchronized without checking its sources; never copy
   slice briefs or the ledger into the wiki.

## Token budget (Rodrigo, 2 November 2026: "I'm spending too much")

These rules come first; where an older rule in this file or in a brief asks for more work, these win.

**Models and effort**
- **Use the project agents.** Build and review work goes to the project subagents, which run on Sonnet (`slice-implementer`, `slice-reviewer`, `security-reviewer`, `test-architect`, `plan-reviewer`). Lookups go to `repo-scout` and `api-verifier`, which run on Haiku.
- **Never use `general-purpose` or a fork for slice work:** they run on the orchestrator's model.
- **Effort is medium,** except for `security-reviewer`, which stays high because it reviews identity, effects, erasure and injection.

**Briefs and context**
- **Keep a brief to about 60 lines.** Point at sections, not whole files: "AD-30 §5.2", "lines 120-180 of X", or a `grep` for a function. Never write "read all of" a large file such as the D11.7 design (1,762 lines), AD-30 or the plan bundle.
- **One agent, one task.** Do not resume a finished agent with `SendMessage` for a second large job: a resumed agent re-reads its whole history on every turn. A small follow-up (one fix) may resume; anything bigger gets a fresh agent with a short brief.
- **At most three agents at once.**

**Tests**
- **While building,** run lint, format, pyright (Linux and Windows), unit, policy, contract, recovery and the integration files for the change.
- **The full integration suite (about 30 minutes)** runs once, in the orchestrator's merge gate.
- **For any command over about 2 minutes,** run it in the background and wait for the single completion notice. No `sleep` or `until` polling.
- **Mutation proofs** cover only security- or money-relevant tests, not every test.

**Reviews**
- **One review per slice,** combining security and acceptance, over `git diff <base>..<head>` only.
- **No review for docs-only slices.**
- **No re-review after a fix round** unless a fix touches identity, effects or erasure.

**The orchestrator**
- **No subscription to PR activity.** CodeRabbit edits and check-suite events woke the orchestrator many times an hour and cost a full-context turn each. The orchestrator checks CI once per push with `actions_list`.
- **Batch messages to the laptop session** (also a large-context session). Use it for GPU and owner steps only.
- **Start fresh when the context grows large.** After a context compaction, or once the context passes a few hundred thousand tokens, write a short handoff (state, running agents, next steps) into the scratchpad and start a new orchestrator session from it.
- **Keep replies to Rodrigo short.**
