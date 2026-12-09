# AUDIT6: the app before the presentation

Scope: every screen in `app/src/screens/**` and `app/src/screens/setup/**`, checked control by
control against what its label promises, what the handler does (traced to `src/pa/appserver/**`)
and what the owner sees afterwards. Method: the fixture build (`?fixtures=all`), Playwright at
1280x800, 1024x768 and 390 px, 91 screenshots before the fixes, and a click through every control.
No live install was reachable; nothing here was checked against real accounts.

Machine checks over every route at 1280, 1024 and 390: no console or page errors, no horizontal
scroll, no interactive element without an accessible name, no snake_case text on screen.

Screenshots after the fixes are in `docs/slices/AUDIT6/` (1280 wide unless the name says
otherwise).

## Findings, most visible first, and what happened

| # | Finding | Where | Verdict |
|---|---|---|---|
| 1 | Setup > Google > **Disconnect** sent the display name ("Gmail") where the server takes the key (`gmail`), so it always failed with the real server; the fixture accepted anything | `setup/Connect.tsx` | fixed: only the three sources the server can disconnect are offered, sent by key; the fixture refuses like the server |
| 2 | Task detail said "Choose one of the three flights" with nothing to choose; the note's numbering differed from the cards | fixtures, `TaskDetail.tsx` | fixed: "Look at the three flights John found and book the one you like yourself"; note order = card order |
| 3 | Chat suggestion chips toasted "Open chat" over the Send button while on Chat | `Chat.tsx`, `state/chat.tsx` | fixed: chips on Chat send as chat turns, no toast |
| 4 | Step dots `●-●-○-○-○` under tasks had no visible meaning; a suggested task lit "Remembered" next to its own "Track this" | `components/ui.tsx` | fixed: each row shows its stage in words beside the dots ("Noticed", "Tracking", "Options ready", "Done, not checked", "Done and checked"); a suggestion reads "Noticed" |
| 5 | Every tool, Change and Source button answered twice (inline and a toast that followed you to other screens) | `state/actions.ts` | fixed: tool lines answer inline only; refusals still toast |
| 6 | "Fix this on the computer" and "For the full checks, use the computer" shown while on the computer | `More.tsx` | fixed: on the computer, Sources rows link "Fix it in Setup" to the right Setup screen and Status links "Run the full checks" to Doctor; Sign out's "open John on your computer" hint is hidden there; LAN and phone keep the old text |
| 7 | Advanced was a command line dressed as forms: raw routine slugs, Turn on/off, Pin, Delete always disabled until a name was typed; near-duplicate section names | `components/tools/sections.tsx` | fixed: routines are rows in words, each with its own Turn on/off, Pin and Delete; a disabled form says why; sections renamed "Skills John can use", "Routines John learned from you", "Trusted sites for web answers" |
| 8 | "Later" meant three things on Tasks (filter, heading, snooze) | `Tasks.tsx`, `en.ts` | fixed: the filter is "Upcoming"; "Later" stays the snooze (UX-A decision) and the heading |
| 9 | Overdue tasks beyond the `/today` cap fell under "Later" with a past date; Google "Check again" understated that it lets mail go | `lib/today.ts`, `setup/Connect.tsx` | fixed: a capped overdue task is placed by its own date; the panel is "Apply my sender list" / "Apply now" and says mail is let go for good |
| 10 | What John did: four identical "Open the task" links; "5 runs, 0 left this computer" read as "0 runs left" | `components/Activity.tsx` | privacy line fixed by APPFIX ("sent to Claude ... on this computer"); each link is named "Open the task: <title>" |
| 11 | Status printed raw values (`hosted_key_unreadable`, condition `baseline`) | `More.tsx` | raw codes fixed by APPFIX; the condition reads "Standard test set" and the tag "Local model: ..." |
| 12 | Advanced "Address" and "Pages" fields misaligned | `tools/parts.tsx` | fixed |
| 13 | Buttons with no visible outcome: Update "Check again"; Yes pressable before the code; Copy failure swallowed | `setup/Maintain.tsx`, `ApprovalCard.tsx`, `ConfirmationCard.tsx`, `More.tsx` | Update shows "Checked at HH:MM"; Yes stays off until the whole code is typed, with a neutral hint; a failed copy says "Could not copy. Select the text instead." |
| 14 | "Today at a glance": circle, square, diamond and "+N" unexplained | `components/Timeline.tsx` | fixed: each line of the day list shows its mark's shape beside its kind, so the list is the legend |
| 15 | Fixture contradictions (future "last read", status counts that disagree with Today, two different Gmail fix commands, wrong held card for a skill switch, "Show earlier" that never ends) | `api/fixtures/**` | fixed: times ordered around now, status counts from the same seed, one Gmail command (`john onboard google`), "Show earlier" ends, every overdue task in Today's overdue list, Setup agrees with Sources |
| 16 | Status and Setup said the Claude key was unreadable and Telegram/WhatsApp not set up while `john status` said both work; a coroutine read as a bool made WhatsApp always "connected" | `appserver/views.py`, `neonize_bridge.py` | fixed by APPFIX: Telegram from its files, the Claude key from the one start-up read ("Not checked here", neutral), `is_connected` awaited |
| 17 | Memory: people without a role, a ring map of unlabelled dots | `Memory.tsx`, `MemoryMap.tsx` | fixed by MEMUI: a person's role under the name, People/Plans/Other panels with counts, a two-column labelled map |
| 18 | Tasks on desktop: one long column, dates in a fixed format with no sense of distance | `Tasks.tsx`, `console.css` | fixed: at 1280+ rows are columns (task, due, stage, actions); due dates add "in 3 days" or "2 days late" up to two weeks out |

