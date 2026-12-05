# Slice APP-5 — app polish, and making the proof visible

| Field | Value |
|---|---|
| Package / tasks | Delivery: the app UX audit of 5 Dec 2026, and five small differentiators |
| Human owner / reviewer | Rodrigo; orchestrator reviews and merges |
| Base commit | `main` after APP-4b is merged |
| Branch | `slice/app-5-polish` |
| Mode | fixture only |

Allowed paths: `app/` (source, tests, fixtures, i18n in both languages), `src/pa/appserver/static/`
(rebuilt output only). No server change: everything below uses fields the API already returns; if
one needs a new field, leave it out and name it in the report.

## Fixes (from the audit; each with a Vitest test where it is logic)

1. **One progress level per task.** `src/lib/phases.ts:19-26` counts an `unknown` outcome as Acted,
   while `rowPhases` (`phases.ts:34`) never can, so the trip task shows 3 of 5 in its row and 4 of 5
   in its detail. Make both use one rule (an `unknown` outcome is not Acted).
2. **Sample data tells one story.** The sample chat must not say a flight is booked while the trip
   task says booking is open (`src/api/fixtures/ad38.ts:55`); no held change may propose a past date
   (`ad38.ts:170`); sample times follow one clock (the status bar's "updated", the greeting and the
   countdowns), and "Steps John took today" counts runs of that day.
3. **Today says each thing once.** The approval in the big card is not repeated as the first "Needs
   you" row; a source problem shows in one place; no two buttons share the name "Review" (name them
   after what they open). An expired approval is not counted in "things need you" nor shown as
   expiring (`src/App.tsx:80-85`).
4. **Plain words.** Hide the hash handle from task rows and the detail badge (keep it where a command
   needs it); "Held change" → "Waiting for your yes"; "Quiet for a while" → "Not touched for a while";
   skill slugs shown with their human name; "Also remembered: N" with its unit; the "John has read N
   messages in this chat" line only where a chat is in view; the sources empty state names the
   command (`john connect`), the tasks empty state says what to do next.
5. **Phone.** Safe-area top padding (`env(safe-area-inset-top)`) in `Shell.tsx:296`; the "needs you"
   count on the phone tab bar; Chat with one scroll area; the task detail heading is the task title;
   the follow-through bar names all five phases on the phone too (smaller, or as a two-line legend);
   the Memory map readable at 390px (on narrow screens show the list by default or render a
   phone-sized map with labels at least 12px and nodes at least 44px tappable); the Memory timeline
   without sideways scrolling.
6. **Accessibility.** Each held-change card named after its change, and its Yes/No buttons
   described by the change text (`ConfirmationCard.tsx:95`, `:133-143`).
7. **Small rough edges.** "3 of 8 steps" and "calls 3/8" say the same thing one way
   (`Activity.tsx:50`, `:81`); "Open the task" without an external-link icon (`Activity.tsx:93`); a
   failed run shows its reason when the data has one; disabled skill switches do not look clickable.

## Make the proof visible (the differentiators)

8. **Approval fingerprint.** On every approval card show the first six characters of the payload
   hash ("Change ab12cd"), and on the task's "What John did" entry the same six for the action that
   ran, so "what you approved is what ran" is visible.
9. **A budget line under each reply.** Keep `Turn.activity` (calls used of cap, seconds) and the
   provider on a finished turn and render "3 of 8 calls · 14 s · on this computer" (or "via Claude"
   when hosted).
10. **One story per task.** In the task detail, one dated list built from evidence `read_at`,
    history, preparation, actions and reminders, from "Noticed in WhatsApp" to "Verified", reusing
    the existing timeline component.
11. **Visible forgetting.** A "text removed" badge where evidence text was dropped or forgotten, and
    old notes faded by their last use in the Memory map and timeline.
12. **Privacy line.** In the status bar: "Today: N runs, 0 left this computer" from the runs'
    provider (the count of hosted runs when any).

Rebuild and commit the static output. `npm run typecheck`, `npm test`, `npm run check-build` pass;
screenshots of Today, a task detail and Chat at 390x844 and 1440x900 under `.playwright-mcp/`.
