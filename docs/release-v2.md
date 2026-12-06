# John AI v2.0.0

1 December 2026. Branch `integration/teacher-improvements`, merged into `main` locally. Owner
instructions (Rodrigo): the teacher-feedback wave of AD-38 (one harness, three interfaces),
"Everything needs to be built before the 6th of december", "finish ad-35 today", "I want a
version 2 of the app in the main checkout with all the teacher improvements and workflows ready
before friday", and after the audit of the first v2 merge, "fix everything". What works, the steps
only the owner can run and the older limits stay in [release-v1.md](archive/release-v1.md) and
[release-v1.1.md](archive/release-v1.1.md); the dated evidence is in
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

## Second audit, and what it fixed

A second, deeper audit of `main` at `9cf0f85` (eight areas, most findings reproduced with an
offline test) found 6 must-fix and 14 smaller findings; all 20 are fixed, each with a test that
fails without its fix.

- **Must fix:**
  - When the context pack dropped recent replies for room, it forgot task and event aliases the
    agenda still showed and restarted their numbering, so "delete E1" could delete a different
    event. Kept aliases are never given back now.
  - Replacing the Telegram owner with `john pairing approve <code> --replace` did nothing while
    `john run` was up: the old account kept full control. The running channel now stops for good
    and reopens on the new owner.
  - One email with a non-text charset label (`zlib`) failed every Gmail page for up to 90 days; it
    is read as UTF-8 now.
  - A terminal session left open across an update kept writing with old code after `john run`
    migrated the schema; every write now refuses once the schema moved under its connection.
  - Forgetting a connection kept text a dropped message still shared (migration 044, and the
    policy test now scans SQL triggers and views too).
  - A published evaluation could name any commit, model or subset of cases; publishing now takes
    the commit, model and Ollama digest from the run record, needs every case, and checks the
    frozen inputs.
- **Should fix:** a move that happened is no longer reported "Not done"; a second uncertain
  delete shows the unknown line; an identical create in one turn is one event or task; a refusal
  is not erased by a later success on another item; the pack is sized with the owner's message; a
  big mailbox clean-up hands over to a capped rebuild; the specialist sees each source's written
  date; an excluded chat's text is always dropped; three reminder bugs (today's due reminded the
  same day, `/snooze` keeps `/remind`, multi-day dues end on their last day); a WhatsApp edit or
  delete counts only when its sender wrote the original; backups (a bad sidecar no longer blocks
  an upgrade, a doctor row, a restore keeps a copy); the installer handles accented account names;
  the hosted usage file is read under its lock and a repeated 400 is a wait; the MCP launch gate
  checks every argument, pins the script, refuses a program in the current folder and shows the
  environment.

## Third audit (an outside review), and what it fixed

An outside audit (Gemini, through Antigravity) of `main` at `9cf0f85` listed 20 findings. Each
was checked against the code. Four were already fixed by the second audit, and six were wrong or
harmless. The rest are fixed, each with a test that fails without its fix.

- **Privacy and boundaries:**
  - a hidden or script tag written self-closing (`<div hidden/>`, `<script/>`) let its text into
    an extracted web page;
  - a damaged excluded-chats file at start-up let excluded WhatsApp text into the bridge log;
  - an MCP tool that became a duplicate name stayed on;
  - an action recovered as unknown after a crash kept its private payload;
  - reconcile did not check that the adapter serves the action's connection.
- **Correctness:**
  - a learned workflow from a turn that viewed a skill first, or one ending before a flight
    search, could never pass its check;
  - `/today` and the briefings lost or gained an hour of events on daylight-saving days;
  - a timed due ended at its start;
  - a corrected travel destination was still searched;
  - from another folder, John read only that folder's `.env` (minimal replies off, a running
    `john run` missed);
  - after a new Google consent, calendar writes stayed refused until restart;
  - one evaluation condition's profile problem contaminated the others.