## Per-screen controls

Verdicts after the fixes. "Chat route" means POST `/chat/messages` to the owner router, the
same path as typing the command.

**Today** (`Today.tsx`): needs-you row opens it in the focus card (OK) · **Track this** / **Not
needed** send `/accept` / `/dismiss` by the chat route, toast with the reply, every screen re-reads
(OK) · **Open the task** links to the task (OK) · **Done** / **Later** (`/done`, `/snooze` with
3 hours, tomorrow morning, other) (OK) · "Gmail needs fixing" links to Sources (OK) · **Get a code**
/ **Yes** / **No** POST `/approvals/{id}/code`, `/approvals/{id}`, `/approvals/{id}/deny`; Yes off
until the code is whole (fixed) · banner ✕ hides for now (OK) · stage dots with stage word (fixed) ·
timeline with its legend in the list (fixed).

**Tasks** (`Tasks.tsx`): search filters on the page with "Clear search" when empty (OK) · All /
Due today / Upcoming (fixed) · row actions as on Today (OK) · "Same message as another task" link
(OK) · rows in columns on desktop with distance to the due day (fixed).

**Task detail** (`TaskDetail.tsx`, `TaskChange.tsx`): **Change** opens due date, name, reminder,
wait, steps and the plan (`/due`, `/rename`, `/remind`, `/wait`, `/step`, `/plan`), answered inline
once (fixed) · flight options are information only, worded so (fixed) · note and Details expand (OK).

**Chat** (`Chat.tsx`): Send off until text is typed (OK) · options menu: new conversation, tell
John it got something wrong, help (OK) · source chips under a reply collapsed (APPFIX) ·
suggestion chips without a toast (fixed).

**Memory** (`Memory.tsx`): search across notes, people and plans (OK) · People, Plans, Other with
counts; a person's role under the name (MEMUI) · Pin / Forget with the question first (OK) · map
with labelled columns (MEMUI).

**More > Status**: rows in words, no raw codes; the unchecked Claude key is a neutral note
(APPFIX) · Details shows the terminal command (on the computer: a link to Doctor, fixed).

**More > Sources** (`SourceControls.tsx`): **Pause reading** / **Start reading again** ask which
source, then `/pause <source>` / `/resume <source>` (OK, two steps) · **Check that X works** runs
`/sources test <name>` (answered once; offered only for Gmail, Calendar and WhatsApp, the sources the server can test; fixed) · **Show excluded senders**, Exclude (asks first) and
Include again (OK).

