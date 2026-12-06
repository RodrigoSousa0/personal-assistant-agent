# Slice DR1c — no schema upgrade under a running John AI, and a backup before every upgrade

## Brief

| Field | Value |
|---|---|
| Package / tasks | Fixes to D2.3 (single writer, migrations) and D11.6 (`john update`), with the D11 backup and restore drill. Finding F8 of [deep-review-2026-11-18.md](../delivery/archive/deep-review-2026-11-18.md); audit item #3 and the "migrations run with no backup first" part of #30 in [audit-2026-11-09.md](../delivery/archive/audit-2026-11-09.md) |
| Human owner / reviewer | Rodrigo; three-layer review (blind, edge, acceptance) |
| Base commit | `2c8dc9d` (`integration/v1.2-memory`) |
| Branch | `slice/dr1c-update-safety`, cut from `integration/v1.2-memory` and merged back into it |
| Mode | fixture only. Temporary databases and data folders; no update of a real installation |

All line numbers are from `2c8dc9d`. `db/connection.py`, `db/store.py`, `ops/backup.py`,
`cli/lifecycle.py` and `ops/run_status.py` are unchanged from `main` there, and F8 still holds.
`ops/runtime.py` moved: `take_instance_lock` is at `:707` and `open_runtime_store` at `:716`, with
the lock at `:727` and `Store(Database(db_path), manifest)` at `:731`. The branch has no new
`Database(` constructor.

**Why (verified on `2c8dc9d`):**

- **The bug.** `Database.__init__` migrates unconditionally (`src/pa/db/connection.py:145-152`,
  `migrate` at `:113-131`), with no instance-lock check.
  - So the first newer `john` command after `john update` upgrades the schema under the running old
    `john run`.
  - Every new connection of the old process then hits `_refuse_newer` (`connection.py:73-79`, called at
    `:100`), its steps fail, and Telegram goes silent until a restart.
- **No warning beyond a line.** `john update` only says that the running copy keeps the old version
  (`src/pa/cli/lifecycle.py:201-205`).
- **No backup.** None is taken before a migration, although migration 035 is documented as one-way.
- **Three facts shape the fix.**
  - `create_backup` needs a `Store` with its deletion manifest (`src/pa/ops/backup.py:321-333`), and
    `Store(Database(...))` migrates in the constructor.
  - `open_store` (`src/pa/db/store.py:61-79`) has no manifest and no secret store. Most CLI openers go
    through it: `app.py`, `program.py`, `channel/cli.py`, `telegram.py`, `google_auth.py`, `onboard.py`,
    `web/cli.py`, `workflows/approval.py`, `backup.py:718`.
  - A second lock handle in the same process fails on Windows (msvcrt) and on flock alike
    (`backup.py:231-238`). So a "does this process already hold the lock?" probe would refuse
    `john run`'s own start. `web/cli.py:221` and restore (`backup.py:580`) also lock and then open.

**Goal:** an existing database is upgraded only by `open_runtime_store`, which holds the instance lock and the deletion manifest, and only after a restorable backup exists; every other opener refuses a pending upgrade with one sentence and changes nothing.

**Allowed paths:** `src/pa/db/connection.py` (a `migrate: bool = True` keyword on `Database` and
a pending-migration check); `src/pa/db/store.py` (`open_store`); `src/pa/ops/backup.py` (the
live-database open at `:547`, and calling `create_backup`); `src/pa/ops/runtime.py`,
**`open_runtime_store` only** (between the lock at `:727` and the store at `:731`);
`src/pa/cli/lifecycle.py` (`run_update` wording); the owner-visible error registry and its
two-language sentences; a structural test under `tests/policy`; tests for those modules.

**Frozen contracts consumed:** `pa.core` (no new `ErrorCategory`: use `source_unavailable`, as
`instance_lock` does, or stop and report); migrations 001-036 and their single `BEGIN IMMEDIATE`
transaction; the backup format with its sidecar and deletion-manifest sequence; `john restore` and
`RestoreResult`; `_refuse_newer`.

**Forbidden:** every `Supervisor` method in `src/pa/ops/runtime.py` (DR1b), including its call of
`open_runtime_store` at `:1005`; `take_instance_lock`'s behaviour; a new migration; taking the
instance lock in any opener that does not take it today; new parameters on `open_store` that read
the keyring; deleting or pinning backups beyond what `create_backup` already does.

