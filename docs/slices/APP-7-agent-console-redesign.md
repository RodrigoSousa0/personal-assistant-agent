# Slice APP-7 — the agent console: a redesign of the John AI app on improved Hyaline components

## Brief

| Field | Value |
|---|---|
| Owner instruction | Rodrigo, 30 Nov 2026: "I really dont like the current app design, you can still use hyaline but improve the hyaline components, take inspiration from KokonutUI, Hermes desktop app, open code, and other similair open source apps. Make the artifact a real react app simulating exactly the john ai app" |
| Base | `a9ec9b2` of `integration/teacher-improvements` (APP-6 design, H1a and H1b routes merged) |
| Branch | `app/design-pass-2` |
| Mode | fixture only. `npm run dev` with `?fixtures=all`, Vitest, Playwright screenshots. No live account, no model |
| Replaces | the look of APP-6 (`docs/slices/APP-6-app-design-pass.md`); its rules on labels, 44 px targets, AA contrast and one accent for the next action stay |

**Goal (one sentence):** the app reads as a calm, dense agent workspace, like the desktop apps of
Hermes and OpenCode, built on Hyaline tokens and improved Hyaline components, with John's
follow-through as its one signature element; and the same React code ships as a self-contained
demo bundle that the orchestrator publishes as an artifact.

## What is wrong today (screenshots of `a9ec9b2`, `?fixtures=all`)

- Every block is the same white bordered card on a grid background, so nothing leads.
- Huge page titles ("5 things need you") push the work below the fold; the left rail is mostly
  empty space.
- Dashed hint boxes ("arrives with the next John update") repeat on several screens and read as
  errors.
- Buttons are plain bordered boxes; the chat composer is a bare input; status is scattered.

## Direction: the agent console

References, used for patterns, never copied: Hermes Desktop ("another surface over one agent", the
same idea as John's three interfaces), OpenCode desktop (persistent sidebar of sessions, tabs,
dense keyboard-first layout, a status line), KokonutUI (the AI input family: auto-growing
textarea in an elevated field, a model chip, suggestion chips, an animated send; refined cards with
soft borders). Write our own code; do not paste third-party component source.

**Shell (desktop, 1024 px and wider).**
- Left sidebar (about 248 px, collapsible to a 56 px icon rail, state remembered): the John
  identity block with a live status dot and one mono line ("running · this computer"), the five
  places with counts, then an "Open tasks" list (the tasks that need the owner, like sessions in
  OpenCode), each row with its follow-through line (below). A "New" button opens the composer.
- Centre: the place, with a compact header (eyebrow plus a 24 to 28 px title, not 48 px), search
  and refresh as icon buttons with tooltips, and the command palette on Ctrl/Cmd K.
- Right inspector (1280 px and wider): the selected task's trail, an approval's card or a held
  change's preview, without leaving the place. Narrower: a slide-over sheet.
- A status bar at the bottom (mono, 11 to 12 px): John running or stopped, the model and provider
  (local or Claude API, from the status route), the interface ("app"), queued questions, last
  update time, "Ctrl K" hint.

**Phone (under 768 px).** The bottom tab bar stays; the sidebar list moves into Tasks; the
inspector is a full-height sheet; no status bar; the composer sticks above the tab bar.

**Signature element: the follow-through line.** Five small segments, Noticed, Remembered, Prepared,
Acted, Verified, drawn from the task's trail state. A thin version on every task row (sidebar,
Tasks, Today's queue); the full labelled version heads the task detail. It is John's differentiator
made visible; it is the one place that gets motion (a segment fills when the state advances).

**Screens.**
- Today: a briefing, not a hero. One line ("Good morning. 5 things need you.") with inline mono
  counters (needs you, due today, calendar). The composer (the AI input) sits first. Then the
  action queue: one row per item, a coloured state stripe (approval amber with its countdown ring,
  held change teal, source problem red, suggestion neutral), the item's own buttons. The day strip
  (today at a glance) as a slim horizontal timeline in the inspector column or under the queue.
- Chat: conversation-first, like an agent app. The owner's messages as compact right-aligned
  bubbles with a small interface badge (Telegram, terminal, app) and time; John's answers as plain
  text with the cited task and facts as chips. The composer is the AI input with the model chip
  and the suggestion chips above it.
