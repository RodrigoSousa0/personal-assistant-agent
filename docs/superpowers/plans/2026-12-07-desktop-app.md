# Desktop app (Tauri) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** a Windows `.exe` that starts John when stopped and opens the John AI app signed in.

**Architecture:** `john app --json` hands out the one-time sign-in link as JSON. A Tauri 2 app
(`desktop-app/`) checks the app port, starts John (service task, else `john run`), waits, asks
`john app --json` for the link, and points its WebView2 window at it. The window shows John's own
web app, so the app redesign shows up with no change here.

**Tech Stack:** Python 3.12 (argparse, existing `run_app_command`), Tauri 2 (Rust, WebView2),
`@tauri-apps/cli` from npm.

**Spec:** `docs/superpowers/specs/2026-12-07-desktop-app-design.md`

## Global Constraints

- Window navigation only to `http://127.0.0.1:<port>` (default 8765, `PA_APP_PORT`) and the bundled start page.
- No shell strings: every process is a program path plus an argument list.
- The login code is never logged, printed by the desktop app or written to disk.
- No change to `uv.lock`, `app/`, core types, schema or action policy.
- Commits `DESKTOP: <imperative>`, no AI attribution, never `--no-verify`, no push.
- Fixtures synthetic.

## Review Focus

1. `john` not found (no `PA_JOHN_EXE`, not on `PATH`): start page shows a fixed fix, no crash.
2. `john app --json` prints extra lines or a URL for another host/port: refused, error page.
3. John never answers within 60 s: fixed time-out message, tray still works.
4. The service task is missing: falls back to `john run` without a console window.
5. A link in John's app pointing elsewhere: blocked (not opened in the window).

---

### Task 1: `john app --json`

**Files:** Modify `src/pa/app.py` (`run_app_command`), `src/pa/app.py` parser block for `app`
(~line 413), the existing `john app` test module (find with `grep -rn run_app_command tests`).

**Produces:** stdout one line of JSON. Success (exit 0):
`{"schema": 1, "url": "http://127.0.0.1:8765/#login=<code>", "expires_in_seconds": 120}`.
Failure (exit 1): `{"schema": 1, "error": "app_off" | "not_running" | "write_failed"}`.
`--json` never calls `open_window`.

- [ ] Tests: `test_app_json_prints_the_link_and_never_opens_a_window`,
  `test_app_json_reports_not_running`, `test_app_json_reports_app_off`,
  `test_app_json_reports_write_failed` (each asserts `json.loads(out)` equals the shape above and the exit code).
- [ ] Run them, see them fail; implement; run them and the module, pass; ruff, pyright clean; commit.

### Task 2: Tauri shell

**Files:** Create `desktop-app/` (`package.json`, `src-tauri/{Cargo.toml,tauri.conf.json,build.rs,src/main.rs,src/launch.rs,capabilities/default.json,icons/}`, `ui/index.html`, `README.md`, `.gitignore`).

**Consumes:** Task 1's JSON contract.

**Pure functions in `launch.rs`, unit-tested with `cargo test`:**
- `fn login_url(json: &str, port: u16) -> Result<String, LaunchError>`: accepts only `schema == 1`, a `url` starting with `http://127.0.0.1:{port}/#login=`; an `error` field maps to `LaunchError::NotRunning | AppOff | WriteFailed`; anything else `LaunchError::BadReply`.
- `fn allowed_navigation(url: &str, port: u16) -> bool`: true only for scheme `http`, host `127.0.0.1`, that port, or the bundled `tauri://localhost` / `http://tauri.localhost` start page.
- `fn find_john(env_exe: Option<String>, path_var: Option<String>) -> Option<PathBuf>`.
- Tests cover Review Focus 1, 2, 5 (another port, `localhost`, `https`, `127.0.0.1.evil`, extra text before JSON).

**Runtime (main.rs):** start page → TCP check → `schtasks.exe /Run /TN "John AI"` (system folder), else spawn `john run` with `CREATE_NO_WINDOW | DETACHED_PROCESS` → poll 500 ms up to 60 s, status text via `eval` on the start page → `john app --json` (no console window) → `login_url` → navigate. `on_navigation` uses `allowed_navigation`. Tray: Open John, Quit. Close hides to tray. Icons via `npx tauri icon` from `src/pa/appserver/static/hyaline/logos/icon-512.png`.

- [ ] Write `launch.rs` tests, see them fail, implement, `cargo test` passes.
- [ ] Wire `main.rs`; `npx tauri build --no-bundle` (or `--bundles nsis` only if fast) succeeds; `cargo clippy` clean of errors.
- [ ] Commit.

### Task 3: Docs and notices (integration owner)

**Files:** `docs/setup.md` ("Desktop app (optional)"), `THIRD_PARTY_NOTICES.md` (Tauri, serde_json and any direct crate/npm package, with licences), `desktop-app/README.md` reviewed.

- [ ] Write, check links, commit.
