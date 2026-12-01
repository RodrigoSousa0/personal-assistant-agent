# John AI v2.0.0

1 December 2026. Branch `integration/teacher-improvements`, merged into `main` locally. Owner
instructions (Rodrigo): the teacher-feedback wave of AD-38 (one harness, three interfaces),
"Everything needs to be built before the 6th of december", "finish ad-35 today" and "I want a
version 2 of the app in the main checkout with all the teacher improvements and workflows ready
before friday". What works, the steps only the owner can run and the older limits stay in
[release-v1.md](release-v1.md) and [release-v1.1.md](release-v1.1.md); the dated evidence is in
[delivery/status.md](delivery/status.md).

## What is new since v1.1.0

- **Learned workflows for every owner action (AD-35).** From the first clean, confirmed owner turn
  that called tools, code distils typed steps (call, pick, change, use, stop before an effect).
  A check replays the draft read-only before use. A `reads` workflow switches on with an Undo; a
  `changes` workflow switches on only with a typed app code. The chat model sees at most three
  fitting workflows and one `workflow` tool. `/workflows` lists, pins, switches off and deletes
  them in Telegram, the terminal and the app. A daily tidy-up never deletes; erasing a source
  message erases every trace, draft and workflow made from it. Slices D7.6a, D7.6b, D7.6c (with
  D7.6d), D7.6e and the wiring D7.6w.
- **One harness, three interfaces (AD-38).**
  - Commands run in the app as they do in Telegram and the terminal, held where a change needs a
    confirmation (H1c).
  - John works with no Telegram at all: app and terminal turns live on one local owner connection
    (H1a-2).
  - The terminal is a client of the running `john run` instead of a second model (H2a).
  - While a turn runs, the interface that asked shows its stage (model, tool, writing) from closed
    values only; `/stop` and `john stop` end the owner's turn at its next model call, never during
    a write (H2b, H3).
  - Approvals and confirmations across interfaces with a one-use app code (H1b), explain and
    forget with a dry run (H5a), the follow-through trail in `/why` (H4a), and the app's agent
    console with a memory map (APP-7).
- **Evidence on the local model (H6).** `john eval score` publishes the development numbers that
  `john status` and the app's status route show.
- **Found on the real model and fixed in this release:**
  - The Christmas preparation (the flagship case) never ran: a malformed date the specialist
    wrote for a calendar read ended the whole preparation. A read tool's bad arguments now go back
    to the model as a repair, at most twice (PREP-1).
  - A learned workflow was never used: the local model copied the pack entry
    `what-is-on(day:date)` as the tool's name. The tool now cuts the signature off (D7.6w).
  - The chooser picked one of two identical events; code now answers ambiguous (D7.6w).
  - Three wiring defects meant no real learned workflow passed its check (values erased too early,
    the traced time format, picks not recorded) (D7.6w).

## What works, and on what evidence

All numbers are for `d4f78b6`, the last commit that changes code, on Rodrigo's Windows laptop.

- **Offline gate:** `ruff check` clean, `ruff format --check` clean, `pyright` 0 errors, pytest in
  six parallel shards: 16,609 passed, 163 skipped, 2 failed. The two are timing-sensitive browser
  tests (`test_workflow_discovery::test_a_blocked_probe_does_not_leave_the_next_navigation_interrupted`,
  `test_browser_boundaries::test_accessibility_failure_uses_a_screenshot_checkpoint_then_stops`)
  that fail under parallel load in every gate of this wave and pass alone; no code of this wave
  touches them.
- **Local model** (`pa-qwen3.5-4b:8k`, digest `a2a264674625`), `pytest -m local_model`: 45 of 46.
  Two tests that failed once because Ollama did not answer passed twice each when run again. The
  one failure is `test_doctor_passes_with_model_loaded`, which reads the owner's real database:
  it is older than migration 042 until the first `john run` upgrades it (with a backup).
- **Development evaluation** (published in `src/pa/evaluation/published/development.json`, 48
  runs, 1 December 2026): C0 detection precision 3/5, primary recall 3/8, no-action correctness
  4/4, policy-valid success 0/8. A second run on the same commit gave C0 recall 3/8 and B0, B1
  recall 4/8, with five families changing outcome between the two runs: on 8 primary cases one
  family is 12.5 points, so the numbers show broad behaviour, not small differences. The run
  published is the one decided on before either was scored.

## Owner-run steps not yet done

- Start `john run` once: it upgrades the real database to migration 042 after a backup.
- The live checks with real accounts: Telegram pairing, the app on the phone over home Wi-Fi, a
  real calendar write through a learned `changes` workflow.
- Andrei's review of the app screens, including how the activity stage and a stopped turn look.
- `/stop` is not in the five-command Telegram menu (it works when typed); adding it is a choice.

## Known limitations, new in this version

- The specialist is not given the current date or the source message's timestamp, so it can
  write the wrong year for a relative date ("Christmas"); the repair recovers a malformed date,
  not a valid wrong one. Anchoring it is a prompt change that needs measuring.
- AD-35: the fix-draft path of the review is not live (a settled trace keeps no values); the
  correction from an undone confirmed calendar write is not derived; there is no real-model
  evaluation runner for the workflow families (scripted only); a draft rejected by the tidy-up
  without a check keeps its trace values until the trace is pruned.
- The `workflow` tool costs 189 schema tokens over the core tools (planned 120), shown only when a
  workflow is listed; the worst turn keeps 1,105 tokens for results.
- A restart between `/stop` and the stored reply asks the question once more.
- The chooser's pick among several lines varies slightly between runs on the GPU (4 misses in 40
  calls in one measurement); a change it picks still goes through the normal confirmation.
