# Clean install on a fresh cloud machine (2026-12-08)

A clean install of `main` at `ffc7ee6` on a fresh Linux cloud container, separate from the Windows
development machine. Fixtures only: no real account, WhatsApp, Telegram or live provider API was
touched. Every exit code below was read from the command itself, never from a piped tail.

## Machine

Linux 6.18 x86_64, 4 CPUs, 15 GiB RAM. uv 0.11.32 with project Python 3.12.3 (its SQLite is
3.45.1), Node v22.23.5, npm 10.9.9, Rust/cargo 1.97.0, OpenJDK 21.0.13. No Android SDK, no Ollama,
no GPU.

## Results

| Step | Command | Exit | Result |
|---|---|---|---|
| Python install | `uv sync --locked` | 0 | |
| Lint | `uv run ruff check .` | 0 | All checks passed |
| Format | `uv run ruff format --check .` | 0 | 1378 files already formatted |
| Types | `uv run pyright` | 0 | 0 errors, 0 warnings |
| Tests | `uv run pytest -q -p no:cacheprovider` | 1 | 10 failed, 17249 passed, 148 skipped, 5049 deselected, 6 warnings in 3726 s (62 min); see "pytest failures" |
| Web app | `npm ci` (app/) | 1 | lockfile out of sync (bug 1) |
| Web app | `npm install` (workaround) | 0 | **rewrites** `package-lock.json` on npm 10.9.9 (adds the 3 missing entries) |
| Web app | `npm run typecheck` | 0 | |
| Web app | `npm test` | 0 | 46 files, 609 tests passed |
| Web app | `npm run check-build` with the lock `npm install` wrote | 1 | "committed app build is stale" (the lock is part of the source hash) |
| Web app | `npm run check-build` with the committed lock | 0 | current (153 source files, 21 built files) |
| Android | `npm ci` (android-app/) | 0 | `npm audit`: 1 high, `tar` 7.5.24 via `@capacitor/cli` (build tool only) |
| Android | `npm test` | 0 | `john.test.js: all checks passed` |
| Android | `npm run sync` on Node 22 | 1 | "The Capacitor CLI requires NodeJS >=24.0.0" (README says Node 24) |
| Android | `npm run sync` on Node 24.23.0 (`npx -p node@24`) | 0 | 4 Capacitor plugins synced |
| Android | `./gradlew assembleDebug` | not run | no Android SDK on the machine (installing one was not done) |
| Desktop | `cargo test --locked` (src-tauri), stock image | 101 | `gdk-3.0` missing: Tauri needs the GTK/WebKit dev libraries on Linux |
| Desktop | same, after `apt-get install libwebkit2gtk-4.1-dev libgtk-3-dev libayatana-appindicator3-dev librsvg2-dev libsoup-3.0-dev` | 0 | 13 passed |
| Desktop | `npx tauri build` | not run | Windows-only target |

## CLI on Linux, demo mode

`PA_DATA_DIR` was a new folder, `.env` held `PA_MODE=fixture` and `PA_RUN_OWNER=tester`.

| Command | Exit | What it said |
|---|---|---|
| `john onboard --non-interactive` | 1 | Settings and Checks done; "Your data: no database for this owner yet"; Telegram "secret store is unavailable" |
| `john onboard instance` | 1 | **Stopped at Your data: the secret store is unavailable** (Windows Credential Manager only) (bug 3) |
| `john doctor` | 1 | Secret store "not needed in demo mode", Disk encryption "not needed in demo mode"; the one failure is Ollama not running; warns SQLite 3.45.1 lacks the WAL-reset fix |
| `john status`, `tasks`, `tools`, `skills`, `memory` (no instance) | 1 | "John AI isn't set up yet. Run john onboard" |
| `john sources` | 1 | raw `no WhatsApp bridge log; run john whatsapp pair first` (bug 4) |
| `john app --json` (no run) | 1 | `{"error": "not_running", "schema": 1}` |

Linux has no approved secret backend by design, so the rest was run with a **test shim** outside
the repository that replaces only `open_windows_secret_store`'s backend with a file-backed fake
(`pa.ops.secrets._platform` and `_new_winvault_backend` patched). Everything else is the real code.

