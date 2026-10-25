# Slice F1 — foundation follow-ups from the 25 October review

Read `docs/slices/CLOUD-SESSION-ENV.md` first: no local test runs are possible; CI is the gate.

## Brief

| Field | Value |
|---|---|
| Package / tasks | D2.4/D4.5/D5.1 follow-ups listed in `docs/delivery/status.md` § "Whole-project review and fixes — 25 October 2026"; plan 7 item 5, 9, 24.7 (in-flight erasure), 24.8 |
| Human owner / reviewer | Rodrigo (D4/D5), Andrei (D2 schema review) |
| Base commit | branch head when the worktree is created (contains contract v1.5 and migrations 011–012) |
| Branch | `slice/f1-foundation-followups` |
| Mode | fixture only |

**Goal:** close four review follow-ups with regression tests: stranded specialist claims, the
redaction audit, busy post-erasure checkpoints, and cancelling an obligation whose evidence was
erased — without changing any schema (the orchestrator already landed migration 011).

**Allowed paths:** `src/pa/agents/runtime.py` (recovery function only), `src/pa/db/writer.py`,
`src/pa/db/retention.py`, `src/pa/db/repositories.py` (forget path only),
`src/pa/db/obligations.py`, `src/pa/obligations/service.py`, new tests under `tests/integration/`
and `tests/unit/`. Nothing else.

**Frozen contracts consumed:** `pa.core.models` v1.5 (do not edit), migration 011 tables
`obligation_redactions` and `maintenance_flags` and trigger `record_obligation_redaction`
(do not edit any `.sql`), `Writer`, `Store`, `ObligationService`, `NextStepService`.

**Forbidden:** schema/migration edits, core model edits, new dependencies, model calls, changes to
the owner router, actions or skills packages.

### Design decisions (orchestrator, fixed)