- **Windows:**
  - personal mode was refused on Portuguese, French or German Windows;
  - a start-up over 5 s never announced the app's port.
- **Performance and housekeeping:**
  - the chat history route opened up to 2,000 database connections per call;
  - forgetting a chat took one checkpoint per message;
  - the app re-rendered on every unchanged poll and ran idle timers;
  - six unused npm packages, eleven unused SVGs and about 40 lines of dead code are gone;
  - CI now runs the app's typecheck, tests and build check.

## Fourth audit, and what it fixed

A whole-repo audit of `main` at `d9a5a57` (six areas, each finding checked against the code,
most reproduced offline) reported 20 findings. The 16 that matter are fixed, each with a test
that fails without its fix. The four left are small (the length of one error message, two due-day
helpers, a fullwidth `@` in the search scrubber, about 650 lines of dead code).

- **Sources that stopped silently:**
  - a Gmail rebuild after a text-extraction change tripped the breaker on every run;
  - a WhatsApp or Calendar rebuild over the batch cap looped forever, and kept WhatsApp text in
    the bridge log;
  - a triage backlog held back calendar updates;
  - a blank text part hid an email's HTML body.
- **Owner-visible mistakes:**
  - a calendar delete that failed once could never be asked again;
  - a date with no time became a midnight event or reminder;
  - a write the outbox sent first was reported as a failure;
  - a move or snooze trusted the model's date over the owner's words;
  - open tasks sorted by creation instead of due;
  - two large results in one turn ran out of room;
  - a forgotten source showed in every briefing;
  - the briefing and Today cut lists at 12 without saying so;
  - an approval that expired before it went out was never mentioned.
- **Privacy and housekeeping:**
  - a reply quoting a message whose text was dropped kept that text (migration 045);
  - forgetting the owner's chat took one checkpoint per message;
  - the uninstall helper gave up after a partial delete.

## After the fourth audit: the paired phone, polish and parity

Work on the app since the fourth audit. Decisions are
[AD-39](decisions/AD-39-paired-phone-with-signed-writes.md) and
[AD-40](decisions/AD-40-app-does-what-the-cli-does.md).

- **The paired phone (AD-39, APP-4).** A phone pairs by QR code on the home Wi-Fi. The network
  listener runs only while a phone is paired, on a private address only. Every change from the phone
  is signed (HMAC over the method, path, time, a one-use nonce and the body) with a key that never
  crosses the network; an unsigned write on the network listener gets a fixed 401 before any route
  runs, and an approval still needs its one-use code. Devices (More, Devices, on the PC only) lists
  and revokes phones. Limit: plain HTTP, so reads can be seen by anyone on the same Wi-Fi.
- **Security review of APP-4: nothing blocking, four fixes.** Wrong pairing codes only burn a live
  code (no hour-long lock that anyone on the Wi-Fi could trigger); revoking a device deletes its key
  first; a phone keeps its key when a signature is refused (a wrong clock) and forgets it only when
  its token is refused; the plain-HTTP note separates someone who only listens from someone who can
  tamper. Before the review, every unsigned write on the network listener was already refused
  (AD-38 S5).
- **Polish and visible proof (APP-5).** An app audit's fixes (one progress rule per task, Today says
  each thing once, plain words, phone layout, accessibility names) and five features that show the
  proof: a change fingerprint on each approval, a budget line under each reply, one dated story per
  task, a "text removed" badge where text was forgotten, and a privacy line in the status bar. A
  phone forgets its key only on a sign-in 401.
- **Design (APP-6).** One signature, the follow-through thread (five stations, filled where the
  data proves a phase), used from the sidebar to the task header; the task detail reads as one story
  down that thread; mono type only for data; Devices shows "your phone, your network"; richer sample
  data for testing; the phone's bottom padding clears the tab bar. A second, Opus-led pass for a
  professional, clean finish is in progress.