| Command | Exit | What it said |
|---|---|---|
| `john onboard instance` | 0 | Created the database for tester |
| `john onboard --non-interactive` | 1 | 1 required step left (Telegram), as designed |
| `john run` (background) | runs | "Telegram is off; the app and the terminal still answer" |
| `john status` | 0 | running, Ollama not reachable, 0 tasks, evidence rows |
| `john app --json` | 0 | one-use login URL, `expires_in_seconds: 120` |
| `john tasks` / `tools` / `skills` / `memory` / `sites` / `workflows` / `mcp` / `logs` / `inbox` | 0 | sensible empty states |
| `john fixture run` / `g1` / `g2` / `d4` / `d5` | 0 | G1, G2, D4, D5 JSON flags all true |
| `john fixture run --cancel` | 2 | `--cancel requires --triage` (argparse) |

Task commands, on a database made by `john fixture g2 --db g2.db` (owner `owner_fixture`), task
`#c56665`:

| Command | Exit | Result |
|---|---|---|
| `why`, `plan` | 0 | evidence trail (12 entries), plan 0/2 |
| `snooze #c56665 tomorrow`, `snooze ... "2026-12-10 09:00"` | 0 | reminder moved |
| `due #c56665 2026-12-20`, `rename ...` | 0 | changed |
| `step ... 1 done`, `step ... add <text>`, `step ... 3 skip` | 0 | changed |
| `step ... 9 done` | 0 | "no step with that number. Nothing changed." (exit 0 for a refusal) |
| `remind ... "in 2 hours"`, `remind ... "2026-12-11 18:00"` | 0 | set |
| `wait`, `resume #c56665` | 0 | waiting, then back on the list |
| `task export #c56665 --out <existing folder>` | 1 | "that file already exists" (bug 6) |
| `task export #c56665 --out <file>.html` | 0 | self-contained page with a CSP |
| `done #c56665` | 0 | done; `tasks` then "No open tasks." |
| `done #ffffff` / `resume #zzz` | 1 | "No task with that ID" / "Type at least 6 characters" |
| `correct <text>` | 1 | "A correction is recorded through your Telegram channel, which is not set up yet" |
| `why #c56665 --owner someone_else` | 0 | "No task with that ID. Send /tasks to see yours." |

**Model-backed chat (no Ollama).** Without `john run`, a question typed in `john` gets at once:
"I cannot reach the language model right now. Please try again." With `john run` up, the
question goes to the run through the app API; the run keeps it until the model answers (by
design, `_ask_step`: "never a fixed line"). The terminal showed nothing after the question for
5 minutes (the wait cap is 12 minutes), `/quit` was not read meanwhile, and `john status` did
not mention a waiting question (bug 5).

## Personal mode, data folder not created yet

`PA_MODE=personal`, `PA_DATA_DIR` pointing at a folder that does not exist.

`john onboard --non-interactive` exits 1 at Checks; `john onboard doctor` exits 1:

- Secret store: not verified (no approved backend on Linux, by design).
- "Disk encryption" row: `sqlite_engine: SQLite 3.45.1 lacks WAL-reset fix; volume_encryption: not
  verified (only implemented on Windows); directory_access: not verified (FileNotFoundError)`.
- The Data folder row shows `+` with the missing path.

So the Windows blocker **does reproduce on Linux**: `PosixAccessProbe.problems_for` calls
`directory.stat()` on the missing folder and `StorageGuard` turns the `FileNotFoundError` into a
failed `directory_access` check, while `ensure_private_directory` runs only inside `run_setup`
(`src/pa/ops/onboarding.py:340`), after the doctor section. On Linux it is masked by the
secret-store and encryption refusals, which come first. After `ensure_private_directory` the same
probe returns no problems.

## pytest failures

The 10 failures fall into three groups. Each was rerun on its own; the backup group was also rerun
on a uv-managed CPython 3.12.13 whose SQLite is 3.53.1, the Windows build.

- **Fails on `main` on any SQLite (4 tests): real.**
  - `tests/unit/test_lock_requirements.py::test_the_lock_file_is_what_uv_exports_from_uv_lock_today`:
    `requirements/john.lock.txt` lacks `zeroconf` and `ifaddr` (bug 0 below).
  - `tests/policy/test_appserver_boundaries.py::test_the_package_imports_no_model_provider_shell_browser_or_secret_code`
    (`discovery.py` imports `socket`) and `::test_starlette_and_uvicorn_are_direct_dependencies_and_none_was_added`
    (`zeroconf` is a new direct dependency). Both come from `d3b4e5b` (mDNS announcement), which
    did not update the appserver boundary policy. Whether to allow it in the policy is a policy
    decision, so it is not changed here.
  - `tests/integration/test_onboarding.py::test_every_pa_variable_the_guide_names_is_read_from_the_environment_and_dotenv`:
    `docs/setup.md` (desktop app section, `1fa71a2`) names `PA_JOHN_EXE`, which the desktop app
    reads but `Settings` does not. The guide or the test's exception list needs a decision.
