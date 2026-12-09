# Slice DESKUX — calmer desktop Today, collapsible Memory

## Brief

| Field | Value |
|---|---|
| Package / tasks | DESKUX (owner request, 9 Dec 2026), app only (AD-36) |
| Human owner / reviewer | Rodrigo |
| Base commit | `bfcf650` on `main` |
| Branch | `claude/festive-ptolemy-kvi68f` |
| Mode | fixture only |

**Goal (one sentence):** make the desktop Today follow the phone's calm order and make Memory's
sections collapsible, without changing any behaviour or approval semantics.

Owner's words: "Improve the today page for the desktop, the design on the phone is much cleaner,
the desktop design is very confusing, same for memory, make it colapsable etc".

**Allowed paths:** `app/src/**`, the rebuilt `src/pa/appserver/static/` and `build_info.py`, this
record and its screenshots.

**Forbidden in this slice:** approval or action semantics, API, Python code, new dependencies.

**Acceptance behaviour:**

1. Desktop Today is one column (no inspector): focus card first, then Needs you, then Overdue and
   Due today as collapsible sections with counts, then the timeline and "Not touched for a while".
2. The focus card stays the one place to decide; a need row opens its decision there; the
   one-use approval flow is unchanged.
3. No duplicated text: "Some buttons are coming in the next update" is said once; no empty
   "Needs you" panel repeats "nothing needs you" under the focus card.
4. Every Memory section (desktop and phone) folds from its heading: a button in the heading with
   `aria-expanded`, `aria-controls` and a count. A search holds every section open.
5. Folds persist across visits in one `localStorage` key, `john.folds`, holding fixed section words
   only (never John's data); unknown stored values are ignored.

## Implementer report

- Files changed:
  - `app/src/components/Fold.tsx` (new): `useFold` and the desktop `FoldPanel` disclosure panel.
  - `app/src/lib/theme.ts`: `readFolds` / `writeFolds` (kept with the other per-viewer layout
    preferences, so `localStorage` stays in the four allowed modules).
  - `app/src/phone/ui.tsx`: `FoldSection`, the phone-kit disclosure section.
  - `app/src/screens/Today.tsx`: desktop single column; the focus card is always its own card first
    (no longer drawn inside "Needs you"); Overdue, Due today and Not touched fold; the commands
    notice under "Needs you" only for its own rows.
  - `app/src/components/Shell.tsx`: Today has no inspector column.
  - `app/src/components/Focus.tsx`: the unused `inline` variant removed.
  - `app/src/screens/Memory.tsx`: every section panel folds (desktop and phone), with counts;
    "Tell John something to remember" moved onto the search row.
  - `app/src/styles/console.css`: `.jc-fold` heading button; the open-menu overflow rule ignores
    the fold button.
  - Tests: new `app/src/deskux.test.tsx`; `today.test.tsx`, `console.test.tsx` and
    `storage.test.tsx` updated for the new structure and the `john.folds` key.
- Phone Today is unchanged (it was the reference).
- Screenshots (fixture build, `?fixtures`, Chromium via Playwright, 1440x900 and iPhone 14), in
  `docs/slices/DESKUX/`: `before-*` and `after-*` for `today` and `memory`, `desktop` and `phone`.
- Commands run (real output):
  - `npx vitest run`: 55 files, 707 tests passed.
  - `npx tsc --noEmit -p .`: clean.
  - `npm run build` then `npm run check-build`: "App build is current (163 source files, 21 built files)".
  - `uv run ruff check .`: exit 0; `uv run ruff format --check .`: 1392 files already formatted;
    `uv run pyright`: 0 errors.
  - `uv run pytest tests/unit/test_app_build.py tests/integration/test_appserver_api.py -q`: 227 passed.
- Not run: the full Python integration suite (no Python code changed; CI runs it).

## Integration

- Merged to `main` as `306b100` (source and tests) and `9dfb4d8` (DESKUX: rebuild the served app),
  rebased on `cbe1977` (AUDIT7 commits that touched no app files).
- The full Python gate was not run locally (owner's call: it takes too long); CI on `main` runs it.
- Owner: pull `main` on the laptop (at or after `9dfb4d8`) to get the rebuilt app.