**More > Advanced**: skill switches held for a one-use code, with the right card (fixed) · Learn new
routines (OK) · **Show my routines** lists rows with Turn on/off, Pin, Delete (fixed) · **Read
every site again**, Add, Remove, programs: the form says why its buttons are off (fixed).

**More > What John did**: runs with calls, seconds and tokens (OK) · wording fixed by APPFIX ·
unique link names (fixed).

**More > Devices**: **Pair a phone** POST `/devices/pairing`, QR code, countdown, Close (OK) ·
**Remove** asks, then DELETE `/devices/{id}` (OK) · card layout and headings (APPFIX).

**More > Settings**: Dark/Light, Simpler look (OK) · Sign out (OK; the loopback hint is gone, fixed).

**Setup** (`setup/**`): hub links each essential to its screen and agrees with Sources (APPFIX) ·
Google: Connect, Use this file, Apply now, Disconnect (fixed) · WhatsApp: Show the code (OK) ·
Telegram: Approve (held card, OK) · Home airport: Save (OK) · Sites: Sign in, **Check now**
("Checked: N deadlines found"), Remove, **Watch for deadlines** (OK; full URL accepted by APPFIX;
"page changed" now says what to do next, fixed) · Doctor: Run the checks (OK) · Backups: Make a backup (OK) ·
Export: Prepare the file (OK) · Update: Check again shows when (fixed) · Keys, MCP, Service: forms
with Save (OK).

**Phone (390 px)**: tab bar named, Answer sheet works, no sideways scroll (OK) · one "Waiting for your OK" on the answer sheet; "Nothing else needs you today" only when nothing is folded away (fixed).

## Beyond the screens: system risks for the demo

A second pass followed the flagship flow, start and stop, sources, the Claude API path, approvals,
the phone and the docs, by reading the code and running the offline commands (`john fixture
run|d4|d5|g1|g2`, `doctor`, `status`, `app`) in a scratch data folder. `john run` itself could not
start here: setup needs the Windows Credential Manager.

| # | Risk | Verdict |
|---|---|---|
| S1 | The checklist's flagship message "vens a Lisboa no Natal?" can never give flight options: a trip is searched only with one certain day (`research.py` `DATE_UNCLEAR`), and "Natal" alone is a period | fixed in `docs/demo.md` (new step 3b) and `final-acceptance.md` 3.3: "Vens passar o Natal a Lisboa? Chegamos dia 20 de dezembro.", answered "Sim!" by the owner or `/accept`ed |
| S2 | The synthetic flight site answers one search only: BRU to LIS on 2026-12-20 (`browser/fixtures/sites/__init__.py`); any other day, origin, or a demo after 20 Dec gives "no flight options" | documented in the demo step; not changed (the fixture is shared with the evaluation and its tests) |
| S3 | A bad `.env` value (`PA_MODE=demo`, `PA_RUN_WHATSAPP_INTERVAL_S=10s`) crashed every command with a Python traceback | fixed: one line `invalid_input: <KEY> in <file> is not valid: <reason>`, never the value |
| S4 | A second `john run` printed "started", then a typed lock failure | fixed: one plain sentence, "John AI is already running ... press Ctrl-C in its window" |
| S5 | Onboard, setup and connect refused with "john run is active; it will sync on its own" | fixed: "john run is running; stop it first (Ctrl-C in its window)"; the sync wording stays for `sync --now` |
| S6 | `john stop` sounds like "stop John" but ends the current answer | fixed: its help says how to stop John itself |
| S7 | `john run` from a shell that dies (SIGHUP) stopped without a drain; no documented stop path for a hidden run | fixed: SIGHUP drains like SIGTERM; `docs/setup.md` section 11 "Stopping John" (Ctrl-C; a run the desktop app started hidden survives tray Quit and is ended in Task Manager, abruptly) |
| S8 | `fixture run --triage` without Ollama ended in a bare `failure=source_unavailable` | fixed: a last line says to start Ollama and run `john doctor --load` |
| S9 | Gmail newsletters and policy updates become suggested tasks | not changed: Gmail's Updates category also holds booking confirmations and bank notices, and the owner decided (`gmail_filter.py`) that `List-Unsubscribe` alone must not filter. A structural fix is a typed "automated" flag from triage, which needs a core type, a migration and a prompt measured on the GPU. Workaround: `john sources exclude-sender <address>` and Not needed |
| S10 | The same deadline suggested twice (one email thread restating it) | not fixed. A rule that linked a dated deadline or bill to the one open task of that kind and day in the same source was built and then reverted: it also merged *different* deadlines due the same day (the review warned; `test_chat_provenance` showed 20 errands collapsing into one). A visible duplicate the owner can dismiss is safer than a lost obligation. A real fix needs evidence that both lines quote the same date, not just the same day |
| S11 | The Leho (Canvas) reader was written for a guessed layout (`bundled_leho_workflow`: a "To Do" heading, `ul.to-do-list > li`, `<time datetime>`) and never checked against real Canvas, which shows due dates as text | not changed, by design: it stops as "the page changed" instead of guessing. The Sites screen now says so under the state: the layout no longer matches, John keeps trying at each pass, open the page yourself, and save it (Ctrl+S, complete) for the reader to be fixed. The fix needs the owner's saved Leho page, to write selectors from it |
| S12 | `john update` while `john run` runs is not refused (Windows may fail to replace `john.exe`) | not changed; checklist item below |