- **Pass on SQLite 3.53.1, fail on 3.45.1 (5 tests): environmental.**
  `test_backup_restore.py::test_restore_with_a_manifest_older_than_the_backup_is_refused`,
  `::test_verify_warns_when_the_manifest_key_was_replaced_or_the_manifest_is_behind`,
  `test_update_safety.py::test_the_runtime_store_backs_up_first_then_migrates_and_logs_only_the_versions`,
  `::test_that_backup_restores_with_the_same_rows_and_reopening_migrates_once`,
  `::test_restore_migrates_its_building_copy_but_never_the_live_file`. After an event body is
  erased, `PRAGMA integrity_check` on the backup returns `malformed inverted index for FTS5 table
  main.evidence_fts`, so the verifier refuses the backup. `john doctor` already warns that 3.45.1
  is for synthetic data only. Still, the suite has no skip for that engine, unlike its other
  engine-dependent tests.
- **Timing under load (1 test).** `test_setup_routes.py::test_the_supervisor_drain_waits_for_a_running_setup_job`
  failed in the full run (an event never set) and passes alone.

On SQLite 3.53.1, before the installer-lock fix, the six affected files gave 4 failed, 248
passed: the lock test and the three policy and guide tests. After the fix,
`test_lock_requirements.py` and `test_install_scripts.py` give 25 passed, 3 skipped, so three
known failures remain on the branch.

## Bugs confirmed

0. **An installer-built John AI cannot start `john run`.** `d3b4e5b` added `zeroconf` to
   `pyproject.toml` and `uv.lock` but did not re-export `requirements/john.lock.txt`, the
   hash-checked list `scripts/install.ps1` and `install.sh` install from. `pa.appserver.server`
   imports `pa.appserver.discovery` at module level, so `john run` in such an environment stops with
   `ModuleNotFoundError: No module named 'zeroconf'`. Reproduced by installing
   `requirements/john.lock.txt` with `--require-hashes` plus the project with `--no-deps`. The
   Windows check used the uv development environment, which has `zeroconf`, so it did not see this.
   Fixed on `slice/ad36-clean-install-fixes` by re-running the export command in the file's header;
   the same installer-style environment then starts `john run`.
1. **`app/package-lock.json` makes `npm ci` fail** on npm 10.9.9/Node 22 and npm 11.6.2 (so not an
   npm 11 quirk): `@rolldown/binding-wasm32-wasi` needs `@emnapi/core` and `@emnapi/runtime`
   2.0.0-beta.2 (and through them `@emnapi/wasi-threads` 2.2.0), none of which has a lock entry.
   Fixed on `slice/ad36-clean-install-fixes` (lock from `npm install --package-lock-only`, then
   `npm run build`; `npm ci` passes on npm 10 and 11.6.2, typecheck, 609 vitest, check-build and
   `tests/unit/test_app_build.py` pass; the built files are byte-identical, only
   `build_info.py`'s source hash changes).
2. **`npm install` as a workaround is not neutral on npm 10**: it writes the missing entries, and
   since the lock is in the build's source hash, `npm run check-build` then reports a stale build.
3. **Personal fresh install: the doctor gate fails on a missing data folder** (Windows and Linux),
   because the folder is created only after the gate. The Data folder row says `+` meanwhile, and
   the failure is filed under "Disk encryption".
4. **`john sources` exits 1 with a raw message** when WhatsApp is not paired, also in demo mode.
5. **A terminal question while `john run` is up and the model is down is silent** for up to
   12 minutes: no activity line, `/quit` not read, no "waiting for the model" in `john status`.
   `docs/setup.md` section 7.1 still says the terminal answers "John AI is running, so ask on
   Telegram, or stop `john run`", which the code no longer does.
6. **`john task export --out <folder>`** says "that file already exists" for an existing folder.
7. **Demo mode on Linux cannot create an instance**: `john doctor` says the secret store is "not
   needed in demo mode", but `john onboard instance` stops on it (the deletion-manifest key lives
   in the keyring). Linux is not a target platform, but the two screens contradict each other and
   send the user in a loop (`-> john onboard doctor`, which passes).
