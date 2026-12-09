# Desktop app (Tauri) — design

Status: approved by Rodrigo, 2026-12-07. Time box: about 40 minutes, minimum viable version.

## Intent

Rodrigo wants John AI on his Windows PC as a real app for the demo: one click on an icon starts
John if it is stopped and opens the app signed in, with no command line. It is for him, not a
public installer.

## Goals

- One Windows `.exe` with John's icon. Launch shows "Starting John…", starts John when it is not
  running, waits until the app server answers, then shows the app signed in.
- A tray icon with **Open John** and **Quit**.
- Connected to the harness the way the other interfaces are: it signs in through `john app`
  (the same one-time login code, the same `app` session interface), starts John through the same
  `john service` task or `john run`, and never reads John's data folder, database or secrets.

## Non-goals

Code signing, an MSI/NSIS installer, auto-update, Stop John in the tray, macOS/Linux, a second
copy of the web app (the window shows John's own app from `http://127.0.0.1:8765`).

## Anti-goals

- The window must never navigate anywhere but `http://127.0.0.1:<app_port>`.
- No shell strings, no command or URL from anything but code constants and `john`'s own JSON.
- The sign-in code is never logged or written to disk by the desktop app.

## Approaches considered

1. Edge installed app plus an offline page and a `john-ai:` link: least code, but starting John
   goes through a protocol workaround and an Edge prompt.
2. `john desktop` Python launcher plus a Start-menu shortcut: least risk, but the window is
   Edge's.
3. pywebview: native window from Python, but adds `pythonnet` to the lockfile.
4. **Tauri 2 (chosen)**: a real `.exe` with WebView2 and a tray; the launcher logic lives in Rust.
5. Electron: same as Tauri at 150 MB+. Dropped.

Rodrigo picked Tauri for a truly native app.

## Design

### Python side (`src/pa/app.py`, `src/pa/cli/parser.py`)

- `john app --json`: implies `--no-open`; prints one JSON document
  `{"schema": 1, "url": "http://127.0.0.1:8765/#login=…", "expires_in_seconds": 120}` on success,
  or `{"schema": 1, "error": "not_running" | "app_off" | "write_failed"}` with exit 1. The text
  messages stay as they are without `--json`.
- Tests in the existing `john app` test module: success shape, each error, `--json` never opens a
  window.

### Desktop app (`desktop-app/`, Tauri 2)

- `src-tauri/` Rust crate; `ui/index.html` is a static "Starting John…" page with a status line.
- Finding `john`: `PA_JOHN_EXE` if set, else `john.exe` on `PATH`, else the error page says how to
  set it. The path is resolved once and run as a program with an argument list.
- Start-up sequence (Rust, testable pure parts split out):
  1. TCP connect to `127.0.0.1:<port>` (port from `PA_APP_PORT`, default 8765).
  2. If refused: run `schtasks.exe /Run /TN "John AI"` (from the Windows system folder); if that
     fails (task not installed), spawn `john run` detached with `CREATE_NO_WINDOW`.
  3. Poll every 500 ms up to 60 s; show progress; on time-out show a fixed error with the fix.
  4. Run `john app --json`; accept the URL only if it parses and starts with
     `http://127.0.0.1:<port>/#login=`; navigate the main window there.
- Navigation guard: an `on_navigation` handler allows only `http://127.0.0.1:<port>` (and the
  bundled start page); anything else is refused.
- Tray: Open John (show and focus the window), Quit (exit the app; John keeps running).
- Closing the window hides it to the tray.
- Icons generated from `src/pa/appserver/static/hyaline/logos/icon-512.png`.

### Docs

`docs/setup.md` gets "Desktop app (optional)": build, where the `.exe` lands, `PA_JOHN_EXE`,
`john service install` for start-up, the SmartScreen warning. `THIRD_PARTY_NOTICES.md` gets rows
for Tauri and its direct crates/npm packages. `desktop-app/README.md` holds build steps.

## Left to the builder

Exact crate versions (current Tauri 2 stable), the progress page's styling (plain, John's colours),
how the pure checks are split for unit tests.
