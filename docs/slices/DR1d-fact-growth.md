# Slice DR1d — a full fact slot degrades instead of breaking preparations

## Brief

| Field | Value |
|---|---|
| Package / tasks | Fixes to D4.14 (candidate facts from triage, publication) and D4.4 (context builder), with the memory search of D4.13. Finding F22 of [deep-review-2026-11-18.md](../delivery/deep-review-2026-11-18.md) (new; not in the 9 November audit) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) plus security review (retrieval) |
| Base commit | `2c8dc9d` (`integration/v1.2-memory`) |
| Branch | `slice/dr1d-fact-growth`, cut from `integration/v1.2-memory` and merged back into it |
| Mode | fixture only. Synthetic facts in temporary databases; no model call |

All line numbers are from `2c8dc9d`. `publication.py`, `context_builder.py`, `memory_index.py`,
`facts.py`, `handoff.py`, `core/models.py`, `obligations/preparations.py` and
`tests/integration/test_temporal_facts.py` are unchanged from `main` there. The branch's memory work
(D4.19, D11.12) does not touch candidate facts. F22 still holds.

**Why (verified on `2c8dc9d`):**

- **Growth.** Triage publishes one candidate `obligation.<kind>.when` fact about the owner entity for
  every window that yields a dated obligation (`src/pa/ingest/publication.py:211-224`).
  - The value is the due label text (`:220`), and the mutation key is per window (`:275`).
  - So one shared slot, for example `(owner, obligation.bill.when)`, gains a row for every dated bill
    or deadline mail, across all connections.
- **Outage.** `FactService.query` raises `budget_exhausted` once a slot has more than
  `MAX_KNOWN_MUTATIONS = 256` mutation rows, erased ones included, or a row over the byte limit
  (`src/pa/memory/facts.py:32`, `:225-247`).
  - The main context path does not catch it: `_facts` builds the slots in a list comprehension
    (`src/pa/agents/context_builder.py:410`). Only the secondary path catches `PaError`
    (`:494-497`).
  - From the 257th dated window of that kind, every preparation whose fact queries include the slot
    fails for good. Retries fail the same way.
  - Fact queries come from the connection's own fact slots, bounded and ordered by subject and
    predicate (`src/pa/agents/handoff.py:102-117`), so the owner entity's slots are reached. That
    includes the flagship travel preparation.
- **Memory index.** `MemoryIndex._fact_entries` takes `ORDER BY rowid DESC LIMIT 3000` and filters
  candidates only afterwards (`src/pa/memory/memory_index.py:178-197`). Its sync is complete
  (`:174`), so past about 3,000 newer candidates the owner's confirmed facts are dropped from the
  index, not only missed in search.
- **Superseding is not available, and would not fix it.** `FactDelta` refuses a candidate that
  supersedes anything: "a candidate cannot supersede or retract supported facts"
  (`src/pa/core/models.py:500-501`). Each new candidate is in any case one more mutation row. The
  degrade below is what removes the outage. Different label texts can still grow the slot, and the
  degrade keeps that harmless.

**Goal:** no number of candidate facts can make a preparation fail or push a confirmed fact out of memory search; repeated mentions of the same obligation with the same label add nothing.

**Allowed paths:** `src/pa/agents/context_builder.py` (`_facts` and `_fact_slot`);
`src/pa/ingest/publication.py` (`_publish_candidate`, `_publish_fact` and their order relative to
`create_or_link_in` in the same transaction); `src/pa/memory/memory_index.py` (`_fact_entries`);
tests for those modules.

**Frozen contracts consumed:** `src/pa/memory/facts.py` unchanged: `MAX_KNOWN_MUTATIONS`, its count
and `budget_exhausted`, pinned by `tests/integration/test_temporal_facts.py:669-673`. Also unchanged:
`FactDelta` and its rules, `FactAuthority`, `FactContext.truncated` (a bool, `core/models.py:666-672`),
`FactQueryStatus` (no `UNKNOWN`, `:463-467`), the migrations, `obligation_links` (migration 003), and
the context budget and coverage-line format.

**Forbidden:** changing what the cap counts; a migration or a new column; deleting or pruning fact
rows (erasure stays the only deletion path); `src/pa/obligations/` (including the second 256-row gate
in `preparations.py:306-322`) and `src/pa/ingest/triage.py` (DR1a); `src/pa/ops/runtime.py` (DR1b,
DR1c).

**Design, fixed:**

- **Degrade.** Around the `FactService.query` call only, a slot that raises `budget_exhausted` becomes
  `FactContext(subject, predicate, truncated=True)`.
  - Its status is `UNCERTAIN`, an honest "may exist", following the precedent at
    `context_builder.py:567-568`. It carries no assertions.
  - The aggregate `selection.truncated` and `trace.truncated` (`:240`, `:260`) become true. The trace
    has no per-slot record, and none is added.
  - `_facts` already skips truncated slots in relation expansion (`:418`).
  - Every other `PaError` category, and every `budget_exhausted` raised outside that call (for
    example by a trigger event), keeps today's behaviour.