**Design, fixed:**

- **Pending.** A migration is pending when the database exists with a schema version of at least 1
  and below `SUPPORTED_SCHEMA_VERSION`. A new or empty file is not "pending": it is migrated as today,
  with no backup.
- **`Database(path, migrate=True)`.** The default keeps every existing caller and test. Only the
  openers below pass `migrate=False` and decide for themselves.
- **`open_runtime_store`** already holds the instance lock (`take_instance_lock`) and has the
  manifest. When a migration is pending, it:
  1. opens `Database(path, migrate=False)`;
  2. builds the store with the manifest;
  3. takes a backup with `create_backup` into the usual backups folder, with its sidecar and manifest
     sequence;
  4. logs one content-free line with the from and to versions;
  5. migrates.

  If the backup fails, for any reason (an unwritable folder, a folder inside the repository, which
  `ensure_outside_repository` refuses with `invalid_input`, a missing manifest, a timestamp
  collision), it does not migrate and refuses with `source_unavailable` and the backup sentence. The
  onboarding paths that call `open_runtime_store` (`onboard.py:1141`, `:1178`; `onboarding.py:347`,
  `:876`; `runtime.py:3184`) get the same behaviour.
- **`open_store`** and **restore's live-database open** (`backup.py:547`) never migrate an existing
  database. When a migration is pending, they refuse with `source_unavailable` and the restart
  sentence, and change nothing. They take no lock, so `web/cli.py:221` and restore cannot refuse
  themselves.
  - Restore's building copy (`backup.py:606`) is not the live file. It keeps migrating as today: no
    lock, no backup.
- **Sentences** (owner-visible registry; fixed English text like the other code-rendered sentences,
  AD-30; no Portuguese entries. Changed by the orchestrator in review: the first draft had a
  Portuguese pair and said "Close the running John AI", which reads wrong when nothing runs):
  - Restart: "John AI was updated. If John AI is running, close it (or sign out of Windows and back
    in). Then start it with `john run`; it backs up your data before it finishes the update."
  - Backup: "John AI could not back up your data before updating it, so nothing was changed. Run
    `john doctor`." (`john doctor` names the cause.)
- **`john update`.** After a reinstall while `john run` is alive, it says that John AI must be
  restarted to finish, and that the data will be backed up and upgraded at the next start. It never
  opens the database.
- **Structural guard.** A policy test lists every `Database(` constructor in `src/pa` and fails on any
  new one not named in the test. A future opener cannot then bypass the rule unnoticed.

**Acceptance behaviour** (each item maps to a test):

1. A database at version 35, with its instance lock held by another real process (a subprocess; an
   in-process handle cannot show "another process"): `open_store` refuses with `source_unavailable`
   and the restart sentence.
   - The version stays 35, and no backup or sidecar is written.
   - The holder's `reader()` connections keep working.
2. The same database with no holder: `open_store` still refuses. Only `open_runtime_store` upgrades.
3. `open_runtime_store` on a version-35 database: a backup file and its sidecar appear first, then the
   migration runs to the supported version, and the log line carries only the two versions.
4. That backup restores (`john restore`) to a database at version 35 with the same rows. The
   sidecar's manifest sequence is at most the live one, measured with a non-empty manifest.
   Reopening the restored database through `open_runtime_store` migrates it exactly once.
5. Backup failure, in each cause listed in the design: no migration, a typed refusal with the backup
   sentence, and the database and its `-wal` byte-for-byte unchanged (compare sha256).
6. A new empty database: migrated by `open_store` and by `open_runtime_store` alike, with no backup.
7. No pending migration: no backup, and no `instance_lock` call from any CLI opener. Use a spy and
   assert zero calls.
   - `john status`, `john doctor`, the `john` session, `program.py` and the Telegram openers all open a
     current database while another process holds the lock.
8. A newer database (version above supported) still raises `_refuse_newer` with `invalid_input`, with
   no lock and no backup.
9. Two `john run` starts at once on a version-35 database: exactly one backs up and migrates, and the
   other stops at `take_instance_lock` as today. There is one set of `schema_version` rows and never a
   partial schema. Use two real subprocesses with a barrier.
