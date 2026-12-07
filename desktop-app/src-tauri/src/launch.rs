//! Pure start-up logic, kept free of Tauri so `cargo test` covers it.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

pub const DEFAULT_PORT: u16 = 8765;

#[derive(Debug, PartialEq, Eq)]
pub enum LaunchError {
    AppOff,
    NotRunning,
    WriteFailed,
    BadReply,
}

pub fn login_url(json: &str, port: u16) -> Result<String, LaunchError> {
    let reply: serde_json::Value =
        serde_json::from_str(json.trim()).map_err(|_| LaunchError::BadReply)?;
    if reply.get("schema").and_then(|v| v.as_i64()) != Some(1) {
        return Err(LaunchError::BadReply);
    }
    if let Some(error) = reply.get("error") {
        return Err(match error.as_str() {
            Some("app_off") => LaunchError::AppOff,
            Some("not_running") => LaunchError::NotRunning,
            Some("write_failed") => LaunchError::WriteFailed,
            _ => LaunchError::BadReply,
        });
    }
    let url = reply
        .get("url")
        .and_then(|v| v.as_str())
        .ok_or(LaunchError::BadReply)?;
    let prefix = format!("http://127.0.0.1:{port}/#login=");
    match url.strip_prefix(&prefix) {
        Some(code) if !code.is_empty() => Ok(url.to_owned()),
        _ => Err(LaunchError::BadReply),
    }
}

/// The window may show only John on loopback and the bundled start page.
pub fn allowed_navigation(url: &url::Url, port: u16) -> bool {
    if !url.username().is_empty() || url.password().is_some() {
        return false;
    }
    let host = url.host_str();
    match url.scheme() {
        "http" if host == Some("127.0.0.1") => url.port() == Some(port),
        "http" | "https" => host == Some("tauri.localhost") && url.port().is_none(),
        "tauri" => host == Some("localhost") && url.port().is_none(),
        _ => false,
    }
}

pub fn find_john(env_exe: Option<OsString>, path_var: Option<OsString>) -> Option<PathBuf> {
    if let Some(exe) = env_exe.map(PathBuf::from) {
        if exe.is_file() {
            return Some(exe);
        }
    }
    std::env::split_paths(&path_var?)
        .flat_map(|dir| [dir.join("john.exe"), dir.join("john.cmd")])
        .find(|p| p.is_file())
}

/// Program and arguments for running `john` with our fixed `args`. A `.cmd`/`.bat` launcher runs
/// through cmd.exe, which re-parses its command line, so a path with cmd metacharacters is refused.
pub fn john_command(
    john: &Path,
    args: &[&str],
    system_root: &Path,
) -> Option<(PathBuf, Vec<OsString>)> {
    let ext = john.extension()?.to_str()?.to_ascii_lowercase();
    let rest = args.iter().map(OsString::from);
    match ext.as_str() {
        "exe" => Some((john.to_path_buf(), rest.collect())),
        "cmd" | "bat" => {
            let text = john.to_str()?;
            if text.contains(['&', '|', '<', '>', '^', '%', '"', '(', ')', '\n', '\r']) {
                return None;
            }
            let mut argv: Vec<OsString> = vec!["/d".into(), "/c".into(), john.into()];
            argv.extend(rest);
            Some((system_root.join("System32").join("cmd.exe"), argv))
        }
        _ => None,
    }
}

pub fn port_from_env(v: Option<String>) -> u16 {
    v.and_then(|s| s.trim().parse::<u16>().ok())
        .filter(|p| *p >= 1024)
        .unwrap_or(DEFAULT_PORT)
}

#[cfg(test)]
mod tests {
    use super::*;

    const OK: &str =
        r#"{"schema":1,"url":"http://127.0.0.1:8765/#login=abc123","expires_in_seconds":120}"#;

    #[test]
    fn login_url_accepts_the_contract_reply() {
        assert_eq!(
            login_url(OK, 8765).unwrap(),
            "http://127.0.0.1:8765/#login=abc123"
        );
    }

