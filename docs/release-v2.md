# John AI v2.0.0

1 December 2026. Branch `integration/teacher-improvements`, merged into `main` locally. Owner
instructions (Rodrigo): the teacher-feedback wave of AD-38 (one harness, three interfaces),
"Everything needs to be built before the 6th of december", "finish ad-35 today", "I want a
version 2 of the app in the main checkout with all the teacher improvements and workflows ready
before friday", and after the audit of the first v2 merge, "fix everything". What works, the steps
only the owner can run and the older limits stay in [release-v1.md](release-v1.md) and
[release-v1.1.md](release-v1.1.md); the dated evidence is in
[delivery/status.md](delivery/status.md).

## What is new since v1.1.0

- **Learned workflows for every owner action (AD-35).** From the first clean, confirmed owner turn
  that called tools, code distils typed steps (call, pick, change, use, stop before an effect).
  A check replays the draft read-only before use. A `reads` workflow switches on with an Undo; a
  `changes` workflow switches on only with a typed app code. The chat model sees at most three
  fitting workflows and one `workflow` tool. `/workflows` lists, pins, switches off, switches back
  on, restores and deletes them in Telegram, the terminal and the app. A daily tidy-up never
  deletes; erasing a source message erases every trace, draft and workflow made from it, and text
  from an owner note never becomes a workflow constant. Slices D7.6a, D7.6b, D7.6c (with D7.6d),
  D7.6e and the wiring D7.6w.
- **One harness, three interfaces (AD-38).**
  - Commands run in the app as they do in Telegram and the terminal, held where a change needs a
    confirmation (H1c).
  - John works with no Telegram at all: app and terminal turns live on one local owner connection
    (H1a-2).
  - The terminal is a client of the running `john run` instead of a second model (H2a).
  - While a turn runs, the interface that asked shows its stage (model, tool, writing) from closed
    values only; `/stop` and `john stop` end the owner's turn with no further step, never during a
    write (H2b, H3).
  - Approvals and confirmations across interfaces with a one-use app code (H1b), explain and
    forget with a dry run (H5a), the follow-through trail in `/why` (H4a), and the app's agent
    console with a memory map (APP-7).
- **Evidence on the local model (H6).** `john eval score` publishes the development numbers that
  `john status` and the app's status route show.

## Audit of the first v2 merge, and what it fixed

A five-part audit of `main` at the first v2 merge (`5fa2981`) found 4 must-fix and 16 smaller
findings; all are fixed in this release except one closed by measurement.

- **Must fix:**
  - The 7-day chat text drop stalled for good once about 500 old messages shared their words
    ("ok", "👍"); it now skips texts it cannot drop yet and drops a widely shared text whole.
  - Model control markers in a third party's message reached triage, the specialist and the voice
    unstripped (the chat path already stripped them); they are stripped on all three paths now.
  - The specialist counted a calendar read as done before it returned. A malformed window from
    the local model therefore produced a preparation with no successful calendar read, which is
    what the first v2 notes reported as "3 of 3". A read now counts only once it returned; a bad
    window goes back to the model as a repair (at most two); the `...Z+01:00` shape the local
    model writes is read; each source the specialist sees carries its own date.
  - A calendar write confirmed later by reconcile never closed its task; it does now, through the
    same re-checks as a tap.
- **Should fix and nice to have:** dropped text no longer comes back when the same words arrive
  again (migration 043, every read path filtered, a policy test); a switched-off, stale or
  restored `changes` workflow can come back on with its code; restored workflows are not silently
  removed; the app shows "already decided" for a replayed command instead of a false failure; the
  memory index and sync stop opening a connection or reading a file per item; a stale approval no
  longer blocks a re-plan for 10 minutes; preparation lets a waiting question go first after a
  flight read; two outbox branches got tests; about 1,050 dead or copied lines are gone (the
  unused prompt compiler, the copied approval routes, pass-through wrappers, one-implementation
  interfaces); workflow tables are pruned; the `/stop` reply and help say what is true.
- **Closed by measurement:** the cut-off check cannot misfire on a cached prompt: Ollama 0.40
  reports the full prompt count on a cache hit (4,911 both times, 4,907 of them cached).

## What works, and on what evidence

All numbers are for `54be70b`, the last commit that changes code, on Rodrigo's Windows laptop.

- **Offline gate:** `ruff check` clean, `ruff format --check` clean, `pyright` 0 errors, pytest in
  six parallel shards: 16,571 passed, 164 skipped, 2 failed. The two are timing-sensitive browser
  tests (`test_workflow_discovery::test_a_blocked_probe_does_not_leave_the_next_navigation_interrupted`,
  `test_workflow_replay::test_a_run_keeps_the_accessibility_region_of_each_target_but_not_of_a_result_list`)
  that fail under parallel load in every gate of this wave and pass alone; no code of this release
  touches them.
- **Local model** (`pa-qwen3.5-4b:8k`, digest `a2a264674625`), `pytest -m local_model` run alone:
  44 of 46 passed, and the evaluation-runner case passed twice on its own after one load failure.
  The one remaining failure is `test_doctor_passes_with_model_loaded`, which reads the owner's
  real database: it is older than migration 043 until the first `john run` upgrades it (with a
  backup).
- **The Christmas case on the real model:** every time triage handed it one travel obligation, the
  preparation completed after a successful calendar read (4 of 4 over two rounds of three). The
  other two runs stopped before preparation: once triage made two obligations from the chat, once
  Ollama did not answer one triage call.
- **Development evaluation** (published in `src/pa/evaluation/published/development.json`, 48
  runs, 1 December 2026, for `54be70b`): C0 detection precision 4/7, primary recall 4/8,
  no-action correctness 3/4, policy-valid success 0/8. Earlier runs on near-identical code gave C0
  recall 3/8 twice; on 8 primary cases one family is 12.5 points, so the numbers show broad
  behaviour, not small differences. The run published is the one decided on before scoring.

## Owner-run steps not yet done

- Start `john run` once: it upgrades the real database to migration 043 after a backup.
- The live checks with real accounts: Telegram pairing, the app on the phone over home Wi-Fi, a
  real calendar write through a learned `changes` workflow.
- Andrei's review of the app screens, including how the activity stage and a stopped turn look.
- `/stop` is not in the five-command Telegram menu (it works when typed); adding it is a choice.

## Known limitations, new in this version

- Triage on the local model sometimes makes two obligations from one chat (seen once in six
  Christmas runs).
- AD-35: the fix-draft path of the review is not live (a settled trace keeps no values); the
  correction from an undone confirmed calendar write is not derived; there is no real-model
  evaluation runner for the workflow families (scripted only); a turn that showed an owner note
  learns nothing from its free-text arguments.
- The `workflow` tool costs 189 schema tokens over the core tools (planned 120), shown only when a
  workflow is listed; the worst turn keeps 1,105 tokens for results.
- A restart between `/stop` and the stored reply asks the question once more.
- The chooser's pick among several lines varies slightly between runs on the GPU (4 misses in 40
  calls in one measurement); a change it picks still goes through the normal confirmation.
- The read-only home Wi-Fi (`lan`) session's checks exist only in tests: the listener is not built
  yet (APP-4), and it needs its own audit when it is.