- Tasks: list and detail side by side (detail in the inspector), denser rows, status pills, the
  follow-through line per row, filters as a segmented control.
- Task detail: the full follow-through line, "Why this task exists" with the quoted source and its
  provenance, next step, what John prepared, reminders, what John did.
- Memory: rows with provenance badges (You said, John noted), last used in mono, pin as an icon
  toggle with a tooltip, forget behind its existing confirmation; skills as switch rows.
- More and Status: plain key and value rows; the fix list with its copyable command.
- "Not available yet" notes become one quiet inline badge ("Soon" with a tooltip that keeps the
  current sentence), never a dashed box.

## Tokens and components (improve Hyaline, do not replace it)

Read `app/design/hyaline/project/tokens.css` and `components/bundle.css` first. Keep Hyaline as the
token source and extend it in `app/src/styles/app.css` (or a new `app/src/styles/console.css`):

- Neutrals: graphite with a slight teal bias. Dark is first-class (agent apps are mostly used
  dark): page `#0b0e0f`, raised `#111516`, overlay `#171c1e`, hairline `rgb(255 255 255 / 7%)`.
  Light: page `#f6f7f7`, raised `#ffffff`, hairline `#e3e8e8`. No grid background except in empty
  states.
- Accent: Hyaline's Lagoon teal, only on the next action, the selected item and focus. Semantic
  colours separate: amber (waiting for the owner), red (broken), blue (prepared, information),
  green (done).
- Type: Geist Sans and Geist Mono (already installed). Mono for times, IDs, counts, the status
  bar and metadata. A tight type scale: 12, 13, 14, 16, 20, 26.
- Shape: 8 px controls, 12 px panels; panels separated by hairlines rather than every block being a
  shadowed card; one soft elevation for overlays and the composer.
- Components to improve or add in `components/ui.tsx`: Button (primary, secondary, ghost, danger;
  sizes; loading), IconButton with tooltip and shortcut hint, Badge and Pill (state colours),
  Kbd, SegmentedControl, Switch, Tooltip, Sheet, the AI input (composer), StatusBar, Sidebar,
  Inspector, FollowThroughLine, list Row with a state stripe. Keep `cva`, `clsx`,
  `tailwind-merge`, `motion` and `lucide-react`; no new dependency.
- Motion: 120 to 180 ms, opacity and small transforms only; the follow-through fill and the
  composer focus glow are the only flourishes; `prefers-reduced-motion` turns them off.

## Rules

- Behaviour, routes, the API client, i18n strings and accessibility stay. Every Vitest test passes.
  Change a test only when it pins a purely visual detail (a class name, a layout wrapper), and list
  each change in the report with its reason. Never weaken a behaviour test.
- 44 px touch targets on phone, visible focus everywhere, AA contrast in both themes.
- No new npm or Python dependency; `package-lock.json` unchanged.
- Untrusted text (source quotes, model text) keeps its current rendering rules (quoted parts, no
  HTML).

## The demo bundle (for the artifact)

- `npm run build:demo` builds the same app with a `demo` Vite mode into `app/dist-demo/` (ignored by
  git) as **one self-contained `index.html`**: JavaScript, CSS and the Geist fonts inlined (no
  other file, no network request). Use Vite settings and a small Node script in `app/scripts/`
  (no new dependency).
- In demo mode the client answers from the `?fixtures=all` fixtures without any query string and
  never calls `fetch`; the session is a fake signed-in session; storage access is wrapped so a
  blocked `localStorage` changes nothing; routes keep working inside an iframe (hash routes; fall
  back to in-memory routing when `location.hash` cannot be written).
- The production build is unchanged in behaviour: fixtures stay dev-only there, and a test proves
  the production bundle does not contain the demo switch.

## Acceptance

1. Screenshots at 1440 x 900 and 390 x 844, light and dark, of Today, Chat, Tasks, Task detail,
   Memory and Status (Playwright with Edge, `?fixtures=all`), saved under the worktree's ignored
   `app/shots/`, and listed in the report. At least one self-critique pass recorded.
