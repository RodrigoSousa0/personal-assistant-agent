# Slice SF — short features: follow-through you can check

| Field | Value |
|---|---|
| Owner request | Rodrigo, 6 Dec 2026: "brainstorm possible new features or improvements that can be made in short time", then "apply all" for ideas 1 to 15 |
| Human owner / reviewer | Rodrigo; orchestrator reviews and integrates |
| Base | `integration/short-features` at the commit that adds this brief (on top of `review/app-4`) |
| Branches | `slice/sf-a-follow-through`, `slice/sf-b-briefing-status`, `slice/sf-c-proof-and-links`, `slice/sf-d-phone` |
| Mode | fixture only; no real accounts, no network beyond loopback, no local model, no GPU |
| Done already (SF-0) | idea 9 (`/stop` in the Telegram menu) and idea 10 (the credit message names a spending limit) |

Four groups run in parallel, one worktree each. **Allowed paths do not overlap**; the only shared
surface is the JSON contract below, which groups a, c and d build to. Another orchestrator session is
also changing `app/` and `src/pa/appserver/` on other branches (APP-7a to APP-7c, phone e2e,
keyring isolation): touch only what your group needs, so the merge stays small.

## Every builder

1. First: `git log --oneline -1 -- docs/slices/SF-short-features.md` must show this brief's commit
   in your `HEAD`; if not, stop and report. Then `uv sync --locked` (and `npm ci` in `app/` for
   group d).
2. Read `AGENTS.md`, `docs/agents/lessons.md`, and this brief. Invoke the `ponytail:ponytail` skill
   (level full) before writing code, and run `ponytail:ponytail-review` on your own diff before
   reporting; list its findings and what you did with each.
3. Test first where it is logic. Fixtures are synthetic. Code-rendered owner text follows the
   surrounding renderer's conventions (its language handling, its fixed words); never route or check
   owner or model language with regexes or word lists.
4. Before reporting run, one at a time, and quote the real output: `uv run ruff check . ; uv run
   ruff format --check . ; uv run pyright ; uv run pytest <the test files you touched or added, plus
   the module's existing test files>` (the whole suite takes hours; the orchestrator runs it on the
   integrated commit). Group d also: in `app/`, `npm run typecheck`, `npm test`, `npm run build`,
   `npm run check-build`.
5. Commit on your branch, messages `SF-<a|b|c|d>: <imperative summary>`, no attribution lines,
   never `--no-verify`. Do not push. Report: what you built per idea, files, test names, the check
   output, ponytail-review findings, anything left out and why.

## Shared contract (frozen; a, c and d build to it)

- **Trail JSON** (`pa.cli.views.trail_to_json`, served at the task trail route and used by `/why`):
  new top-level key `"awaiting"`: the obligation's `closure` value (`"booking_confirmation"`,
  `"payment_match"`, `"calendar_readback"`, `"submission_receipt"`, `"owner_verified"`) while the
  task is open, else `null`. Group a adds it; group d shows it.
- **Tasks JSON** (`GET /api/v1/tasks`, `pa.appserver.views.tasks`): each entry gets
  `"same_source_as": [<task id>, ...]`, the other *open or proposed* tasks of the same owner that
  cite at least one of the same evidence messages, sorted, `[]` when none. Group a adds it; group d
  shows it.
- **Task detail JSON** (`pa.appserver.views._actions`): each action gets `"payload_hash"`
  (`"sha256:<64 hex>"`, the same value the approval card already shows for that action). Group d
  adds it (server and app); nothing else from the actions row (no preview, nonce or payload).

## Group a — follow-through (`slice/sf-a-follow-through`)

Allowed: `src/pa/obligations/trail.py`, `src/pa/cli/views.py` (trail and tasks views and their
renderers), the `/why` and `/tasks` renderers in `src/pa/channel/` and `src/pa/cli/`,
`src/pa/appserver/views.py` (function `tasks` only), tests.