- **The app does what the CLI does (AD-40, APP-7): in progress.** Buttons for the router commands,
  and desktop-only setup, secrets and sources. `uninstall`, `backup restore`, `recovery release`,
  `run`, `sync --now` and the developer tools stay in the CLI on purpose.
- **A real phone, 6 December:** a Samsung phone over home Wi-Fi paired by QR code, read Today and
  made a signed write. It also found that every John instance on one computer shares one Windows
  keyring entry: a test instance refused to start because it found the personal install's
  deletion-manifest mark (the refusal is correct, but two instances cannot coexist). A fix that
  gives other instances their own keyring namespace is in progress.

## What works, and on what evidence

Numbers are for `8bb492e`, the last commit that changes code (the merged fixes plus two test
corrections), on Rodrigo's Windows laptop.

- **Offline gate** on `4fc6fff` (all 20 fixes merged): `ruff check` clean, `ruff format --check`
  clean, `pyright` 0 errors, pytest in six parallel shards 16,669 passed, 165 skipped, 3 failed.
  Two were tests, corrected in `8bb492e` and passing (the retired-adapter test expected no error
  where the documented hold is `known_not_sent`; the owner-text guard flagged the launch gate's
  internal `uv` program name). The third is the timing-sensitive browser test
  `test_workflow_discovery::test_a_blocked_probe_does_not_leave_the_next_navigation_interrupted`,
  which fails under parallel load in every gate of this wave and passes alone.
- **Offline gate after the fourth audit** on `9e8a742`: `ruff`, `format` and `pyright` clean;
  pytest 16,721 passed, 166 skipped, 5 failed. The 5 were tests, corrected in `59055b1`:
  - the recovery sim's breaker invariant still counted a rebuild's content conflicts;
  - three wiring tests asked a move in ISO text the owner-time resolver rightly calls ambiguous.

  App: Vitest 310 of 310, build current. No prompt changed; `-m local_model` was not re-run.
- **Offline gate after the third audit** on `b2d7b6f`: `ruff`, `format` and `pyright` clean;
  pytest 16,699 passed, 165 skipped, 0 failed; the app's `tsc`, Vitest (309 of 309) and build check
  pass. The third audit's fixes changed no prompt or model call, so the local-model numbers below
  were not re-run.
- **Local model** (`pa-qwen3.5-4b:8k`, digest `a2a264674625`), `pytest -m local_model` run alone on
  `8bb492e`: 44 of 46; the one chat failure (`model_unavailable`) passed on both re-runs. The one
  remaining failure is `test_doctor_passes_with_model_loaded`, which reads the owner's real
  database: it is older than migration 044 until the first `john run` upgrades it (with a backup).
- **The Christmas case on the real model:** 3 of 3 on `8bb492e`, each preparation after a
  successful calendar read.
- **Development evaluation** (published in `src/pa/evaluation/published/development.json`, 48
  runs, 2 December 2026, provenance from the run record: commit `8bb492e`, the full Ollama digest):
  C0 detection precision 4/7, primary recall 4/8, no-action correctness 4/4. Earlier runs on
  near-identical code gave C0 recall 3/8 to 4/8; on 8 primary cases one family is 12.5 points, so
  the numbers show broad behaviour, not small differences.

## Owner-run steps not yet done

- Start `john run` once: it upgrades the real database to migration 045 after a backup.
- The live checks with real accounts: Telegram pairing, the app on the phone (tried once on 6 December,
  see above), a
  real calendar write through a learned `changes` workflow.
- Andrei's review of the app screens, including how the activity stage and a stopped turn look.
- `/stop` is not in the five-command Telegram menu (it works when typed); adding it is a choice.

## Known limitations, new in this version

- Triage on the local model sometimes makes two obligations from one chat (seen once in nine
  Christmas runs).
- The MCP launch gate refuses any single-dash flag starting with `-c` or `-e` (Java's `-cp`
  included), and a compiled server started with flags asks to confirm that its code is not pinned.
- A repeated hosted 400 is shown with the no-credit sentence, though the cause may be a spending
  limit.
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