2. `npm test`: every test passes (report the counts); `npm run build` and the build-meta check pass;
   the committed `src/pa/appserver/static` and `build_info.py` are regenerated, and
   `uv run pytest tests/unit/test_app_build.py tests/integration/test_appserver_api.py -q` passes.
3. `npm run build:demo` produces one `app/dist-demo/index.html` that opens from disk with no
   network request and shows every screen with the fixtures.
4. Keyboard: Ctrl/Cmd K, Tab order through sidebar, centre and inspector, Escape closes sheets.

## Out of scope

New API routes or fields (show only what the client already receives; the model name only if the
status route already carries it, otherwise the provider word); the terminal client; any change in
`src/pa/` other than the regenerated static build and `build_info.py`.

## Addendum, 30 Nov 2026: memory as a map, elements from the agent harnesses, every design skill

Owner instruction, the same day: "Run a major design improvement pass with all design skills ...
For the memory, brainstorm a better way to visualise stored memory, maybe include a graph? Get
elements from all harnesses and make it a unique experience, make it look very professional and easy
to use. Use all skills and plugins."

**Memory: three views of one store** (a segmented control: Map, List, Timeline; Map is the default on
desktop, List on phone). Built only from what `/memory` already returns (`notes` with kind, source,
pinned, last used and created; `facts` groups with counts; `skills`; `conversation_turns`). Never
invent a link the route does not carry.

- **Map** (the memory graph): a deterministic radial layout in SVG, no graph library. "You" at the
  centre; four hubs on the first ring (About you, Things to remember, Facts, Skills); every note,
  fact group and skill a leaf on the outer ring. Two origin nodes show provenance honestly: "You told
  John" links the owner's notes, "John noticed in your chats" (with the conversation count) links the
  derived ones. Encoding: filled node for "You said", outlined for "John noted"; a pin mark for
  pinned; brightness by recency of use (used this week bright, never used faint, a mono "last used"
  label on focus); skills show on or off. Hover or focus highlights a node's edges; selecting a node
  opens it in the inspector with its provenance, dates and the existing Pin and Forget actions (same
  handlers and the same forget confirmation). Search dims every node that does not match. Keyboard:
  every node focusable in reading order, arrow keys move along the ring, Enter selects; the Map has a
  text equivalent (the List) and an `aria-label` summary. Reduced motion: no layout animation.
- **List**: the current rows, improved (provenance badge, last used in mono, pin toggle, forget).
- **Timeline**: notes on a horizontal time axis by when John learned them, with a tick for the last
  use; skills by when they were learned.
- Named follow-up, not in this slice: per-note source messages in the Map need the H5a source reach
  on the app's memory route (a route field, orchestrator work).

**Elements from the agent harnesses** (patterns, own code), mapped to what John already has:
- Permission prompts (Claude Code, Codex): the approval and held-change cards become one consistent
  "decision card": what changes, the quoted parts with their origin, the countdown, the decision
  buttons, the code entry when the kind needs one.
- The live task list under a reply (Claude Code desktop) and the agent activity views (Hermes): an
  **Activity** panel from the existing `/agents` route: each run with its role, task, provider (local
  or Claude API), outcome, and two budget meters (model calls used of the cap, seconds used of the
  cap), like the context meters of agent apps. It lives under More and as a tab of the inspector.
- Session sidebar and tabs (OpenCode): the open-tasks list in the sidebar; the status line at the
  bottom (already in the brief).
- Skills panel (Hermes): skills as switch rows with learned dates.
- The command palette (all of them): every place, every open task and the main actions.
- John's own three interfaces: one consistent interface badge (Telegram, terminal, app) wherever a
  message, a held change or a decision says where it was asked.

**Use every design skill and plugin that applies**, and record in the report which ones ran and what
each changed: `frontend-design`, `design-council`, the `vectorlab-ux-skills` set (run `ux-audit`
at the end), `web-design-guidelines`, `design:design-critique`, `design:accessibility-review`,
`dataviz` (for the Map and the meters), `react-doctor`, `vercel-react-best-practices`,
`vercel-composition-patterns`; the Playwright plugin or the shoot script for screenshots. Add
Memory Map, Memory Timeline and Activity to the screenshot set.