8. Smaller ones: `john skills` shows `web-search · on` and "2 on" while `john tools` lists it under
   Off (no Tavily key) and `docs/setup.md` promises a "(not set up)" label (only `john onboard`'s
   skills step has it); `skills`, `why`, `due`, `step`, `remind` print emoji and ✓ with
   `NO_COLOR`, ASCII-only detection or `--ascii`; `john skills --ascii` is refused while
   `john tasks --ascii` is accepted; `why` for an unknown task exits 0 and says "Send /tasks" in
   the shell where `done` exits 1 and says `john tasks`; `step <task> 9 done` exits 0 for a
   refusal; `john tasks --help` says "john ai" in lower case; the `integrated-verify` skill still
   uses `uv run pa doctor` and says the suite takes about five minutes.

9. **`main` is red**: the lock test, the two appserver boundary tests and the guide-variable test
   above fail on every platform.

Not reproduced here (needs the local model): the chat reply that called a task `T1`.

## Fixes on `slice/ad36-clean-install-fixes`

Each bug above, what changed, and its test. Commits are `AD36: ...` on the branch.

| Bug | Fix | Evidence |
|---|---|---|
| 0 installer lock | `requirements/john.lock.txt` re-exported with the command in its header | installer-style venv (`--require-hashes`) starts `john run`; `test_lock_requirements.py` |
| 1, 2 npm lock | `app/package-lock.json` regenerated; `build_info.py` source hash | `npm ci` 0, typecheck 0, 609 vitest, `check-build` 0 |
| 3 missing data folder | the access check judges the nearest existing parent (icacls on Windows, permissions on POSIX); a check creates nothing; a storage failure names the check that failed, and the row reads "Storage" | 6 tests in `test_storage_guard.py`, `test_doctor.py`, CLI snapshots |
| 4 `john sources` | without a paired WhatsApp, bare `john sources` shows the overview (exit 0) | `test_cli_presentation_fixes.py` |
| 5 silent wait | after 10 s with the turn still `waiting`, the client calls `SLOW` once: the spinner says "waiting for the model", a still terminal or screen reader prints one line (Ctrl+C, `john status`); `docs/setup.md` 7.1 rewritten | `test_terminal_harness.py`, `test_cli_keyboard_session.py` |
| 6 export to a folder | `--out <folder>` writes the default file name inside it | `test_task_export.py` |
| 7 demo secret store | fixture-mode doctor row off Windows says creating an instance needs the Windows Credential Manager | `test_doctor.py` |
| 8 smaller ones | `skills` shows `on, but not set up` for a built-in skill whose tool lacks its key, in the terminal and in Telegram alike; task-edit replies drop the chat emoji; ASCII consoles get `+ x - -> ...` for `✓ ✗ · → …`; every verb accepts the look flags after it; help keeps "John AI"; a task edit that did not fit the task (typed `CommandResult.refused`) exits 1, while an edit that is already true ("already waiting") stays 0; the skill text says `john doctor` and about an hour | `test_cli_presentation_fixes.py`, `test_skill_listing_order.py`, `test_cli_screens.py`, `test_command_parity.py` |
| 9 red main | boundary tests name the mDNS module's two socket calls and the zeroconf file; the guide test knows the desktop app reads `PA_JOHN_EXE` | policy and onboarding tests |
| `T1` in a chat reply | code writes each task alias this turn issued as the task's handle (`#859af5`); exact issued aliases only, no regex, no other word read | `test_chat_task_handles.py`, 676 chat tests |
| old SQLite backups, racy drain | the five erasure-backup tests skip on an engine without the supported fixes (reason given); the drain test gets a 5 s grace instead of the suite's 0.3 s, which equalled its job | both pass on 3.53.1; skipped on 3.45.1 |

### Verification of the branch

| Check | Exit | Result |
|---|---|---|
| `ruff check .`, `ruff format --check .`, `pyright` | 0, 0, 0 | clean; 0 errors |
| `pytest -q -p no:cacheprovider`, SQLite 3.53.1 (uv Python 3.12.13) | 0 | 17278 passed, 149 skipped, 5049 deselected in 3626 s |
| same, SQLite 3.45.1 (system Python 3.12.3) | 0 | 17273 passed, 154 skipped (the five backup tests), 5049 deselected in 3865 s |
| web app `npm ci`, typecheck, `npm test`, `check-build` | 0 | 46 files, 609 tests; build current |
| Android `npm ci`, `npm test` | 0 | all checks passed |
| desktop `cargo test` | 0 | 13 passed |
| CLI demo walk-through (doctor, status, tasks, why, tools, skills, memory, sources, step, export, `--ascii`) | as expected | doctor 1 only for "Ollama is not running"; unknown IDs and non-fitting edits exit 1 |

Not done here: the local-model suite (no GPU or Ollama), `gradlew assembleDebug` (no Android SDK),
`tauri build` (Windows target), and anything with a real account.
