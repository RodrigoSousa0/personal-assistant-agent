# Slice APP-2 — the app's screens for desktop and phone (Hyaline, React)

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-36 section 1 (`docs/decisions/AD-36-john-ai-app.md`); the contract `docs/slices/APP-api-v1.md`; the teachers' "a better interface that shows more info like the stored memory, tasks etc. like a dashboard" and "the tasks system is too simple" (make what exists visible) |
| Human owner / reviewer | Rodrigo; three-layer review; the `vectorlab-ux-skills:ux-audit` checklist |
| Base commit | `integration/john-app` at `d38bf0c` |
| Branch | `slice/app-2-screens`, forked from `integration/john-app` |
| Mode | fixture only: the app runs on recorded fixtures; no server is needed for tests |

**Goal:** a simple, calm app for a personal assistant, not a console.
- Four places: **Today, Chat, Tasks, Memory**, plus **More**.
- The same React components lay out as a sidebar with a detail pane on a desktop and as a bottom
  tab bar with sheets on a phone.
- Every screen reads the version-1 API.

**Who it is for.** The owner is not a developer. John "is primarily a simple assistant" (Rodrigo,
24 Nov). Every screen answers one question in plain words: what needs me, what John knows, what
John did. No identifiers on screen except the short task handle; no jargon ("obligation",
"episode", "payload"). Say "task", "what John did", "approval".

**Allowed paths:**
- everything under `app/` except `app/design/hyaline/` (read-only reference) and
  `app/package-lock.json`;
- `src/pa/appserver/static/` and `src/pa/appserver/build_info.py`, regenerated only by
  `npm run build`, never edited by hand;
- `THIRD_PARTY_NOTICES.md`, only for a KokonutUI component copied in.

**Frozen contracts consumed:**
- `docs/slices/APP-api-v1.md` (types for every route; derive the TypeScript types from it and from
  the named Python builders in `src/pa/cli/views.py`);
- the pinned packages in `app/package.json`;
- `app/src/lib/motion.ts`; `app/src/styles/app.css`;
- the Hyaline v4 design in `app/design/hyaline/project/`. Read `README.md` and `01`–`07` first; each
  component has `components/<Name>/README.md` and `preview.html` showing its markup with `hy-*`
  classes.

**Forbidden in this slice:**
- any write route other than `POST/DELETE /api/v1/session` (actions are APP-3);
- new npm packages (stop and report if one seems needed), CDN or remote assets, and inline
  `<script>` or `<style>` (the server sends `default-src 'self'`);
- `dangerouslySetInnerHTML` anywhere;
- Python source other than the generated `build_info.py`;
- changing the API contract;
- placeholder or invented figures shown as real; demo content must stay out of the built app's
  real screens.

**Design, fixed:**
1. **Shell.**
   - Breakpoints follow `03-layout.md`: under 720px a floating glass tab bar (Today, Chat, Tasks,
     Memory, More) and sheets; 720–1023px a NavBar; 1024px and up a Sidebar (Hyaline `Sidebar`)
     with the same five places and a detail pane.
   - The page starts from a Hyaline backdrop (`dusk-grid` / `day-grid` in `app/public/hyaline/`).
   - Theme `dusk` by default; it follows the system on first visit, then the owner's choice
     (`localStorage`, wrapped in try/catch).
   - `MotionConfig reducedMotion="user"`.
   - A Settings switch "Solid surfaces" sets `data-glass-tier="solid"`.
2. **Sign-in.**
   - On load, a `#login=<code>` fragment is read once and posted to `POST /api/v1/session`, and the
     fragment is removed from the address bar (`history.replaceState`) whether or not the post
     succeeds.
   - Any 401 shows one calm screen: "Open John AI from your computer: run `john app`." No form,
     no password.
3. **Today** (the home, `AssistantToday` on a phone, `DailyDigest` and `AssistantHome` on a
   desktop).
   - Sections from `/api/v1/today` in its order, under the headings:
     - "Needs you" (`waiting` plus proposed tasks);
     - "Due today", "Overdue", "Calendar", "Quiet for a while" (`stale`);
     - "Sources" (only when something is wrong).
   - Sorted by who acts (07-assistant rule 2).
   - An empty "Needs you" says so plainly: "Nothing needs you right now."
   - A source problem names what John cannot see (rule 5).