- **No duplicate candidates.**
  - Publish the candidate after `create_or_link_in`, in the same transaction, so the linked
    obligation is known.
  - Take the result's `obligation_id`, read its `window_id`s from `obligation_links`, and recompute
    their candidate keys (`"triage-" + stable_key(window_id, subject, predicate)`, `publication.py:275`).
  - If any of those keys has a live row (`erased = 0`) with the same label text, write nothing for this
    window.
  - Equal value means identical label text, not the same resolved date: a different phrasing of the
    same day writes a new row.
  - A `no_match`, `ambiguous` or cancel result has no obligation and writes as before.
  - Accepted consequence: a deduplicated window leaves no row, so replaying it later with changed
    content cannot be detected. A replay of a window that did write still refuses changed content
    (`publication.py:308-309`).
- **Memory index.** `_fact_entries` filters candidate authority in SQL before the `LIMIT` with
  `CASE WHEN json_valid(payload_json) THEN json_extract(payload_json, '$.authority') END`. A bare
  `json_extract` would fail the whole sync on one malformed payload. The Python filter (`:194-200`)
  stays as a second check.

**Acceptance behaviour** (each item maps to a test):

1. A slot with 300 candidate mutation rows, and a second case with 257 rows of which 200 are erased:
   - a preparation whose fact queries include the slot builds its context;
   - the slot is `FactContext(truncated=True)` with status `UNCERTAIN` and no assertions, and the
     aggregate `truncated` is true;
   - the other slots are unaffected, and no `budget_exhausted` escapes;
   - a build with a capped slot and a calendar slot still passes the preparation's checks.
2. The same obligation mentioned in 50 later windows with the same label adds no candidate row after
   the first.
3. A window that moves that obligation's label writes exactly one new candidate row. No supersession
   is attempted.
4. Two obligations of the same kind with the same label, in two different chats (same label in one
   chat links to one obligation by creation key, `core/models.py:1782-1790`), each keep their own
   candidate.
5. Memory search after 3,500 candidate rows newer than one confirmed owner preference: after sync, the
   preference still has its index row and is found by search.
6. A row with a malformed `payload_json` does not fail the index sync.
7. Erasure: erasing the first window's source erases its candidate. A later window with the same label
   then writes a fresh candidate, because an erased row never counts as live.
8. Replay: a window that wrote a candidate, replayed with changed content, is still `invalid_input`.
   Replayed unchanged, it writes nothing.
9. A `no_match` or cancel result writes its candidate as before.
10. Failure case, injected text: a candidate whose label overlaps text that looks like instructions is
    still skipped before publication (`publication.py:210-213`). It never counts as live, and it never
    suppresses a clean later mention.
11. Failure case, size: a prior row over the byte limit does not crash the duplicate check.
12. Failure case: the 256-mutation cap tests in `test_temporal_facts.py` pass unchanged, and
    `FactService.query` called directly still raises `budget_exhausted`. A capped slot in
    `_memory_slots` is still skipped (`:487-497`).
13. Failure case: a slot that raises `stale_revision` or `invalid_input`, and the `budget_exhausted`
    cases asserted in `tests/integration/test_context_builder.py` that do not come from the slot query,
    still raise.
14. The duplicate check compares label text only; it reads no clock. Test a label whose window lies on
    25 Oct 2026, the night the clocks go back.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit -q -k "context_builder or memory_index or publication or facts or prepared_notice"
uv run pytest tests/integration -q -k "temporal_facts or context_builder or memory_index or publication or travel_slot or fixture_triage or end_to_end or scan_flags or condition_runner or prepare or erasure"
```

**Evidence required:** test names per item, the real command output tails, and for item 1 the slot's
row count and the rendered truncation (IDs and counts only, no text).

**Existing tests to change on purpose, not loosen:** where these repeat a label across windows and
count `.when` candidate rows:

- `tests/integration/test_travel_slot_publication.py`, `test_fixture_triage.py`, `test_end_to_end.py`,
  `test_scan_flags_use.py` and `test_condition_runner.py`;
- `tests/unit/test_prepared_notice.py`;
- `tests/integration/test_sync_publication.py`, the `budget_exhausted` case in the publication path;
- the candidate fixtures in `tests/integration/test_memory_index.py`.

The `budget_exhausted` asserts in `test_context_builder.py` that come from triggers must keep
raising. If one of them in fact comes from the slot query, list it in the report as a deliberate
change.

**Out of scope / follow-ups:**

- **Decision for Rodrigo (integration owner).** Choose one:
  - candidates stop counting toward `MAX_KNOWN_MUTATIONS` (a change to `memory/facts.py` and its
    pinned test);
  - candidates move out of the shared owner slot to a subject per obligation (a design change);
  - a candidate may replace an older candidate of the same obligation (a change to the `FactDelta`
    rule in `pa.core`).

  Until then, a busy slot stays truncated rather than broken.
- The second 256-row gate on preparation slot writes (`src/pa/obligations/preparations.py:306-322`).
- A compaction of erased or candidate rows.
- F27 (memory lanes off in the default `lexical` profile) and F29 (control tokens in hybrid results).

## Implementer report

- Slice / branch / base → head commit:
- Files changed:
- Contracts consumed / changes requested:
- Commands run (real output tails):
- Acceptance evidence (item → test):
- Failure cases covered / not covered:
- Limitations, assumptions, open questions:

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):
