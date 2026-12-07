#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod launch;

use std::ffi::OsString;
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use launch::{allowed_navigation, find_john, john_command, login_url, port_from_env, LaunchError};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const DETACHED_PROCESS: u32 = 0x0000_0008;

// Fixed status texts: the start page never shows text that came from a process.
const MSG_STARTING: &str = "Starting John. This can take up to a minute.";
const MSG_OPENING: &str = "John is running. Opening the app.";
const MSG_NOT_FOUND: &str =
    "Set PA_JOHN_EXE to the full path of john.exe or john.cmd, or put john on PATH.";
const MSG_TIMEOUT: &str = "John did not start. Run `john run` in a terminal to see why.";
const MSG_SPAWN_FAILED: &str = "Could not start John. Run `john run` in a terminal to see why.";
const MSG_APP_OFF: &str = "John's web app is switched off. Turn it on in John's settings.";
const MSG_NOT_RUNNING: &str =
    "John stopped before the app opened. Run `john run` in a terminal to see why.";
const MSG_WRITE_FAILED: &str =
    "John could not create a login code. Close this window and try again.";
const MSG_BAD_REPLY: &str =
    "John gave an unexpected reply. Update John and this app to matching versions.";

fn hidden(cmd: &mut Command, flags: u32) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(flags);
    }
    #[cfg(not(windows))]
    let _ = flags;
    cmd
}

fn listening(port: u16) -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(500)).is_ok()
}

fn set_status(window: &WebviewWindow, msg: &'static str) {
    // `msg` is one of the constants above; JSON-encoding makes it a safe JS string literal.
    let js = format!(
        "document.getElementById('status').textContent = {};",
        serde_json::to_string(msg).unwrap_or_default()
    );
    let _ = window.eval(js);
}

fn system_root() -> PathBuf {
    std::env::var_os("SystemRoot").map_or_else(|| PathBuf::from(r"C:\Windows"), PathBuf::from)
}

type ProgramArgs = (PathBuf, Vec<OsString>);

fn run_service_task() -> bool {
    let root = system_root();
    hidden(
        Command::new(root.join("System32").join("schtasks.exe"))
            .args(["/Run", "/TN", "John AI"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null()),
        CREATE_NO_WINDOW,
    )
    .status()
    .is_ok_and(|s| s.success())
}

fn spawn_john((program, args): &ProgramArgs) -> bool {
    hidden(
        Command::new(program)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null()),
        CREATE_NO_WINDOW | DETACHED_PROCESS,
    )
    .spawn()
    .is_ok()
}

fn ask_login_url((program, args): &ProgramArgs, port: u16) -> Result<String, LaunchError> {
    let out = hidden(
        Command::new(program)
            .args(args)
            .stdin(Stdio::null())
            .stderr(Stdio::null()),
        CREATE_NO_WINDOW,
    )
    .output()
    .map_err(|_| LaunchError::BadReply)?;
    login_url(&String::from_utf8_lossy(&out.stdout), port)
}

/// Runs off the UI thread: make sure John listens, then open the window on a fresh login link.
fn start(window: WebviewWindow, port: u16) {
    let root = system_root();
    let commands =
        find_john(std::env::var_os("PA_JOHN_EXE"), std::env::var_os("PATH")).and_then(|john| {
            Some((
                john_command(&john, &["run"], &root)?,
                john_command(&john, &["app", "--json"], &root)?,
            ))
        });
    let Some((run_cmd, app_cmd)) = commands else {
        return set_status(&window, MSG_NOT_FOUND);
    };
    if !listening(port) {
        set_status(&window, MSG_STARTING);
        if !run_service_task() && !spawn_john(&run_cmd) {
            return set_status(&window, MSG_SPAWN_FAILED);
        }
        let deadline = Instant::now() + Duration::from_secs(60);
        loop {
            std::thread::sleep(Duration::from_millis(500));
            if listening(port) {
                break;
            }
            if Instant::now() >= deadline {
                return set_status(&window, MSG_TIMEOUT);
            }
        }
    }
    set_status(&window, MSG_OPENING);
    // The login link carries a one-use code: navigate to it, never log it.
    match ask_login_url(&app_cmd, port)
        .and_then(|u| url::Url::parse(&u).map_err(|_| LaunchError::BadReply))
    {
        Ok(url) => {
            if window.navigate(url).is_err() {
                set_status(&window, MSG_BAD_REPLY);
            }
        }
        Err(LaunchError::AppOff) => set_status(&window, MSG_APP_OFF),
        Err(LaunchError::NotRunning) => set_status(&window, MSG_NOT_RUNNING),
        Err(LaunchError::WriteFailed) => set_status(&window, MSG_WRITE_FAILED),
        Err(LaunchError::BadReply) => set_status(&window, MSG_BAD_REPLY),
    }
}

fn show_main(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}

fn main() {
    let port = port_from_env(std::env::var("PA_APP_PORT").ok());
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main(app)
        }))
        .setup(move |app| {
            let started = Arc::new(AtomicBool::new(false));
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("John")
                .inner_size(1100.0, 760.0)
                .on_navigation(move |url| allowed_navigation(url, port))
                .on_page_load(move |window, payload| {
                    // Start once, after the start page can receive status updates.
                    if payload.event() == PageLoadEvent::Finished
                        && !started.swap(true, Ordering::SeqCst)
                    {
                        std::thread::spawn(move || start(window, port));
                    }
                })
                .build()?;

            let open = MenuItem::with_id(app, "open", "Open John", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open, &quit])?;
            let mut tray = TrayIconBuilder::new()
                .tooltip("John")
                .menu(&menu)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "open" => show_main(app),
                    // Quits only this window app; John keeps running in the background.
                    "quit" => app.exit(0),
                    _ => {}
                });
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running the John desktop app");
}