1. **Idea 1, "Why isn't this closed yet?"** Add `awaiting` to `Trail` (from `Obligation.closure`,
   `None` unless the state is open) and to the JSON. `/why` in the terminal and Telegram gets one
   line after the state, e.g. "Closes when: a booking confirmation arrives" / "a payment matches" /
   "the calendar shows it" / "a submission receipt arrives" / "you say it is done". Tests: each
   predicate's line; a closed and a cancelled task have none; minimal replies still show it (it is
   not source text).
2. **Idea 3, duplicate tasks.** Compute `same_source_as` once in the tasks view builder from the
   obligations' `evidence` (an evidence ref's event/message identity, the same key the trail uses).
   Terminal and Telegram `/tasks`: under a task that has one, "Same message as <handle>: if it is a
   duplicate, /dismiss <handle>" (the newer task's handle; the existing dismiss command, no new
   write path). Add the key to `views.tasks`. Tests: two tasks citing one message point at each
   other; a closed task is never listed; another owner's task is never listed; three tasks sharing
   two messages.

## Group b — briefing and status (`slice/sf-b-briefing-status`)

Allowed: `src/pa/channel/briefing.py`, `src/pa/channel/status.py`, `src/pa/cli/views.py` (function
`build_status_view` and its renderer only), read-only queries over existing tables, tests. No
migration: if something needs a new column, leave it out and say so.

1. **Idea 2, follow-through score** in the weekly digest only: over the last 7 days in the owner's
   zone, tasks noticed, closed with a receipt (closure other than `owner_verified`), closed on the
   owner's word (`owner_verified`), cancelled, and the median time from first noticed to closed
   (hours or days). Built by code from the obligation events, no model call, rendered by
   `render_digest`. An empty week shows nothing. Tests on a virtual clock, including a week that
   crosses 25 Oct 2026 (DST).
2. **Idea 4, waiting on others.** Check what the digest already does with `WAITING_EXTERNAL`
   (`briefing.py:125`). Give it its own section "Waiting on others" in the daily and weekly digest,
   the late ones (due passed) first and marked late, capped with "+N more" like the other sections.
   `/status` counts them. Tests: ordering, cap, a task that leaves the state disappears.
3. **Idea 7, weekly privacy line** in the status view (terminal, Telegram, and whatever else renders
   `build_status_view`): "Last 7 days: N model runs, 0 left this computer" or "..., M on Claude",
   from the runs' provider, the same source the app's daily line uses (`app/src/lib/proof.ts`
   `runsToday`). Tests: all local, some hosted, none.
4. **Idea 8, notes you have not used** in the weekly digest: owner notes (`pa.memory.notes`), not
   pinned, `last_used_at` older than 60 days: the count and up to three, each with the existing
   command that forgets it, so the owner can keep or forget. No automatic forgetting. Tests: pinned
   excluded, 59 vs 61 days, cap.

## Group c — proof and links (`slice/sf-c-proof-and-links`)

Allowed: `src/pa/cli/` (a new `task export` verb; register it the way other verbs are), a new module
for the export renderer, `src/pa/ops/forget_preview.py` and the forget reply renderers,
`src/pa/channel/notifications.py` and the notice renderers it calls, tests. Read-only use of
`src/pa/appserver/files.py` and the device store.

1. **Idea 5, export a task as proof.** `john task export <handle> [--out PATH]` writes one
   self-contained HTML file (inline CSS, no script, no external URL, every value HTML-escaped) built
   from `build_trail` and the task's actions: title, kind, state, `awaiting`, evidence quotes (as the
   trail gives them, so the minimal-replies setting holds), each action with its payload hash's
   first six characters, outcome and time, the full trail list, and a footer with the export time and
   the John version. Default path `./john-task-<handle>.html`; refuse to overwrite without
   `--force`. Tests: escaping (a quote containing `<script>`), minimal replies, unknown handle,
   overwrite refusal.
