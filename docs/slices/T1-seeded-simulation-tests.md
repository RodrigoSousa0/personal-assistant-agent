# Slice T1 — seeded simulation tests of sync, publication, quarantine and retraction

## Brief

| Field | Value |
|---|---|
| Package / tasks | AD-27 item 9; D3.1, D3.9, D3.12 evidence; plan 24.8 |
| Human owner / reviewer | orchestrator |
| Base commit | `integration/runnable-assistant` after D3.12 is merged |
| Branch | `slice/t1-simulation` |
| Mode | offline, deterministic, stdlib `random` with the seed in the test ID |

**Goal:** prove the sync, publication, quarantine and retraction invariants under random
interleavings, crashes at every transaction boundary and provider faults. These are bugs that
example tests miss; one such bug, the poison loop, already slipped past them.

**Allowed paths:** `tests/recovery/` (new folder with `__init__.py` and `conftest.py`),
`tests/recovery/sim_support.py` (a fake provider with scripted faults, and a crash-injecting
writer wrapper), `docs/delivery/traceability.toml` (evidence lines only). **No source changes.**
If a test finds a bug, stop, write it up with the seed and a minimal reproduction, and report it.
Do not fix it.

**Design:**

- **The model.** A fake provider holds a ground truth of objects and revisions, including
  deletes and per-sender revokes. Each step is one of:
  - add, edit or delete;
  - deliver a page twice, reorder delivery, or drop a page;
  - expire the cursor;
  - inject a provider error (`source_unavailable`, `rate_limited`, `invalid_input`);
  - inject a poison item (conflicting content);
  - run `SyncRunner.run_once`;
  - crash at a transaction boundary;
  - restart (reopen the store);
  - pause, resume or forget the connection;
  - erase an event.
- **Crash injection.** Wrap the writer so a chosen `commit` raises once, simulating a process
  death between transactions, then reopen.
- **Seeds.** Use 200 seeds by default (fast), and 5,000 under a `slow` marker that does not run
  in CI by default. Every seed number appears in the test ID so a failure can be replayed.
- **Invariants,** checked after every step and at quiescence:
  1. Nothing is lost: every non-poison object revision the provider delivered while the
     connection was active, and the owner did not erase, is stored, or quarantined with a
     record.
  2. Nothing is duplicated: one event per (connection, provider ID, revision).
  3. The cursor is never ahead of published events.
  4. No staged text is left behind after a batch ends, the generation moves, or the connection
     is forgotten.
  5. Erasure is never resurrected: an erased object's text never reappears in `source_bodies`,
     FTS or chunks, through redelivery, re-add or restore.
  6. Retraction is correct: an object whose head is a delete by its author has no retrievable
     revision; a delete by another sender retracts nothing.
  7. Quarantine is visible: every quarantined revision has an open row until a later healthy
     revision of the object publishes.
  8. The circuit breaker trips on mass refusal and never on a single poison item.
  9. No sync failure leaves a batch that can never complete without a visible sync-state
     failure.
- **Shrinking.** On failure, minimise the step list (simple delta debugging) and print the
  minimal sequence.

**Acceptance:**

1. Each invariant has at least one targeted test plus coverage in the random run.
2. The default run stays under 60 s on a laptop.
3. A deliberately broken build (for example, the D3.9 release rule reverted in a scratch copy)
   is caught within the default seeds. Show this by mutation; never commit the mutation.
4. The suite is deterministic: the same seed gives the same step sequence on Windows and Ubuntu.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/recovery -q
uv run pytest -q
```

## Implementer report

## Review

## Integration (orchestrator)