1. **Stranded specialist claim.** A hard-killed process can leave a `specialist_runs` row in
   `pending`; the unique index then blocks the episode forever and the plan forbids silently
   re-attempting an interrupted request (D5 handoff: "A pending interrupted request cannot be
   silently attempted again"). Add an explicit recovery path:
   `recover_interrupted_specialist_claims(store: Store, ctx: TrustedContext) -> int` in
   `pa/agents/runtime.py`. It must be called only by trusted startup/recovery code that holds
   exclusive instance admission (document that in its docstring, like the fixture lease
   recovery in `pa/app.py`). In one writer transaction it marks every `pending` row for
   `ctx.owner_id` as `invalidated` (output stays NULL) and returns the count. Consequences, all of
   which must be tested: the same request key then fails with `budget_exhausted` (no reusable
   completed output); a *new* request key for the same episode fails with
   `budget_exhausted` ("invalidated episode cannot resume" — already implemented); a different
   episode for the same obligation can claim normally; another owner's pending row is untouched;
   budget counters are never reset. No lease column is added (no schema change).
2. **Redaction history.** Migration 011's trigger writes one `obligation_redactions` row per
   redacted obligation and erased event, without bumping `revision` (every revision-keyed cache
   is fenced by the context epoch; a bump would strand reminders). Expose it read-only:
   `ObligationRepository.redactions(ctx, obligation_id) -> tuple[ObligationRedaction, ...]`
   (a frozen dataclass `ObligationRedaction(obligation_revision, source_event_id, recorded_at)`
   defined in `pa/db/obligations.py`, next to `ObligationEvent`) and the same method on
   `ObligationService`. Owner scoped; another owner's rows are indistinguishable from none.
3. **Busy checkpoint after erase/forget.** `Writer.checkpoint()` returns False when a reader
   keeps the WAL busy and today both callers ignore it. Change: `Writer.checkpoint()` keeps its
   signature and return value; after a busy result it records the durable flag
   (`INSERT OR REPLACE INTO maintenance_flags(flag, recorded_at) VALUES
   ('wal_checkpoint_pending', ?)` in its own short write transaction, wall clock from
   `datetime.now(UTC)` via `pa.db.codec.to_text`), and after a successful checkpoint it deletes
   that row. Add `Writer.checkpoint_pending() -> bool` reading the flag. `Database.close()` must
   attempt one checkpoint before closing when the flag is set. Do not add sleeps or retry loops
   (each attempt already waits up to `busy_timeout`). Test with a real second connection holding
   an open read transaction (`BEGIN; SELECT ...`) on a `tmp_path` database: erase → flag set and
   `checkpoint_pending()` True; release the reader; next `checkpoint()` → True and flag cleared.
   Keep the test short (the busy wait is `BUSY_TIMEOUT_MS`; if that makes the test slower than
   ~6 s, open the writer with a smaller busy timeout through an explicit test helper rather than
   changing the production constant).
4. **Cancelling an obligation that cites erased evidence.** Today
   `ObligationService.create_or_link_in` calls `require_evidence` on the *target's* evidence,
   so a later source cancellation (the new message is retained) cannot cancel an obligation whose
   original evidence was erased. Decision: for `LinkIntent.CANCEL` only, target evidence that is
   *erased* is skipped (cancelling removes work; it cannot resurrect content); every other
   mismatch (wrong revision, provider, chat, connection state/generation) still fails, and the
   *command's* own evidence is always fully required. LINK and REOPEN keep failing closed with
   `source_unavailable` (relinking erased support must not regain derivatives). Implement this by
   adding a keyword argument to `ObligationRepository.require_evidence`
   (`allow_erased: bool = False`) used only in that one call site. Test: create from message A,
   erase A, cancel from retained message B in the same chat → `cancelled`, reminder cancelled,
   history row written; the same with a REOPEN/LINK intent → `source_unavailable`, nothing
   written.
5. **One-time VACUUM note** is documentation (D11); not in this slice.

### Acceptance behaviour (each maps to a test)

1. Pending claim recovery: the five consequences in decision 1 (one test each or one
   parametrised test), using the existing specialist fixtures in
   `tests/integration/test_assistant_workflows.py` / `test_required_specialist_reads.py` for
   how to build a handoff and episode (open them; reuse their helpers).
2. Crash simulation: insert the pending claim through the real `_claim` path, then close and
   reopen the store (new `Store` on the same file) before recovery — the claim survives restart
   and recovery still applies.
3. Redaction audit: erasing one message of a chat with two obligations writes two rows; repeat
   erasure writes nothing new; owner B sees no rows for owner A's obligation; the obligation's
   `revision` is unchanged.
4. Busy checkpoint: decision 3 test; plus `Database.close()` clears a pending flag when no
   reader remains (reopen and check the flag row is gone).
5. Erased-evidence cancel: decision 4 tests (cancel succeeds; link/reopen still fail; wrong
   revision with `allow_erased` still fails `invalid_input`).
6. Raw-bytes check stays green: the existing erasure tests that scan `.db`/`-wal` bytes must keep
   passing (do not weaken them).

**Check commands:** see `CLOUD-SESSION-ENV.md`; list every file you touched with
`ruff check`, `ruff format --check` and `py_compile` output.

**Out of scope:** owner-command replay store and echo suppression (D6 slice), VACUUM docs (D11).

## Implementer report

Branch `slice/f1-foundation-followups`, base `6a7ed85`. Nothing could be run as tests here (no
`.venv`, see CLOUD-SESSION-ENV.md); hosted CI is the gate. Checked locally: ruff check, ruff format
--check and `py_compile` on every touched file; the migration-011 SQL I use (redactions query,
flag insert/delete, recovery updates) against the real schema with stdlib SQLite; and
`Writer` itself, loaded with a stubbed `pa.db.codec`, against a real WAL database with a second
connection holding a read transaction (busy result, one flag row, clear on success, close
behaviour).

Changes: `Writer.checkpoint()` records `wal_checkpoint_pending` on a busy result and clears it on
success; new `Writer.checkpoint_pending()`; `Writer.close()` makes one best-effort checkpoint
when the flag is set (decision 3 names `Database.close()`, but `connection.py` is not an allowed
path, and `Database.close()` only calls `Writer.close()`, so the behaviour is identical).
`ObligationRedaction` and `ObligationRepository.redactions` / `ObligationService.redactions`;
`require_evidence(..., allow_erased=False)` skips only the retention check, used for
`Action.CANCEL` targets only; `recover_interrupted_specialist_claims(store, ctx) -> int` also
invalidates the interrupted specialist's own `specialist:<key>` preparation buffer (the failure
path of `prepare` does the same). `retention.py` / `repositories.py`: comment only; their
`checkpoint()` calls already benefit.

Tests: `tests/integration/test_specialist_claim_recovery.py`,
`tests/integration/test_checkpoint_flag.py`, `tests/integration/test_erasure_followups.py`.

## Review

## Integration (orchestrator)

- Review: independent `slice-reviewer` **approve**, no blocking findings. Two minor findings fixed
  by the orchestrator in `1ec9515`: a failed flag write after a busy checkpoint no longer makes a
  committed erasure raise (`contextlib.suppress(sqlite3.Error)`), and the `close()` docstring no
  longer claims a retry at open time. The orchestrator also read the diff (writer lock reentrancy,
  `Writer` construction sites, `allow_erased` call sites).
- Merged as `d1f89be` (`--no-ff`), fix `1ec9515`.
- Checks on the integrated commit `1ec9515`, hosted CI run 40229478002 (local runs impossible,
  see `CLOUD-SESSION-ENV.md`): ruff, format, pyright and pytest **success on Windows and Ubuntu**;
  Ubuntu `1202 passed, 25 skipped, 6 deselected in 30.67s` (skips are Windows-only Edge/ACL
  tests); hygiene (pre-commit) success. No model call touched, so no `-m local_model` run is due.
- Not yet wired: `recover_interrupted_specialist_claims` has no caller (startup recovery lives in
  the G1/G2 replay slice). Human minutes: not reported; AI elapsed ≈ 8 min implementation, 5 min
  review, 10 min integration and CI; GPU 0; provider waits 0.
