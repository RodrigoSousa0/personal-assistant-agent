# Slice MEMUI — who people are, a People view and a readable map

## Brief

| Field | Value |
|---|---|
| Package / tasks | MEMUI (owner request after the 2.6.2 user test), AD-31 digest, AD-30 language rules |
| Human owner / reviewer | Rodrigo (owner), orchestrator review + slice-reviewer + ponytail-review |
| Base commit | `main` at `dc3ae4e0` plus this brief |
| Branch | `slice/memui-people-and-map` |
| Mode | fixture only (no live accounts, no real model) |

**Goal (one sentence):** the Memory screen says who each person is and what they are part of,
separates people from plans, and replaces the unreadable radial map with a labelled
people-and-plans map.

**What the owner saw (synthetic restatement):** person lines show only "Person · Other" with no
hint of who the person is; people and plans are one long mixed list with months-old plans next to
current ones; the Map is a ring of unlabelled dots whose only named hubs are relation words
("Other", "Colleague"), labels overlap, and it scrolls sideways.

**Root causes (verified in code):**
- `src/pa/memory/digest.py`: a person is stored as name + `Relation` only; nothing records their
  role or organisation. Line format is six `|` fields (module docstring).
- `src/pa/agents/templates/digest.agent.md`: asks for `relation` only, `other` when unsaid.
- A newer item with the same key overwrites the stored one, so a later `other` erases an earlier
  `colleague`.
- `src/pa/appserver/views.py::memory` sends no link between a person and the plans they appear in;
  the app cannot connect them without matching names (forbidden: no wording heuristics).
- `app/src/components/MemoryMap.tsx`: radial layout of every item, relation words as hubs.

**Allowed paths:**
- `src/pa/memory/digest.py`, `src/pa/ingest/digest.py`, `src/pa/agents/templates/digest.agent.md`,
  `src/pa/agents/roles.py` (only the DIGEST prompt-version pin), `src/pa/appserver/views.py`
  (the `memory` view), the prompt renderers that print digest lines
  (`src/pa/agents/chat_context.py`, `src/pa/agents/chat_tools.py`, `src/pa/ops/memory_view.py`)
  only to carry the new field the same way as `with_whom`.
- `app/src/screens/Memory.tsx`, `app/src/components/MemoryMap.tsx`, `app/src/api/types.ts`,
  `app/src/api/fixtures*`, `app/src/lib/labels*`, `app/src/i18n/en.ts`, app tests.
- The rebuilt app (`src/pa/appserver/static/**`, `src/pa/appserver/build_info.py`) via
  `cd app; npm ci; npm run build; npm run check-build`.
- Tests under `tests/unit`, `tests/contract`, `tests/integration` for the above.

The integration owner grants this slice the digest **line format** change (it is note text, not a
table: no migration). Everything else in `src/pa/core/`, migrations, `uv.lock` and policy stays
frozen.

**Forbidden in this slice:** DB migrations, new dependencies (Python or npm), live calls, real
model runs, regexes or keyword lists over names or message text (links are structural only),
touching the Timeline view beyond what a shared type change forces.

### Design

Backend:
1. `DigestFields.about: str | None`, person only, cleaned with `_clean(..., MAX_SHORT_CHARS)`.
   The line gets a seventh field: `kind|text|relation|when|with_whom|from_owner|about`. The decoder
   reads both the old six-field lines (`about=None`) and seven-field lines; `encode_line` writes
   seven. Update the module docstring's format paragraph. `DigestEntry` gains `about`.
2. Update rule for a person whose key is already stored: a newer `about` replaces the stored one
   only when it is not empty; a newer relation replaces the stored one only when it is not
   `other` (or the stored one is empty). Owner-backed lines keep the existing protection.
3. Template: the person item gets `about`: who the person is to the owner in a few words (their
   role, organisation or how the owner knows them), copied as written, in the message's language;
   null when the messages do not say. Rule with its reason: never guess a role, a wrong role is kept
   as a fact. `DigestItemOut.about: str | None` (max 80, flattened like `with_whom`). The prompt
   version changes: update the DIGEST pin and its test.
4. View: each digest entry adds `about` (person only, through `_text(..., 60, hidden)`) and
   `linked`: the short ids of the other digest entries **in this response** that share at least one
   source event with it (from `derived_from`), at most 20, stable order. `linked` holds ids
   only, so it is sent under minimal replies too.
5. Wherever a digest line is printed into a prompt, print `about` the same way and in the same
   fence as `with_whom`: it is third-party text (the turn stays tainted).

App:
6. List view: the "People and plans" panel becomes three panels:
   - **People**: one card per person: name; `about` under it when present; the relation badge only
     when it is not `other`; "In N plans" listing the linked plans' titles (each opens/scrolls to
     that plan). A person with no `about`, no specific relation and no linked plan shows "John
     doesn't know more about them yet".
   - **Plans**: "Recent" (recorded in the last 30 days, newest first) and "Earlier" (older,
     collapsed behind a "Show N earlier plans" button). Each plan row keeps when / with whom and
     shows its linked people as small chips.
   - **Other things John noted** (digest `preference` and `owner_fact`).
   Search keeps matching text, `with_whom` and now `about`.
