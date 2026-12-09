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
| 3 | Chat suggestion chips toasted "Open chat" over the Send button while on Chat | `Chat.tsx`, `state/chat.tsx` | see batch 3 below |
| 4 | Step dots `●-●-○-○-○` under tasks had no visible meaning; a suggested task lit "Remembered" next to its own "Track this" | `components/ui.tsx` | fixed: each row shows its stage in words beside the dots ("Noticed", "Tracking", "Options ready", "Done, not checked", "Done and checked"); a suggestion reads "Noticed" |
| 5 | Every tool, Change and Source button answered twice (inline and a toast that followed you to other screens) | `state/actions.ts` | fixed: tool lines answer inline only; refusals still toast |
| 6 | "Fix this on the computer" and "For the full checks, use the computer" shown while on the computer | `More.tsx` | see batch 3 below |
| 7 | Advanced was a command line dressed as forms: raw routine slugs, Turn on/off, Pin, Delete always disabled until a name was typed; near-duplicate section names | `components/tools/sections.tsx` | fixed: routines are rows in words, each with its own Turn on/off, Pin and Delete; a disabled form says why; sections renamed "Skills John can use", "Routines John learned from you", "Trusted sites for web answers" |
| 8 | "Later" meant three things on Tasks (filter, heading, snooze) | `Tasks.tsx`, `en.ts` | fixed: the filter is "Upcoming"; "Later" stays the snooze (UX-A decision) and the heading |
| 9 | Overdue tasks beyond the `/today` cap fell under "Later" with a past date; Google "Check again" understated that it lets mail go | `lib/today.ts`, `setup/Connect.tsx` | fixed: a capped overdue task is placed by its own date; the panel is "Apply my sender list" / "Apply now" and says mail is let go for good |
| 10 | What John did: four identical "Open the task" links; "5 runs, 0 left this computer" read as "0 runs left" | `components/Activity.tsx` | privacy line fixed by APPFIX ("sent to Claude ... on this computer"); link names: batch 3 |
| 11 | Status printed raw values (`hosted_key_unreadable`, condition `baseline`) | `More.tsx` | raw codes fixed by APPFIX; condition name: batch 3 |
| 12 | Advanced "Address" and "Pages" fields misaligned | `tools/parts.tsx` | fixed |
| 13 | Buttons with no visible outcome: Update "Check again"; Yes pressable before the code; Copy failure swallowed | `setup/Maintain.tsx`, `ApprovalCard.tsx`, `ConfirmationCard.tsx`, `More.tsx` | Update shows "Checked at HH:MM"; Yes stays off until the whole code is typed, with a visible hint; Copy: batch 3 |
| 14 | "Today at a glance": circle, square, diamond and "+N" unexplained | `components/Timeline.tsx` | fixed: each line of the day list shows its mark's shape beside its kind, so the list is the legend |
| 15 | Fixture contradictions (future "last read", status counts that disagree with Today, two different Gmail fix commands, wrong held card for a skill switch, "Show earlier" that never ends) | `api/fixtures/**` | wrong held card fixed; the rest: batch 3 |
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
suggestion chips (batch 3).

**Memory** (`Memory.tsx`): search across notes, people and plans (OK) · People, Plans, Other with
counts; a person's role under the name (MEMUI) · Pin / Forget with the question first (OK) · map
with labelled columns (MEMUI).

**More > Status**: rows in words, no raw codes; the unchecked Claude key is a neutral note
(APPFIX) · Details shows the terminal command (OK on LAN; loopback wording: batch 3).

**More > Sources** (`SourceControls.tsx`): **Pause reading** / **Start reading again** ask which
source, then `/pause <source>` / `/resume <source>` (OK, two steps) · **Check that X works** runs
`/sources test <name>` (OK, answered once) · **Show excluded senders**, Exclude (asks first) and
Include again (OK).

**More > Advanced**: skill switches held for a one-use code, with the right card (fixed) · Learn new
routines (OK) · **Show my routines** lists rows with Turn on/off, Pin, Delete (fixed) · **Read
every site again**, Add, Remove, programs: the form says why its buttons are off (fixed).

**More > What John did**: runs with calls, seconds and tokens (OK) · wording fixed by APPFIX ·
link names (batch 3).

**More > Devices**: **Pair a phone** POST `/devices/pairing`, QR code, countdown, Close (OK) ·
**Remove** asks, then DELETE `/devices/{id}` (OK) · card layout and headings (APPFIX).

**More > Settings**: Dark/Light, Simpler look (OK) · Sign out (OK; its loopback hint: batch 3).

**Setup** (`setup/**`): hub links each essential to its screen and agrees with Sources (APPFIX) ·
Google: Connect, Use this file, Apply now, Disconnect (fixed) · WhatsApp: Show the code (OK) ·
Telegram: Approve (held card, OK) · Home airport: Save (OK) · Sites: Sign in, **Check now**
("Checked: N deadlines found"), Remove, **Watch for deadlines** (OK; full URL accepted by APPFIX;
"page changed" next step: batch 3) · Doctor: Run the checks (OK) · Backups: Make a backup (OK) ·
Export: Prepare the file (OK) · Update: Check again shows when (fixed) · Keys, MCP, Service: forms
with Save (OK).

**Phone (390 px)**: tab bar named, Answer sheet works, no sideways scroll (OK) · duplicate
"Waiting for your OK" and the footer under a collapsed list (batch 3).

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
| S10 | The same deadline suggested twice (one email thread restating it) | fixed for deadlines and bills: a dated restatement in the same window links to the one open task instead of making a second; two distinct meetings on one day stay apart. A restatement from a *different* thread of the same sender is still a second task. Trade-off (review finding): two *different* deadlines due the same day in one thread now become one task, with the second message's line added to its evidence; we judged that rarer than the duplicate seen in the live test |
| S11 | The Leho (Canvas) reader was written for a guessed layout (`bundled_leho_workflow`: a "To Do" heading, `ul.to-do-list > li`, `<time datetime>`) and never checked against real Canvas, which shows due dates as text | not changed, by design: it stops as "the page changed" instead of guessing. The Sites screen now says what to do next (batch 3). The fix needs the owner's saved Leho page, to write selectors from it |
| S12 | `john update` while `john run` runs is not refused (Windows may fail to replace `john.exe`) | not changed; checklist item below |

Checked and fine: Claude API failures reach the owner as plain typed sentences (key missing, credit,
budget, unreachable, rate) with no fallback to the other provider; the app server answers a
generic `failed` with no traceback; Telegram refusals never echo an exception; the g2 replay shows
no dispatch before approval and a replayed approval refused.
