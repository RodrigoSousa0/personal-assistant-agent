# Plan to the 6 December delivery

Owner instruction (Rodrigo, 30 Nov 2026): "Everything needs to be built before the 6th of december,
use sonnet subagents for faster code implementation if necessary but review the outputs" and "you
can deploy an army of sonnet models".

The orchestrator (main session, integration owner) writes or reviews every brief, owns every
contract (core records, migrations, action policy, `uv.lock`), reviews every slice (three layers,
plus a security review where AD-38 or the brief asks), merges with `--no-ff`, runs the gate in
shards and runs every GPU check. Sonnet subagents draft briefs and implement slices, each in its own
worktree. Nothing is pushed until the final gate.

## Lanes (independent paths, run in parallel)

| Lane | Slices, in order | Notes |
|---|---|---|
| A, interfaces (AD-38) | H1c (command kind, three-interface parity, the app's command path) and H2a (the terminal as a client of the running harness) in parallel; then H2b (one activity stream); then H3 (`/stop`) | H2a's draft brief is reviewed and rebased on H1b first. H3 needs a GPU check |
| B, learned workflows (AD-35), **finished on 30 Nov** (Rodrigo: "finish ad-35 today") | D7.6a (contracts with the store, trace and runner interfaces; orchestrator) → D7.6b (trace and draft), D7.6c (run, check and change steps, with the old D7.6d merged in) and D7.6e (upkeep, `/workflows`, evaluation families) in parallel | AD-35 section 11 binds every slice. GPU checks after D7.6b and D7.6c |
| C, evidence (H6) | H6-c (published report, `john status`, the app's status route) | The app screen shows it after APP-7 |
| D, app | APP-7 (agent console, memory map, demo artifact; running) → APP-8 (the evaluation numbers and the trail timeline on screen, H4b's part) | |
| E, owner without Telegram | H1a-2 (a dedicated local owner connection) | |

## Days

| Day | Work |
|---|---|
| 30 Nov | Briefs for H1c, H2a, H1a-2, D7.6a to D7.6e; H6-c built; APP-7 built |
| 1 Dec | D7.6a contract merged; H1c, H2a, H1a-2 built and reviewed; briefs for H2b and H3 |
| 2 Dec | D7.6b and D7.6c built; H2b built; APP-7 reviewed and published; merges and gates |
| 3 Dec | D7.6d and H3 built; APP-8; GPU checks for D7.6b, D7.6c, H3 |
| 4 Dec | D7.6e; the remaining reviews and fixes; full gate in shards |
| 5 Dec | Local-model suite, development evaluation published, ledger, release notes, final gate |

## Gates

Every merge: the slice's checks, then the full offline suite in six shards on the merged tip. A
slice that touches prompts, roles, retrieval admission or model calls gets the local-model suite on
the GPU, run alone. A red gate stops the lane until it is fixed.
