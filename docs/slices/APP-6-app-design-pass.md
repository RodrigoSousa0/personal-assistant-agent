# Slice APP-6 — A design pass on the John AI app

**Owner request, Rodrigo, 29 November 2026:** "use all design skills to improve the app design".

| Field | Value |
|---|---|
| Base | `integration/teacher-improvements` at `498701e` |
| Branch | `app/design-pass` (for Andrei's review; `app/` is his area, AD-38 section 3) |
| Mode | fixture only (`npm run dev`, `?fixtures` and `?fixtures=all`); no server, no model, no GPU |
| Scope | presentation only: layout, spacing, type, colour use, components, copy, focus states and motion |
| Kept | every API call and the data shown, the polling, the untrusted-text rule, secret masking, the one-use app code, minimal replies, the Hyaline v4 tokens, the Lagoon accent, Andrei's Studio layout (APP-5) |
| Changed paths | `app/src/**` (components, screens, `i18n`, `styles/app.css`, `lib/theme.ts`, seven test files), the rebuilt `src/pa/appserver/static/**` and `build_info.py` |
| Dependencies | none added (`package.json` and `package-lock.json` unchanged) |

## 1. Design plan

**Subject and job.** John notices what other people expect of the owner and follows it through. The
app answers two questions for a non-developer owner, on a desktop and a phone: "what needs me now?"
and "what has John done about it?". The direction is fixed by the brief (Hyaline v4, Lagoon, Studio),
so this pass refines; it does not restyle.

**Palette** (Hyaline tokens; nothing new):

| Name | Dusk | Day | Job |
|---|---|---|---|
| Field | `#070808` | `#f3f3f1` | the backdrop (grid SVG) every screen starts from |
| Ink | `#f4f4f5` | `#0a0a0a` | text, row titles, the focus ring |
| Ink muted | `#a9a9b2` | `#52525c` | secondary text and meta |
| Lagoon | `#5fe0d0` (text `#8cebdf`) | `#0b6b63` (text `#095c55`) | **the next action only**: one primary button per view, the countdown ring, what is selected |
| Amber (warning) | `#ffcc2a` | `#8a5a00` | waiting on the owner, a task due, a third party's words |
| Signal red (danger) | `#ff8080` | `#b91c1c` | overdue, expired, failed |

The one rule of the pass: before it, Lagoon was on every link and task title, three filled buttons on
Today, every chat avatar, the selected filter and the brand mark, so nothing read as "do this next".
After it, Lagoon marks the next action and the selection; titles are ink.

**Type** (Geist and Geist Mono, already bundled; weights 400, 500, 600 only):

| Role | Size | Use |
|---|---|---|
| Page title, on the field | 40px (30px phone), line height 1.1 | the greeting or the place |
| Focus title | 26px (21px phone) | the one thing that needs the owner |
| Panel heading | 17px / 600 + a mono count | Needs you, Due today, About you |
| Row title | 16px / 500, ink | a task, a note, an approval |
| Secondary and meta | 14px and 12px | due, source, time; never the main content |
| Data | Geist Mono, tabular | times, handles, counts, the app code |

**Layout.** Sorted by who acts (Hyaline Assistant rule 2). On a desktop from 1280px, Today has two
columns: what needs the owner on the left, the day John watches on the right. On a phone it stays one
column in Studio's order. Tasks is a split pane whose detail pane is always there. Chat fills the
screen so its composer never leaves view.

```
Desktop Today (>= 1280px)                          Phone Today (390px)
+--------+-------------------------------------+    Good evening      [S][R][T]
| J John | Good evening          [Search][R][T]|    5 things need you
|        | 5 things need you                   |    Mon 30 Nov * John is running
| Today 5| Mon 30 Nov * John is running        |    [ Tell or ask John ....... > ]
| Chat   | [ Tell or ask John ............. > ]|    (13:58) Needs your approval
| Tasks  | +-----------------------+ +--------+|            Approve moving ...
| Memory | |(13:58) Needs approval | | Today  ||            [Review]
| More   | |  Approve moving ...   | | at a   ||    Today at a glance
|        | |  [Review]             | | glance ||    Needs you (rows)
|        | +-----------------------+ +--------+|    Due today, Calendar,
|        | | Needs you 5 (rows)    | |Calendar||    Quiet for a while,
|        | | Due today (rows)      | |Quiet   ||    John cannot see
|        | +-----------------------+ |Cannot  ||    [Today Chat Tasks Memory More]
+--------+-------------------------------------+
```

**Signature: the decision ring.** The focus card's countdown is a Lagoon ring with the time left
inside it in Geist Mono; it empties as the window closes, turns amber in the last two minutes and is
empty at 0:00. The beam runs round the card only while the approval is open, and never under reduced
motion. Its small sibling, `hy-expiry`, sits on every approval and held-change card.

**Review against the brief.** Near-black with one bright accent is a common default look, but here it
is the brief (Hyaline dusk and Lagoon), so it stays; the identity comes from the structure (who acts)
and the ring. Two first ideas were cut: a date tile for date-only dues in the focus card (an accessory:
the due line already says it), and a vertical line threading all task-detail sections (the history
already uses Hyaline's timeline; one trail device is enough, so sections are divided by hairlines).

## 2. Which skill led to which change

| Skill | Finding | Change |
|---|---|---|
| `frontend-design` | the accent was spent everywhere; desktop Today was one 1080px column | the plan above: Lagoon only for the action, who-acts columns, the decision ring |
| `design:design-critique` | phone Chat hid its composer below about 200px of chrome; phone tools wrapped to their own row; task rows were tall cards; "Suggested tasks1" collision; phase labels ran together; the beam ran on an expired approval | full-height Chat, tools in the header's top corner, list rows, key-value columns fixed, phase labels centred, beam only while open |
| `vectorlab-ux-skills:ux-audit` | the hard gate and the domain checklists below (section 3) | every hard-rule fail fixed or recorded in section 7 |
| `vectorlab-ux-skills:spacing` | mixed paddings (`p-3`, `p-4`, `hy-pad--sm md:p-5`) | panels 16/20px, rows 12px by 16/20px, 4px-step gaps; reply column 68ch, thread 768px |
| `vectorlab-ux-skills:typography` | Today's row titles at 14px, page titles at line height 1.05 | row titles 16px/500 everywhere, page titles 1.1 |
| `vectorlab-ux-skills:colour-palette` | the accent's area was already small (0.3 to 1.9% of the pixels), but it was spread over many things: in the first desktop viewport (dusk) 5 accent elements on Today, 8 on Tasks, 7 on Chat, counted on the before screenshots | 3, 2 and 1 after (counted in the DOM: the current place's icon, the ring and Review; the selected filter; nothing else), 0.01 to 1.4% of the pixels; lists framed as L1 panels with hairlines |
| `vectorlab-ux-skills:anti-slop` | a sentence in a pill (the run state) | a mark and a word in Geist |
| `vectorlab-ux-skills:viewports` | 160 controls under 44px on a phone | 76 left, all explained in section 5; no sideways scroll at 320, 390, 800, 1100 or 1440px |
| `vectorlab-ux-skills:page-patterns` | patterns named: Today = Inbox (10A) with a day rail; Tasks = Split Pane (8); a task = Detail (2); Memory = List (1); More = Settings (5); signed out = Form, auth (3); Chat = Hyaline's Agent workspace | detail pane always present on a desktop; the Detail's actions moved under its header; Memory as a list, not a card grid |
| `vectorlab-ux-skills:surfaces` | forgetting a note confirmed without naming what happens | "Forget this note? John stops using it. This cannot be undone." with "Forget note", Cancel focused, Escape cancels |
| `vectorlab-ux-skills:forms` | "Approve this change" greyed out with no reason | the reason is written under it ("Type all six characters of the code first.") and linked with `aria-describedby` |
| `vectorlab-ux-skills:keyboard` | focus fell to the page when "Get a code" disappeared | focus moves to the first code box; Escape closes Snooze's choices and returns focus |
| `vectorlab-ux-skills:icon-buttons` | icon-only buttons had no tooltip | Hyaline tooltips (hover and keyboard focus, Escape hides) on Refresh, Switch theme, Search on a phone, both Send buttons, Copy and the toast's Dismiss |
| `vectorlab-ux-skills:defaults` | no selects; drafts would store the owner's words | n/a (section 7) |
| `vectorlab-ux-skills:verbs` | "Done" is not a verb | "Mark done" / "Concluir" |
| `vectorlab-ux-skills:errors` | two refusals had no next step | "Check it and try again", "Try again in a moment" |
| `vectorlab-ux-skills:labels` | search and quick add were placeholder-only | visible labels "Tell or ask John", "Search tasks", "Search what John knows", "Snooze until, in your own words", "Type the code"; placeholders are examples ending in an ellipsis |
| `vectorlab-ux-skills:loaders` | skeletons already in the final layout | skeleton panels matched to the new panels |
| `vectorlab-ux-skills:empty-states` | empty Tasks and Memory were dead ends | "Tell John what you need to do" and "Tell John something to remember" open Chat with the composer focused; empty Sources names `john onboard` |
| `vectorlab-ux-skills:motion` | a background-colour transition on rows | rows change instantly; only transform and opacity move |
| `vectorlab-ux-skills:transitions` | picking a task reflowed the list (the pane appeared) | the pane holds its place ("Pick a task ...") and the new task enters 16px from the right over 300ms |
| `vectorlab-ux-skills:reduced-motion` | the new pane motion needed a reduced path | opacity only under `prefers-reduced-motion`; the beam and typing dots stay off as before |
| `design:design-system` | four section-header styles, three row styles, the backdrop URL in three files | `SectionTitle` and `john-count`, one row pattern (`john-row`), `.john-field`, `.john-note` |
| `design:accessibility-review` | measured contrast, targets, overflow and the Tab order (section 5) | the 44px floor on a phone; `scroll-padding-bottom` so a focused control clears the tab bar; switch hit area; pin boxes 44px wide at 390px |
| `design:ux-copy` | generic or unclear lines | "Make this change?" over held changes (so Yes and No answer a question), the signed-out note, the chat empty line, the hints above |
| `web-design-guidelines` | no `color-scheme`, a fixed `theme-color`, `touch-action`, `autocomplete`, `translate` | `color-scheme` per theme, `theme-color` read from `--field-base`, `touch-action: manipulation`, `autocomplete="off"` on non-auth fields, `translate="no"` on the brand and commands, `overscroll-behavior: contain` in the palette and thread |
| `vercel-react-best-practices` | static JSX and no components inside components | the row chevron is hoisted; no inline components added |
| `vercel-composition-patterns` | avoid boolean modes | `TaskActions variant="row" \| "focus"` instead of a flag; the toast and tooltip parts compose by children |
| `react-doctor` (0.9.23, published 13 Nov 2026) | a new full Motion import in Tasks | replaced by a CSS keyframe (Hyaline: CSS when CSS can do it); score unchanged against the same baseline (section 6) |
| `design-council:design-council` | Norman: a tappable row and an informing row looked the same on a touch screen | chevrons on rows that only open something (Hyaline CellList) |

## 3. UX audit (ux-audit)

Profile: `.ux-profile.md` is missing, so the catalog defaults apply (WCAG 2.1 AA, 44px targets,
utilitarian voice); where they conflict with Hyaline, the project's design system wins and the
conflict is listed in section 7. Install root: the VectorLab skills come from the plugin catalog.

| Hard gate | Result |
|---|---|
| 1. Banned look | pass, with one recorded conflict: Hyaline glass blurs behind a 14% rim, below VectorLab's 3:1 border (tier-0 solid fallback and "Solid surfaces" exist) |
| 2. Modal instead of inline | pass: the palette is the only dialog; Forget asks in place |
| 3. Single-field rename | n/a |
| 4. Destructive confirmation | pass in place (named consequence, "Forget note", Cancel focused, Escape); not a modal dialog (section 7) |
| 5. Verb-first, blameless | pass ("Mark done"; Yes and No answer the card's question) |
| 6. Blur-first validation | n/a (no validated fields) |
| 7. Motion tokens, reduced motion | pass |
| 8. Named page pattern | pass (section 2, page-patterns) |
| 9. No overflow at 375; targets | pass at 320, 390, 800, 1100 and 1440px; targets in section 5 |
| 10. Visual finish | pass: lists framed, primary content at body size, labelled search, rows with a resting cue (title weight, hairlines, chevron or actions) |

Domain skills: spacing pass; typography pass; colour-palette pass; anti-slop pass (glass conflict
above); viewports pass; page-patterns pass; surfaces pass with the inline-confirm deviation; forms
pass with the disabled-with-reason deviation; keyboard pass; icon-buttons pass; defaults n/a; verbs
pass; errors pass (no technical details are ever shown, so "Copy error details" is n/a); labels pass
except the chat composer and the palette input (section 7); loaders pass (no inline spinners added);
empty-states pass; motion pass; transitions pass; reduced-motion pass. Unproven: a real screen reader.

## 4. Screenshots

Taken with Playwright from the dev server, each as the viewport and as the full page
(`<view>-<desktop|phone>-<dusk|day>.png` and `...-full.png`), desktop 1440x900 and phone 390x844:

- Before: `%LOCALAPPDATA%\Temp\claude\50cc46fe1f2e082b\71b85791-f2ba-40c3-a3c0-e6b199ca7932\scratchpad\app-design\before\` (148 files)
- After: `%LOCALAPPDATA%\Temp\claude\50cc46fe1f2e082b\71b85791-f2ba-40c3-a3c0-e6b199ca7932\scratchpad\app-design\after\` (157 files)

Views: `today`, `today-h0` (plain `?fixtures`, the waiting lines), `chat`, `chat-waiting`, `tasks`,
`task-detail` (a desktop pane, a pushed screen on a phone), `memory`, `more`, `more-status`,
`more-sources`, `more-agents`, `more-settings`, `approval-code` (the card with a code and five
characters typed; `-card.png` crops), `palette`, `signed-out` (a 401), `empty-today`, `empty-tasks`,
`empty-memory` (an empty server). The after folder adds `narrow320-*` (320px) and `width800-*` and
`width1100-*` (tablet and narrow desktop). "Sign-in code step" was read as the approval code step
(`approval-code`), since signing in has no code to type (the link from `john app` carries it).

## 5. Accessibility results

Measured in Chromium with Playwright on every view above, both themes:

| Check | Before | After |
|---|---|---|
| Text below 4.5:1 (3:1 for large) | 0 | 0 |
| Lowest text contrast, dusk / day | 5.31 / 4.67 | 5.00 / 4.67 |
| Controls under 44px at 390 and 320px (dusk) | 160 in 38 views | 76 in 16 views |
| Sideways scroll at 320, 390, 1440px (and 800, 1100 after) | none | none |
| Tab stops without a 2px ring (Today, desktop and phone) | none | none |

- **The 76 left:** row titles whose box is one text line, but whose target is the whole row through
  the stretched link (checked with `elementFromPoint`: rows are 47 to 150px tall and their buttons
  stay on top); the settings switch, whose 26px track keeps Hyaline's look while its hit area is
  46px (`::before`) and its label is clickable; and the six code boxes at 320px, 33x52px each (six
  44px boxes and their gaps cannot fit 288px). At 390px the boxes are 44px wide.
- **Contrast method:** each ancestor's background composited over the field colour, plus the glass
  wash in dusk; the tokens hold, and the selected-row tint was lightened to keep badges above 4.5:1.
- **Keyboard:** skip link first; every stop ringed in both themes; the palette traps Tab and returns
  focus; Escape closes Snooze's choices, cancels Forget and hides a tooltip; focus moves to the first
  code box when a code appears, and back to Forget when the question is cancelled.
- **Reduced motion:** `MotionConfig reducedMotion="user"` as before; the task pane fades only; the
  beam and the typing dots stop (`reducedMotion.test.tsx` green).
- **Phone:** 48px tabs, header tools and row buttons; 44px everywhere else; focused controls scroll
  clear of the floating tab bar.

## 6. Tests and build

Run one at a time, in `app/` then at the root, on the final tree:

```
npm run typecheck            exit 0   (tsc --noEmit -p .)
npm test                     Test Files  26 passed (26)
                             Tests  291 passed (291)
npm run build                ✓ built in 929ms
                             Wrote build_info.py for 99 source files.
npm run check-build          App build is current (99 source files, 27 built files).
uv sync --locked             exit 0
uv run pytest tests/unit/test_app_build.py tests/policy/test_appserver_boundaries.py tests/integration/test_appserver_api.py -q
                             214 passed in 117.17s (0:01:57)
```

`react-doctor@0.9.23`, full scope, against the base commit's `app/` (sources and `design/`): 56/100,
3 errors, 36 warnings, 18 files, before and after. The 3 errors (a ref read during render in
`lib/useNow.ts` and `state/chat.tsx`) are logic that this pass did not touch.

Tests changed on purpose, because their copy changed:

- the button "Done" is now "Mark done": `App.test.tsx`, `actions.test.tsx`, `signin.test.tsx`,
  `storage.test.tsx`, `tasks.test.tsx`, `untrusted.test.tsx`;
- the confirm button in "Forget this note?" is now "Forget note": `memory.test.tsx`.

One existing test, `App.test.tsx` "search filters on the client and offers to clear", failed once
under a parallel run and passed alone and in two later full runs: it counts reads while the 5-second
polling can fire. Not changed here.

## 7. Chosen not to change, and why

- **Data, calls and polling.** No route, field, poll interval or request body changed; every screen
  shows what it showed.
- **Repeated items on Today.** The focus card repeats the first "Needs you" row, the glance list
  repeats the calendar, and "John cannot see" repeats the source row. APP-5 specifies all three, and
  Hyaline rule 5 asks for the blind spot wherever a decision depends on it.
- **"Yes" and "No" on held changes.** APP-5 specifies them; the card's title is now the question
  ("Make this change?"), so they answer it.
- **Disabled buttons.** Send stays disabled on an empty line (the composer convention), and Approve
  and Yes stay disabled until a whole code is typed (a safety gate). Each now says why in visible text.
- **Forget asks in place, not in a modal dialog** (VectorLab and Hyaline prefer a dialog): the question
  sits in the note's own row, names the consequence, focuses Cancel and closes with Escape.
- **No draft saving** (VectorLab defaults): APP-5 keeps nothing of John's in the browser, and
  `storage.test.tsx` enforces it.
- **Glass.** Hyaline is the mandated system; its rim is subtle by design and its solid tier exists.
- **Badges in Geist Mono** (Hyaline's bundle choice): only the run-state sentence left its badge.
- **Labels.** The chat composer (Hyaline Composer) and the palette input (a command dialog) keep an
  accessible name without a visible label.
- **Hyaline itself.** `app/design/hyaline/**` and the tokens are untouched; every override is in the
  `components` layer of `app/src/styles/app.css`.
- **The ring's stroke and the expiry ring** keep Hyaline's widths.
- **No inline spinners** on action buttons: the calls are local and the buttons disable while busy.
- **The pre-existing react-doctor errors** are behaviour, not presentation, and belong to a code slice.