4. **Tasks** (`ObligationCard`, `Kanban` on a desktop, `CellList` on a phone).
   - Groups: "Suggested" (proposed), "To do" (active), "Waiting for you" (`waiting_user`),
     "Waiting on others" (`waiting_external`), "Blocked". Empty groups are hidden.
   - Each card shows the title, the due ("by Fri 24 Dec" or "at 14:00", "date not certain" when
     `due_uncertain`), the handle in mono, the kind as a small label, and "Prepared" when
     `prepared`.
   - The detail (desktop pane, phone pushed screen):
     - why it exists, with the quoted evidence as `hy-evidence` (quote, source label, time read;
       "The original text was removed after a while" when `dropped`);
     - the history as a `Timeline`;
     - reminders; John's preparation text;
     - actions as `ActionReceipt` (outcome in words: "Done and checked", "Not sent", "Unknown —
       check it yourself"; never a retry button);
     - the phase strip `hy-phase` (Noticed, Remembered, Prepared, Acted, Verified), derived only
       from fields that exist; a phase John has no data for stays empty, never guessed.
   - Actions (Accept, Dismiss, Done, Snooze) appear as disabled buttons with "Coming in the next
     update; use Telegram or the terminal for now". APP-3 enables them.
5. **Memory** (`MemoryFact` on a desktop, `MemoryList` on a phone).
   - Sections "About you" (profile), "Things to remember" (notes), "Skills John learned", and a
     line "John has read N messages in this chat" (`conversation_turns`).
   - Each note shows its text, whether you said it or John noted it ("You said" / "John noted"), a
     pin mark, and when it was last used.
   - Search filters on the client.
   - Forget and pin are disabled with the same APP-3 note.
6. **Chat** (`OwnerChat`).
   - The layout and composer are built; sending is disabled with "Chat in the app arrives in the
     next update; message John on Telegram meanwhile." APP-3 wires it.
7. **More.**
   - **Sources** (`SourceHealth`): state in words and the fix text.
   - **What John did** (`RunTrace`, list form): each run with a plain role name (triage → "Read a
     new message", digest → "Summarised a chat", specialist → "Prepared a task", chat → "Answered
     you", briefer → "Wrote your briefing", owner_facts → "Noted something you said",
     skill_learner → "Learned a skill"), its task link, "3 of 8 steps · 14 s", the outcome in
     words, and "on this computer" / "on Claude".
   - This is where the teachers see the agents.
   - **Settings**: theme, solid surfaces, sign out (`DELETE /api/v1/session`).
   - **About**: version and build from `/me`.
8. **Data.**
   - `src/api/client.ts`: `fetch` with `credentials: "same-origin"`, typed results, the error
     shape of the contract, and one place that turns 401 into the sign-in screen.
   - Poll `/me` and the visible screen every 5 s while the tab is visible; stop when hidden.
   - Every data view has the five states of `03-layout.md`: skeleton, empty, no results, error
     with retry, partial.
9. **Language.**
   - The chrome follows `/me.language` (`en` or `pt`; English when null) from two string tables in
     `src/i18n/`.
   - Code-rendered server text is shown as it comes.
10. **Rules.**
    - Hyaline's five laws: one blur per stack; glass only on the backdrop; no text on the bare
      field except the page title; one accent; motion only from `src/lib/motion.ts`, with one
      entrance per view.
    - 48px targets on a phone; visible focus; everything reachable by keyboard.
    - Untrusted text only through React text nodes.
11. **KokonutUI.**
    - Prefer Hyaline's own components (plain markup with `hy-*` classes, from the references).
    - Copy in a KokonutUI component only where Hyaline has none for the need (the
      `06-kokonutui.md` table), with `npx shadcn@latest add @kokonutui/<name>` and a
      `components.json` that registers `@kokonutui`.
    - Keep the MIT notice at the top of each copied file and add a row to `THIRD_PARTY_NOTICES.md`
      for the files you copied.

**Acceptance behaviour** (Vitest with Testing Library, fixtures in `app/src/api/fixtures/` that
match the contract exactly, synthetic names only):
1. Each of Today, Tasks, Task detail, Memory, Chat, Sources, What John did, Settings and About
   renders from its fixture with the headings and words of the design.
2. Layout: at a 375px viewport (mock `matchMedia`) the tab bar shows five places and no sidebar; at
   1280px the sidebar shows them and no tab bar; at 375px nothing overflows horizontally (assert
   the shell's width).
3. Sign-in:
   - a `#login=abc` fragment causes exactly one `POST /api/v1/session` with `{"code":"abc"}`;
   - the fragment is gone afterwards;
   - a 401 from any later call shows the "run `john app`" screen.
4. A title `<img src=x onerror=alert(1)>` and a quote with `<b>` render as literal text (assert
   `textContent`, and that no `img` or `b` element exists).
5. Minimal replies: with `null` titles and quotes, cards show "Hidden" and nothing breaks.
6. Every data view shows a skeleton while loading, its empty state with no items, and an error with
   a working Retry when the client throws.
7. Reduced motion: with `prefers-reduced-motion: reduce` mocked, no transform animation runs (the
   Motion config is `user`, asserted on the shell).
8. Language: `language: "pt"` shows the Portuguese chrome ("Hoje", "Tarefas", "Memória") and
   English otherwise.
9. `npm run typecheck`, `npm test` and `npm run build` pass; `npm run check-build` passes on the
   committed build; `tests/unit/test_app_build.py` (from APP-1, if merged) passes.
10. No `dangerouslySetInnerHTML`, no inline `<script>` or `<style>` in the built `index.html`, and
    no `http://` or `https://` URL to another host in the build (a test greps `static/`).

**Check commands:**

```powershell
cd app ; npm ci ; npm run typecheck ; npm test ; npm run build ; npm run check-build ; cd ..
uv run ruff check . ; uv run ruff format --check .
```

**Evidence required:**
- test names per item; real output tails;
- screenshots of Today, Tasks, Task detail and Memory at 375px and 1280px in the dusk theme and of
  Today in the day theme. Render them with the Vite preview and a headless browser (the
  `playwright-cli` skill or Playwright, which is installed), saved under the scratchpad, not in the
  repository;
- the `vectorlab-ux-skills:ux-audit` result.

**Out of scope / follow-ups:** actions, chat sending and approvals (APP-3); pairing and devices
(APP-4); task steps, editing due and title, waiting-for (tasks v2); live data (the server is
APP-1).

## Implementer report

**Branch** `slice/app-2-screens`, from `integration/john-app` at `e3a2a41`.

**What was built.** The shell (tab bar under 720px, nav bar 720-1023px, sidebar from 1024px), sign-in
(`#login=` exchange before React renders, one calm 401 screen), Today, Tasks (board with a detail pane
on desktop, cells and a pushed screen on a phone), Task detail, Memory, Chat (composer disabled),
More (Sources, What John did, Settings, About), English and Portuguese chrome, theme and solid
surfaces, 5 s polling that stops when the tab is hidden. No KokonutUI component was copied in, so
`THIRD_PARTY_NOTICES.md` and `components.json` are untouched. No new npm package.

**Acceptance to tests** (Vitest, 72 tests in 9 files under `app/src/`):

| # | Test file and names |
|---|---|
| 1 | `App.test.tsx`: Today, Tasks, Task detail, Memory, Chat, More (Sources, What John did, Settings, About) describe blocks |
| 2 | `layout.test.tsx`: 375px tab bar and no sidebar, 1280px sidebar and no tab bar, 800px nav bar, shell width classes |
| 3 | `signin.test.tsx`: one POST with `{"code":"abc"}` (also under StrictMode), fragment removed on success, refusal and network failure, 401 screen |
| 4 | `untrusted.test.tsx`: untrusted text (`<img onerror>` title, `<b>` quote and note) |
| 5 | `untrusted.test.tsx`: minimal replies (null titles, quotes, text show "Hidden") |
| 6 | `states.test.tsx`: skeleton, empty, error with Retry, partial, for Today, Tasks, Memory, Sources, What John did; Task detail error and Retry |
| 7 | `reducedMotion.test.tsx` and `layout.test.tsx` (shell `data-motion="user"`, `data-reduced-motion`) |
| 8 | `language.test.tsx` |
| 9 | command output below |
| 10 | `build.test.ts`: no inline script or style, no remote host (allowlist of namespace strings), no `dangerouslySetInnerHTML`, only POST and DELETE |
| extra | `polling.test.tsx`; `build.test.ts` proves the `?fixtures` switch works in dev and is ignored with `DEV=false`, and that the built files contain no fixture text |

**Limits.** Fixtures are served in tests through a `fetch` stub; the screenshots serve them through
Playwright request routing against `vite preview`, because the production build ignores `?fixtures`.
Phone "sheets" are pushed screens (task detail, More pages); no bottom sheet was needed yet.
`tests/unit/test_app_build.py` does not exist on this base (APP-1 not merged), so it was not run.

**Fixes after review.** (1) `startSession` removes any `#login...` fragment first, decodes inside
try/catch, posts only a non-empty code of the exact shape `#login=<code>` and treats every other
shape as refused; the bootstrap promise has a rejection handler that shows the signed-out screen.
(2) `parseRoute` falls back to the list when the task id does not decode, and a top-level
`ErrorBoundary` shows "Something went wrong. Reload John AI." with a Reload button and no exception
text. (3) see 1. (4) "Acted" counts only `confirmed` or `unknown` outcomes; "Verified" only
`confirmed`. (5) The phase strip is contiguous; the confirmed calendar move now sits on the active
report task, and the proposed Christmas task stops at "Acted" (an unknown outcome). Task-detail
screenshots (phone and desktop, dusk) were retaken. (6) Tasks in a state with no group (for example
`closed`) show under "Other" (en and pt). (7) `format.test.ts` pins the 25 Oct 2026 change, a UTC
instant after local midnight, and date-only `2026-12-24` in English and Portuguese. Tests live in
`review.test.tsx` and `format.test.ts`; 91 tests pass. I did not run the new tests against the
pre-fix code; each asserts behaviour the old code lacked. Deferred as instructed: raw server due
text (APP-3) and an in-flight guard for overlapping polls.