2. **Idea 6, a receipt after forgetting.** First check what `forget chat`, forgetting a note and
   forgetting a connection already reply after they run. If they already state what was removed, say
   so in the report and only add what is missing: the counts actually removed (from the erasure that
   ran, not the preview) and one line that the deletion manifest keeps it erased after a backup is
   restored. Tests on each of the three.
3. **Idea 11, open it on the phone.** When at least one phone is paired and the home-network
   listener is running (read its address the way the app server publishes it, `files.py`
   `listening_file`), notices about one task (reminders, new task, prepared, approval request) end
   with one line "On your phone: http://<lan-address>:<port>/#/tasks/<task id>". Code builds the URL
   from the listener's own record; no model or source text in it; never a public or loopback address;
   nothing when no phone is paired or the listener is off. Tests for each of those. Note in the
   report: the link carries the private address and the task ID to Telegram.

## Group d — the phone (`slice/sf-d-phone`)

Allowed: `app/` (source, tests, fixtures, both i18n files), `src/pa/appserver/static/` (rebuilt
output only), `src/pa/appserver/views.py` (function `_actions` only), its tests. Read AD-39 and
AD-43 first.

1. **Server:** `payload_hash` on each task action (contract above); update the comment above
   `_actions` (the payload hash is already shown on approval cards, so it is not a secret). Test in
   the existing appserver API tests.
2. **Idea 12, the phone keeps its own copy.** A small module (for example `app/src/lib/witness.ts`)
   that, on a paired phone only (`readDevice() !== null`), appends `{action_id, payload_hash, at}`
   to `localStorage` after a *successful* approval sent from that phone (hook the one place
   approvals are sent, `api/harness.ts` `approve`), capped at the newest 200 entries, never throwing.
   In the task's actions ("What John did" / the story), an action whose ID this phone approved shows
   "Approved from this phone · change ab12cd" when the hashes match, and a danger badge "Differs from
   what this phone approved (ab12cd)" when they do not. Desktop and unpaired browsers show nothing
   new. Tests: record on success only, cap, corrupt storage, match, mismatch, unpaired.
3. **Idea 13, "John lives at home".** On a paired phone, when reads fail as unreachable (status 0)
   and earlier data is on screen, show one calm banner instead of the per-panel refresh errors: "Can't
   reach your computer. You may be away from your home Wi-Fi, or the computer is asleep. John keeps
   working there; this phone catches up when it is back. Showing what it saw at 14:02." It clears by
   itself on the next good read. Nothing changes on the desktop (there, status 0 still means John
   stopped). Tests: appears after a failed read with data shown, not on desktop, clears on success,
   the time is the last good read.
4. **Idea 14, read Today aloud.** A "Read aloud" control on Today when
   `window.speechSynthesis` exists: speaks, in the app's language, the greeting, how many things need
   the owner, and the titles of what needs them and is due today (the text already on screen; at most
   ten items); the control becomes "Stop". On-device voice only, nothing sent. Hidden when the API is
   missing. Tests with a stubbed `speechSynthesis`.
5. **Idea 15, hold to approve (AD-43).** On a paired phone the approval card offers "Hold to approve
   change ab12cd" (1.5 s press-and-hold with a filling ring; releasing early does nothing; reduced
   motion: no animation, same timing) which calls `approvalCode` then `approve` with that code. The
   keyboard and screen-reader path is the same button needing a second press within five seconds
   ("Press again to approve change ab12cd"). Errors are shown as the card shows them today. Desktop:
   unchanged (typed code). Tests: early release does nothing, full hold sends the two calls in order
   with the hash, the double-press path, desktop unchanged, a changed card (new hash) voids it.
6. **Show the contract's fields:** `awaiting` as one line on the task detail ("Closes when ..."),
   `same_source_as` as a small "Same message as another task" note on the task row linking to it,
   and each action's change fingerprint ("change ab12cd"). Fixtures get matching sample values (one
   pair of sample tasks shares a message).

Rebuild and commit the static output. Screenshots at 390x844 and 1440x900 of Today (banner and
read-aloud), a task detail (witness match and mismatch, closes-when), and the approval card (hold)
under `.playwright-mcp/sf-d/` (not committed).