Checked and fine: Claude API failures reach the owner as plain typed sentences (key missing, credit,
budget, unreachable, rate) with no fallback to the other provider; the app server answers a
generic `failed` with no traceback; Telegram refusals never echo an exception; the g2 replay shows
no dispatch before approval and a replayed approval refused.

## User testing against the real app (9 December, second pass)

The real app server (`scripts/seed_world.py`, a synthetic world, no model) was driven in a headless
browser along the demo path at 1280x800, 1024x768 and a 390 px phone, by this session and by a
second, fresh-eyes tester. The seed world now wires the command runner, so the task buttons run
for real there. Found and fixed, each with a test:

| # | Found | Fix |
|---|---|---|
| U1 | **The flagship's flight options vanished at the next new message.** Any new source event or task update moved the owner's context epoch, and the epoch wiped every completed specialist run, so after the Telegram notice the task page and the chat's `offers` tool showed no options (measured: 3 options, then 0 after one unrelated message). (The
chat's `offers` tool covers tasks the owner made in chat; a task from a source shows its options
on the task page and in Telegram.) This was the 2.5.0 known limit. | Migration 047: the epoch sets aside only a claim in flight; one trigger per erasure event (erased or dropped message, deleted message, retraction, redaction, erased fact, removed note, site or MCP server, source revoked, forgotten or re-generated) still wipes finished output, registered in the forget preview's reach map. Pausing a source keeps it. End-to-end test in `test_flight_preparation.py`. |
| U2 | A task with options but no preparation text read "Tracking" in the list while its page showed options. | The list counts stored options as prepared. |
| U3 | **Sources: Pause reading did nothing.** The app sends a bare `/pause` to get the choices; the chat route refused it ("I did not understand that") and the app then said "No source is running" while WhatsApp was working. | The bare `/pause` and `/resume` reach the command service, which lists the sources. Checked in the browser: pause, the list shows Paused, resume. |
| U4 | Check that Gmail works: the answer appeared below the sender form, out of view, so the press looked dead (same for every tool section). | A new answer scrolls itself into view. |
| U5 | Track this, Not needed, Done and Later showed Telegram's line: "🗑️ Dismissed — it will not be tracked #a8a869", "⏰ Snoozed until 2026-12-10 09:00 #30eb9a". | The app says it in words ("John is tracking this now.", "Snoozed until tomorrow morning."); a refusal still shows the router's sentence. |
| U6 | The task history showed codes: "owner accepted", "owner waiting", "owner completed"; reminders read "Reminder: Done". | Every reason the backend writes has words ("You chose to track it"); a sent reminder reads "Sent". |
| U7 | "Acted: Not proven yet" above a "Tell you · Done and checked" entry. | A confirmed action and its checked receipt date their own stations. |
| U8 | A finished task still said "John is keeping track of this"; a suggested one too. | The caption follows the state: "This is done", "Marked as not needed…", "John noticed this. Track it, or mark it not needed". |
| U9 | Tasks had a "Later" group and a "Later" button on every row. | The group is "Coming up". |
| U10 | Memory filed the Christmas plan under "Earlier" (it was *noted* earlier); "Show 1 earlier plans". | "Noted in the last 30 days" / "Noted earlier"; "Show 1 plan noted earlier". |
| U11 | An app test built its dates from the real clock under the suite's fixed clock: from 9 December the 30-day line moved and the test failed (CI would have gone red). | The data is built inside each test. |