7. Map: replace the radial layout with a two-column people-and-plans map: people on the left
   (name, `about` as a second line), plans on the right (title, when), straight or curved lines from
   `linked`. Every node shows its label (truncate with an ellipsis, full text in the accessible name
   and detail panel). No relation hubs, no notes/facts/skills on the map (they stay in the list).
   No horizontal scrolling at 1024 px wide and up; keep the existing "map only when it fits" rule
   and the arrow-key navigation plus Enter-to-open. Selecting a node highlights its lines and opens
   the existing detail panel. Empty state when there are no people or plans.
8. Owner-facing wording through `en.ts` only; code-rendered text stays language-neutral where it
   is now. Accessible names on every interactive element; respects reduced motion.

### Acceptance behaviour (each maps to a test)

1. A six-field line written by an older version decodes with `about=None`; a seven-field line
   round-trips; a `|` in `about` cannot add a field.
2. Person update: stored `colleague` + new `other` keeps `colleague`; stored about "X" + new about
   null keeps "X"; new non-empty about replaces it.
3. The template's person rule mentions `about`; DIGEST prompt-version pin matches the template hash.
4. `DigestItemOut` accepts `about` on a person and the step stores it; `about` on a plan is dropped
   (person only).
5. View: two lines citing a common event list each other in `linked`; a line sharing no event has
   `linked: []`; after the shared event is erased (forget this chat) the link is gone; `linked`
   never names an id absent from the response.
6. A prompt that prints digest lines prints `about` inside the same fence as `with_whom`.
7. App: a person card shows `about`, hides an `other` badge, lists linked plans; the empty-knowledge
   sentence appears for a bare name.
8. App: plans older than 30 days sit under "Earlier", collapsed until the button is pressed.
9. App: the map renders a visible label for every person and plan node, draws one line per `linked`
   pair (no duplicates), draws no relation-hub node, and is keyboard navigable.
10. The existing console test ("the memory map invents no link") still holds in its new form: the
    map draws only links present in `linked`.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit/test_digest.py tests -q -k "digest or memory"
cd app; npm ci; npm test; npm run typecheck; npm run build; npm run check-build
uv run pytest -q
```

**Skills to invoke:** `ponytail:ponytail` (full) while building and `ponytail:ponytail-review` on
your own diff before reporting (list its findings); for the app, `frontend-design:frontend-design`
or `design:design-critique` on the two new views and `design:accessibility-review` on them; render
the screen with fixtures (`npm run dev`, `?fixtures=all`) and look at it at 1280x800 and 1024x768.

**Evidence required:** test names per acceptance item, real command output tails, two screenshots
(People list, new map) from the fixture build saved under `docs/slices/MEMUI/`.

**Out of scope / follow-ups:** re-digesting old chats to fill `about` for existing people (they
fill as new messages arrive); "Owner prefers…" wording of owner notes (that text is also prompt
context); the Timeline view; a Leho reader fix.

## Implementer report

Built by a laptop builder (WIP `b4aa662a`) and finished in the cloud session (9 Dec 2026).

| Acceptance | Test |
|---|---|
| 1 six/seven-field lines | `tests/unit/test_digest.py::test_an_older_six_field_line_decodes_and_a_seven_field_line_round_trips`, `test_a_stored_line_cannot_gain_a_field_or_a_line` |
| 2 person update rule | `tests/integration/test_appserver_api.py::test_a_later_message_that_says_less_never_erases_a_person_s_role` |
| 3 template + pin | `tests/unit/test_digest.py::test_the_template_asks_for_about_with_its_reason_and_the_import_drops_it_from_plans`, `test_the_template_carries_the_rules_with_their_reasons` and the prompt-version pin test |
| 4 step stores `about` on a person only | `tests/integration/test_chat_digest_review.py::test_the_step_stores_about_on_a_person_and_drops_it_from_a_plan` |
| 5 `linked` | `tests/integration/test_appserver_api.py::test_digest_lines_that_share_a_source_event_list_each_other_in_linked`, `test_minimal_replies_hide_about_but_keep_the_link_ids` |
| 6 prompt fence | `tests/unit/test_digest.py::test_a_prompt_row_prints_about_quoted_after_with_whom` |
| 7-10 app | `app/src/console.test.tsx` (person card, Earlier plans, map labels/lines/keyboard, no invented link) |
| extra: chat search matches `about` | `tests/integration/test_memory_recall.py::test_a_person_is_found_by_who_they_are_not_only_by_name` |

Checks (worktree, 9 Dec): ruff check and format clean; pyright 0 errors (Linux); app `vitest` 46 files / 618 tests passed; `tsc` clean; targeted
`pytest tests/unit tests/contract tests/integration -k "digest or memory or appserver or chat_tools"` all passed. A person's `about` sits under
the name (not after the meta line). Screenshots: `docs/slices/MEMUI/` (people list 1280, map 1280 and 1024; no horizontal scroll, no console errors).

## Review

## Integration (orchestrator)
