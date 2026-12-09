# Delivery status

Working ledger for the implementation (plan section 21.2). The orchestrator updates it after each
integrated slice. Status values: `not_started`, `in_progress`, `blocked`, `verified`, `deferred`.
Mode values: `fixture_only`, `live_limited`, `live_pass`, `blocked`. A row is `verified` only with
its acceptance evidence on an integrated commit; generated files alone do not count.

## Packages

This table tracks whole packages. The completed milestones below show delivered slices;
`in_progress` does not mean that no implementation is complete.

| ID | Package | Owner / reviewer | Status | Mode | Evidence (commit, tests, docs) | Next dependency |
|---|---|---|---|---|---|---|
| D1 | Runtime and account gates | Rodrigo (model), Andrei (sources) | in_progress | fixture_only | Runtime, MCP and local structured output pass (24 Oct). **D1.3 30-minute workload passed 26 Oct:** 1,070/1,070 valid, 0 errors, 100% GPU, p95 2.6 s (`docs/probes/results.md`). [D1–D3 audit](D1-D3-audit.md). 8 Nov laptop probes and Google read probes: see *Laptop acceptance evidence* below | Vision samples, 4k/8k comparison, selected live-source/OAuth probes, personal storage (encryption, ACL) |
| D2 | Shared core, storage, safe fixture | both | in_progress | fixture_only | Fixture package/store/queue/modes/clocks complete; **432 foundation checks passed / 1 skipped** on 24 Oct, including 1,001/10,000-event drain/rollback tests. [Subtask audit](D1-D3-audit.md) | Joint current contract/schema review and actual personal admission; later effect/capability contracts remain explicit. **Hosted CI green on Windows and Ubuntu since 25 Oct** (see review below) |
| D3 | Sources and owner channel | Andrei | in_progress | fixture_only | Synthetic selected-chat adapter, strict owner router, bounded windows verified. **25 Oct cloud (for Andrei's review):** durable owner-command replay store and assistant-sent echo suppression by stored provider IDs, `/approve` `/deny` execution through the gateway (`bc21ea8`, CI run 40231264080). [Audit](D1-D3-audit.md), [D6 slice](../slices/D6-effects-gateway.md) | Provider staging/cursors, live WhatsApp/Gmail/Calendar adapters, `/status` `/tasks` `/why` `/correct` `/pause` execution, live receive/write/readback (D3.6) |
| D4 | Triage, memory, obligations | Rodrigo | in_progress | fixture_only | Reviewed D4/D5 work integrated at `c5adf29`; ancestry of D4 completion `10839a2` verified 25 Oct. D4.4c improves bounded evidence selection; [slice evidence](../slices/D4.4c-context-quality.md). Current integrated-check results are recorded below. | Joint contract/schema review, protected personal storage, selected live-source acceptance and remaining full-package gates |
| D5 | Bounded next-step preparation and specialist | Rodrigo | in_progress | fixture_only | Reviewed replay/calendar/cancellation safeguards integrated at `c5adf29`; browser fixture `b6549b0` is an ancestor. [Handoff](D5-plan.md). Current offline evidence is recorded below; historical GPU results remain separately dated. | Live-site admission/coverage and real source/storage/effect gates; no full-package or live acceptance claim |
| D6 | Effects, receipts, reminders | Andrei (policy: both) | in_progress | fixture_only | **Implemented for Andrei's review, 25 Oct cloud:** policy v1, canonical proposals with logical-effect reservation, exact one-use approvals, atomic dispatch claim, `confirmed`/`known_not_sent`/`unknown` outcomes, reconciliation, receipts, semantic refusal, reminder delivery to a fake owner channel, receipt-driven closure (calendar readback). `bc21ea8`, `4c1d3f4`; CI 40232829217. [Slice](../slices/D6-effects-gateway.md) | Andrei's review; real adapters; nonce-not-stored delivery; MCP action server; quiet hours/digest; bill allocation; recovery generation (H-10) |
| D7 | Learned procedure | Rodrigo | in_progress | fixture_only | Strict SKILL.md import, owner catalog with pointer+head+audit CAS, episode pinning, structured preconditions, deterministic selection, R1 admission/reset, learning events → coalesced reviews → restricted `FunctionModel` generator, synthetic development validation, guarded auto-activation, rollback, erasure suspension; two personas get different repaired slots. `9648f6d`; CI 40232829217. [Slice](../slices/D7-personal-procedures.md) | D8 independent promotion cases (Andrei), planner wiring into the specialist prompt, real-model generator check, pin-marker schema follow-up |
| D8 | Data, harness, gold custody | Andrei | in_progress | fixture_only | **Implemented for Andrei's review (code only):** manifest/gold schemas, split validator, freeze, gold custody, reveal clock, harness, verifiers; four synthetic development cases. Independent review: changes required → fixed (`e3acb04`) → approve with 9 minor follow-ups; merged `a5518b0`, CI 40235468886. No hidden gold. [Slice](../slices/D8-D9-evaluation-harness.md) | Andrei: review, gold custody root, promotion/pilot/final authoring outside the repo, label review, 9 minor review follow-ups (slice report) |
| D9 | Experiment and analysis | Andrei (method review: Rodrigo) | in_progress | fixture_only | **Implemented for Andrei's review (code only):** plan 15.2 metrics with explicit denominators, paired contrasts, descriptive report; merged `a5518b0`, CI 40235468886. No pilot or final run. [Slice](../slices/D8-D9-evaluation-harness.md) | G3 readiness, pilot (G4), frozen protocol, final runs |
| D10 | Training route probe | Rodrigo | in_progress | fixture_only | Separate `finetune/` project (not in the runtime lock): deterministic 20/8 synthetic dataset, leakage and label-permutation tests, train/export/evaluate scripts, stage-report template (all `not_run`). `f483046`, `8097b66`; CI 40232829217. [Slice](../slices/D10-finetune-route.md) | Rodrigo's GPU: lock, train, export, Ollama import, post-restart checks; Andrei: label review |
| D11 | Integration, report, defence | both | in_progress | fixture_only | Operations guide (`docs/operations.md`), gate replays `pa fixture g1`/`g2`, demo and limitations docs, handoff table below. v1.0.0 notes: [release-v1.md](../archive/release-v1.md) | Clean-checkout replay on both partners' machines, backup/restore drill, report, defence |

## Presentation fixes — 9 December 2026 (cloud session, on `main` after `v2.6.2`)

Built on their own branches, reviewed, merged into `main`. Checks were targeted (the app suite in
full, the touched backend tests, ruff and pyright); the full offline suite runs in CI on the
pushed commit. Nothing here was checked against the owner's live install. Findings, verdicts and
what remains: [AUDIT6-presentation-frontend.md](../slices/AUDIT6-presentation-frontend.md).

| ID | What | Branch | Status | Mode |
|---|---|---|---|---|
| MEMUI | a person's role (`about`) under the name and in chat search, People/Plans/Other panels, a labelled two-column memory map | `slice/memui-people-and-map` | in_progress | fixture_only |
| APPFIX | Status and Setup tell the truth without a keyring read per poll (Telegram from its files, the Claude key "not checked here"), no raw codes, WhatsApp `is_connected` awaited, chat source chips collapsed, Devices, More, Activity and Browser form fixes | `slice/appfix-status-truth` | in_progress | fixture_only |
| AUDIT6-U | user testing against the real app server: flight options kept when an unrelated message arrives (migration 047, erasure still wipes them), Pause/Resume reading works, tool answers come into view, task toasts and history in words, Acted/Verified no longer contradict, Coming up group; third pass U12–U17 (an open task no longer reads "Done and checked", evidence quotes once, "No date yet", "on Tue 22 Dec", language note named, migrations 048–049: a cancel, a new task revision or an owner correction that changes a value retires the output built on the old state; an unrelated message keeps it); harness cleanup (six dead names removed, the two scripted-verb tables pinned equal); deep dive D1–D5 (phone change code folded, code hint names its button, memory timeline fits its box, history reasons in words, fixture build made consistent) | `main` | in_progress | fixture_only |
| AUDIT6 | task rows with a stage word and due distance, desktop columns, timeline legend, honest flight copy, Disconnect by key, tool answers once, Advanced routines as rows, Yes off until the code is whole, shorter `john --help`, plain `.env`/second-run/busy lines, SIGHUP drains, flagship demo script with a message that works | `slice/audit6-*` | in_progress | fixture_only |

## Delivery 2.5.0 — 6 December 2026 (evening merges on `main`, up to `b2b8c2b`)

Merged after the app section below, each built on its own branch and then merged into `main`
(`git log --first-parent b2b8c2b`). Each stays `in_progress` until the gate on the integrated commit is recorded. The
audit that set AUDIT-SEC and AUDIT-REL is
[architecture-audit-2026-12-06.md](architecture-audit-2026-12-06.md); the owner's run is
[final-acceptance.md](final-acceptance.md).

| ID | What | Merge | Status | Mode |
|---|---|---|---|---|
| AUDIT-SEC | Edge launched with its sandbox (fails closed as `source_unavailable`), `site_read` quotes site text, site items with hidden characters refused, profile deleted before the site row, bounded browser-lock wait (audit S1, S2, S4, R3) | `ff843f8` | in_progress | fixture_only |
| AUDIT-REL | notice voice rewritten before the dispatch claim, restart refused while a setup job runs, a busy database is a typed `source_unavailable`, chat output repairs capped at 2, a job failed after 25 leases, browser test limits widened on every run, scheduled backups documented (audit R1, R2, R4, R6, R7, T1, D1) | `49f2cc5` | in_progress | fixture_only |
| UX-A, UX-B, UI-MOTION | each Today decision once, one button vocabulary, plain switches, note menu, calmer Memory map, motion on Devices and Sources | `6eda90a` (`8a26e6e`, `1203773`) | in_progress | fixture_only |
| MEM-REL | `/memory` sends stored facts, digest lines, note sources and the learning policy; the Memory page shows them | `6eda90a` (`bb37381`) | in_progress | fixture_only |
| UX-C | phone and Memory design-audit fixes; real-phone fixes: send with the keyboard open, landscape composer above the tab bar | `6eda90a` (`75ce6aa`, `9bae236`) | in_progress | fixture_only |
| MEM-MAIL | Gmail threads go through the same digest as chats; mail text waits for the digest; a digest line from email says so on the Memory page | `6eda90a` (`c5d19e0`, `a2fdc2d`) | in_progress | fixture_only |
| FLIGHT-VIEW | the travel task page shows the typed flight options and says nothing is booked | `b2b8c2b` | in_progress | fixture_only |

- **Measured on `b2b8c2b`:** `uv run pytest --collect-only -q -p no:cacheprovider` collects
  17,325 tests (22,371 in all; 46 `local_model` and the 5,000-seed `slow` simulation are left out
  by default); `npx vitest list` in `app/` lists 502 app tests in 42 files; 46 migrations
  (`001` to `046`).
- **Gate on the integrated commit:** pending (full offline suite, CI run ID not yet known).
- **Open:**
  - The owner's final acceptance run ([final-acceptance.md](final-acceptance.md)): not run.
  - The real-phone end-to-end script (`scripts/phone_e2e.py`): not run.
  - Live checks of the restart, Tailscale and a Leho read: not run (fake JSON and synthetic pages
    only).
  - The sign-in notice for a site is not retried after `known_not_sent`.
  - A CLI command that writes while `john run` holds the write lock is refused, now with a typed
    busy line (AUDIT-REL); use the app or Telegram then.
  - Known limits for the defence (audit S3, S5, S6) and the after-delivery structure list stay as
    written in the audit.

## The app for the delivery — 6 December 2026 (branch `review/app-4`)

Owner requests of 6 Dec: the app does what the CLI does, simple enough for anyone ("your grandma
should be able to use John AI"), a professional design, synthetic seed data, Tailscale away from
home (no Funnel), a model switch, and "Make the proper browser work, it should synergise with
learned workflows". Gate on the integrated commit: see *Gate* below.

- **AD-40, APP-7a/7b/7c:** buttons for every router command (Tools, Sources, task Change menu,
  chat controls); desktop-only setup routes (403 `desktop_only` on network listeners); the Setup
  screens. Merges `d889367`, `53a5583`, `da40b69`.
- **AD-41, APP-8:** remote listener on loopback for `tailscale serve`; the QR names the tailnet
  HTTPS name. Merge `ebb8747`.
- **AD-42, BROWSER-1/2:** live Edge with a John-owned profile per site, the owner signs in, Leho as
  the bundled `course_deadlines` workflow, watched sites as a source, `site_read` for chat and
  learned workflows. Merges `3307efe`, `5530ded`; the app server reaches the browser only through a
  port (policy test).
- **APP-9, design pass:** the Opus critique applied (one decision card, type scale, no CLI strings
  on daily screens). Merge `6fb0076`.
- **DEV-SEED, KEYRING, E2E, Audit4:** a synthetic ten-week world; per-instance keyring names
  (personal mode keeps the old name); `scripts/phone_e2e.py`; small fixes. Merges `40b76fd`,
  `cf64672`, `084be77`, `e935652`.
- **SEC, the security review fixes:** a setup hold is bound to the session that asked (a phone can
  neither see nor decide a desktop hold); remote on and off are held changes; a stop during a
  restart wins; `tailscale` only from Program Files or a system folder; refused over a Funnel or a
  foreign 443 handler; atomic `.env` writes, share paths refused, a Claude key replacement is held.
  Merge `7cf167d`.
- **Not verified for real:** the restart, Tailscale and a live Leho read (fake JSON and synthetic
  pages only); the real-phone run (`scripts/phone_e2e.py`) waits for Rodrigo.
- **Known gaps:** the sign-in notice does not retry after `known_not_sent`; a CLI read while
  `john run` runs fails (now a typed busy line, AUDIT-REL; see *Delivery 2.5.0* above); an empty to-do list reads as `layout_changed`; the design pass left the
  next step as a button, chat scrolling and the "Ask John" tab.

## Teacher improvements (`integration/teacher-improvements`)

Every slice integrated on this branch since `main` (`38e2b94`, 16 Nov), newest first. Counts are
quoted from the brief's implementer report (on the slice branch, not on the integrated commit)
unless a line says otherwise. "No counts recorded" means the brief holds none that can be quoted.

- **30 Nov, APP-6, the app design pass** ([brief](../slices/APP-6-app-design-pass.md)): merge
  `91eee15`. One accent for the next action, Today by who acts, Chat fills the screen, lists as
  rows, labels, tooltips, 44px targets, AA contrast. Done on the owner's instruction; no review
  layer is recorded. `npm test` 26 files, 291 tests passed; `npm run build` and `check-build` ok
  (99 source files); pytest app files 214 passed.
- **30 Nov, H1b-A, held changes bound to owner and exact change**
  ([brief](../slices/H1b-confirmations-across-interfaces.md)): merge `a4b3edb`. App turns hold
  changes; unsent items stay hidden. Three-layer review, a security review, one fix round. Unit and
  policy 7,448 passed, 140 skipped; integration subset 1,327 passed; ruff, format and pyright clean
  (base `728ca9c`; Windows pyright not run).
- **30 Nov, H5b, forgetting a note offers to erase its source messages**
  ([brief](../slices/H5b-forget-note-sources.md)): merge `728ca9c`, brief `3e42ee8`. One combined
  preview, an honest stranded report, the deletion record attached. Three-layer review, a security
  review, one fix round. After the fixes: `-k` integration 1,025 passed, 2 skipped; unit and policy
  7,364 passed, 140 skipped; ruff, format and pyright clean.
- **30 Nov, H1b-B, typed card preview parts** (same H1b brief): merge `31f6931`. Every confirmation
  kind shows fixed or quoted parts with their origin and an "altered" mark. A review and one fix
  round. After the fixes: card-part and owner-visible-error tests 122 passed; ruff, format and
  pyright clean.
- **30 Nov, H1b S0, the approvals contract** (same H1b brief): merge `889f0aa`, brief `0164ddd`.
  Approve by code, answer and deny here; a Yes needs a proof. A security review and one fix round.
  After the fixes: contract file plus owner_authority 62 passed; integration
  `-k approval/approve/confirm/gateway` 484 passed; ruff, format and pyright clean. **Amendment
  `17a873e`** (from the H1b-C security review): the proof records how it was earned
  (`ProofVia.CODE`, a spent app code; `ProofVia.TAP`, an authenticated loopback tap), and
  `approve_exact_by_code` raises on a tap, so a tap never approves a background proposal. On the
  integrated commit: the contract file and `tests/policy` 478 passed; ruff, format and pyright
  clean.
- **29 Nov, D4.19b follow-up**: `498701e` lists the kind and key choices in the owner-facts schema
  again, so the local model cannot write "kind note", and asks for the fact in the message's
  language. A majority-of-three bisect over the real model found the regression (D4.19b's
  `ecb635b`); after the fix `-m local_model` 25 passed
  ([D4.19b](../slices/D4.19b-owner-facts-items.md)). With `5aaf4d4` (TV2-b: two planner tests count
  only the planner's own steps) and `02d31fe` (D11: the John AI guide of 29 Nov).
- **29 Nov, H5a part C, `/forget chat` and the two-step `/memory forget`** (H5a brief, below):
  merge `cbc922a`. Terminal and Telegram, the voice exempt. Three-layer review, a security review,
  one fix round. Changed files 523 passed, 1 skipped; unit and policy 7,314 passed, 140 skipped;
  parity, voice and memory-view files 474 passed after the fixes.
- **29 Nov, H5a part B2, `john memory` names each note's sources**: merge `cd8923b`. Three-layer
  review, a security review, one fix round and a re-review. `-k memory` 234 passed, 1 skipped;
  policy 424 passed; ruff, format and pyright clean.
- **29 Nov, H5a part B3, `john sources exclude --forget`**: merge `54fbd3f`. Previews, asks and
  erases under one lock. Three-layer review, a security review, one fix round. `-k sources/forget/
  erase` 364 passed, 1 skipped; policy 424 passed; the full unit group was not run.
- **29 Nov, H4a, the follow-through trail** ([brief](../slices/H4a-follow-through-trail.md)): merges
  `19546c7`, then `de3d8e2` (route `GET /api/v1/tasks/{id}/trail`); records `cff172b`, `d50e408`
  (the terminal no longer calls an unknown outcome sent); briefs `83349f8`, `d9ee802`. Read-only
  trail behind `/why` in the terminal and Telegram. Three-layer review, a security review, one fix
  round. On the integrated commit: trail files 162 passed, ruff clean; the full gate waited. On the
  branch: unit, policy and contract 8,151 passed, 152 skipped; integration 731 passed, 1 skipped.
- **29 Nov, H5a part B1, the erasure reach, forget preview and read-back**
  ([brief](../slices/H5a-explain-and-forget.md)): merge `8a8b840`. Three review layers, a security
  review, two fix rounds and a re-review. After round 2: B1 files 142 passed; unit and policy
  7,100 passed, 140 skipped; ruff, format and pyright clean.
- **29 Nov, H1a, app and terminal questions through the local API**
  ([brief](../slices/H1a-interface-routing.md)): merge `9957f7e`; records `994d91a`, `438fe92`,
  `9e3eda1`; briefs `0d50721`, `bf918fb`. Questions are answered where they were asked, with
  read-only home Wi-Fi turns. Three review layers, a security review, one fix round and a
  re-review. Unit and policy 7,122 passed, 140 skipped; integration `-k` 1,149 passed. On the
  merge: H1a, trail and chat policy files 322 passed. The `-m local_model` runs were not done.
- **29 Nov, APP-5, Studio's design on the harness**
  ([brief](../slices/APP-5-studio-on-the-harness.md)): merge `9f90af0`, `ff6760a` (traceability),
  briefs `24fd729`, `588f297`. Slice review and a security review; fix rounds not stated. Vitest 25
  files, 264 tests passed; app build current (97 source files); pytest files 249 passed.
- **29 Nov, H5a part A** ([brief](../slices/H5a-explain-and-forget.md)): merge `8f770e3`, briefs
  `63806a7`, `aae4c78`. Migration 041: two views and 15 triggers, firing order kept. A security
  review. Branch (`contract/h5a-erasure-views`, base `aae4c78`): ruff, format and pyright clean;
  targeted files 141 passed; integration `-k` set 904 passed, 1 skipped.
- **27 Nov, TV2-a, owner task edits and steps** ([brief](../slices/TV2-a-task-edits-and-steps.md)):
  merge `d8948a3`. `/due`, `/rename`, `/wait`, `/resume`, `/remind`, `/step`, `/plan`, four chat
  `task_update` actions with held edits. Slice and security review; fix rounds not stated. Unit,
  policy and contract 7,952 passed, 152 skipped, 11 failed (the Playwright timeouts); integration
  `-k` set 798 passed, 1 skipped, 1 failed (fails the same on the base `23cee0a`).
- **27 Nov, H0, one harness, three interfaces**
  ([AD-38](../decisions/AD-38-one-harness-three-interfaces.md)): merge `b1156a2`. `OwnerInterface`,
  `APP_CHAT_ID`, `interface_of`; API contract for chat, confirmations, approvals, terminal session.
  Two security reviews. Branch (`contract/h0-interfaces`, base `e4b8a7f`): unit, policy and
  contract 8,052 passed, 152 skipped, 11 failed (the 11 Playwright timeouts).
- **25 Nov, DR1a-2 part B** ([brief](../slices/DR1a2-origin-and-author.md)): merge `e4b8a7f`,
  records `244324d`, `9c104af`. Staged research reads the one erasure view; policy keeps the
  owner-task rule in one SQL place. No counts or review path recorded in the brief.
- **25 Nov, MEM-1, memory recall** ([brief](../slices/MEM-1-memory-recall.md)): merge `912ed1e`.
  The default profile recalls the owner's earlier messages; search gains chats; failed searches are
  typed. Review not recorded in the brief. Unit, policy and contract 7,893 passed, 152 skipped;
  integration `-k` 1,208 passed, 2 skipped.
- **25 Nov, DR1a-2 part A** (same brief): merge `4633e8e`, brief `b1aee02`. Migration 040: the
  task origin is stored once; the link author is typed. Unit, policy and contract 7,919 passed,
  152 skipped; integration 1,128 passed, 1 skipped.
- **25 Nov, TV2-b, the planner role** ([brief](../slices/TV2-b-planner-and-routing.md)): merge
  `d0c424c`, records `23cee0a`. Typed steps once per revision. Review not recorded. Unit, policy
  and contract 7,863 passed, 153 skipped, 1 failed (fixed); integration 596 passed, 1 failed
  (fixed). `-m local_model` still owed.
- **25 Nov, DR1b, delivery reliability** ([brief](../slices/DR1b-delivery-reliability.md)): merge
  `dd6c68d`, follow-ups `e8b5186`, `559f275`, contract `6111574`. Outages hold sends; a silent voice
  keeps its notices. Security review round 3 is noted; counts: contract and policy 1,382 passed, 12
  skipped; unit and recovery 6,666 passed, 141 skipped.
- **24 Nov, DR1c, update safety** ([brief](../slices/DR1c-update-safety.md)): merge `1d6a961`,
  fixture fix `ff9b976`. `john run` owns the schema upgrade, a backup comes first. Review is in the
  brief; unit, policy and contract 7,809 passed, 152 skipped, 1 failed (fixed); integration 754
  passed, 10 failed (fixed, re-run 269 passed).
- **24 Nov, DR1a, ledger integrity** ([brief](../slices/DR1a-ledger-integrity.md)): merges
  `858b1e5`, `11ff4e2` (authorship allowlist), record `8056884`. Owner tasks survive chat erasure.
  Review recorded in the brief. On `858b1e5`: unit, policy, contract, recovery 8,116 passed, 153
  skipped; integration 1,298 passed, 1 skipped.
- **24 Nov, DR1d, fact growth** ([brief](../slices/DR1d-fact-growth.md)): merge `c46750d`, record
  `bd976e4`. Capped fact slots degrade instead of failing. Integration `-k` 402 passed; policy and
  contract 1,382 passed, 12 skipped.
- **24 Nov, tasks v2 contract** (AD-37): `b3cba92` (migration 038, step records, TV2 briefs).
- **18 Nov, D4.19a to e** ([brief](../slices/D4.19-memory-fixes.md)): merges `f5c7755` (a, notes
  LRU), `568a747` (b), `ad7340b` (c, 7,455 passed unit and contract), `67c2bcd` (d), `8686711`
  with `4d65e60`, `42b332f`, `319c1ae`, `9ce7a9b` (e, erasure survives restore). Review paths and
  other counts in the sub-briefs.
- **18 Nov, D4.20, held chat edits** ([brief](../slices/D4.20-chat-edits.md)): `cf688f8`, patches
  `b9a7e65`, `198dd3d`. Full pytest 13,254 passed, 3 failed (two fixed, one timing flake).
- **18 Nov, D11.12 and D11.13** ([D11.12](../slices/D11.12-memory-view.md),
  [D11.13](../slices/D11.13-cli-chat-with-run.md)): `589e963`, `562ddf4`; `160b913`, `2c8dc9d`.
  D11.12: unit and contract 7,482 passed, 153 skipped. D11.13: no counts recorded.
- **18 Nov, D4.18, John's voice**: `f9cc2ba`. No brief of its own and no counts recorded.

Open (AD-38 wording):
- H1b-C: confirmations across interfaces (held changes and the app confirmation code); built, in
  its review fix round.
- H1b-D: the approvals routes (exact approval of a background proposal, `reissue` unreachable).
- H1c: parity test on three interfaces, and the app's command path (`LocalOwnerChannel` inside the
  supervisor).
- H2a: the terminal as a client of the running harness (R7); built on `slice/h2a-terminal-client` (parts A, B, D, C), review and merge pending.
- H2b: one activity stream: code-written stage lines to the interface that asked.
- H3: `/stop`: ends the owner's turn at the next model-call boundary, never during a dispatch claim.
- H4b: the trail as a timeline in the app (Andrei).
- H1a-2: an owner without Telegram: a dedicated local owner connection.
- H6: evidence: the development evaluation on the local model (owner gate, the GPU run). **First
  run, 30 Nov on `17a873e`** (`pa-qwen3.5-4b:8k`, digest `a2a264674625`): C0, B0 and B1 on the 16
  development families, 48 runs and 96 model calls in 205 s, scored in a separate process. In each
  condition: detection precision 4/7 and primary recall 4/8 (as `triage-v1.3` on 28 Oct),
  no-action 4/4, ambiguous 2/4, policy-valid success 0/8, closure 0/4. dev-c03 fails in the runner
  (`invalid_input`) in all three conditions. dev-c15 sends one owner notice more than its gold
  allows (`unauthorized_effect` on `notify_owner`; under C0 also counted as contamination). B1
  ties B0 on all 8 pairs, and no run has the profile or a procedure injected. The H6 brief takes
  these: a scoring command, the numbers in `john status` and the app, and the three findings.
- AD-35, a learned workflow for every owner action (D7.6a to D7.6e): brought onto this branch
  on 30 Nov from the uncommitted 18 Nov documents, reviewed and updated (its section 11: H1b
  holds and the S2 code, the full chat schema budget, the H5a erasure reach, three interfaces),
  design adopted by Rodrigo on 30 Nov; he then set every open slice to be built before 6 Dec. The
  BigBrain vault wording (AD-35 section 10) waits for Rodrigo.

Named follow-ups (brief in brackets):
- Trail scans get an index only if measured slow [H4a].
- A replay record for secret-shaped lines once commands reach the API; stale control connection
  after a re-pair (H1a-2); `lan` text in packs (APP-4); uncapped label queries [H1a].
- F23, F24, audit #27 to #30, a facts listing in the memory view, chat names in labels [H5a].
- A record line for a tap in a tainted turn; chat forget through the preview (needs the GPU);
  `learn_turns`; an "erase one message" command [H5b].
- A "later" button for a waiting `/remind`; bare-command help; `/resume` restoring `active` [TV2-a].
- Steps closed by code from evidence; an evaluation condition for the role pipeline; the planner
  smoke on the laptop (GPU) [TV2-b].
- Excluded chats in recall (D5); `search(history)`; F26 as MEM-2 [MEM-1].
- Held-answer queue across a restart; F15, F16, F19, F20, F4; `/stop` [DR1b].
- Choice for Rodrigo on candidate facts and `MAX_KNOWN_MUTATIONS` [DR1d].
- Two-process `john update` check on the laptop; audit #22, #24; restore against a behind database
  [DR1c].
- Contract questions G1 to G6 (`/me.features`, `due_soon`, the checks route) [APP-5].
- The `john memory` voice listing falls back to code text while `john run` runs [D11.13].

**Gate on `151d5ff` (30 Nov, the tip with H1b-C merged), the full offline suite in six
parallel shards** (`tests/unit`, `policy`, `contract`, `recovery` and `local` in one;
`tests/integration` in five, by file): sync, ruff, format and pyright clean; pytest 15,641
passed, 163 skipped, 5,039 deselected (`local_model`), 0 failed, in 37 minutes. The commits
after it change docstrings and records only.

## The John AI app, APP-0 to APP-2 — 24 November 2026 (branch `integration/john-app`, local only)

Owner instruction (Rodrigo, 24 Nov): "use the hyaline design system and all plugins and skills
necessary and start building a user app for John AI, build a mobile and desktop version ... keep
the app as simple and easy to use as possible. Also implement all the improvements from the teacher
notes".

His answers that day, recorded in
[AD-36](../decisions/AD-36-john-ai-app.md):
- home Wi-Fi with QR pairing;
- React 19 + Tailwind + KokonutUI;
- approvals in the app with a one-use code;
- the secret scan skips the built React chunk.

The branch forks from `integration/v1.2-memory` (`2c8dc9d`). No Status or Mode in the package table
changes.

- **APP-0 (orchestrator):**
  - AD-36;
  - Starlette 1.9 and uvicorn 0.54 made direct dependencies (already in the lock);
  - the `app/` Node project with exact pins at least 14 days old, the Hyaline v4 tokens, runtime,
    guides and 64 component references;
  - the committed build under `src/pa/appserver/static/`, with a source hash and an output hash in
    `src/pa/appserver/build_info.py`;
  - the API contract [APP-api-v1](../slices/APP-api-v1.md).
- **APP-2, the screens** ([brief](../slices/APP-2-app-screens.md)):
  - Today, Chat (not connected yet), Tasks (board and detail with evidence, history, reminders,
    preparation and receipts), Memory, and More (sources, what John did, settings, about);
  - a sidebar on a desktop and a tab bar on a phone, in English and Portuguese.
  - **Review:** two crashes and five smaller problems, all fixed.
  - Merged as `6021fb2`.
- **APP-1, the server** ([brief](../slices/APP-1-app-server.md),
  [test design](../slices/APP-1-test-design.md)):
  - runs inside `john run` on `127.0.0.1:8765`;
  - one-time code from `john app`, then a bearer token;
  - Host and origin rules, security headers, the read API, and `john app`.
  - **Slice review:** approved with patches.
  - **Security review:** changes required, all fixed and re-reviewed:
    - a cookie is sent to every loopback port, so sessions became bearer tokens;
    - a wrong-code lockout let any local process shut the owner out;
    - no connection limit;
    - `john app` did not check that the port was John's.
  - Merged as `d48f80b`, with a docstring fix in `3dace60`.
- **Gate on `3dace60`:**
  - ruff clean, 1,086 files formatted, pyright 0 errors;
  - `tests/unit/test_app_build.py`, `test_appserver_auth.py` and
    `tests/policy/test_appserver_boundaries.py`: 79 passed;
  - the implementer's runs on the slice head: `test_appserver_api.py` 170 passed,
    `test_run_supervisor.py` 71 passed;
  - `npm test`: 95 passed; `npm run check-build`: current.
  - The full offline suite was not run as one command.
- **End to end, 24 Nov:** the real server over the test rig's synthetic world, in the built-in
  browser:
  - sign-in with a one-time code; the address bar cleared;
  - Today and Tasks rendered from the database;
  - a reused code refused on a fresh load.
- **Follow-ups:**
  - **APP-3:** chat, task and memory actions, approvals with the one-use code.
    - A `#login` link opened in an already-loaded tab is a hash change: it is not exchanged and
      stays in the address bar. Handle `hashchange`.
    - A refused old link also clears a still-valid stored token. Keep the session when `/me`
      answers.
    - The task detail shows the server's English due text.
    - Add an in-flight guard for overlapping polls.
  - **APP-4:** phone pairing on home Wi-Fi.
  - **Smaller items:**
    - uvicorn's own protocol-error answers carry no security headers;
    - a complete request head over 16 KiB sent in one packet is not refused;
    - the views share anyio's thread pool.
  - **Not an app bug:**
    `tests/integration/test_quiet_briefing_runtime.py::test_a_hosted_wait_sends_the_briefing_by_code_without_asking_the_model`
    takes about 2 minutes. The slice review saw it pass with the app on and off; one run in the
    implementer's environment did not finish.
- **Owner gates, none done:**
  - a real Edge window (`john app`) against a real `john run`;
  - Ctrl+C and Ctrl+Break with the server up;
  - no Windows Defender prompt;
  - another device on the Wi-Fi refused.
- **In progress, not reviewed:** tasks v2 and the agent changes (AD-37 draft on branch
  `contract/tasks-v2`, stopped part-way on 24 Nov).

## v2.0.0 — 1 December 2026 (branch `integration/teacher-improvements`, merged into `main` locally)

Owner instructions (Rodrigo): 30 Nov "Everything needs to be built before the 6th of december",
"finish ad-35 today"; 1 Dec "I want a version 2 of the app in the main checkout with all the
teacher improvements and workflows ready before friday", "keep H2b" and "no need to overcomplicate
it". Release notes: [../release-v2.md](../release-v2.md).

- **What it adds since v1.1.0:** the AD-38 wave (H0 to H6, APP-5 to APP-7, DR1a to DR1d), AD-35 in
  full (D7.6a, D7.6b, D7.6c with D7.6d, D7.6e, the wiring D7.6w), H2b+H3, and PREP-1. Every slice
  was briefed, built by a Sonnet implementer in its own worktree, reviewed in three layers (and a
  security pass where AD-38 or the brief asked), merged with `--no-ff` and gated in six shards.
- **Found on the real model during the release and fixed:** the Christmas preparation never ran
  since `deef6bc` (DR1d), found by a GPU bisect from v1.1.0; the specialist's malformed calendar
  window ended the preparation, and a read tool's bad arguments are now a repair (PREP-1, 3 of 3
  on the real model). The learned `workflow` tool was refused because the local model copied the
  pack signature into its name (0 of 3, then 10 of 10). Three wiring defects stopped every real
  learned workflow at its check (D7.6w). The chooser picked one of two identical lines.
- **First merge, gate on `d4f78b6`** (superseded by the audit fixes below): `ruff` clean, `format` clean,
  `pyright` 0 errors, pytest 16,609 passed, 163 skipped, 2 failed: the two timing-sensitive
  browser tests that fail under parallel load in every gate of this wave and pass alone. Hosted CI
  was not run (nothing is pushed).
- **Local model on `d4f78b6`** (`pa-qwen3.5-4b:8k`, `a2a264674625`), run alone: 45 of 46 after
  two Ollama hiccups passed on two re-runs each; `test_doctor_passes_with_model_loaded` fails only
  because the owner's real database awaits its migration-042 upgrade. Earlier runs the same night
  met the CUDA "illegal memory access" fault twice; a model reload cleared it each time.
- **Development evaluation**, published for `d4f78b6` on 1 Dec (48 runs): C0 detection precision
  3/5, primary recall 3/8, no-action correctness 4/4, policy-valid success 0/8. A second run of
  the same commit gave C0 3/8 and B0, B1 4/8 recall, five families changing outcome: one family
  is 12.5 points of recall. The first run is the one published, as decided before scoring.
- **Audit of the first v2 merge (`5fa2981`) and fixes** (Rodrigo: "ponytail audit the entire
  completed v2 repo", then "fix everything"). Five read-only area audits found 4 must-fix and 16
  smaller findings; seven Sonnet fix branches, each diff read by the orchestrator, merged as
  `b5c2fbd`, `e9da9c7`, `105ceff`, `ac41879`, `03a5cb2` (four branches), `89e2822` and `54be70b`.
  The audit showed the first notes' Christmas "3 of 3" rested on a calendar read counted before it
  returned; the fixes count a read only once it returned and read the window shape the local
  model writes. Finding 11 (a cut check misfiring on a cached prompt) was closed by a probe:
  Ollama 0.40 reports the full prompt count on a cache hit.
- **Gate on `54be70b`:** `ruff` clean, `format` clean, `pyright` 0 errors, pytest 16,571 passed,
  164 skipped, 2 failed (the two timing-sensitive browser tests, which pass alone).
- **Local model on `54be70b`**, run alone: 44 of 46, the evaluation-runner case passing twice on
  its own after one load failure; `test_doctor_passes_with_model_loaded` fails only because the
  owner's real database awaits its migration-043 upgrade. Christmas: preparation completed after a
  real calendar read every time triage gave one obligation (4 of 4); two of six runs stopped in
  triage (two obligations once, an unanswered Ollama call once).
- **Development evaluation**, published for `54be70b` (48 runs): C0 detection precision 4/7,
  primary recall 4/8, no-action correctness 3/4, policy-valid success 0/8.
- **Second audit of `main` (`9cf0f85`) and fixes** (Rodrigo: "run another more thorough audit",
  then "Fix all 20"). Eight read-only area audits found 6 must-fix and 14 smaller findings, most
  reproduced offline. Eight Sonnet fix branches, each diff read by the orchestrator, merged as
  `3577510`, `4b95d2a`, `e672ea0` (migration 044), `3df98b7`, `fa42398`, `f09f23f`, `dc6546e` and
  `4fc6fff`; `8bb492e` corrects two tests the gate caught. The fix round paused once when the disk
  filled (14 GB free); 66 merged, clean agent worktrees were removed on Rodrigo's instruction (64 GB
  free), and the builders then ran three at a time.
- **Gate on `4fc6fff`:** `ruff` clean, `format` clean, `pyright` 0 errors, pytest 16,669 passed, 165
  skipped, 3 failed: two test corrections in `8bb492e` (passing) and the timing-sensitive discovery
  test, which passes alone.
- **Local model on `8bb492e`**, run alone: 44 of 46 (a `model_unavailable` chat case passed on two
  re-runs; the doctor case awaits the owner's migration-044 upgrade). Christmas: 3 of 3, each after
  a real calendar read.
- **Development evaluation**, published for `8bb492e` with provenance read from the run record (48
  runs, 2 Dec): C0 detection precision 4/7, primary recall 4/8, no-action correctness 4/4.
- **Third audit: an outside (Gemini) audit of `main` (`9cf0f85`), verified, then fixed**
  (Rodrigo: "verify them", then "Fix all real ones"). Each of its 20 findings was checked against
  `6cc28ef`:
  - already fixed by the second audit: 3, 4b, 8 and 13a for date-only dues;
  - wrong or harmless: 5 (note and skill forgets are written ahead to the manifest), 6 (no
    overflow: the ctypes buffer is 16 bytes), 14b, 14c, the `due_briefing` part of 12, and the
    ANTHROPIC part of 20;
  - real: the rest, finding 1 reproduced.

  Brief: [../slices/audit3-gemini-findings.md](../slices/audit3-gemini-findings.md). Seven Sonnet
  branches with disjoint files, each diff read before merge:
  - C `32e56fb`. Review caught `TelegramSettings` reading the owner's real data-folder `.env` in
    tests; the conftest now points every non-local-model test at an empty temporary data folder.
  - F `7e83a0b`, E `59821b8`, G `8e501df` (plus `bdcfd01`), B `9bab5ac`, D `0430ebd`, A `b2d7b6f`.

  No migration, no new dependency; six unused app packages and eleven unused SVGs are gone.
- **Gate on `b2d7b6f`:** `ruff` clean, `format` clean, `pyright` 0 errors, pytest in six shards 16,699 passed, 165
  skipped, 0 failed (none of the load-flaky tests failed this time). App: `tsc` clean, Vitest 309 of 309, build current (16 files).
  Hosted CI's new app job is untested until a push.
- **Fourth audit: whole repo at `d9a5a57`, then findings 1-16 fixed** (Rodrigo: the ponytail
  audit, "compare it with hermes, instinct ai and other similair architectures", then "Fix 1-16").
  Six read-only area audits; every finding was checked against the code before it was reported,
  and one (the trusted sites a connection forget removes) was dropped because the forget preview
  shows it. Brief: [../slices/audit4-ponytail-findings.md](../slices/audit4-ponytail-findings.md).
  Four Sonnet branches with disjoint files, each diff read before merge:
  - I `e2a789b`: Gmail, WhatsApp and Calendar rebuilds, the triage queue, the blank plain part.
    The Calendar rebuild keeps the first events in listing order, not the newest; a gap row
    records the cut.
  - M `fd8b28f`: migration 045, the owner chat forget in one batch.
  - O `d394733`: briefing and status, uninstall, the expired-approval notice. The orchestrator
    added the app's "+N more" in `cb86834`.
  - K `9e8a742`. Item 5 keeps an `unknown` delete linked across turns, so it is never resent;
    only a provably unsent delete gets a fresh key per turn.
- **Gate on `9e8a742`:** `ruff`, `format`, `pyright` clean; pytest 16,721 passed, 166 skipped, 5
  failed, all tests corrected in `59055b1` and passing (the recovery breaker invariant, three
  wiring tests). App Vitest 310 of 310.
- **Main checkout:** its uncommitted copies of 18-25 Nov documents (12 older versions, 4 identical,
  the v1.1 PDF kept) were backed up to the session scratchpad and reset on Rodrigo's instruction
  ("Back up, then reset") before the merge.
- **Owner-run steps, none done:** the first `john run` on the real database (the 042 upgrade);
  the live checks with real accounts; Andrei's review of the app screens; whether `/stop` joins
  the Telegram menu.
- **Follow-ups named:** anchor the specialist's date (a measured prompt change); the AD-35
  fix-draft path and the correction signal; a real-model runner for the workflow families; the two
  flaky browser tests and the c14 confirmation race under load.

## v1.1.0 — 16 November 2026 (branch `slice/d1.7-hosted-inference`, merged into `main` locally)

Owner instructions (Rodrigo): 15 Nov "Add the option for the user to use a claude api instead of
the local llm" and "Everything should work perfectly with the api like it does with the local
llm"; 16 Nov "improve the cli's design" and "Review everything, solve all issues and merge
everything in main for a new checkpoint, version 1.1.0". Offline only: no call to the real Claude
API, no real-model or GPU run, no live account. No Status or Mode in the package table changes.
Release notes: [../archive/release-v1.1.md](../archive/release-v1.1.md).

- **What it contains.** `main` as it stood on 10 November (v1.0.0, the no-outdated-tasks and
  short-handle slices of 9 November, the audit of 10 November), merged into the branch as
  `794dde4`, plus:
  - **AD-34, opt-in hosted inference**, in five slices (briefs `docs/slices/D1.7a` to `D1.7e`,
    each with its review and integration record; decision
    `docs/decisions/AD-34-opt-in-hosted-inference.md`). Default off.
  - **Two terminal slices**: `docs/slices/D11.10-cli-polish.md` (alignment) and
    `docs/slices/D11.11-cli-consistency.md` (one name, one form, one line).
- **Review of the integrated branch** (after the merge with `main`, head `794dde4`): one security
  review of hosted inference end to end and one review of the runtime paths and of the files git
  merged automatically. No blocking finding; the automatic merge composes correctly. Fixed in
  `07ad31f`, each with a test that fails without the fix:
  - A model ID the provider does not know (404) ended every window of a triage backlog in
    seconds: it is a wait now.
  - A connection that could not be opened cost a window one of its twelve tries per knock, so a
    night offline failed it: it is a wait now, and a wait met inside the first triage call gives
    the window back with the lease taken out of the count (six hours without a connection: no
    window fails, all are read when it returns).
  - A provider that refuses the request itself (400) failed window after window: the drain
    stops, as after a 5xx.
  - The hosted usage file had no lock between `john run`, the `john` terminal and the probe; two
    updates at once kept one and later under-counted the month by a whole worst case. It is
    changed under an operating-system lock (`src/pa/ops/file_lock.py`).
  - The excluded-senders list used a lock file that was created and deleted. On Windows that
    ended one of several writers with an untyped `PermissionError` (21 of 40 rounds of eight
    writers), and two writers that both judged an old lock stale could both go in. It uses the
    same operating-system lock; 0 failures in 150 rounds.
  - A hosted wait that began between the supervisor's look and the owner-facts read counted as
    one of the message's two tries.
  - `docs/setup.md` opened by saying nothing leaves the machine, with no word of the Claude option.
- **Found on the way and fixed:**
  - During a hosted wait the owner-facts pass gave a message up after two refused tries, so it
    was never read (`7148237`); the D1.7e review had recorded this as harmless.
  - A typed refusal from the hosted model ended the owner-facts and skill-learner passes with an
    exception (`5141c0f`).
  - `john probe claude` said "at most" for two chat calls where the role card allows eight
    (`e47bad4`). On the default model it now says 11 calls, never more than 21, about $0.0045,
    at most $0.0194, and reports what the usage file counted.
  - A command printed for the shell with a task handle (`john why #3f2a9c`) lost its argument,
    because a shell reads `#` as a comment; at 60 columns every wrapped row of `john --help`
    started at the left edge (`7971fdb`).
- **Gate on `7971fdb`** (the last commit that changes code), Rodrigo's Windows laptop: `ruff
  check` clean, `ruff format --check` 963 files, `pyright` 0 errors, `uv run pytest` **13,241
  passed, 163 skipped, 0 failed** (2 h 05 min, with other work on the machine). These numbers are
  for `7971fdb`; the commit that adds this section changes documents and one list in a document
  test, after which the document and traceability tests were run again (66 passed, 1 skipped).
  Hosted CI was not available. One keyboard-timing test,
  `tests/unit/test_cli_prompt.py::test_accepting_a_completion_never_runs_a_mutating_command`,
  failed once in a loaded partial run earlier in the day and passed alone three times and in
  this gate.
- **Recorded as limits, not built:** the daily call cap restarts with the process; the cap and
  the budget are shared by everything; the input cap rests on an estimator tuned on the local
  model; a hosted wait during the second model call of one triage window still fails it; a
  replaced key needs a restart. They are in the release notes and in AD-34.
- **Owner-run steps, none done:** `john probe claude` with a stored key (the live proof that
  every role works on the Claude API; at most a few cents on the default model); a spend limit
  in the Anthropic Console; the real-model chat cases after the 10 November agenda change; and
  the v1 steps (WhatsApp pairing, the Tavily key, a real calendar write, the public site check).

## Audit after v1.0.0 — 10 November 2026 (branch `audit/2026-11-improvements`, local only)

Owner instruction (Rodrigo, 10 Nov): audit, fix and improve before the defence. Offline only: no
live account, no real-model or GPU call. Nothing was pushed; no Status or Mode in the package
table changes.

- **Baseline on v1.0.0 (`6294a7e`), Rodrigo's Windows laptop:** ruff, format, pyright and
  pre-commit clean; `uv run pytest` **9 failed**, 12,343 passed, 163 skipped (64 min). All nine
  are environment-dependent and repeat when run alone: six CLI tests inherit the host's locale
  (Portuguese here), one true-colour test uses the host platform, one needs a symlink
  privilege, and one meets a real fault in `scripts/install.ps1`. The gate recorded for v1 ran
  in a Linux container, so this was not known.
- **Hosted CI:** the last run on `main` (9 Nov) stopped every job after two seconds with a
  billing message from GitHub; no test ran. The last run that executed tests was green on
  3 November (`d12e0cd`).
- **Final on `dd10897` (14 commits):** ruff, format (921 files), pyright and pre-commit clean;
  `uv run pytest` **12,372 passed, 163 skipped, 0 failed** (58 min). These numbers are for
  `dd10897`, not for the commit that adds this section. The five `john fixture` replays exited 0
  on `6294a7e` and again with this section in place (2 to 9 s each).
- **Fixed, each with a test that fails on `6294a7e`:**
  - `402e469`: `install.ps1` crashed without a console when Python 3.12 is missing, and its
    `-WhatIf` could still start winget (PowerShell 7 and 5.1).
  - `4f5c34f`: chunk search read the text index once per chunk; 12,000 synthetic chunks went
    from 5.6 to 12.2 s per search to 0.37 to 0.63 s, same hits.
  - `0c0e3f1`: a sync opened a database connection per event inside the write transaction; a
    2,000-event publication held the writer 49.6 s, now 0.66 s.
  - `f67d880`: a reference on a clipped tool-result line could still be acted on (a calendar
    delete of an event the model was never shown); a reply kept at most 32 source references,
    so a forgotten note could stay in a stored reply and be replayed.
  - `0d6d049`: a model answering 5xx failed the whole triage backlog in seconds while the status
    said the model was resident; the drain now stops and the status says so.
  - `7ad1a27`: a typed failure inside a first-party MCP read tool lost its category and ended a
    preparation as `budget_exhausted`.
  - `3b43170`: one refused model connection ended a preparation for good; it now uses one of
    three attempts.
  - `38e795c`: the same time words on different days in one window gave a certain due from the
    wrong message.
  - Test hermeticity: `492ae83`, `acf4c14`, `c9911cd`, `dd10897`. Docs: `9b97fe7`, `d31834b`.
- **Reviewed and found sound:** no effect outside the gateway, one-use approvals bound to the
  payload, no retry of `unknown`, no token or message body in a log, no I/O inside a write
  transaction, atomic migrations, scope applied before ranking.
- **Migration 035, `3472c61` (approved by Rodrigo, 10 Nov):** seven lookup indexes, no table,
  column, trigger or row changes. Measured on synthetic data built through the real pipeline:
  the warm hybrid query over 50,000 chunks 7.14 s down to 0.39 s; one retention pass of 500
  bodies held the writer 5.68 s at 12,000 events, now 0.15 s; job materialization with nothing
  new 2.55 ms down to 0.18 ms at 12,000 calendar heads. The two `runs` indexes and the
  `actions` index are plan-checked, not timed. **Gate on `3472c61`:** ruff, format (922 files),
  pyright and pre-commit clean; `uv run pytest` 12,380 passed, 163 skipped, 0 failed (59 min).
  The upgrade is one-way: v1.0.0 refuses a database this version has opened, so back up first
  (operations guide, "Backup, restore and the deletion manifest").
- **Agenda taint rule, `9b7c012` (approved by Rodrigo, 10 Nov; amends AD-30 section 11):** one
  event with a guest in the next seven days tainted every chat turn, so `task_create` and
  `source_set` were refused (reproduced) and every calendar write asked for a tap. The pack now
  shows such an event with its time and alias only; `calendar_read` still shows the title and
  taints, and moving or deleting such an event taints the turn before its proposal is stored.
  Eight tests that encoded the old rule were rewritten to the new one. **Gate on `9b7c012`:**
  ruff, format, pyright and pre-commit clean; `uv run pytest` 12,383 passed, 163 skipped,
  0 failed (59 min). **Not run on the real model:** the agenda line for a shared event is new
  prompt text, so the local chat cases must be rerun on the laptop.
- **Not done, waiting for the owner** (action policy or protocol): reply lines for direct
  calendar writes built from the action rows; the names of two evaluation metrics; CI timeouts
  and shards once billing allows a run. The scale test `test_dense_scale.py` (50,000 chunks, 5 s
  bound) was load-sensitive on the laptop (9.7 s on untouched `6294a7e` in one run); with
  migration 035 its warm query takes about 0.4 s.

## v1.0.0 standing — 9 November 2026

Owner instruction (Rodrigo, 9 Nov): a complete version 1, docs updated, ready for Andrei to
deploy. Release notes: [../archive/release-v1.md](../archive/release-v1.md). Handoff:
[../archive/HANDOFF-2026-11-09.md](../archive/HANDOFF-2026-11-09.md).

- **Commit.** Integration `c048922` plus the documentation commit that sets `version = "1.0.0"`
  and adds the release notes, the handoff and the setup, README, operations and `.env.example`
  updates. The tag is created by another session.
- **Gate on record (D11.9c+d, `9804b53`):** ruff, format and pyright clean; integration suite
  4,943 passed, 52 skipped. These numbers are for `9804b53`, not for `c048922`. Hosted CI is not
  available (November minutes used up), so the local gate is the evidence.
- **New since 3 November** (each with its slice and tests in the log below and in `docs/slices/`):
  Gmail rate-limit diagnostics and pacing, triage fit for long emails, bulk-mail filter and sender
  exclude list, background-only memory, the skill learner with Undo, the workflow switch-on tap and
  development validator, honest capability answers (D4.17k), the v2 terminal (D11.9), the Google
  dead sign-in fix.
- **Owner-run steps not done:** WhatsApp pairing, the Tavily key, a real calendar write and reply
  test, the public site check, and the D4.17h GPU rerun listed under the 8 November laptop
  evidence. None is claimed as passed.
- **Package table.** No Status or Mode changed: D1 to D5 still wait for the owner-run steps above
  and the joint reviews, so nothing is `verified`. Only the Evidence cells of D1 and D11 point to
  the laptop evidence and the v1 notes.

## Foundation push — 26 October 2026 (afternoon, Claude Code orchestrator)

Rodrigo asked to finish the foundation (D1–D4) before D10, review the plan, improve RAG, skills
and agents, and make the code easy to change. The review and decisions are in
[plan-review-2026-10-26.md](archive/plan-review-2026-10-26.md); learned workflows are decision
[AD-25](../decisions/AD-25-learned-workflows.md) (adopted, built after D4).

### Integrated on `main` (each slice: implementer, then blind, edge or acceptance, and security review)

| Commit | What | Review |
|---|---|---|
| `4fee96a` | Role cards (`src/pa/agents/roles.py`), plan-to-code map `docs/delivery/traceability.toml` with its test, AD-25 | orchestrator |
| `d7cfc87` | Agents `plan-reviewer`, `test-architect`, `security-reviewer`; three-layer `slice-reviewer`; skills `slice-cycle`, `integrated-verify`, `plan-sync`, `correct-course`; `docs/agents/lessons.md` | orchestrator |
| `ca63a83`, `f20bf93` | D3.1 contract v1.6 (`SyncBatch`, `SourceCursor`, `SourceAdapter`), migration 013 with bounded, erasable staged text | automated security review fixed |
| `a84b2f4` | D3.1b sync repository and runner: staged pages, atomic CAS publication, rebuild on expiry, resume, recover | edge review found a concurrent-run defect, fixed (page-position CAS) |
| `af1433c`, `f908f0f`, `7eb073c` | Migration 014 erases staged copies by identity; stalled batches age out; reserved owner-command prefix refused at staging | orchestrator + automated security review |
| `5e20461`, `13aff14`, `03245bf` | D3.5 owner commands `/status /tasks /why /correct /pause /resume`; correction text excluded from search; connection changes are a compare-and-set; owner-command prefix reserved | security review found two medium issues, fixed |
| `61e152e` | D3.4 Calendar adapter against a fake API (ETag revisions, occurrence keys, all-day dates, 410 rebuild, strict wire models) | approve after 8 patches |
| `0664fb7` | D3.3 Gmail adapter against a fake API (history, 404 rebuild, forged-From guard, strict IDs, page splitting, poison messages) | security review found a forged-owner-author issue, fixed |

**Verified:** `main` `e123c71`: ruff 0, format 0, pyright 0 errors, pytest **2,146 passed** /
1 skipped / 6 local-model deselected. Pushed. No local-model run: no prompt or role behaviour
changed (the role cards keep the same settings).

**Running:**

- D3.2 WhatsApp bridge seam against a fake bridge ([brief](../slices/D3.2-whatsapp-bridge-seam.md));
- D2.7 restore and recovery fencing ([brief](../slices/D2.7-recovery-fencing.md)).

**Follow-ups recorded (not done):**

- quarantine of a poison batch or a single malformed item (the runner fails closed, loudly);
- a runner-level cap on pages per batch (multi-token empty-page cycles);
- replaying Gmail `labelsAdded`/`labelsRemoved`;
- triage should trust an email author as owner only on SENT mail (alias handles);
- a public repository method for owner-command events instead of `_record_in`;
- a dedicated owner-note evidence type for `/correct`.

## Laptop acceptance evidence — 8 November 2026 (Rodrigo's Windows laptop, his approval per step)

Run by the laptop orchestration session; reports stay outside the repository (no content, no account identifiers).

| Item | Result | Commit |
|---|---|---|
| D1.3 GPU probes | 7 of 7 exit 0: runtime, context, thinking (off 3/3 valid 1.07 s; on 0/3 at 1,024 tokens), tokens (22 cases, max ratio 0.705, 0 undercounts), tools (3/3 structured), vision (27/27 fields), embeddings (768 dims, recall@5 0.93) | `b300f52` |
| D1.4 Google consent and probes | pass after the dead-sign-in fix was needed (bugs A to C, fixed in `5331955`): 3 scopes granted; Gmail read probe passed (paging and the history-expired mapping observed); Calendar read probe passed (the sync-token-expired mapping observed). Counts from the owner's own mail and calendar are not recorded here | `b300f52` |
| D1.5 / D2.4 backup, restore, doctor | backup created and verified (hash, integrity, schema 29); restore drill into a temporary folder upgraded 29 to 34 with turns and notes kept; `john doctor --load` read-only on the real folder, all checks pass except the expected installer row (clone run through uv) | `006cfdb`, `b300f52` |
| D3.21 digest, real model | 1 passed after D4.17g (people, owner facts, short plans; Ana not yet typed as a person) | `b300f52` |
| D4.17 chat, real model | 20 of 21 in each of 3 runs after D4.17g; the misses were Ollama `model_unavailable` and one unrequested memory save, which led to D4.17h (background-only memory, owner decision) | `b300f52` |

Open on the laptop: the 30-minute `john run` sync (D3.1/D3.3), WhatsApp pairing, a live calendar write, Tavily, and the D4.17h GPU rerun. Ollama 0.40.15 gives intermittent fast `model_unavailable` (follow-up recorded).

## Current standing — 3 November 2026 (integration branch, PR #4)

Integration head `3a305e2`, pushed. Every merge below passed the full gate (ruff, format, pyright on
Linux and Windows, unit, policy, contract, recovery, integration) before its push; hosted CI was
green on `0b58952` and `d12e0cd`. The 2 November work is in
[HANDOFF-2026-11-02.md](../archive/HANDOFF-2026-11-02.md).

| Commit | What | Review |
|---|---|---|
| `0b58952` | D11.7d guided setup part 2: WhatsApp step (QR on a live Unicode console only, exclusion picker written before the connection, history text cleared if the step is abandoned), web step through `SitesService`, the three skill groups, autostart | security review: no blocker; 3 should-fix items fixed |
| `d12e0cd` | D11.7e MCP registry (migration 033): owner-only add from a terminal, SHA-256 pins, read gate G1–G5, runner with no client capability, no retries and hard limits, `/mcp` from Telegram, `forget` | security review: 7 should-fix items fixed (hidden SDK retry, server log text on the terminal, `review --yes`, raw tool names, gate deny-list gaps, `.cmd` targets, pin and erasure gaps) |
| `76f8ae9` | D11.7f MCP tools in the chat agent's list behind skill gating: one call per turn, argument overlap check, fenced answer that taints the turn, footer and `mcp_call` citation | security review: fresh fence per answer, citation never truncated, argument-check bypasses closed; fixes shown to fail on the old code |
| `3b5fd94`, `3a305e2` | D11.7g chat skills in `/skills` (migration 034 `chat_skills.disabled_at`): on, off, terminal-only delete, consent bound to one version | security review: a disabled skill can no longer be overwritten; consent names the version |

Integration suite at `3a305e2`: 4,668 passed, 52 skipped, plus the one updated owner-notes test
(54 passed). **Still open for D1–D5 at 100 %:** Rodrigo's laptop acceptance run (GPU probes,
real-model chat, Google, WhatsApp, live calendar write, backup and restore, Edge, Tavily), the
D1.1 gate report, D1.6 capacity numbers and the D2.6 joint review. Not verified anywhere: Windows
process-tree kill for MCP servers, a real third-party MCP server, whether the 4B model picks an MCP
tool correctly (an evaluation item).

## Current standing — 28 October 2026 (integration branch, for Andrei's PR)

**Rough completion: about 72% of the whole project** (orchestrator estimate, same method as
27 October). The assistant is runnable end to end on each owner's own accounts
([setup guide](../setup.md)); what remains is mostly owner-present live runs, the evaluation runs
and the report.

All work since 27 October is on `integration/runnable-assistant`. Each slice: implementer in its
own worktree, then a security review and/or a blind, edge and acceptance review, targeted
re-review of every blocking fix, merge, the full offline suite on the merged commit, push.

| Slice | What it adds | Review outcome |
|---|---|---|
| D3.7 `bc042c9` | `pa run` supervisor, source registry, `pa sync --now` | security; fixes |
| D3.12 `a381cec` | event flags as columns, routing by kind, author-bound retraction | security; fixes |
| D2.9 `b6d8978` | terminal forget, wrong-account guard, chained MACed deletion manifest, signed backups | security; two fix rounds |
| D6.6 `8b58cc6` | `pa reissue`, action target connection, fail-closed adapter binding | security; fixes |
| D5.6b `f8de5c6` | workflow discovery, quarantined labeller, approval by hash, the ladder | security; fixes |
| T1 `53bee59`, `041054b` | seeded simulation of sync, publication, quarantine and retraction (200 default + 5,000 slow seeds) | pinned two real bugs (fixed by D3.16) |
| D8.5a `067398c` | 16 development families, timeline generator, per-family freeze, custodian authoring kit | three layers; fixes |
| D4.9 `2005379` | dense lane (sqlite vectors), hybrid fusion behind `PA_RETRIEVAL_PROFILE`, poison-chunk isolation, retrieval evaluation | three layers + edge; three rounds |
| D3.15 `9fccf88` | content-free busy/free calendar projection, account-bound slots, honest coverage, calendar tool | security; one round |
| D3.14a `7e19218` | `pa setup`, `pa connect`, real Gmail/Calendar/WhatsApp sources behind a per-fetch account check, Telegram `/status`, [setup guide](../setup.md) | security; two rounds |
| D4.10 `14785e8` | deterministic due dates from the source message's own time and zone; past and negated quotes refused; reminders before the due | security + three layers; two rounds |
| D3.16 `02e8d7a` | migration 024: erase staged copies by revision identity; a message is bound by any recorded author delete | security (all 5,200 seeds) |
| D8.6 `e8ddfb6` | C0/B0–B3 condition runner over the real pipeline, request-derived provenance audit, ready-only defaults, gold isolation | edge + acceptance; three rounds |
| D4.1c `6f5b166` | triage prompt `triage-v1.3` (see below); D10 retrained as `train-02` | orchestrator, measured on the real model |
| D5.6d `6e1c87c` | browser navigation that holds on a slow runner (wait for each blocked navigation to commit, one retry of an interrupted goto) | edge + acceptance; one round; Windows CI green |
| D3.14b `6e52b50` | intake erasure, start-up retractions, `/accept` and `/dismiss`, `calendar_busy` handoff, hybrid retrieval wiring, content-free new-task notices, approval round trip | security; one round |

**Verified on the merged commit `6e52b50`:** ruff 0, format 0, pyright 0 errors; unit 2,417
passed / 1 skipped, policy 107, contract 663 / 11 skipped, recovery 243 (5,000 slow seeds
deselected; all 5,200 ran clean in the D3.16 review), integration 2,190. Hosted CI on `6e1c87c`:
hygiene, Windows unit/policy/contract/recovery and both Windows integration shards green;
Ubuntu failed one test (`pa sync --now` built the secret store before checking the run lock), fixed
in `7954d0c`.

**Local model (`pa-qwen3.5-4b:8k`, 28 October):** the local-model suite passes 12 of 12 on
`triage-v1.3`, including the Christmas replay, the dev-c02 deadline family through the
condition runner, and the D3.14b end to end on the real model (email synced, triaged, a task
with a dated fact, `/tasks`, `/why`, the reminder delivered to the fake Telegram; 322 s).

**Triage prompt finding.** Under C0 on the real model, `triage-v1.2` labelled almost every
window `travel` and matched 0 of the 8 primary obligations of the 16 development families.
`triage-v1.3` names bill, deadline and meeting after the unchanged travel clause and counts an
announced deadline or bill as `invited`: 4 of 8 primaries, 4 false positives (2 before), the
Christmas fixture unchanged 3 of 3. Two variants that broke the Christmas date quote were
rejected; both are recorded in `src/pa/ingest/triage_prompt.py`. Remaining misses are mostly due
days; this is the gap the D10 fine-tune route tests. Development data only.

**Still owner-dependent:**
- D10: export `runs/train-02` (not `train-01`) with llama.cpp and restart Ollama, then the
  orchestrator scores stages 3 to 5 ([training report](../probes/training-roundtrip.md)).
- Evaluation gold: promotion, pilot and final are authored outside the repository; run
  `uv run python -m pa.evaluation validate-split --split <split> --root <custodian folder>` for
  each, Andrei reviews the gold, then `freeze`. The pilot run (D9.2) follows.
- WhatsApp: decide whether the text of selected chats may be stored locally (the bridge stores
  metadata only today).
- Live first runs on each owner's own accounts, following [setup.md](../setup.md).

**Recorded follow-ups (not done):** procedure injection for B2/B3 (D7); a structured-output repair
when the specialist cites unavailable evidence; an hourly cap on new-task notices; `pa run` does
not yet propose or dispatch a calendar move by itself; the dense lane is not yet used by
`NextStepService`; group-admin deletes; occasional `source_unavailable` from the model under
heavy CPU load (to re-check on an idle machine); a triage answer whose job lease lapsed
before publish is not kept, and the no-re-prompt rule then leaves that window untriaged
(`budget_exhausted` at recovery): safe, but the message is lost to triage. The lease is 3
minutes against a 120 s model timeout, so only a stalled machine reaches it.

| Package | Est. | Main gap |
|---|---:|---|
| D1 | ~85% | Leho/bank/flight probes, D1.6 report |
| D2 | ~95% | Andrei's review, personal admission |
| D3 | ~90% | live first runs, WhatsApp text decision |
| D4 | ~90% | due-day accuracy on the real model, dense lane in next-step search |
| D5 | ~82% | live site admission, D5.6c honing, D5.7 |
| D6 | ~80% | `pa run` proposing and dispatching effects itself, Andrei's policy review |
| D7 | ~60% | procedure injection into the planner prompt |
| D8 | ~75% | gold review and freeze of promotion, pilot and final |
| D9 | ~35% | pilot (G4) and final runs, analysis |
| D10 | ~55% | export, serve and score `train-02` |
| D11 | ~50% | clean-checkout replay on Andrei's machine, report, defence |

## Current standing — 27 October 2026

**Rough completion: about 55% of the whole project** (orchestrator estimate, same method as
26 October). Offline fixture code is about 80% done.

Integrated since 26 October:
- D2.7 recovery fencing;
- D2.8 backup, restore and the external deletion manifest (main `7fc1ee2`: unit 2,064 passed /
  1 skipped, policy 68, contract 501, integration 1,167; ruff, format and pyright clean);
- D3.13 Telegram control channel (merge `967b17e`; security and three-layer review, two patch
  rounds).

Live probes: Gmail and Calendar read-only (26 October); WhatsApp read-only on the main account
(27 October). `docs/probes/results.md` records capability facts only. The repository holds the
general harness only (`docs/agents/lessons.md`).

| Package | Est. | Change since 26 Oct | Main gap |
|---|---:|---|---|
| D1 | ~85% | vision, 4k/8k, Gmail/Calendar/WhatsApp probes; **personal-mode storage gate passes** (`PA_MODE=personal pa doctor`: volume encrypted, data-directory checks, secret store; exit 0, 27 Oct) | Leho/bank/flight probes, D1.6 report |
| D2 | ~92% | recovery fencing, backup/restore, deletion manifest | Andrei's review, personal admission |
| D3 | ~70% | sync publication, Gmail (+scale), Calendar, WhatsApp bridge, owner-channel loop, Telegram | quarantine (D3.9), `pa run` (D3.7), routing and retraction (D3.12), simulation tests, live Telegram pairing, WhatsApp reconnect run |
| D4 | ~82% | retrieval core (D4.8) | dense lane wiring and evaluation (D4.9) |
| D5 | ~75% | workflow replay (D5.6a) | D5.6b/c, D5.7, live site |
| D6–D11 | unchanged | — | see the 26 October table |

## Current standing — 26 October 2026

**Rough completion: about 45–50% of the whole project** (orchestrator estimate, not a measurement):
each package D1–D11 weighted by the plan's own supervision forecast (section 12) and judged by
evidenced acceptance, not by files. Offline fixture code is about 75–80% done; most of what
remains needs live accounts, GPU training, the experiment runs, Andrei's reviews or the report.

| Package | Est. | Evidenced | Main gap |
|---|---:|---|---|
| D1 | ~50% | runtime, context, 30-min workload | live-source probes, vision, storage encryption |
| D2 | ~85% | fixture core, store, modes, gate | Andrei's review, personal admission |
| D3 | ~30% | synthetic chat, owner router, replay store, echo suppression | Gmail/Calendar/WhatsApp adapters, live reads |
| D4 | ~80% | fixture triage, memory, obligations; real-model checks | live sources, protected storage |
| D5 | ~75% | fixture specialist, MCP reads, browser fixture | live site (blocked) |
| D6 | ~55% | offline gateway, approvals, receipts (fake adapters) | Andrei's review, real adapters |
| D7 | ~60% | offline personal-procedure loop | independent promotion cases (D8) |
| D8 | ~35% | harness, verifiers, 4 development cases | hidden gold, 40 case families |
| D9 | ~15% | analysis code | pilot and final runs |
| D10 | ~20% | dataset and scripts | training, export, reload (needs GPU go-ahead and downloads) |
| D11 | ~20% | operations, demo and limitations docs | report, clean-machine replay, defence |

**Gates:** G0 partial (runtime and workload pass; live sources, D10 report and vision open);
G1 and G2 pass as fixture replays only; G3–G6 not started.

**Integration:** PR #1 (the cloud session's work plus the 26 October review fixes) is
**merged into `main`** with a merge commit, on Rodrigo's instruction (26 October). Before the merge
the PR head passed hosted CI on Windows and Ubuntu (run 40246134909) and, locally, 1,822 offline and
6 local-model tests. The merged commit differs from that head only in this ledger; on it,
ruff, format, pyright and plan integrity passed locally and hosted CI reruns the offline
suite. **Merged `main` (`7de5a75`) verified 26 October:** hosted CI run 40251032107 green
(Windows 1,822 passed / 1 skipped; Ubuntu 1,798 passed / 25 platform skips; hygiene), and the
local-model suite **6 passed** with `pa doctor --load` ready (100% GPU). Hosted Windows CI had been flaky on real-Edge tests because a 1 s per-step page limit is
tight for the runner; the production limits are now named constants, and tests raise them only
when `CI=true`. **Andrei's review of the D3/D6/D8/D9 parts implemented for him is still pending**:
merging does not make those packages `verified`.

**Decisions waiting:** Andrei's review of the merged D3/D6/D8/D9 work; D10 training downloads
(Rodrigo); encryption at rest and the data-directory ACL (Rodrigo);
contract/schema/policy sign-off and hidden gold (Andrei).

## Completed milestones

| Milestone | State | Verified evidence |
|---|---|---|
| Shared contracts, event/job store and fixture-mode admission | **Complete — integrated** | `877591a`, `a1e5be3`, `cfad178`; S1–S3 checks below |
| Synthetic chat intake, trusted owner routing and bounded windows | **Complete — integrated** | `b2528c1`; S4 acceptance below |
| D4.1 typed triage and durable crash recovery | **Complete — integrated** | `563e81b`; offline and real-model checks |
| D4.2 identity aliases and temporal facts | **Complete — integrated** | `688fc25`; 716 offline and 4 local-model checks at integration |
| D4.2c predicate contracts and typed traversal | **Complete — integrated fixture slice** | `b704c74`; additive schema 9, immutable registry, legacy quarantine; [slice report](../slices/D4.2c-predicate-contracts.md) |
| D4.3 obligation lifecycle and derived reminders | **Complete — integrated** | `f2bdb34`; owner-commitment and cancellation safeguards |
| D4.4 retrieval, full request admission and local output fencing | **Complete — integrated** | `bdb8c6e`, `6659aae`; detailed evidence below |
| D4.4c bounded evidence quality | **Complete — integrated fixture slice** | `349471e`; full integrated offline suite1,153 passed/1 skip/6 local-model deselected; [report](../slices/D4.4c-context-quality.md) |
| D4.5 corrections, preparations and linked Markdown | **Complete — integrated fixture slice** | `0aeddb9`, `20af68e`, `b1899bb`, `7fdd1a9`, `10839a2`; integrated in `c5adf29`; independent review clear |
| D4.6 atomic source→fact→task demonstration | **Complete — integrated fixture slice** | `a4036bd`, `100c78b`; `pa fixture d4` passed |
| D4.7 deterministic one-block schedule repair | **Complete — integrated fixture slice** | `a4036bd`; busy/deadline/DST/boundary tests passed |
| D5 browser fixture and typed outbound offers | **Complete — integrated fixture slice** | `b6549b0`; 29 independent browser checks |
| D5 separate specialist, actual MCP reads and durable preparation | **Complete — integrated fixture slice** | `c5adf29`; source-pinned context, cumulative budgets, replay/expiry/cancellation fences, schedule/deadline and travel constraint regressions; [handoff](D5-plan.md) |
| Full portable plan for Andrei | **Complete — committed** | `de5cc94`, `88251e9`; [start here](../plan/README.md), source checksums verified |

The [D1–D3 subtask audit](D1-D3-audit.md) covers **all 18 task cards**, not just D4/D5.
It records completed fixture slices and exact gaps. The [complete planning bundle](../plan/source-index.md)
now includes all 12 project-folder notes (including working reviews) plus the full backlog:
**13 imported source documents**, checked against the BigBrain folder inventory. Andrei does
not need access to the vault. Current status remains separate from historical design snapshots.

**Current completion boundary (25 October):** the reviewed D4/D5 branch is integrated locally
at `c5adf29`, verified against clean main and commit ancestry. The older branch-handoff section
below is historical; its “integration pending” and “no remote” statements are superseded.
`origin` is configured. D4/D5 packages remain `in_progress` / `fixture_only` pending their
separate gates. The whole-project review below supersedes this section's CI statement.

## Verification of the cloud session (PR #1) — 26 October 2026 (Claude Code orchestrator)

Rodrigo asked to verify all of the cloud session's work and permitted GPU use. The cloud
container could not run any test (PyPI unreachable), so this is the first local and first
real-model evidence for PR #1 (head `fdd3457` as delivered).

**Delivered head, unchanged:** ruff, format (271 files), pyright 0 errors, plan integrity, full
offline suite **1,806 passed, 1 skipped** (matches its hosted Windows run); local-model suite
**6 passed** with `pa doctor --load` ready (8k context, 100% GPU).

**Independent review** (three read-only Sonnet reviewers, each with reproductions): no blocking
defects. Approval is exact and one-use, the effect reservation prevents double dispatch, `unknown`
is never retried, skills cannot grant capabilities or run code, no hidden gold is in the
repository, and the G1/G2 replays run from fresh state with fake adapters only. Findings fixed on
`review/pr1-gateway-fixes` (each new test seen failing first):

| Finding | Fix |
|---|---|
| Approval-request notice stored the clear nonce in `actions.payload_json` | redacted in the settling transaction (confirmed/unknown); test scans every table for the nonce |
| `close_on_receipt` accepted a receipt for an action planned against an older obligation revision | receipt's action must be pinned to the current revision |
| Erased skill versions kept private values in `manifest_json` | erasure writes a scrubbed tombstone (migration 012 amended before it reached `main`) |
| A worker context could activate or roll back a skill without standing consent | worker needs `auto_activate_non_effect` |
| Multi-line markdown links bypassed the SKILL.md importer | pattern matches across lines |
| Applying a preference turned a schedulable case into `blocked` | `repair_with_procedure` falls back and reports "preference not met" |
| A contaminated evaluation run still earned probe credit | probe credit requires verified credit |
| `demo.md`/ledger overclaimed G2 ("facts alter the proposal") and G1 ("unprompted") | wording corrected; limitations note held-out-by-name D10 checks |

**Added:** `pa probe workload` (D1.3) and its 30-minute GPU run (see `docs/probes/results.md`);
the probe resolves `nvidia-smi` from system paths only (automated security finding).

**Final review head:** ruff, format, pyright and plan integrity clean; **1,822 passed, 1 skipped**
offline; **6 passed** local-model; `pa fixture d4`, `d5`, `g1`, `g2` and `run` all pass on fresh
databases. Open reviewer minors are recorded in the slice reports (recovery has no production
caller yet, an approved `ready` action cannot be denied, notices without evidence escape erasure,
denominators are frozen only if the caller passes a manifest, runner-reported evidence channels).
Hosted Windows CI on the first pushed review head failed three real-Edge boundary tests (the hostile page's popup/WebSocket/service-worker attempt was observed after the read returned on the slow runner; 45/45 local runs passed); the test now waits a bounded time for the real event. D10 training was not started: it needs multi-gigabyte CUDA packages and a base-model download,
which waits for Rodrigo's go-ahead. PR #1 was merged on Rodrigo's instruction; Andrei's review of
D3/D6/D8/D9 is still pending.

## Cloud whole-project session — 25 October 2026 (evening, Claude Code orchestrator)

Scope `WHOLE_PROJECT`, set by Rodrigo: implement offline fixture code for Andrei's packages too,
for his review. Ownership does not move; D3/D6/D8/D9 slices are "implemented for Andrei's
review". Pull request: [RodrigoSousa0/personal-assistant-agent#1](https://github.com/RodrigoSousa0/personal-assistant-agent/pull/1).

**Environment limits (this session):** Linux cloud container, no GPU, no Ollama, no accounts or
personal data. PyPI is unreachable (the egress proxy denies `files.pythonhosted.org`; direct
DNS fails), so `uv sync --locked` could not complete and **no test ran locally**. Every slice is
verified by hosted CI on the pull request (Windows and Ubuntu). SQL was additionally checked
against the stdlib SQLite 3.45.1 here. No `-m local_model` run or probe happened.

**Starting state (trusted only from integrated evidence on `main` = `3c5ef8f`, hosted CI run
40219732857 green on both OSes):**

| Area | State at session start |
|---|---|
| D1 | partial: runtime/context/thinking probes and doctor pass; 30-minute workload, vision, embeddings, live-source/OAuth probes, personal storage open |
| D2 | fixture contracts/store/queue/modes/clocks integrated; joint schema review and personal admission open |
| D3 | synthetic chat, owner router (connection-scoped), windows integrated; provider adapters, durable replay store, echo suppression, command execution open |
| D4, D5 | fixture slices integrated (`c5adf29` and later); package gates (joint review, personal storage, live sources) open |
| D6, D7, D8, D9, D10, D11 | not started |
| Gates | G0 partial (D1.3 workload, D10 report, live sources missing); G1 partial (owner notice needs D6); G2–G6 not started |

**Offline-completable here:** review follow-ups, D6 minimal gateway/notice/receipts with fakes,
D7 procedures with synthetic development reports, G1/G2 fixture replays, D8/D9 code with
synthetic development cases, D10 dataset/scripts (no training, no lock), D11 docs.
**Not completable here:** anything needing the GPU, Ollama, accounts, personal storage, hidden
gold, Andrei's human review, a `finetune/uv.lock` (needs PyPI) or a live provider.

### Results of this session (integrated on the session branch, verified by hosted CI)

| Slice | What it adds | Integrated | Review | Hosted CI on the integrated commit |
|---|---|---|---|---|
| Contracts v1.5 | D6/D7 core records, migrations 011–012, action policy v1 | `5365024`, `6a7ed85` | orchestrator-owned; SQL checked on stdlib SQLite | run 40228770128: Ubuntu 1176 passed / 25 skipped |
| F1 | specialist claim recovery, redaction audit, busy-checkpoint flag, cancel on erased evidence | `d1f89be`, `1ec9515` | approve (2 minor fixed) | run 40229478002: 1202 passed |
| D6 (for Andrei's review) | effects gateway, approvals, outbox, receipts, reminders, replay store, echo suppression | `bc21ea8` | changes required → fixed → approve | run 40231264080: 1328 passed |
| G1/G2 | gate replays, receipt-driven closure | `c23845a`, `4c1d3f4` | changes required → fixed by orchestrator | run 40232829217: 1590 passed |
| D7 | personal procedures | `9648f6d` | changes required → fixed → approve | run 40232829217 |
| D10 | separate training-route project, dataset and checks | `f483046`, `8097b66` | changes required → fixed | run 40232829217 |
| D8/D9 (for Andrei's review) | evaluation manifests, splits, gold custody, reveal clock, harness, independent verifiers, plan 15.2 metrics, report; four synthetic development cases | `a5518b0` (slice `e3acb04`) | changes required (13) → fixed → approve, 9 minor follow-ups | run 40235468886: Ubuntu 1782 passed / 25 skipped; Windows 1806 passed / 1 skipped |
| D11 | operations guide, ledger, demo/limitations docs | `95fd80e` and later | orchestrator-owned | run 40233961233 on `95fd80e`; final state in the D8/D9 run and the docs commit after it |

All runs: ruff, format, pyright and pytest on Windows and Ubuntu plus the pre-commit hygiene job.
Skips are Windows-only (installed Edge browser, Windows ACL). `-m local_model` was never run (no
GPU or Ollama here). Every review layer found real defects that tests would not have caught
(DST-ambiguous approval previews, expired proposals linked forever, a disabled skill revived by
auto-activation, a learning model call under a frozen policy, vacuous replay assertions).

### Handoff — what this session could not do

| Item | Owner | Why not here | Exact steps | Unblocks |
|---|---|---|---|---|
| Local-model suite on the integrated commit | Rodrigo (laptop/GPU) | **done 26 Oct** on the review head (6 passed); rerun after merge | `uv run pytest -m local_model` | D4/D5 model evidence for the new head |
| Real-model gate replays | Rodrigo (GPU) | same | inject the local model into `run_d5_demo`/`seed_d5_workflow` as the D5 handoff describes; the G replays use scripted models only | G1/G2 beyond scripted models |
| D1.3 30-minute representative workload, VRAM/TDR, vision samples | Rodrigo (GPU) | **workload done 26 Oct** (`pa probe workload`, see `docs/probes/results.md`); vision samples and 4k/8k comparison still open | add vision fixtures; compare a 4k Modelfile | G0 |
| D10 training, export, reload, checks | Rodrigo (GPU) | no GPU, no PyPI (no `finetune/uv.lock`) | `cd finetune ; uv lock ; uv sync --extra train`, then the command block in `docs/probes/training-roundtrip.md` (choose one base checkpoint for both `$Base` and `$OllamaBase`) | G0 training report, X1 decision |
| Encryption at rest for the data directory | Rodrigo (laptop) | Windows-only, personal device | enable Device Encryption/BitLocker; `uv run pa doctor` in personal mode must pass the storage check | personal mode, all live gates |
| Data-directory ACL check | Rodrigo (laptop) | personal device | inspect `%LOCALAPPDATA%\personal-assistant-agent` ACL; decide on `OWNER RIGHTS` | personal mode |
| OAuth / WhatsApp / Calendar read probes | Rodrigo (accounts) + Andrei (adapters) | no accounts, no live APIs allowed | build D3.1–D3.4 adapters against the existing fakes first; then owner-present read-only probes per D1.4 (test number for WhatsApp, read-only scopes) | D3 live, G2 live parts |
| Contract/schema review (core v1.5, migrations 001–012, policy v1) | Andrei (+ Rodrigo) | human sign-off | review `src/pa/core/models.py` (D6/D7 sections), migrations 011–012, `src/pa/actions/policy.py`, D6 slice report | D2/D6 verification |
| Nonce-not-stored approval delivery | Andrei (D6 owner) | **post-send redaction implemented 26 Oct** (review fix); the clear nonce stays in the DB only while the notice is `ready`/`dispatching` or `known_not_sent` | decide whether an adapter-side template should remove that window too | G3 |
| Exogenous receipt path and bill verifier | Andrei + integration owner | schema decision | nullable `action_id` for exogenous receipts or a separate table; `payment_match` verifier | bill workflow, D9 exogenous recognition |
| D8/D9 review follow-ups (episode budget from harness-observed calls so approval resumes share it, narrower C0 `search` marker, approval stamp time, `last_step` leak, exogenous amount/reference check, per-condition contamination, missing provider log reported) | Andrei (D8/D9 owner) | owner review and design choices | see `docs/slices/D8-D9-evaluation-harness.md` Review | G3 harness sign-off |
| Episode "pinned nothing" marker (D7) | integration owner | schema change, one at a time | add a pin-marker row so the state survives a restart (D7 slice report) | D7 restart fidelity |
| `finetune/uv.lock` and the cloud environment's PyPI access | Rodrigo | PyPI unreachable from this container | `cd finetune ; uv lock` on the laptop; optionally allow `pypi.org`/`files.pythonhosted.org` in the cloud environment's network policy | local test runs in future cloud sessions |
| Hidden gold, promotion/pilot/final cases | Andrei (gold custodian) | must stay outside coding contexts | author in a custodian root outside the repo; validate with `python -m pa.evaluation validate` | G3, G4 |
| Pilot and final experiment runs | both | needs G3, gold and GPU | per plan 15 and D9 after the protocol freeze | G4, G5 |
| Labels and family-overlap review for D10 | Andrei | human review | `finetune/README.md` notes four renamed families | D10 result interpretation |
| Human active minutes for this session | Rodrigo | not observable here | record in this table | calibration (plan 12) |

## Whole-project review and fixes — 25 October 2026 (Claude Code orchestrator)

Scope: Rodrigo asked to review the project's standing, fix every problem found, finish anything
incomplete and check it against the plan. Evidence in this section is from this session.

**Found and fixed (all on `main`, pushed):**

| Problem | Fix | Evidence |
|---|---|---|
| Hosted CI had failed on its only run (24 Oct, `1882631`, Windows and Ubuntu), unrecorded here: two doctor tests depended on the laptop's patched SQLite 3.53.1; runners ship 3.45.1/3.49.1 | Tests inject a fixed engine profile; product behaviour (unpatched engine refuses personal mode) unchanged | `84bb18d`; hosted run 40187051950 **success** on both OSes |
| `main` was 35 commits ahead of `origin`; D4/D5 had never been through CI | Pushed after verification | `origin/main` = `main` |
| Erasing a source left its text in `obligations.title`, the due label and cached `runs.output_json`; forgetting a connection left its events retained and bodies readable; erased bytes stayed in the SQLite file | Migration 010 triggers redact obligation text and clear the chat's cached output on erasure; forget erases the connection's events and unshared bodies (firing every per-event purge); `secure_delete`, FTS secure-delete and a WAL checkpoint after erase/forget | regression tests scan every table **and the raw `.db`/`-wal` bytes** for a marker word |
| Owner router accepted a command with the right chat ID and handle from **any** connection | `OwnerChannelConfig.control_connection_id`; other connections are source content | router tests |
| Triage prompt: a contact could write `owner 19:06:` inside a message; the renderer accepted raw strings | In-text author labels are defused; the renderer refuses lines not produced by `message_line`; `triage-v1.1` so older cached answers are not reused | measured messages render byte-for-byte as before |
| Triage accepted any model object (could skip the wire guard); `ContextDraft` was model output without the `ModelOutput` field guard | Same model guard as the specialist; `ContextDraft(ModelOutput)` | unit/integration tests |
| ~30 lint/type suppressions without the reason AGENTS.md requires; an uncommitted doc closeout in a Codex checkout; 15 stale local slice branches | Reasons added; closeout committed after ancestry checks; merged or patch-equivalent branches deleted (IDs recorded in the session) | — |

**Checks on the final reviewed head before merge:** ruff and format clean, pyright 0 errors, plan
integrity (13 documents, no drift from BigBrain sources), **1,187 passed, 1 skipped, 6 local-model
deselected**; separate serialized local-model suite **6 passed** (GPU use under Rodrigo's 24 Oct
D4/D5 verification authorization). Independent read-only audit (Sonnet) of the whole codebase:
owner scoping, transactions, model-call settings, time and money found clean; its three major
findings are the erasure, secure-delete and router rows above.

**Open follow-ups found by the audit (not fixed here):** a durable replay store for owner
commands and assistant-sent echo suppression before D6 executes approvals; global single-column
IDs allow a cross-owner existence oracle (only if multi-owner is ever supported); a hard-killed
specialist leaves a `pending` claim with no lease or recovery path; obligation redaction on
erasure does not bump the revision or write a history row (the context epoch bump does invalidate
every cache); `Writer.checkpoint()` reports a busy result that erase/forget ignore, so pre-erasure
WAL frames can survive until the next checkpoint while a reader is open; an obligation citing an
erased event can no longer be linked or cancelled (`require_evidence` fails closed, pre-existing);
a database upgraded from v9 needs one `VACUUM` to scrub pages freed before `secure_delete`.
Independent review of the fixes (Sonnet, v9→v10 upgrade with synthetic data reproduced):
**approve**; its uncited-lead-in finding was fixed (redaction covers the whole chat).

**Against the plan's dates (13.1/13.3):** D4/D5 are ahead of plan as fixtures. **G0** (target
25 Oct) remains partial: the D1.3 30-minute workload, the D10 training stage report and all
live-source probes are missing. **D10** (gate 26 Oct) has not started. **G1** (26–29 Oct) needs
the owner notice, which is D6 — Andrei's paused package — so it cannot pass under the current
Rodrigo-only instruction. G2 additionally needs D6 effects, D3 live sources and D8 fixtures.
Remaining Codex worktrees (`d4-4b-review` on `slice/d4-completion`, four `.codex/worktrees/*`
on patch-equivalent slice branches) are clean or hold the committed closeout; they belong to
Codex chats and were left in place.

**Cloud continuation:** `docs/archive/cloud-orchestrator-prompt.md`. **Scope decision, 25 October:** Rodrigo set `SCOPE = WHOLE_PROJECT` — "implement offline fixture code for Andrei's packages too, for his review." This supersedes the earlier "Focus only on my part" instruction for that continuation. Andrei stays the accountable owner and reviewer of D3/D6/D8/D9; such slices are marked "implemented for Andrei's review". Hidden evaluation gold, live accounts, personal data and GPU runs remain excluded.

## Current session — 25 October 2026

User scope: continue research-backed BigBrain improvements, improve the existing assistant
context database and refine its plan. D4.4c keeps the canonical SQLite authority and changes
only bounded evidence selection/excerpts, with synthetic regressions. No shared schema/core
contract, dependency lock, policy, model or provider changes. The [slice report](../slices/D4.4c-context-quality.md)
records regression-first evidence and precise limitations.

The synchronized plan adds section 24.9, architecture AD-22 and FR-13 clarification: define
scalar-per-scope versus set-valued predicates before broader relationships, preserve temporal
support/correction/forget, and measure decisive admitted evidence plus all follow-up/request
costs. The later D4.2c continuation implements the registry and additive schema 9; see its slice
report and plan 24.10. Automated review does not impersonate human partner sign-off. Existing five-condition inputs/counts and ownership remain unchanged.

Two independent reviews are clear after the repeated-query-word regression fix. The reviewed
branch passed lint, formatting (185 files), pyright (0 errors/warnings), plan integrity and the full
offline suite: **1,153 passed, 1 skipped, 6 local-model tests deselected in260.85s**. Local
main integration/acceptance is recorded in the slice report; no model/GPU, hosted-CI or live-account
checks are part of this continuation.

**Integrated main:** `349471e`, clean-commit checks passed: lint, formatting(185 files),
pyright(0 errors/warnings), full 13-document plan integrity and **1,153 passed,1 skipped,
6 deselected in 247.87 s**. The initial temporary-folder setup error was corrected and the
full suite rerun; see the slice report. The documentation follow-up changes no application code.


## Context remaining-work continuation — 25 October 2026

**Integrated acceptance:** `b704c74`; lint, format (192 files), types and 13-document integrity passed. Full offline suite: **1,175 passed, 1 skipped, 6 local-model deselected in 206.78 s**. [Exact evidence](../slices/D4.2c-predicate-contracts.md). This closes the bounded registry slice, not the entire D4/live package.

D4.2c implements code-owned predicate contracts, confirmed entity kinds, scalar/set/scope
semantics, legacy version quarantine and registry-gated bounded traversal. Migration 009 keeps
retained payload JSON/hashes and exact receipts, while invalidating stale derived contexts.
Independent reviews found and corrected unknown-legacy and incompatible-retraction gaps;
focused compatibility passed 233 tests. Full integrated acceptance is recorded in
[the slice report](../slices/D4.2c-predicate-contracts.md). No personal database was opened.

A separate BigBrain/local-model diagnostic froze 8 answerable + 2 negative general-knowledge
questions, outside protected study data. It measured full wire costs and incomplete answers;
exposed retests and blocked requests remain separate. It does not establish general answer
quality or token savings, and does not change the five-condition experiment.

## Historical branch handoff — 24 October 2026 (superseded by the integration record above)


**User scope:** finish D4 and D5, and keep the full plan in the repository for Andrei.
Rodrigo authorized GPU use again on 24 October. Model checks run only in the integration
owner's session, one at a time; workers use synthetic offline models.

**D4 implementation ready, awaiting main integration.** Shared records/schema 007, authenticated
feedback, read-only preparations, deterministic linked Markdown, exact page-hash edits,
atomic source/fact/obligation publication and one-block schedule repair are implemented.
`pa fixture d4` passed the executable acceptance, including unchanged replay without inference,
current versus earlier-known answers, stale edits/preparations and mixed/sole-support erasure.
Independent review found an erased-link refresh defect; RED reproduced, fixed in `10839a2`,
and independently rechecked. No remaining D4 review findings.

Observed branch checks: ruff passed; 156 files formatted; pyright 0 errors; **1,086 passed,
1 skipped, 5 deselected in 158.59 s**. Separate existing GPU queue: **5 passed in 27.23 s**.
The skip is the POSIX permission-bit check on Windows. These are branch results, not yet
the required final integrated-main evidence.

**D5 in progress.** The real installed Edge reads intercepted synthetic flight and Leho pages
under dedicated profiles, exact URL/query boundaries, blocked downloads/WebSockets/popups/service
workers and bounded snapshots/time. Independent browser review passed **29 checks**. Supported
flight fixtures are single-passenger outbound offers from named BRU/LIS departure zones;
unsupported round trips/group pricing explicitly abstain. D5.4 is **live blocked**: no permitted
live target or verified hostile-page egress isolation; no live-site request was made.

The orchestrator now invokes a separately constructed specialist Agent, which discovers and
calls the pinned first-party MCP context service. Both roles share the existing source episode's
durable counters. Native JSON initially bypassed the model's required read; the real GPU check
exposed it. The fixed read phase precedes final JSON output. The representative real-model
episode passed **1 check in 8.28 s**, including actual MCP calls, complete request accounting,
five cumulative calls including triage, and cached replay without inference. It leaves the
obligation open and dispatches no effects.

Review fixes are being verified: exact source-job trigger binding, omission of known busy
appointments, final cancellation/time and failed-buffer cleanup, clock-only fact expiry on
cached replay, and calendar/preference constraints on observed travel offers. D5 is not yet
marked verified. Final combined review and the four checks plus serialized GPU tests on main
remain required.

**Portable handoff:** [full plan, architecture, PRD and D1–D11 backlog](../plan/README.md),
with source/repository checksums and an executable integrity check. Detailed API maps and limits
are in [D4](D4-plan.md), [D5](D5-plan.md) and the slice briefs. BigBrain synchronization follows
the final integrated evidence; authored plan files remain read-only during coding.

**Still separate:** Andrei's paused D3/D6/D8/D9 packages, actual owner delivery/Calendar effects,
protected personal storage, live accounts, pre-pilot retrieval/profile freeze, personalized-skill
activation and experiments. No full-project G1/G2 completion, live acceptance or performance
benchmark is claimed. No Git remote is configured, so no hosted CI result exists.

## Slices

| Slice | Tasks | Implementer / reviewer | Base → merged | Human min (R / A) | AI elapsed | GPU min | Provider waits | Result |
|---|---|---|---|---|---|---|---|---|
| S0 | Environment, G0 runtime probes | setup session | `e4ed7ab` → `9f8d08c` | — | — | ~2 | — | doctor, probes, MCP smoke, 45 tests |
| S1 | D2.2 core contracts v1 (+v1.1 owner commands/windows, v1.2 strict lease/close fields, v1.3 `triage_window`) | orchestrator / Andrei (pending) | `1759a01` → `877591a`, `e160feb`, `b7d80ca`, `54a1858` | R: ask · A: 0 | ~45 min | 0 | — | 60 contract tests; automated security review caught half-filled lease/close fields (fixed) |
| S2 | D2.3 event and job store | slice-implementer / slice-reviewer + orchestrator | `7226681` → `a1e5be3` | R: ask · A: 0 | ~35 min (18 impl, 2 review, 15 integration) | 0 | — | 52 store tests; 154 pass integrated; review approve; 3 test gaps + leased-job revocation gap fixed before merge |
| S3 | D2.4 modes, SecretStore, storage gate | slice-implementer / slice-reviewer + orchestrator | `52b0eef` → `cfad178` | R: ask · A: 0 | ~40 min est. (impl split by a tool rate limit; ~6 min after resume, 3 review, ~15 integration) | 0 | — | 254 pass integrated; review approve; erased-body read gap (D2.3 code) + 3 minors fixed |
| S4 | D3 fixture chat, owner router, windows, `pa fixture run` | slice-implementer / slice-reviewer + orchestrator | `52b0eef` → `b2528c1` | R: ask · A: 0 | ~55 min est. (impl split by the rate limit; ~9 min after resume, 4 review, ~25 integration) | 0 | — | 441 pass integrated; review approve, ~60 adversarial router inputs, no bypass; stranded window job + brief error (windows) fixed |
| — | Migration 002 (windows, `triage_window`) | orchestrator | `bc2aa6b` → `54a1858`, fix `0117491` | — | ~15 min | 0 | — | **`54a1858` was red for one commit** (a test pinned schema version 1; merged through a pipeline that ignored pytest's exit code). Fixed in `0117491`; merges now gate on the test command's own exit status |
| — | S5 prompt/schema scratch probe | orchestrator | not committed | — | ~10 min | ~1 | — | Quote-based schema: "Natal" + tentative + travel 3/3 (thinking off, ~1.6 s, ~94 output tokens); cancellation not expressible without open-obligation context |
| S5a | D4.3 obligation service and derived reminders | GPT slice-implementer / independent GPT slice-reviewer + orchestrator | `c192416` → `f2bdb34` (branch `35612ee`, fix `f1816f5`) | not measured | implementer ~40 min est. including repair; review/integration not separately timed | 0 | 0 | 83 slice tests; 563 pass, 1 skip integrated; approved proposed-only reopening safeguard; retained-source/generation fencing |
| S5b | D4.1 bounded triage and crash recovery | GPT slice-implementer / independent GPT slice-reviewer + orchestrator | `55257d9` → `563e81b` (fix `01fa538`) | D4 overall: 0 reported, not split per slice | not separately timed | local suite 14.24 s wall | 0 | Independent approve; integrated 599 offline + 3 local-model pass |
| S5c | D4.6 integrated fixture replay and recovery | orchestrator / independent GPT slice-reviewer | `476de3a` → `d3dad7d` (fix `54fd232`) | D4 overall: 0 reported, not split per slice | see 23 October calibration | final local suite 13.17 s wall; triage active 4.095 s | 0 | Independent approve after CLI restart fix; integrated 612 offline + 4 local-model pass; one uncertain obligation, cancellation, dedupe, process exclusion |
| S5d | D4.2 identity, temporal facts and memory retention | integration owner + GPT implementer / independent GPT reviewer | `545bde8` → `688fc25` (review fix `3f525dc`) | not reported | 39 min 27 s tracked wall, isolation → integrated checks; prior survey unmetered | occupancy unmetered; baseline/final local suites 9.41/14.81 s wall | 0 live | 74 new offline checks; 716 offline + 4 local-model pass integrated; P1 forget/reactivate memory resurrection reproduced and fixed |

Tool interruption: a Claude usage limit stopped both S3 and S4 implementers mid-slice (about 16:00 to
17:20 on 22 October); both resumed from their saved worktrees with no lost work. Not a provider wait
of the application.

## Gates

| Gate | Status | Evidence |
|---|---|---|
| G0 | partial (target 25 Oct missed) | Runtime, model, context, thinking, SQLite engine, tz, contracts pass; **D1.3 30-minute workload passed 26 Oct** (1,070/1,070 valid, no errors, 100% GPU, p95 2.6 s). Still open: D10 training report, vision samples, all live-source probes |
| G1 | **fixture replay passes** (25 Oct cloud); live parts open | `pa fixture g1` + `tests/integration/test_gate_replays.py` on `b06d257` (CI 40232829217): one obligation despite duplicate delivery, a next step via the separate specialist without an owner request (triggered by the replay script; no scheduler exists yet), owner notice through the gateway with receipt and echo suppression, one reminder at its due time, cancellation, owner correction as current answer. Fake owner channel; no live source or transport; human review pending |
| G2 | **fixture replay passes** (25 Oct cloud); live parts open | `pa fixture g2` on `b06d257`: changed meeting and study deadline through the same services, specialist/MCP trace, exact owner approval via the router (replay refused), fake-calendar move with readback receipt closing the meeting, deadline honestly open. **Not shown by the replay:** current facts or constraints altering a proposal (plan 13.3); see the D7 persona tests. Fake calendar/owner channel; FR-8 live travel trace and live sources still separate |
| G3 | partial (code only) | D6 effect tests, D7 candidate/report/activation mechanics and D8/D9 harness, verifiers, contamination audit and metrics code (`a5518b0`) exist with synthetic development data; no independent promotion fixtures, no frozen manifests, no gold custody root |
| G4–G6 | not started | Pilot, final runs and hand-in package need G3, Andrei's gold and Rodrigo's GPU |

## Calibration (after the first completed implementer slices, plan section 12)

Recorded 22 October 2026 after S2–S4, the first three slices that went through the full cycle
(brief → implementer → reviewer → orchestrator diff read → fix → merge → integrated checks). S1 and
the migration were orchestrator-only.

**What was measured**

| Quantity | Observed | Forecast (plan 12) |
|---|---|---|
| Human active minutes | **0 minutes**, user-reported for S1–S4 on 22 October; no independent timing record | D2 2–3 h combined, D3 3–5 h |
| AI elapsed (orchestrator + subagents) | ≈ 3 h 15 min wall time for S1–S4 plus migration and probes, excluding the ~80 min usage-limit pause | not forecast (separate quantity) |
| Integration repair | Every implementer slice needed orchestrator fixes before merge: S2 4, S3 5, S4 5 (one major each in S3/S4) | not forecast |
| GPU occupancy | ~1 min (scratch extraction probe); local-model suite not needed (no slice called the model) | — |
| Provider waits | none (fixture only) | — |

**Observations**

1. **Review finds real defects every time.** The independent reviewer, the automated security
   review and the orchestrator's own diff read each caught at least one defect that tests passed
   with: a revoked connection's leased job could still commit; an erased body stayed readable when
   shared; intake could strand a window job; half-filled lease fields were valid. Keep all three
   review layers; none is redundant.
2. **Brief errors propagate faithfully.** S4's wrong window acceptance item was implemented as
   written and only caught at integration. Briefs need the same scrutiny as code: check each
   acceptance item against the plan section it cites.
3. **The orchestrator's merge gate must use exit codes,** not output tails (one red commit).
4. **Parallel slices worked** on disjoint paths with one shared-contract change landed by the
   orchestrator first; no merge conflicts.
5. **D2 and most of D3-fixture took one AI session.** The human effort cannot be compared with the
   forecast until Rodrigo records his minutes; the AI-side pace suggests the human review/decision
   load, not implementation, will set the schedule.

**Revised remaining estimate:** not inferred from the reported zero minutes; this does not
measure later partner review, live setup or dataset work (plan 12 forbids a speed multiplier from
AI time alone). The 26–29 October fixture flagship target remains plausible
on the AI side: S5 (D4 triage) and S6 (D5/D6 notify) remain, each larger than S2–S4.

**Decisions and recorded context before S5**

1. **Window context for triage — recorded in the existing brief.**
   `docs/slices/D4.1-triage-window.md` records Rodrigo's choice of option (a): the previous closed
   window supplies a bounded lead-in (at most 10 messages / 4 KiB), counted in the budget and
   shared across experiment conditions. The 60 s quiet default is unchanged. This is a design
   decision in the brief, not evidence that triage is implemented.
2. **Encryption at rest** for the personal data directory on Windows 11 Home (BitLocker status reads
   `0`): enable Device Encryption if the hardware supports it, or choose another verified option.
   Personal mode stays refused until then.
3. **Data-directory ACL**: check the real `%LOCALAPPDATA%\\personal-assistant-agent` once; if it
   lists `OWNER RIGHTS`, decide whether that principal is acceptable.
4. **Contract review**: Andrei reviews `src/pa/core/` (v1.4) and migrations 001–003 (D2.6).
5. **Human minutes** for S1–S4: Rodrigo reported 0 on 22 October; no allocation or independent
   stopwatch record was supplied.

## Foundation refresh and continuation checkpoint — 22 October 2026

Checked application source at `55257d9`; no implementation was recreated. Rodrigo authorized
available GPT agents in place of the kickoff's Opus/Sonnet/Haiku models for this session, retaining
the same roles, worktree separation, two-implementer maximum and main-session-only GPU queue.

| Check | Actual output / result |
|---|---|
| `uv sync --locked --python .venv\Scripts\python.exe` | `Resolved 103 packages`; `Checked 100 packages`; exit 0 |
| `uv run ruff check .` | `All checks passed!`; exit 0 |
| `uv run ruff format --check .` | `77 files already formatted`; exit 0 |
| `uv run pyright` | `0 errors, 0 warnings, 0 informations`; exit 0 |
| `uv run pytest --basetemp=.ruff_cache/codex-pytest-foundation-native` | `480 passed, 1 skipped, 3 deselected in 65.58s`; exit 0; skip is a POSIX permission-bit check on Windows |
| `uv run pa doctor --load` (explicit fixture settings) | `environment ready`; Ollama 0.40.6, context 8192, 100% GPU, 3.4 GB, agent model only; exit 0 |
| `uv run pytest -m local_model --basetemp=.ruff_cache/codex-pytest-local-foundation` | `3 passed, 481 deselected in 4.21s`; exit 0 |

**Execution environment:** initial sandbox attempts could not persist the uv interpreter cache,
open temporary SQLite files or use loopback sockets. The successful checks used an ignored
workspace uv cache and temporary directory; async MCP and local-model checks ran with approved
native execution. Offline network guards remained enabled. The doctor's data path was a separate
synthetic fixture path under the session's writable visualization directory; personal runtime
data, `.env`, credentials and live accounts were not opened. These were execution-environment
failures, not repaired application defects.

**Current boundary:** G0 remains partial; G1/G2 are not passed. Personal storage, live-source
access, representative GPU workload and Andrei's contract/schema review remain open. No Git
remote is configured, so no push or hosted CI result is available.

**Preserved work:** the pre-existing worktree
`.claude/worktrees/agent-af79e187a4424670d`, branch `slice/d4.3-obligation-service`, base
`c192416`, contains untracked obligation service/repository and three test files. Those files
were inspected only; they were not modified, committed, merged or removed. Their checks have
not been run in this session. Do not treat them as delivered D4.3.

**Next three slices and contracts:**

1. Resume/review D4.3 against core v1.4's `ObligationLinkCommand`, `ObligationLinker`,
   `Obligation`, `TransitionCommand`, `LinkResult` and migration 003; retain the existing work.
2. Implement D4.1 against `TriageExtraction`, `EpisodeBudget`, `RunOutcome`, window/event/job
   repositories, `triage-v1` and the frozen `ObligationLinker` port. No new shared contract is
   assumed; any required change returns to the integration owner.
3. Integrate the S5 fixture replay and local-model cancellation test after both slices pass
   independent review; check one uncertain Christmas obligation and retirement of its reminder.
   G1 additionally needs its first flight-search fixture; S6 then owns typed options and fixture
   owner notification for G2.

**Continuation authorization:** Rodrigo explicitly approved continuing D4 past the earlier
calibration checkpoint and resuming the existing uncommitted D4.3 implementation while preserving
and reviewing its changes. He reported 0 active human minutes for S1–S4. No new vertical slice
was completed by this foundation refresh; no remaining-capacity estimate is asserted.

### D4.3 integration evidence and approved correction

The inherited work was completed and independently reviewed. The first review found that the
brief itself required reopening a cancelled/closed obligation for a proposed-only contact
invitation, contradicting the plan's unsupported-commitment rule. Rodrigo explicitly approved
the correction: only an active owner-backed command reopens it; a proposed-only match records
an unchanged link and preserves state, revision, receipt, history and reminders. Four new
cancelled/closed regressions failed before the fix and passed afterward. Scoped re-review:
spec compliance PASS, code quality PASS, APPROVE.

Integrated commit `f2bdb34` (normal `--no-ff` merge; one brief indentation conflict resolved):
`ruff check` → `All checks passed!`; format → `84 files already formatted`; pyright →
`0 errors, 0 warnings, 0 informations`; pytest →
`563 passed, 1 skipped, 3 deselected in 68.22s`. The skip is POSIX permissions on Windows.
No local-model rerun was required for this model-free service. Main-session baseline local-model
evidence remains the three passing tests recorded above; D4.1/replay will require a new run.

Atomic obligation publication checks the owner, retained source event, revision/provider/chat,
active connection and current connection generation. Full derivative purging, owner-output
admission, retention-generation snapshots and downstream D6 dispatch remain unimplemented;
this service does not authorize personal-mode use. The integrated contact-invitation seam
regression belongs to D4.6 after D4.1 integration.

## S5 calibration and scope checkpoint — 23 October 2026

S5's bounded synthetic path is verified at `d3dad7d`. D4.1 and D4.6 each passed independent
review and integrated checks. This does not complete the D4 package or gates G1/G2.

- **Human effort:** Rodrigo reported **0 active minutes** for D4, including Andrei; this is
  user-reported, not independently timed or allocated per slice.
- **Agent effort:** Rodrigo estimated **about six hours of agent work**, give or take, during
  this session. This is not metered wall time or a sum of concurrent agent time; later recovery
  repair and final verification are not separately timed. Do not add it to older session estimates
  or infer a productivity multiplier/remaining-hours forecast.
- **Review lesson:** ordinary successful replay hid a CLI-level crash gap. A frozen source clock
  could strand a completed answer behind an unexpired lease forever. Fixture recovery now requires
  exclusive OS admission before advancing abandoned fixture leases. Interrupted attempts without
  completed output stop; persisted completed output is reused. Normal-worker semantics did not change.
- **Proof:** final offline suite `612 passed, 1 skipped, 4 deselected in 69.30s`; local suite
  `4 passed, 613 deselected in 13.17s`; lint, format and pyright clean. All on integrated
  implementation commit `d3dad7d`. Local triage charged 4095 ms across three requests; this is not
  a representative workload or privacy/production acceptance result.
- **Remaining gates:** protected personal storage, live source access, Andrei's contracts/schema
  review (including the additive replay clock), POSIX lock execution, remote/hosted CI, broader
  memory/retrieval and the full study remain open. No remote is configured; nothing was pushed.

**Latest scope instruction:** Rodrigo said **"Focus only on my part for now."** Continue only
Rodrigo-owned packages and the shared integration/contracts strictly necessary for them. Leave
Andrei's remaining D3/D6/D8/D9 work alone; the combined S6 notification/effects slice is not the
next task. Existing accepted work remains intact. Hidden gold remains outside coding contexts.

The current BigBrain hub/PRD/plan/architecture also record Rodrigo's separate 23 October
clarification: flight search is an illustrative case, not the product boundary. This milestone's
Christmas fixture verifies shared pipeline behavior; it does not narrow the remaining personal
assistant work to travel. Rebalancing the demonstration/evaluation case mix is still a planning TODO.

**Next / upcoming task:** D4.2, freeze the bounded identity/temporal-fact contracts and brief its
offline slice; then D4.4/4.5/4.7 and D5 bounded specialist research as dependencies permit. D7 and D10 remain
later Rodrigo-owned work. The kickoff's calibration review boundary is reached with this report;
no new package is started before that review.

**BigBrain consulted:** project development plan, architecture, PRD, project hub, and
`_bmad-output/implementation-artifacts/personal-assistant-2026-10-19/implementation-backlog.md`,
plus the vault's operating/filing rules. Authored plan/backlog content was not changed.
Updated `30-projects/genai-connected-life-assistant/genai-connected-life-assistant.md` (verified
milestone, delivery status, recovery lesson and Rodrigo-only scope) and `00-meta/log.md`
(`2026-10-23 | genai-synthetic-triage-milestone`). Current note contents and concurrent scope
clarifications were preserved. Required maintenance: `index: 0 files updated`,
`index: 0 files would change`; `lint: 483 notes · 0 errors · 5 warnings · 81 info`, report
`00-meta/reports/lint-2026-10-23.md`. Existing length warnings are not application test failures.

## R1 — pinned upstream source reuse, 23 October 2026

Reviewed current Hermes and Odysseus source, then adapted small mechanisms rather than replacing
this repository's tested source/obligation core. New `pa.agents.context_budget` uses Odysseus
reserve/window arithmetic behind an explicit8192/6144/1024/1024 profile; triage input admission
and generation now share that profile. New `pa.skills.context` uses Hermes compact summaries and
content-digest repeat suppression behind immutable owner pins, bounded catalogs, explicit
post-admission acknowledgement and per-instance/generation reset. It is a read-only D7 primitive,
not an active learned-skill registry or model-visible planner integration.

Source commits, exact licenses, local modifications and hashes: `docs/upstream-reuse.md`,
`docs/upstream-provenance.toml`, `THIRD_PARTY_NOTICES.md`, `licenses/`. Rodrigo explicitly authorized
Odysseus copying after the license discussion and said the project will not be distributed.
No runtime dependency, lockfile, schema, permission policy or provider integration was added.

Branch verification: **642 offline tests passed, 1 platform skip, 4 local-model tests deselected**;
ruff check/format and pyright clean. Independent patch review found no remaining material issues.
Detailed red/green and environment evidence is in `docs/slices/R1-upstream-reuse.md`. Existing
synthetic credits remain; this does not complete D4/D5/D7 or establish a measured improvement.

The 23 October BigBrain plan rebalance is now filed: shared capabilities determine the build order,
schedule/deadline cases are the proposed main demonstration, and final evaluation is balanced
across schedule/deadline/bill/research-travel (10 cases each; same40/200 totals). The prior entry's
case-mix planning TODO is resolved. Current execution remains Rodrigo-owned work only; Andrei's
remaining packages/S6 are not started. Next core work remains identity/temporal facts and the
remaining context/correction/repair slice; future D5/D7 callers consume these loading/budget seams.

## D4.2 — verified offline identity and temporal facts, 23 October 2026

Integrated implementation **`688fc25`** adds confirmed handle identities and source-backed
assertion/retraction/supersession with effective, observed and trusted recording times. Explicit
valid-at/known-at queries preserve pre-correction knowledge; conflicts, uncertain timing and stale
retained sources remain explicit. Owner scope, complete-command replay, slot CAS, exact evidence
and connection generations are checked in the existing SQLite transaction path. Query work is
capped at 256 known mutations; no automatic model/triage/context entry point was added.

Independent review found one P1 privacy defect: forget followed by reactivation could expose the
new memory payload again. The owner reproduced it before fixing unreleased migration 004 to purge
those payloads and aliases in the connection transaction. Regression checks cover restart,
mixed/independent support, owner scope, rollback, receipts and supersession tombstones. Reviewer
approved `3f525dc` after independently rerunning the two regressions. Source-body lifecycle and
broader reconnect policy remain separate inherited work; this is not complete private-data erasure.

**Evidence on main `688fc25`:**

- Ruff: `All checks passed!`; format: `114 files already formatted`.
- Pyright: `0 errors, 0 warnings, 0 informations`.
- Offline: `716 passed, 1 skipped, 4 deselected in 114.77s (0:01:54)`.
- Local model: `4 passed, 717 deselected in 14.81s`.
- Full repository hooks passed on the combined implementation; all repair-commit hooks passed.
  The platform skip concerns POSIX permission bits. See `docs/slices/D4.2-temporal-facts.md`
  for RED/GREEN, source grounding, review and exact limitations.

**Remaining:** Andrei's joint contract/schema review, protected personal admission, live source
access, source-body forget/reconnect lifecycle, full restoration/deletion manifests, FTS/retrieval,
condition-aware context/output fencing, linked projections and schedule repair. D4 and G1/G2 stay
incomplete. An erased supersession interval causes conservative abstention rather than restoring
old truth. No hosted/runtime/provider integration or general assistant utility is claimed.

**Next / upcoming task:** Rodrigo's D4.4a exact/FTS evidence and condition-aware context builder;
freeze row/excerpt/one-hop limits, test index parity and owner/time/retention filtering before
ranking, reuse R1's complete request budget. D4.4b/4.5 and D4.7 follow; Andrei's paused packages
and hidden gold remain outside this work.

## D4.4a — bounded lexical evidence and context, 23 October 2026

Integrated implementation **bdb8c6e** adds exact/FTS retrieval and the five-condition context
selector. Original source spans retain revision/time/anchor metadata. Owner, selected-source,
cutoff, retention, current generation and principal gates precede the 64-candidate cap.
Transactional migration 005 maintains/backfills the disposable index; ranking uses only owned
candidate bodies. Historical excerpts, trigger admission, temporal assertions, one-hop relations
and canonical selection bytes have explicit caps. This is lexical retrieval.

C0 excludes history/profile/facts; B0/B2 exclude temporal augmentation; B1/B3 add scoped
valid/known-time projections. Frozen profile content is owner-bound and hash-pinned. Context
construction rejects concurrent source/fact changes. Current operational metadata remains a
trusted caller snapshot; final admission/effects must still verify current policy/ledger state.

Independent review found three P2 defects: fact support loaded before scope/size checks, Greek/Indic
search misses from token normalization, and an initial target slot hiding another requested
predicate. Each had a failing regression before correction. The reviewer approved ae6a3da after
16 fix/edge tests and 56 temporal/identity/contract tests. Scoped fact reads now guard before Python
body hydration and expose omissions; default D4.2 historical uncertainty semantics are preserved.

**Evidence on main bdb8c6e:**

- Ruff: All checks passed; format: 122 files already formatted.
- Pyright: 0 errors, 0 warnings, 0 informations.
- Offline: **819 passed, 1 skipped, 4 deselected in 168.03s (0:02:48)**; all four checks exited zero.
- Commit hooks passed without bypass. Branch proof passed the same counts in 188.26s.
  The skip concerns POSIX permission bits on Windows. No remote is configured; nothing was pushed.
- Rodrigo's gaming instruction stopped local-model work and unloaded the assistant model.
  The interrupted run has no passing result; all remaining work was CPU/offline only.
  No GPU probes, personal/runtime data, real accounts, provider effects or hidden gold were used.

**Limits/remaining:** D4.4b owns complete rendered instructions/schema/catalog/skill/tool-output/
repair admission and candidate-to-admitted traces. The current 6,144-byte cap is an intermediate
selection bound. Atomic final output/derivative fencing remains D4.4b/4.5. Mandatory triggers must
fit completely within the frozen limits; oversized triggers fail closed. Metadata/copy coverage
and bounded candidate hashes do not detect arbitrary FTS corruption. Embeddings require a
development comparison before the pilot. Source-body forget/reconnect, private storage, live
integration, linked projections, schedule repair and joint contract/schema review remain open.
D4/G1/G2 stay incomplete; no measured retrieval gain or general assistant utility is claimed.

**BigBrain:** consulted hub/plan/PRD/architecture and execution backlog; updated
30-projects/genai-connected-life-assistant/genai-connected-life-assistant.md and 00-meta/log.md
(genai-retrieval-context-milestone), preserving authored planning changes. Maintenance: index
0 updated/0 would change; 487 notes, 0 errors, 6 existing warnings, 81 info; generated report
00-meta/reports/lint-2026-10-23.md. Detailed RED/GREEN, caps and rollback:
docs/slices/D4.4a-retrieval-context.md. Human/GPU active time unmeasured; worktree creation to main
verification wall span 47 min 50 s, excluding earlier context gathering.

**Next / upcoming task:** Rodrigo's D4.4b complete request admission/provenance and final release
fencing; D4.5/4.7 and D5 follow. Andrei's paused packages remain outside this execution.

## D4.4b — complete request admission and local output, 24 October 2026

Integrated implementation **6659aae** checks the complete serialized SDK request before it
reaches local Ollama. The fixed 8k model profile reserves 6,144 input tokens, 1,024 output and
1,024 headroom; UTF-8 bytes plus framing provide a conservative estimate. Prompt compilation
keeps mandatory inputs and prunes optional history/fact slots with explicit provenance. Candidate,
selected and actually admitted IDs remain distinct. Traces contain metadata rather than prompts.

The local draft gate verifies owned canonical evidence/facts and current operational ledger,
binds one prepared prompt/schema to one actual request, buffers typed output and consumes it
once. Source/fact/connection/ledger epoch mutations invalidate pending/ready buffers and clear
their output in the same SQLite transaction. Tests cover erasure during inference, forged
sources/facts/tickets, owner isolation, unsupported citations, rollback and actual DB restart.
No external delivery, action, autonomous planner loop or skill activation was added.

Independent read-only review approved **cc0d19b**, with no P0-P2 defects and **202 focused
offline checks passed**. The parent added canonical-fact/ledger and DB-restart regressions without
changing reviewed production code. Local-model RED exposed client cleanup after loop shutdown
and native schema annotation changes; ownership/teardown and narrowly pinned schema handling
were repaired and rechecked. SDK/framework retries and streaming fail closed; proxy inheritance
is disabled for model HTTP traffic.

**Evidence on main 6659aae:**

- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `132 files already formatted`
- `uv run pyright`: `0 errors, 0 warnings, 0 informations`
- `uv run pytest -q`: **980 passed, 1 skipped, 5 deselected in 150.13s (0:02:30)**
- Separate local-model suite: **5 passed in 16.64s**. GPU permission was restored by Rodrigo;
  only the root ran model jobs, serially, with fixture settings, an empty working directory and
  a dedicated synthetic dev folder. No personal env/runtime data, accounts, provider effects or
  hidden gold were accessed. Commit hooks passed without bypass. The Windows skip is POSIX
  permission bits; no remote or observed hosted Windows/Ubuntu CI result exists.

**BigBrain:** consulted project hub, development plan, architecture, PRD and execution backlog.
Updated `30-projects/genai-connected-life-assistant/genai-connected-life-assistant.md` and
`00-meta/log.md` (`genai-prompt-admission-milestone`), preserving authored changes. Maintenance:
1 generated index update/0 files would change; 488 notes, 0 errors, 6 existing warnings, 81 info.
Maintenance created `00-meta/reports/lint-2026-10-24.md` and regenerated `00-meta/index.md`.
Detailed proof/review/rollback:
`docs/slices/D4.4b-prompt-admission.md`. Active human/AI/GPU minutes were unmeasured; the recorded
checkout-to-verification wall span was 2 h 05 min 14 s including the usage interruption and waits.

**Remaining:** local take is a synchronous handoff, not external output draining, delivered-text
retraction or citation entailment proof. D4.5 linked projections/corrections, D5 worker callers,
D6 delivery/effects and D7 behavioral validation/activation remain separate. Source-body lifecycle,
protected storage, live sources, embeddings comparison and joint contract/schema review remain
open; D4/G1/G2 stay incomplete. Schema006 has no downgrade: future personal upgrades need a
verified backup; fixture databases can be recreated. Older code refuses newer schema versions.

**Next / upcoming task:** Rodrigo-owned D4.5 correction/preference paths and deterministic linked
projections, then D4.7/D5 as dependencies permit. Andrei's paused packages remain outside this work.

Cleanup: three temporary managed worktrees were recoverably archived. The app retains
`d4-4b-review` as this chat's primary checkout; it is clean and aligned to main. The application
refused its archive, so it was retained without bypassing that constraint.