| U12 | **The flagship's header said "Done and checked"** while the task waits for the booking: the five dots count John's own step (the notice, read back), not the task. | An open task's caption says "John's step is done and checked"; a closed one still says "This is done". |
| U13 | The same quote twice in a task's evidence ("Natal" above the message that contains it). | A cited span inside a wider citation of the same message revision is shown once (a structural span check, no wording rule). |
| U14 | An undated task's page said "no date" (the terminal's words, lower case) while the list said "Date not fixed yet". | The page sends no due text for an undated task and the app says "No date yet". |
| U15 | Event rows read "at Tue 22 Dec" for a day with no time. | "on Tue 22 Dec"; a timed event keeps "at 14:00". |
| U16 | Memory > About you showed a bare "en": a saved language preference is stored as its code. | The view marks a language note (one bit; the note's key is not validated text) and the app shows "Language: English". |
| U18 | **048's fact rule was too wide** (flagship audit, measured): any new revision of a pinned fact retired the run, and some slots are one per owner (a task kind's date, the destination), so an unrelated dated WhatsApp task re-asserting a slot, even with the same value, emptied the flight screen for good (an unchanged task revision is not prepared again). | Migration 049: only an owner correction that changes the value retires the runs built on the old one (the D5 acceptance still passes). |
| U17 | **CI on `e27db553` failed (Windows integration):** with 047, cancelling a task or correcting a fact no longer retired the finished preparation built on it (`test_cancellation_invalidates_published_result_and_reminder`, the D5 demo's `correction_purges_output`). | Migration 048: a new task revision retires the runs of the revision it replaces (by request key or by the preparation published from the run); a new revision of a fact retires the runs that pinned the fact it replaces. An unrelated new message still keeps the options. |

Checked and fine: approving with a one-use code (Get a code, type it, Yes: "Approved; it goes out
on the next pass", the count drops); Today's suggestion rows, Show more, the glance legend; Tasks
filters and search; Memory search and the person's role; Ctrl+K; theme; sidebar; keyboard focus;
no horizontal overflow at 1024 px or on the phone; no page errors.

Not changed, and why:
- **Approval cards print dates as `2026-12-13 16:00 until 2026-12-13 17:00`.** The card's parts are
  rendered by the backend for Telegram and the app alike, language-neutral on purpose (AD-30): what
  the owner approves must read the same everywhere. Say so if asked.
- **Advanced tool answers still show Telegram's command hints** ("Add one with /sites add <url>",
  "/workflows off|on|…"). Advanced is not on the demo path.
- **The same short quote can appear twice in a task's evidence** ("Natal" from two messages).
- **The preparation's text (not the options) still goes when the context moves**: the page then
  shows the options alone. Seen in the seed world as "John has not prepared a next step yet" on a
  task whose seeded preparation has no flight run.
- Setup pages and "Last active" read wrong **only in the seed world**, which does not wire the
  setup routes or the runtime; `john run` does. Check them once on the demo machine.

## Harness cleanup (ponytail audit of the `john` command surface)

A read-only audit compared every registered `john` verb with the help, the hidden verbs, the
Telegram menu, the bare-command table and the help texts. Nothing was broken; done before the demo:

- Six names with no caller deleted (`PROGRAMS`, `PROGRAM_VERBS`, `_fix_commands`,
  `MAX_EVIDENCE_DAYS`, `_force_terminal`, `_SENT_STATES`), each confirmed by grep.
- The bare-command module no longer claims the Telegram menu sends commands bare (the six menu
  commands take no argument); a test now keeps the two tables of scripted owner verbs equal.

Left as it is: `john help` prints the chat's command list (`/status`, `/forget chat`) while
`john --help` prints the shell verbs. It looks like two lists, but the help verb is held to say
what the chat's `/help` says (`test_command_parity.py`); for the demo, show `john --help`.

Left for after the presentation (they change owner-visible text that tests pin): generating the
Telegram/app `HELP_TEXT` from one table with the terminal's `/help`, a shorter owner help, and
checking `BARE_COMMANDS` against the router grammar (it lacks `due`, `rename`, `remind`, `wait`,
`step`, `plan`, which then get the router's refusal instead of their choices).

## Telegram texts

Every text the owner sees in Telegram during the demo, rendered from the real code paths, is in
[AUDIT6/telegram-texts.md](AUDIT6/telegram-texts.md). Fixed: `/status` counted a suggestion as
an open task (now agrees with `/tasks`); `/status` showed `source_unavailable` for a failing source
(now in words); a short reply showed literal backticks. No parse mode is ever sent, times are
Brussels, nothing claims a booking. Note for the presenter: the flagship sends **two** Telegram
messages, the new-task notice (with its buttons) and then the prepared notice with the options.

## Deep-dive audit (AUDIT7, 9 December)

Three read-only audits ran in parallel (flagship pipeline, startup and operations, every app
screen); each finding was checked by hand before a fix. The flagship one found U18 above.

| # | Finding | Fix |
|---|---------|-----|
| D1 | The phone's task page printed "Change a1a1a1" on every action line; the desktop folds it under Details (it only matters when matching an approval card). | The phone folds it the same way. |
| D2 | A code approval said "Get a code first, then type it here." before any box existed. | "Tap Get a code first." (names the button that is there). |
| D3 | Memory > Timeline at 1280 px beside the inspector: the drawing was fixed at 760 units in a 606 px box, so today's line and the last date sat behind a sideways scroll. | The drawing takes its box's width (12 px text kept; a 560 px floor scrolls rather than squash). Checked at 1024, 1280 and 1440. |
| D4 | A task's history fell back to the raw code for three reasons the ledger writes: every task added in chat read "owner created", and dropped suggestions read "expired unanswered" or "stale on arrival". | "You added it", "Dropped: nobody answered it in time", "Dropped: it was already out of date when John read it". |
| D5 | **Fixture build only** (`?fixtures=all`, what a screen recording or a dry run shows): the flagship trip showed "Not sent" and "couldn't confirm" actions it never had; Deny answered "Approved."; a held skill card opened already expired and showed the raw slug; `/sources test`, `/pause` and `/plan` answered "Done."; the status counts disagreed with the inbox; Setup showed Telegram done and unpaired at once; the seed's Porto weekend, Ghent date, statistics date and flight budget contradicted each other. | Fixed in the fixtures (branch `slice/audit7-fixtures`, 13 tests). A refresh of the trusted sites still asks for a code, as the router does, now on a card in `card_parts.py`'s words. The live app never reads these fixtures. |

## Before you present (the owner, by hand)

1. **Pull and restart.** `git pull` (or `john update` the day before, never on the day), then start
   `john run` once and let it finish its first start.
2. **Start `john run` from a visible terminal**, not from the desktop app: Ctrl-C there is the
   clean stop. A run the desktop app started hidden survives tray Quit.
3. **Flight search on, the day before:** `john onboard travel --flow advanced` (home airport
   `BRU`), then `john workflow seed flights --approve`. Edge must be installed.
4. **Use the scripted flagship message exactly:** a second phone writes "Vens passar o Natal a
   Lisboa? Chegamos dia 20 de dezembro." in a selected WhatsApp chat, and you answer "Sim!" from
   your own phone (or `/accept` the task in Telegram). The synthetic site answers only Brussels
   to Lisbon on 20 December 2026, so it must happen before that day.
5. **After editing `.env`, run `john status`.** Whole numbers only for `PA_RUN_*_INTERVAL_S`;
   `PA_MODE` is `personal` or `fixture`. A bad value now gives one `invalid_input` line naming the key.
6. **Tidy what is on the projector:** Not needed on newsletter and policy-update suggestions, and
   `john sources exclude-sender <address>` for their senders (see S9); `/forget` with its dry run
   in Memory.
7. **During the flagship, keep other sources quiet if you can.** Since migration 047 a new message
   no longer wipes the flight options, but the preparation's text still goes with it; "Pause
   reading" on Gmail in More > Sources now works and keeps the options. **Do not ask John for a
   second trip in chat during the flagship:** the owner has one destination slot, so a second
   trip corrects the fact the first trip's options were built from and migration 048 retires
   them (correct for a corrected fact, but it empties the screen you are presenting). Do not
   rename, re-date or add steps to the flagship task live either: the options belong to the
   task's revision, so a change empties the flight screen until John prepares again.
8. **Keep the message text for the demo day (your choice, undo after).** `john run` drops a
   message's raw text 7 days after it was stored (WhatsApp; Gmail 90), and a dropped text also
   removes what was prepared from the owner's messages, the flight options included (an erasure
   by design, migrations 043/045/047). If any chat had a message about 7 days before the demo,
   that drop can land mid-flagship. For the day, set `PA_CHAT_BODY_DAYS=3650` and
   `PA_MAIL_BODY_DAYS=3650` in `.env`, run `john status`, restart `john run`; put them back
   afterwards. Do all tidying (Not needed, `exclude-sender`, `/forget`, excluding a chat) **before**
   the flagship message, never after the options are on screen: removing stored mail or chat text
   is an erasure too.
   **Show the flagship's options on the task page or in Telegram, not by asking chat:** the chat's
   `offers` tool reads options only for tasks the owner made in chat, and the Christmas task came
   from WhatsApp, so chat refuses. Use **either** "Sim!" **or** `/accept`, not both, and do not tap
   the first notice's buttons after replying (they belong to the task's first revision). Ask the
   second phone not to write again in that chat after "Sim!": a follow-up adds evidence, which is
   a new revision, and John prepares again and sends a second notice.