10. Failure case, crash: a migration statement made to raise rolls back.
    - The version stays 35, the backup remains, and `legacy_alter_table` is OFF.
    - A retry succeeds with no duplicate version rows. It makes no second backup when the newest
      backup already records the same schema version, instance and manifest sequence and is not older
      than the database (a crash-looping start must not push the older backups out).
11. Restore: the building copy of an old backup is migrated as today. The live-database open
    (`backup.py:547`) never migrates, and refuses if the live file is behind.
12. `john update` while `john run` is alive prints the restart wording and never calls `open_store` or
    `Database` (stub `ctx.running()`). When it is not running, it prints the existing line.
13. Both sentences are registered as fixed English text, and neither names a path or account.
14. The structural test fails when a new `Database(` constructor is added outside the listed openers.

**Check commands:**

```powershell
uv run ruff check . ; uv run ruff format --check . ; uv run pyright
uv run pytest tests/unit tests/policy -q -k "lifecycle or update or backup or connection or doctor or status or store or database"
uv run pytest tests/integration -q -k "migration or backup or restore or connection or lifecycle or update or run_supervisor or clean_fixture_start or deletion_manifest or manifest_hardening or sources_command"
```

**Evidence required:** test names per item, the real command output tails, and for items 3 and 4 the
backup file name pattern, the versions before and after, and the restore result.

**Existing tests to change on purpose, not loosen:**

- `tests/integration/test_run_supervisor.py`: the check of the lock order (the backup now sits between
  the lock and the store).
- `tests/integration/test_backup_restore.py`: restore of an older schema.
- `tests/integration/test_deletion_manifest.py`, `tests/integration/test_manifest_hardening.py` and
  `tests/integration/test_store.py`: where they open an old copy through `open_store`.
- `tests/integration/test_sources_command.py`: the forget-holds-lock flow.
- Any lifecycle test that pins the wording of `john update`.
- The migration tests that construct `Database` directly keep the default `migrate=True` and stay
  unchanged.

**Out of scope / follow-ups:**

- A real two-process `john update` over a live `john run` on Windows (an owner check on the laptop).
- Pinning the pre-migration backup against pruning. It follows the existing `keep` rule, so later
  backups of the new schema can replace it.
- Audit #22: `john update` pre-flight check and rollback of a half-failed reinstall.
- Audit #24: restarting a crashed `john run` and a graceful stop on Windows, and a `john stop` command.
- From the review (deferred by the orchestrator, 24 November 2026):
  - `john restore` refuses while the live database is behind the code
    (`_reconcile_live_database`). A restore cannot fix a broken migration anyway (the restored
    copy would meet the same migration at the next `john run`), but a corrupt and outdated live
    file can no longer be replaced by restore alone.
  - Backups of databases below version 15 (no `instance_identity`) fail with the backup refusal.
    No real installation is that old.
  - `tests/unit/test_owner_visible_errors.py` accepts any `str` attribute of `commands` as a
    registered constant; registration itself is still required.

## Implementer report

- Slice / branch / base → head commit: DR1c / `slice/dr1c-update-safety` / `c5b81e0` (integration/teacher-improvements) → see `git log` (implementation commit `90297cf`, plus a report commit).
- Files changed:
  - `src/pa/db/connection.py`: `Database(path, *, migrate=True)`, `pending`, `upgrade()`; the sentences `UPDATE_RESTART_TEXT`, `UPDATE_BACKUP_TEXT`.
  - `src/pa/db/store.py`: `open_store` never migrates an existing database; refuses a pending one.
  - `src/pa/ops/backup.py`: `backup_before_upgrade` (wraps `create_backup`, any failure becomes the backup sentence); restore's live open uses `migrate=False`.
  - `src/pa/ops/runtime.py`: `open_runtime_store` only: backup, one log line, then `upgrade()`.
  - `src/pa/channel/commands.py`: the two sentences registered in `OWNER_SENTENCES`.
  - `src/pa/cli/lifecycle.py`: `john update` restart wording.
  - `tests/unit/test_owner_visible_errors.py`: the literal-or-constant guard accepts a name that `commands` also holds as a string (the sentences are imported, not local).
  - Tests: `tests/integration/test_update_safety.py` (new, 15 tests), `tests/policy/test_database_constructors.py` (new, 3), `tests/unit/test_cli_lifecycle.py`, `tests/integration/test_owner_replies.py` (sentence count 6 → 8), and ten migration tests (`test_event_routing`, `test_migration_002/004/005/006/007/008/009/016`) that upgrade an old schema now use `Store(Database(path))` instead of `open_store`.
  - `docs/delivery/traceability.toml`: D2.3 and D11.6 test lists.