    #[test]
    fn login_url_trims_surrounding_whitespace() {
        let reply = format!("  {OK}\r\n");
        assert!(login_url(&reply, 8765).is_ok());
    }

    #[test]
    fn login_url_maps_errors() {
        let e = |name: &str| login_url(&format!(r#"{{"schema":1,"error":"{name}"}}"#), 8765);
        assert_eq!(e("app_off"), Err(LaunchError::AppOff));
        assert_eq!(e("not_running"), Err(LaunchError::NotRunning));
        assert_eq!(e("write_failed"), Err(LaunchError::WriteFailed));
        assert_eq!(e("other"), Err(LaunchError::BadReply));
    }

    #[test]
    fn login_url_refuses_bad_replies() {
        let bad = [
            "",
            "not json",
            &format!("warning: something\n{OK}"),
            &format!("{OK}\nextra"),
            r#"{"schema":2,"url":"http://127.0.0.1:8765/#login=abc"}"#,
            r#"{"url":"http://127.0.0.1:8765/#login=abc"}"#,
            r#"{"schema":1,"url":"http://127.0.0.1:9999/#login=abc"}"#,
            r#"{"schema":1,"url":"http://localhost:8765/#login=abc"}"#,
            r#"{"schema":1,"url":"https://127.0.0.1:8765/#login=abc"}"#,
            r#"{"schema":1,"url":"http://127.0.0.1:8765.evil.com/#login=abc"}"#,
            r#"{"schema":1,"url":"http://127.0.0.1:8765/#login="}"#,
            r#"{"schema":1,"url":"http://127.0.0.1:8765/"}"#,
            r#"{"schema":1,"url":42}"#,
            r#"{"schema":1}"#,
            "[1]",
        ];
        for reply in bad {
            assert_eq!(
                login_url(reply, 8765),
                Err(LaunchError::BadReply),
                "{reply}"
            );
        }
    }

    fn nav(s: &str) -> bool {
        allowed_navigation(&url::Url::parse(s).unwrap(), 8765)
    }

    #[test]
    fn navigation_allows_john_and_start_page() {
        assert!(nav("http://127.0.0.1:8765/"));
        assert!(nav("http://127.0.0.1:8765/chat?x=1#login=abc"));
        assert!(nav("tauri://localhost/index.html"));
        assert!(nav("http://tauri.localhost/index.html"));
        assert!(nav("https://tauri.localhost/"));
    }

    #[test]
    fn navigation_blocks_everything_else() {
        for s in [
            "http://127.0.0.1:8766/",
            "http://127.0.0.1/",
            "http://localhost:8765/",
            "https://127.0.0.1:8765/",
            "http://127.0.0.1.evil.com:8765/",
            "http://x@127.0.0.1:8765/",
            "http://x:y@127.0.0.1:8765/",
            "file:///C:/Windows/win.ini",
            "data:text/html,hi",
            "https://example.com/",
            "tauri://evil/",
            "http://tauri.localhost:8080/",
        ] {
            assert!(!nav(s), "{s}");
        }
    }

    #[test]
    fn find_john_prefers_existing_env_exe() {
        let dir = std::env::temp_dir().join(format!("john-desktop-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let exe = dir.join("john.exe");
        std::fs::write(&exe, b"").unwrap();
        let other = dir.join("other");
        std::fs::create_dir_all(&other).unwrap();
        let on_path = other.join("john.exe");
        std::fs::write(&on_path, b"").unwrap();
        let path_var = std::env::join_paths([&other]).unwrap();

        assert_eq!(
            find_john(Some(exe.clone().into()), Some(path_var.clone())),
            Some(exe)
        );
        // A missing or directory PA_JOHN_EXE falls back to PATH.
        assert_eq!(
            find_john(Some(dir.join("nope.exe").into()), Some(path_var.clone())),
            Some(on_path.clone())
        );
        assert_eq!(
            find_john(Some(dir.clone().into()), Some(path_var)),
            Some(on_path)
        );
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn find_john_returns_none_when_absent() {
        let empty = std::env::temp_dir().join(format!("john-desktop-empty-{}", std::process::id()));
        std::fs::create_dir_all(&empty).unwrap();
        let path_var = std::env::join_paths([&empty]).unwrap();
        assert_eq!(find_john(None, Some(path_var)), None);
        assert_eq!(find_john(None, None), None);
        std::fs::remove_dir_all(&empty).unwrap();
    }

    #[test]
    fn find_john_finds_cmd_launcher_and_prefers_exe() {
        let base = std::env::temp_dir().join(format!("john-desktop-cmd-{}", std::process::id()));
        let (a, b) = (base.join("a"), base.join("b"));
        std::fs::create_dir_all(&a).unwrap();
        std::fs::create_dir_all(&b).unwrap();
        std::fs::write(a.join("john.cmd"), b"").unwrap();
        std::fs::write(b.join("john.exe"), b"").unwrap();
        // First directory wins, even a .cmd against a later .exe.
        let path_var = std::env::join_paths([&a, &b]).unwrap();
        assert_eq!(find_john(None, Some(path_var)), Some(a.join("john.cmd")));
        // Within one directory .exe beats .cmd.
        std::fs::write(a.join("john.exe"), b"").unwrap();
        let path_var = std::env::join_paths([&a]).unwrap();
        assert_eq!(find_john(None, Some(path_var)), Some(a.join("john.exe")));
        // PA_JOHN_EXE may name a .bat launcher.
        let bat = b.join("john.bat");
        std::fs::write(&bat, b"").unwrap();
        assert_eq!(find_john(Some(bat.clone().into()), None), Some(bat));
        std::fs::remove_dir_all(&base).unwrap();
    }

    fn cmd(name: &str, args: &[&str]) -> Option<(PathBuf, Vec<OsString>)> {
        john_command(Path::new(name), args, Path::new(r"C:\Windows"))
    }

    #[test]
    fn john_command_runs_exe_directly() {
        let (prog, args) = cmd(r"C:\x\john.exe", &["app", "--json"]).unwrap();
        assert_eq!(prog, PathBuf::from(r"C:\x\john.exe"));
        assert_eq!(args, vec![OsString::from("app"), OsString::from("--json")]);
    }

    #[test]
    fn john_command_wraps_batch_launchers_in_cmd() {
        for name in [r"C:\Users\u\.local\bin\john.cmd", r"C:\x\JOHN.BAT"] {
            let (prog, args) = cmd(name, &["app", "--json"]).unwrap();
            assert_eq!(
                prog,
                Path::new(r"C:\Windows").join("System32").join("cmd.exe")
            );
            let want: Vec<OsString> = ["/d", "/c", name, "app", "--json"]
                .iter()
                .map(OsString::from)
                .collect();
            assert_eq!(args, want);
        }
    }

    #[test]
    fn john_command_refuses_batch_paths_cmd_would_reparse() {
        for name in [
            r"C:\a&b\john.cmd",
            r"C:\a|b\john.cmd",
            r"C:\a<b\john.cmd",
            r"C:\a>b\john.cmd",
            r"C:\a^b\john.cmd",
            r"C:\%x%\john.cmd",
            r#"C:\a"b\john.cmd"#,
            r"C:\a(b)\john.bat",
            "C:\\a\nb\\john.cmd",
        ] {
            assert_eq!(cmd(name, &["run"]), None, "{name}");
        }
        // Only .exe, .cmd and .bat are runnable.
        assert_eq!(cmd(r"C:\x\john.ps1", &["run"]), None);
    }

    #[test]
    fn port_from_env_validates() {
        assert_eq!(port_from_env(None), 8765);
        assert_eq!(port_from_env(Some("9000".into())), 9000);
        assert_eq!(port_from_env(Some("1024".into())), 1024);
        assert_eq!(port_from_env(Some("65535".into())), 65535);
        assert_eq!(port_from_env(Some("1023".into())), 8765);
        assert_eq!(port_from_env(Some("0".into())), 8765);
        assert_eq!(port_from_env(Some("70000".into())), 8765);
        assert_eq!(port_from_env(Some("abc".into())), 8765);
        assert_eq!(port_from_env(Some("".into())), 8765);
    }
}