9. **No old hidden `john run`.** Before `git pull`, check `john status` says John is not running;
   a run the desktop app started stays hidden and holds the lock (end that `python` process in
   Task Manager). The app's Status page does not check Ollama; show `john status` in the terminal
   for the model.
10. **Leho:** if Setup > Sites says "The page changed", do not show it live. Save the Leho start
   page (Ctrl+S, "Webpage, complete") after the demo, so the reader can be written from it (S11).
11. **Warm the model:** `john doctor --load` just before, or `OLLAMA_KEEP_ALIVE=-1`. On Claude,
   check the credit and the stored key first.
12. **Mind the question cap** (20 an hour, `PA_ASK_RATE_PER_HOUR`); rehearsal turns count.
13. **Fallback:** keep `http://localhost:5173/?fixtures=all` (or the `npm run build:demo` file)
    open in a tab; the Christmas task there shows the same flight screen.

## Summary

Fixed in this session and merged on `main`: MEMUI and APPFIX finished and merged; eighteen
frontend findings and twelve system risks addressed (tables above), each with tests; the
Telegram texts reviewed and three fixed; `john --help` shortened by the cleanup (developer
verbs hidden, `docs/superpowers` and old explainers moved under `docs/delivery/archive/`).

The second pass (user testing against the real app server) fixed eleven more (U1–U11), the most
important being U1: the flagship's flight options no longer vanish when another message arrives.
A third pass fixed seven more (U12–U18): the flagship's header no longer claims "Done and checked"
for an open task, migration 048 restores what CI caught (a cancel or a correction retires the
output built on the old state) and 049 narrows its fact rule to an owner correction that changes
a value, so an unrelated message cannot empty the flight screen. A routine text drop still can,
by design (checklist item 8). Seen once and not reproduced: `test_hosted_waits.py[rate_pause]`
failed in one local full integration run and passed 16/16 alone (timing; untouched here). The harness cleanup above removed six dead names and
pinned two command tables together.

Remains, by decision or for lack of the owner's data: the Gmail automated-mail flag (S9, needs a
core type, a migration and a GPU-measured prompt); duplicate suggestions of one deadline (S10,
reverted); the real Leho selectors (S11, needs the saved page); a fixture flight site that
answers any date (S2); `john update` not refusing while `john run` runs (S12); a stop button for
a hidden run (S7, documented instead). Nothing here was checked against the live install.