## Out of scope

The triage change that would extract what others owe the owner from the owner's own messages (it
must be measured on the 16 development families and the Christmas fixture on the local model
first: integration owner's GPU queue); push notifications; anything needing a migration.

## Outcome (6 Dec 2026)

Integrated on `integration/short-features`: SF-0 `ac91826`, SF-a `8a8d4da`, SF-b `4e750b0`, SF-c
`2cc0cb8`, SF-d `c36bac5`, plus orchestrator commits (listening file `6377875`, wiring `3c534c7`,
AD-43 limit `67a27d7`). Every group had a slice-reviewer pass; c and d also a security review.

Review fixes folded in before merge:

- **SF-b:** the code-written footer (score, unused notes) is never cut by the 1,200-character
  limit; the daily digest lists waiting tasks only when late or due today (so a quiet day stays
  quiet); the app's Today keeps waiting tasks where it showed them; a task counts as closed only
  if it is closed now.
- **SF-c:** a damaged `listening.json` (huge pid) gives no link instead of stopping the reminder
  pass; a stored notice whose link changed is resumed as stored (the outbox sends the stored
  payload; `unknown` is never re-sent); the export forbids base and form targets, refuses a
  symlink, writes through a temp file, and refuses a git working tree without `--force`; the task
  ID is checked before it enters a URL.
- **SF-d:** the hold button fits a 390px card; held Enter or two quick presses cannot approve
  (600 ms gap, repeats ignored); screen readers arm and confirm with two presses whatever
  `click.detail` says; sliding the finger off cancels; the witness skips replayed answers and is
  cleared on unpair; read aloud uses on-device voices only and hides otherwise; an answering
  server clears "away".

Orchestrator decisions:

- The phone link goes on reminders and new-task notices only, which resume a stored notice when
  the link changed. Approval requests and prepared notices keep no link (their send path has no
  resume, so a changed link could strand an approval request).
- `listening.json` carries `lan_address` only while the phone listener serves.

Left out, named follow-ups:

- The Telegram `/status` has no 7-day privacy line (`OwnerCommandServices` carries no settings);
  the terminal, toolbar and app status have it.
- The privacy split uses the current `claude_model` setting; a provider column on `runs` (a
  migration) would make it exact.
- The triage change for what others owe the owner (needs the local-model measurement).
- Real-device checks: hold to approve with TalkBack and VoiceOver, touch slide-off, the away
  banner on a phone leaving the Wi-Fi, a local voice for read aloud, the phone link opening the
  paired browser (an iOS home-screen app keeps separate storage from Safari).
- `tests/integration/test_quiet_briefing_runtime.py::test_a_hosted_wait_sends_the_briefing_by_code_without_asking_the_model`
  hangs (seen on the branch and reported on base `9cc0fe9`); deselected in the integrated run.

### Merge into `review/app-4`

- The decision was written as AD-41; `review/app-4` had meanwhile adopted AD-41 (Tailscale) and
  AD-42 (live browser), so hold to approve is **AD-43**. Its file and every reference were renamed.
- The APP-9 design pass rebuilt the approval card, Task detail and Today. SF-d follows it: on a paired
  phone the hold control replaces the code boxes and "Yes", "No" (deny) stays; the witness badges and
  "Closes when" sit in the new Task detail without icons ("one mark per badge"); "Change ab12cd" uses
  the code face; Read aloud moved from the removed counters row to its own row above the focus card.
- Integrated-run fixes before the merge (`c1bffd9`): the phone link imported `pa.appserver.server`,
  which put the app server and chat side in what `pa.evaluation` reaches (the closure policy test);
  `is_rfc1918` now lives in `pa.appserver.files`. `john task` is in the help, the proof page keeps
  the CLI style rule, and Today's fixture fakes the digest's two new reads.
- `tests/integration/test_workflow_discovery.py::test_a_blocked_probe_does_not_leave_the_next_navigation_interrupted`
  fails on base `3316dea` too; not touched here.
