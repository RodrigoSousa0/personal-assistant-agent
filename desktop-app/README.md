# John desktop app (Windows)

A small Tauri 2 window for John. It starts John if needed, asks John for a one-use login link
(`john app --json`) and opens John's web app in its own window. It only shows
`http://127.0.0.1:<port>` and its own start page; every other link is blocked. Closing the window
hides it to the tray; **Quit** in the tray closes the window app, and John keeps running.

## Build

Needs Rust (stable, MSVC), Node 20+ and the WebView2 runtime (part of Windows 11).

```powershell
cd desktop-app
npm ci
npx tauri build --no-bundle
```

The app lands in `desktop-app\src-tauri\target\release\john-desktop.exe`. Run `cargo test` in
`desktop-app\src-tauri` for the start-up logic tests.

## Run

- The app finds John through `PA_JOHN_EXE` (full path to `john.exe`) or the first `john.exe` on
  `PATH`.
- If John is not listening, the app runs the scheduled task `John AI` (install it once with
  `john service install`). Without the task it starts `john run` in the background, with no
  console window.
- The port is `PA_APP_PORT` (default 8765), the same setting John uses.
- If John does not start within 60 seconds, the window says so; run `john run` in a terminal to
  see why.

## SmartScreen

The exe is not code-signed. On first start Windows SmartScreen may show "Windows protected your
PC"; choose **More info**, then **Run anyway**, only for an exe you built yourself.