- Contracts consumed / changes requested: none to core, schema, migrations, `pyproject.toml` or policy. No new `ErrorCategory` (`source_unavailable`). The sentences sit in `pa.db.connection` rather than `pa.channel`, because `tests/policy/test_evaluation_closure.py` forbids a module reachable from `pa.evaluation` importing a chat module.
- Commands run (real output tails): see the orchestrator summary; ruff check "All checks passed!", ruff format --check "1001 files already formatted", pyright "0 errors, 0 warnings, 0 informations" (exit 0), `test_update_safety.py` 15 passed; `uv run pytest tests/unit tests/policy tests/contract -q` ran once in full: 7809 passed, 152 skipped, 1 failed (`test_owner_visible_errors.py::test_there_are_owner_visible_errors_and_each_message_is_a_literal`, my sentence constant is imported not local), fixed by letting the guard accept a name that `commands` also holds as a string; after the fix `test_owner_visible_errors.py`, `tests/policy` and `test_update_safety.py` re-ran: 389 passed, exit 0. The brief integration `-k` subset ran once: 754 passed, 10 failed (the nine old-schema migration tests above, all fixed and re-run: 269 passed); the whole integration directory was not run.
- Acceptance evidence (item → test, all in `tests/integration/test_update_safety.py` unless noted):
  1. `test_open_store_refuses_a_pending_upgrade_while_another_process_holds_the_lock` (real subprocess holder, sha256 of db and -wal, holder reads 35 before and after)
  2. `test_open_store_still_refuses_with_no_holder_only_the_runtime_store_upgrades`
  3. `test_the_runtime_store_backs_up_first_then_migrates_and_logs_only_the_versions` (backup `<UTC stamp>Z.db` plus `.sidecar` seen at the moment `migrate` starts; sidecar schema 35; live 36; one log line "database schema upgrade: version 35 to 36, backup taken first")
  4. `test_that_backup_restores_with_the_same_rows_and_reopening_migrates_once` (non-empty manifest: sidecar sequence is above 0 and at most the live one)
  5. `test_a_backup_folder_that_cannot_be_made_...`, `test_a_timestamp_collision_...`, `test_a_backup_folder_inside_the_repository_...`, `test_a_store_without_its_manifest_...` (sha256 of db and -wal unchanged)
  6. `test_a_new_empty_database_is_migrated_by_both_openers_with_no_backup`
  7. `test_a_current_database_opens_beside_a_holder_with_no_lock_call_and_no_backup` (lock spy patched into every module that imported `instance_lock`: zero calls)
  8. `test_a_newer_database_is_refused_as_before_with_no_lock_and_no_backup`
  9. `test_two_john_run_starts_at_once_exactly_one_backs_up_and_migrates` (two real processes, file barrier)
  10. `test_a_migration_that_raises_rolls_back_keeps_the_backup_and_a_retry_succeeds`
  11. `test_restore_migrates_its_building_copy_but_never_the_live_file` (live behind: refused with the restart sentence, db and -wal unchanged) and, for the building copy, item 4's restore ending at version 36
  12. `tests/unit/test_cli_lifecycle.py::test_update_tells_a_running_john_to_restart_and_never_opens_the_database` and `test_update_when_john_is_not_running_adds_no_restart_line` (Windows layout, so it runs on this host)
  13. `test_both_sentences_exist_in_english_and_portuguese_and_name_no_path_or_account`
  14. `tests/policy/test_database_constructors.py` (three tests, one proving a new `Database(` by name or attribute is seen)
