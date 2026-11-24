# Slice DR1c — no schema upgrade under a running John AI, and a backup before every upgrade

## Brief

| Field | Value |
|---|---|
| Package / tasks | Fixes to D2.3 (single writer, migrations) and D11.6 (`john update`), with the D11 backup and restore drill. Finding F8 of [deep-review-2026-11-18.md](../delivery/deep-review-2026-11-18.md); audit item #3 and the "migrations run with no backup first" part of #30 in [audit-2026-11-09.md](../delivery/audit-2026-11-09.md) |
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
- **Sentences** (owner-visible registry):
  - Restart:
    - EN: "John AI was updated and needs one restart to finish. Close the running John AI (or sign out
      of Windows and back in), then start it with `john run`. Your data is backed up first."
    - PT: "O John AI foi atualizado e precisa de ser reiniciado uma vez para terminar. Fecha o John AI
      que está a correr (ou termina a sessão do Windows e volta a entrar) e inicia-o com `john run`.
      Os teus dados são guardados primeiro."
  - Backup:
    - EN: "John AI could not back up your data before updating it, so nothing was changed. Run
      `john doctor`."
    - PT: "O John AI não conseguiu fazer cópia de segurança dos teus dados antes de os atualizar, por
      isso nada foi alterado. Corre `john doctor`."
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
    - A retry succeeds and makes a second backup, with no duplicate version rows.
11. Restore: the building copy of an old backup is migrated as today. The live-database open
    (`backup.py:547`) never migrates, and refuses if the live file is behind.
12. `john update` while `john run` is alive prints the restart wording and never calls `open_store` or
    `Database` (stub `ctx.running()`). When it is not running, it prints the existing line.
13. Both sentences exist in EN and PT in the registry, and neither names a path or account.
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