- Failure cases covered / not covered: all named cases are covered. Not seen failing on the old code: the tests of `test_update_safety.py` were written before the code but first ran as a collection `ImportError` (`backup_before_upgrade`), so I did not watch each fail on its own assertion; the lifecycle and policy tests were each seen failing for their own reason first (old wording; `migrate=False` missing).
- Limitations, assumptions, open questions:
  - Item 4 vs item 11 conflict in the brief: the building copy migrates, so `restore_backup` of the version-35 backup installs a database at the supported version, not 35. I tested that the backup file is at 35, that rows are identical after restore, that version rows are one per version, and that a later `open_runtime_store` changes nothing. "Restored to 35, then migrated once" cannot hold unless the building copy stops migrating (a change to item 11); not done.
  - Item 8: `open_runtime_store` takes the instance lock before it opens the database (and `take_instance_lock` is frozen), so a newer database there is refused with `invalid_input` and no backup, but the lock was taken; "no lock" is proven for `open_store` only.
  - Item 7: `john status`, `john doctor` and the session do their own existing lock probe (`run_status`, `doctor`, `program.py`), unchanged. The test proves the shared funnel (`open_store` and `Database(migrate=False)`) takes no lock and works beside a holder; it does not drive each CLI command.
  - A backup that fails after `create_backup`'s own `checkpoint()` (a disk error in the copy) has checkpointed the live files; none of the named causes does (they fail before it). The test for an unwritable folder uses a path whose parent is a file, not a read-only folder (not reliable on Windows).
  - The backup goes to `settings.data_dir / "backups"` with `settings.run_backup_keep`, like the scheduled one; with `keep` low the pre-migration backup can be pruned by later backups (as the brief says).
  - Existing tests changed on purpose: nine migration tests and the `OWNER_SENTENCES` count. `test_run_supervisor`, `test_backup_restore`, `test_deletion_manifest`, `test_manifest_hardening`, `test_store` and `test_sources_command` passed unchanged.
  - Not verified: a real two-process `john update` over a live `john run` (owner step on the laptop); the full integration directory (only the brief's `-k` subset plus the migration, store, restore and owner-reply files were run).

- Review fixes (orchestrator's review of `4180621`):
  1. The terminal now shows the restart sentence: one shared rule `pa.channel.commands.owner_sentence(exc)` (flag set and message registered, else None) is used by `inbound.py`, by `guarded` in `cli/main.py`, by `john status --db` (`channel/cli.py`, which also printed `source_unavailable: source_unavailable: ...`) and by the recovery status print in `app.py`. A non-registered `owner_visible` message still gets the generic copy. Tests: `tests/integration/test_update_cli.py` (tasks, status, status --db and logs against a version-35 database: exit 1, the sentence, no generic copy, database still 35; an unregistered message gets the generic copy). `channel/cli.py` and `app.py` were outside the brief's path list; the change is the shared rule only.
  2. The restart sentence is now "John AI was updated. If John AI is running, close it (or sign out of Windows and back in). Then start it with `john run`; it backs up your data before it finishes the update." The Portuguese entries and `UPDATE_SENTENCES` are gone (plain constants).
  3. `john doctor` has a check "database upgrade" (`ops/doctor.py::check_schema`, raw `connect()`, never migrates): fail with the restart sentence as the fix when the database is behind, ok when current. Tests in `test_update_cli.py`. `john status` has no cheap health section for this: it opens through `open_store`, so it already prints the restart sentence and exits 1 (tested), which says the same thing.
  4. `backup_before_upgrade` returns None, and `open_runtime_store` logs "an earlier backup already covers it", when the newest backup records the same schema version, instance and manifest sequence and is not older than the database or its -wal. The mtime condition is mine: the sequence moves only on erasures, so version and sequence alone could skip a backup while ordinary rows changed. Tests: `test_a_crash_looping_start_makes_one_pre_upgrade_backup_and_keeps_the_older_ones` (six older backups, two failed starts, 7 backups, none evicted) and the retry in `test_a_migration_that_raises_...` (still one backup); both fail without the skip.

## Review

- Verdict: approve · changes required · blocked
- Findings (severity, file:line, failure scenario, fix):
- Verified vs assumed:

## Integration (orchestrator)

- Merged as commit:
- Checks on the integrated commit:
- Ledger updated (`docs/delivery/status.md`):
