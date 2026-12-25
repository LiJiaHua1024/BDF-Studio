use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, RunEvent, State, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_opener::OpenerExt;

#[cfg(target_os = "windows")]
use std::os::windows::io::AsRawHandle;
#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;
#[cfg(not(target_os = "windows"))]
use std::os::unix::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const WINDOWS_SAFE_PATH_THRESHOLD: usize = 248;
const MAX_LOG_LINES: usize = 300;
const MAX_PIPE_LINE_BYTES: usize = 16 * 1024;
const MAX_SIDECAR_LOG_BYTES: u64 = 2 * 1024 * 1024;
const CLOSE_REQUEST_HOOK_JS: &str = "if (window.__bdfStudioCloseRequested) { window.__bdfStudioCloseRequested(); } else if (window.__TAURI__ && window.__TAURI__.core) { window.__TAURI__.core.invoke('desktop_resolve_close', { action: 'close' }); } else if (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke) { window.__TAURI_INTERNALS__.invoke('desktop_resolve_close', { action: 'close' }); }";

fn generate_desktop_token_from<F>(mut fill: F) -> Result<String, String>
where
    F: FnMut(&mut [u8]) -> Result<(), String>,
{
    let mut bytes = [0u8; 32];
    fill(&mut bytes)?;
    let mut hex = String::with_capacity(64);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    Ok(hex)
}

fn generate_desktop_token_checked() -> Result<String, String> {
    generate_desktop_token_from(|buf| {
        getrandom::getrandom(buf).map_err(|err| format!("OS CSPRNG failure: {err}"))
    })
}

fn redact_token_value_in_place(input: &str, marker: &str) -> String {
    let lower_marker = marker.to_ascii_lowercase();
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while !rest.is_empty() {
        let lower_rest = rest.to_ascii_lowercase();
        let Some(pos) = lower_rest.find(&lower_marker) else {
            out.push_str(rest);
            break;
        };
        let end_marker = pos + marker.len();
        out.push_str(&rest[..end_marker]);
        let after = &rest[end_marker..];
        let ws_len = after
            .bytes()
            .take_while(|b| *b == b' ' || *b == b'\t')
            .count();
        out.push_str(&after[..ws_len]);
        let val_slice = &after[ws_len..];
        let val_len = val_slice
            .bytes()
            .take_while(|b| !matches!(b, b' ' | b'\t' | b'\r' | b'\n' | b'&' | b'"' | b'\'' | b',' | b';' | b')' | b']' | b'}'))
            .count();
        if val_len > 0 {
            out.push_str("[REDACTED]");
            rest = &val_slice[val_len..];
        } else {
            rest = val_slice;
        }
    }
    out
}

fn is_allowed_navigation_url(url: &tauri::Url) -> bool {
    match url.scheme() {
        "tauri" => true,
        "about" => matches!(url.as_str(), "about:blank" | "about:srcdoc"),
        "http" => matches!(
            url.host_str(),
            Some("127.0.0.1" | "localhost" | "[::1]" | "tauri.localhost")
        ),
        "https" => matches!(url.host_str(), Some("tauri.localhost")),
        _ => false,
    }
}

fn is_path_delimiter(b: u8) -> bool {
    matches!(
        b,
        b'"' | b'\'' | b'\r' | b'\n' | b',' | b';' | b')' | b']' | b'}' | b'<' | b'>'
    )
}

fn is_path_stop_word(word: &str) -> bool {
    matches!(
        word.to_ascii_lowercase().as_str(),
        "failed"
            | "error"
            | "warning"
            | "not"
            | "is"
            | "was"
            | "were"
            | "at"
            | "in"
            | "on"
            | "for"
            | "with"
            | "from"
            | "to"
            | "by"
            | "and"
            | "or"
            | "missing"
            | "denied"
            | "invalid"
            | "returned"
            | "exited"
    )
}

fn consume_path_span(input: &str, start: usize, quoted: Option<u8>, allow_spaced_tail: bool) -> usize {
    let bytes = input.as_bytes();
    let mut j = start;
    if let Some(q) = quoted {
        while j < bytes.len() && bytes[j] != q && bytes[j] != b'\r' && bytes[j] != b'\n' {
            j += 1;
        }
        return j;
    }
    while j < bytes.len() && !is_path_delimiter(bytes[j]) {
        if bytes[j] == b'\t' {
            break;
        }
        if bytes[j] == b' ' {
            // Peek ahead across spaces to see if another path separator belongs to this same path
            let mut k = j + 1;
            let mut saw_sep = false;
            let mut next_word_end = k;
            while next_word_end < bytes.len()
                && bytes[next_word_end] != b' '
                && bytes[next_word_end] != b'\t'
                && !is_path_delimiter(bytes[next_word_end])
            {
                next_word_end += 1;
            }
            while k < bytes.len() && !is_path_delimiter(bytes[k]) && bytes[k] != b'\t' {
                if bytes[k] == b'\\' || bytes[k] == b'/' {
                    saw_sep = true;
                    break;
                }
                if bytes[k] == b':' && k + 1 < bytes.len() && (bytes[k + 1] == b'\\' || bytes[k + 1] == b'/') {
                    break;
                }
                k += 1;
            }
            if saw_sep {
                j += 1;
                continue;
            }
            // Also check if the space-separated final segment is a filename with extension or user-dir second token
            if next_word_end > j + 1 {
                let next_word = &input[j + 1..next_word_end];
                let looks_like_file = next_word
                    .rsplit_once('.')
                    .map(|(stem, ext)| {
                        !stem.is_empty()
                            && !ext.is_empty()
                            && ext.len() <= 8
                            && ext.bytes().all(|b| b.is_ascii_alphanumeric())
                    })
                    .unwrap_or(false);
                if looks_like_file
                    || (allow_spaced_tail
                        && !is_path_stop_word(next_word)
                        && !next_word.contains('=')
                        && !next_word.contains(':'))
                {
                    j = next_word_end;
                    continue;
                }
            }
            break;
        }
        j += 1;
    }
    j
}

fn redact_absolute_paths(input: &str) -> String {
    const UNIX_ROOT_PREFIXES: &[&str] = &[
        "/Users/",
        "/home/",
        "/opt/",
        "/var/",
        "/tmp/",
        "/etc/",
        "/usr/",
        "/root/",
        "/mnt/",
        "/srv/",
        "/Volumes/",
        "/Library/",
        "/Applications/",
        "/private/",
        "/System/",
        "/proc/",
        "/run/",
        "/nix/",
    ];

    let mut out = String::with_capacity(input.len());
    let bytes = input.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let prev = if i > 0 { Some(bytes[i - 1]) } else { None };
        let quoted = match prev {
            Some(b'"') => Some(b'"'),
            Some(b'\'') => Some(b'\''),
            _ => None,
        };
        // Match Windows drive path: [A-Za-z]:\ or [A-Za-z]:/ (not preceded by URL scheme chars)
        if i + 2 < bytes.len()
            && bytes[i].is_ascii_alphabetic()
            && bytes[i + 1] == b':'
            && (bytes[i + 2] == b'\\' || bytes[i + 2] == b'/')
            && (i == 0 || !bytes[i - 1].is_ascii_alphanumeric())
        {
            let rest_lower = input[i..].to_ascii_lowercase();
            let is_user_dir = rest_lower[2..].starts_with("\\users\\")
                || rest_lower[2..].starts_with("/users/");
            let j = consume_path_span(input, i + 3, quoted, is_user_dir);
            out.push_str("<redacted-path>");
            i = j;
            continue;
        }
        // Match Unix absolute filesystem paths (never match inside URLs like https://host/opt/...)
        let rest = &input[i..];
        let valid_unix_boundary = match prev {
            None => true,
            Some(b) => !b.is_ascii_alphanumeric() && b != b'/' && b != b'.' && b != b'-' && b != b'_',
        };
        if valid_unix_boundary
            && UNIX_ROOT_PREFIXES.iter().any(|prefix| rest.starts_with(prefix))
        {
            let is_user_dir = rest.starts_with("/Users/") || rest.starts_with("/home/");
            let j = consume_path_span(input, i + 1, quoted, is_user_dir);
            out.push_str("<redacted-path>");
            i = j;
            continue;
        }
        let ch = rest.chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn is_python_exception_line(trimmed: &str) -> Option<&str> {
    let colon = trimmed.find(':')?;
    let head = &trimmed[..colon];
    if head.is_empty() || head.len() > 96 {
        return None;
    }
    let valid_ident = head
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'.');
    if !valid_ident {
        return None;
    }
    let class_name = head.rsplit('.').next()?;
    let starts_upper = class_name
        .bytes()
        .next()
        .map(|b| b.is_ascii_uppercase())
        .unwrap_or(false);
    if starts_upper && (class_name.ends_with("Error") || class_name.ends_with("Exception")) {
        Some(head)
    } else {
        None
    }
}

fn redact_lyric_fields(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while !rest.is_empty() {
        let lower = rest.to_ascii_lowercase();
        let mut best: Option<(usize, usize)> = None;
        for pat in [
            "\"lyrics\"",
            "\"lyric\"",
            "'lyrics'",
            "'lyric'",
            "lyrics",
            "lyric",
            "歌词",
        ] {
            let search_haystack = if pat.is_ascii() { lower.as_str() } else { rest };
            if let Some(pos) = search_haystack.find(pat) {
                let end = pos + pat.len();
                let before_ok = if pat.is_ascii() && !pat.starts_with('"') && !pat.starts_with('\'') {
                    pos == 0 || !rest.as_bytes()[pos - 1].is_ascii_alphanumeric()
                } else {
                    true
                };
                if !before_ok {
                    continue;
                }
                let after = &rest[end..];
                let ws = after.bytes().take_while(|b| *b == b' ' || *b == b'\t').count();
                let after_ws = &after[ws..];
                let sep_len = if after_ws.starts_with('=') || after_ws.starts_with(':') {
                    1
                } else if after_ws.starts_with('：') {
                    '：'.len_utf8()
                } else {
                    0
                };
                if sep_len > 0 {
                    let candidate = (pos, end + ws + sep_len);
                    if best.map_or(true, |b| candidate.0 < b.0) {
                        best = Some(candidate);
                    }
                }
            }
        }
        let Some((_pos, sep_end)) = best else {
            out.push_str(rest);
            break;
        };
        out.push_str(&rest[..sep_end]);
        let after_sep = &rest[sep_end..];
        let ws2 = after_sep.bytes().take_while(|b| *b == b' ' || *b == b'\t').count();
        out.push_str(&after_sep[..ws2]);
        let val = &after_sep[ws2..];
        if val.starts_with('"') || val.starts_with('\'') {
            let q = val.as_bytes()[0];
            out.push(q as char);
            out.push_str("[REDACTED_LYRICS]");
            let mut k = 1usize;
            let vb = val.as_bytes();
            while k < vb.len() {
                if vb[k] == b'\\' && k + 1 < vb.len() {
                    k += 2;
                    continue;
                }
                if vb[k] == q {
                    out.push(q as char);
                    k += 1;
                    break;
                }
                k += 1;
            }
            rest = &val[k..];
        } else {
            let mut k = 0usize;
            for (idx, ch) in val.char_indices() {
                if matches!(ch, ',' | ';' | '}' | ']' | ')' | '\r' | '\n') {
                    break;
                }
                k = idx + ch.len_utf8();
            }
            out.push_str("[REDACTED_LYRICS]");
            rest = &val[k..];
        }
    }
    out
}

fn redact_log_line(raw: &str) -> String {
    let trimmed = raw.trim_end_matches(&['\r', '\n'][..]);
    if trimmed.is_empty() {
        return String::new();
    }
    let check = trimmed.trim_start();
    if check.starts_with("Traceback (most recent call last):") {
        return "[redacted traceback]".to_string();
    }
    if check.starts_with("File \"") && check.contains("\", line ") {
        return "[redacted stack frame]".to_string();
    }
    if let Some(exc_name) = is_python_exception_line(check) {
        return format!("{exc_name}: [redacted exception]");
    }
    let mut s = trimmed.to_string();
    for marker in [
        "X-BDF-Studio-Desktop-Token:",
        "X-BDF-Studio-Token:",
        "Authorization: Bearer ",
        "Bearer ",
        "access_token=",
        "access_token:",
        "desktop_token=",
        "desktop_token:",
        "api_key=",
        "api_key:",
        "apikey=",
        "apikey:",
        "token=",
        "token:",
        "secret=",
        "secret:",
        "password=",
        "password:",
    ] {
        s = redact_token_value_in_place(&s, marker);
    }
    s = redact_lyric_fields(&s);
    redact_absolute_paths(&s)
}

#[derive(Clone, Serialize)]
struct BackendStatusPayload {
    ready: bool,
    progress: f32,
    message: String,
    error: String,
    port: u16,
    base_url: String,
}

#[derive(Clone, Serialize)]
struct WindowControlResult {
    ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    minimized: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    maximized: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    frameless: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    closed: Option<bool>,
}

#[derive(Clone, Serialize)]
struct FileDialogResultPayload {
    ok: bool,
    canceled: bool,
    paths: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    path: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

#[derive(Clone, Serialize)]
struct RevealResultPayload {
    ok: bool,
    path: String,
    mode: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

#[derive(Clone, Deserialize, Default)]
#[serde(default)]
struct FileDialogRequestPayload {
    directory: Option<String>,
    allow_multiple: Option<bool>,
    save_filename: Option<String>,
    file_types: Option<Vec<String>>,
}

struct RuntimePaths {
    python_exe: PathBuf,
    app_root: PathBuf,
    ffmpeg_bin: Option<PathBuf>,
    data_dir: PathBuf,
    log_dir: PathBuf,
}

fn strip_windows_verbatim_str(raw: &str) -> String {
    if let Some(rest) = raw
        .strip_prefix(r"\\?\UNC\")
        .or_else(|| raw.strip_prefix(r"\\?\unc\"))
    {
        let normalized = format!(r"\\{rest}");
        if normalized.chars().count() < WINDOWS_SAFE_PATH_THRESHOLD {
            return normalized;
        }
        return raw.to_string();
    }
    if let Some(rest) = raw.strip_prefix(r"\\?\") {
        if rest.chars().count() < WINDOWS_SAFE_PATH_THRESHOLD {
            return rest.to_string();
        }
    }
    raw.to_string()
}

fn strip_windows_verbatim_prefix(path: PathBuf) -> PathBuf {
    match path.to_str() {
        Some(raw) => PathBuf::from(strip_windows_verbatim_str(raw)),
        None => path,
    }
}

#[cfg(target_os = "windows")]
struct SidecarJobObject {
    handle: windows_sys::Win32::Foundation::HANDLE,
}

#[cfg(target_os = "windows")]
unsafe impl Send for SidecarJobObject {}

#[cfg(target_os = "windows")]
unsafe impl Sync for SidecarJobObject {}

#[cfg(target_os = "windows")]
impl SidecarJobObject {
    fn new() -> std::io::Result<Self> {
        use std::mem::{size_of, zeroed};
        use std::ptr;
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::JobObjects::{
            CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        unsafe {
            let handle = CreateJobObjectW(ptr::null_mut(), ptr::null());
            if handle.is_null() {
                return Err(std::io::Error::last_os_error());
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok = SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                (&info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok == 0 {
                let err = std::io::Error::last_os_error();
                let _ = CloseHandle(handle);
                return Err(err);
            }
            Ok(Self { handle })
        }
    }

    fn assign_child(&self, child: &Child) -> std::io::Result<()> {
        use windows_sys::Win32::Foundation::HANDLE;
        use windows_sys::Win32::System::JobObjects::AssignProcessToJobObject;

        unsafe {
            let proc_handle = child.as_raw_handle() as HANDLE;
            let ok = AssignProcessToJobObject(self.handle, proc_handle);
            if ok == 0 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        }
    }
}

#[cfg(target_os = "windows")]
impl Drop for SidecarJobObject {
    fn drop(&mut self) {
        use windows_sys::Win32::Foundation::CloseHandle;
        unsafe {
            if !self.handle.is_null() {
                let _ = CloseHandle(self.handle);
            }
        }
    }
}

fn is_pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    #[cfg(target_os = "windows")]
    {
        use windows_sys::Win32::Foundation::{CloseHandle, STILL_ACTIVE};
        use windows_sys::Win32::System::Threading::{
            GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
        };
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle.is_null() {
                return false;
            }
            let mut exit_code: u32 = 0;
            let ok = GetExitCodeProcess(handle, &mut exit_code);
            let _ = CloseHandle(handle);
            ok != 0 && exit_code == STILL_ACTIVE as u32
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        Command::new("kill")
            .args(["-0", &pid.to_string()])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
    }
}

fn current_exe_filename() -> Option<String> {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.file_name().map(|n| n.to_string_lossy().to_ascii_lowercase()))
        .filter(|s| !s.is_empty())
}

fn process_exe_name(pid: u32) -> Option<String> {
    if pid == 0 {
        return None;
    }
    #[cfg(target_os = "windows")]
    {
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::Threading::{
            OpenProcess, QueryFullProcessImageNameW, PROCESS_QUERY_LIMITED_INFORMATION,
        };
        unsafe {
            let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            if handle.is_null() {
                return None;
            }
            let mut buf = vec![0u16; 1024];
            let mut size = buf.len() as u32;
            let ok = QueryFullProcessImageNameW(handle, 0, buf.as_mut_ptr(), &mut size);
            let _ = CloseHandle(handle);
            if ok == 0 || size == 0 {
                return None;
            }
            let full = String::from_utf16_lossy(&buf[..size as usize]);
            Path::new(&full)
                .file_name()
                .map(|n| n.to_string_lossy().to_ascii_lowercase())
                .filter(|s| !s.is_empty())
        }
    }
    #[cfg(not(target_os = "windows"))]
    {
        if let Ok(comm) = fs::read_to_string(format!("/proc/{pid}/comm")) {
            let name = comm.trim().to_ascii_lowercase();
            if !name.is_empty() {
                return Some(name);
            }
        }
        Command::new("ps")
            .args(["-p", &pid.to_string(), "-o", "comm="])
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .output()
            .ok()
            .filter(|out| out.status.success())
            .and_then(|out| {
                let raw = String::from_utf8_lossy(&out.stdout).trim().to_string();
                Path::new(&raw)
                    .file_name()
                    .map(|n| n.to_string_lossy().to_ascii_lowercase())
                    .filter(|s| !s.is_empty())
            })
    }
}

fn parse_lock_owner(raw: &str) -> (u32, Option<String>) {
    let mut lines = raw.lines();
    let pid = lines
        .next()
        .and_then(|line| line.trim().parse::<u32>().ok())
        .unwrap_or(0);
    let exe = lines
        .next()
        .map(|line| line.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty());
    (pid, exe)
}

struct InstanceLockGuard {
    path: PathBuf,
}

impl InstanceLockGuard {
    fn acquire(lock_path: PathBuf) -> Result<Self, String> {
        if let Some(parent) = lock_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        for attempt in 0..4 {
            match OpenOptions::new().write(true).create_new(true).open(&lock_path) {
                Ok(mut f) => {
                    let _ = writeln!(f, "{}", std::process::id());
                    if let Some(exe) = current_exe_filename() {
                        let _ = writeln!(f, "{exe}");
                    }
                    let _ = f.sync_data();
                    return Ok(Self { path: lock_path });
                }
                Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists && attempt < 3 => {
                    let (mut existing_pid, mut expected_exe) = fs::read_to_string(&lock_path)
                        .ok()
                        .map(|raw| parse_lock_owner(&raw))
                        .unwrap_or((0, None));
                    if existing_pid == 0 {
                        let is_fresh = fs::metadata(&lock_path)
                            .ok()
                            .and_then(|m| m.modified().ok())
                            .and_then(|t| t.elapsed().ok())
                            .map(|age| age < Duration::from_secs(2))
                            .unwrap_or(false);
                        if is_fresh {
                            for _ in 0..6 {
                                thread::sleep(Duration::from_millis(25));
                                let parsed = fs::read_to_string(&lock_path)
                                    .ok()
                                    .map(|raw| parse_lock_owner(&raw))
                                    .unwrap_or((0, None));
                                existing_pid = parsed.0;
                                expected_exe = parsed.1;
                                if existing_pid > 0 {
                                    break;
                                }
                            }
                        }
                    }
                    if existing_pid == std::process::id() {
                        return Ok(Self { path: lock_path });
                    }
                    if existing_pid > 0 && is_pid_alive(existing_pid) {
                        let pid_matches_exe = match (&expected_exe, process_exe_name(existing_pid)) {
                            (Some(expected), Some(actual)) => actual == *expected,
                            _ => true,
                        };
                        if pid_matches_exe {
                            return Err(format!(
                                "Another BDF Studio instance is already running (PID {existing_pid})."
                            ));
                        }
                    }
                    let _ = fs::remove_file(&lock_path);
                }
                Err(err) => {
                    return Err(format!("Failed to acquire single-instance lock: {err}"));
                }
            }
        }
        Err("Another BDF Studio instance is already running.".to_string())
    }
}

impl Drop for InstanceLockGuard {
    fn drop(&mut self) {
        let owner_pid = fs::read_to_string(&self.path)
            .ok()
            .map(|raw| parse_lock_owner(&raw).0);
        if owner_pid == Some(std::process::id()) {
            let _ = fs::remove_file(&self.path);
        }
    }
}

struct SharedState {
    status: Mutex<BackendStatusPayload>,
    logs: Mutex<VecDeque<String>>,
    child: Mutex<Option<Child>>,
    #[cfg(target_os = "windows")]
    sidecar_job: Mutex<Option<SidecarJobObject>>,
    instance_lock: Mutex<Option<InstanceLockGuard>>,
    data_dir: Mutex<Option<PathBuf>>,
    log_dir: Mutex<Option<PathBuf>>,
    generation: Mutex<u64>,
    open_file_arg: Mutex<Option<String>>,
    desktop_token: String,
    allow_main_close: AtomicBool,
    has_unsaved_changes: AtomicBool,
    close_prompt_acked: AtomicBool,
    last_close_request: Mutex<Option<Instant>>,
}

impl Default for SharedState {
    fn default() -> Self {
        Self {
            status: Mutex::new(BackendStatusPayload {
                ready: false,
                progress: 0.15,
                message: "正在初始化本地引擎… / Starting local engine…".to_string(),
                error: String::new(),
                port: 0,
                base_url: String::new(),
            }),
            logs: Mutex::new(VecDeque::with_capacity(MAX_LOG_LINES)),
            child: Mutex::new(None),
            #[cfg(target_os = "windows")]
            sidecar_job: Mutex::new(SidecarJobObject::new().ok()),
            instance_lock: Mutex::new(None),
            data_dir: Mutex::new(None),
            log_dir: Mutex::new(None),
            generation: Mutex::new(0),
            open_file_arg: Mutex::new(None),
            desktop_token: generate_desktop_token_checked()
                .expect("OS CSPRNG unavailable while generating desktop session token"),
            allow_main_close: AtomicBool::new(false),
            has_unsaved_changes: AtomicBool::new(false),
            close_prompt_acked: AtomicBool::new(false),
            last_close_request: Mutex::new(None),
        }
    }
}

fn rotate_log_if_oversized(path: &Path, max_bytes: u64) {
    let Ok(meta) = fs::metadata(path) else {
        return;
    };
    if meta.len() < max_bytes {
        return;
    }
    let backup = PathBuf::from(format!("{}.1", path.display()));
    let _ = fs::remove_file(&backup);
    let _ = fs::rename(path, &backup);
}

fn push_log(shared: &SharedState, line: impl AsRef<str>, log_file: Option<&Path>) {
    let text = redact_log_line(line.as_ref());
    if text.is_empty() {
        return;
    }
    if let Ok(mut queue) = shared.logs.lock() {
        if queue.len() >= MAX_LOG_LINES {
            queue.pop_front();
        }
        queue.push_back(text.clone());
    }
    if let Some(path) = log_file {
        rotate_log_if_oversized(path, MAX_SIDECAR_LOG_BYTES);
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(path) {
            let _ = writeln!(f, "{text}");
        }
    }
}

fn pick_free_port() -> u16 {
    if let Ok(listener) = TcpListener::bind("127.0.0.1:0") {
        if let Ok(addr) = listener.local_addr() {
            return addr.port();
        }
    }
    8787
}

fn find_repo_root_fallback() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(Path::to_path_buf);
        for _ in 0..6 {
            if let Some(dir) = cur {
                candidates.push(dir.clone());
                cur = dir.parent().map(Path::to_path_buf);
            } else {
                break;
            }
        }
    }
    for dir in candidates {
        if dir.join("bdf_studio").join("server").join("app.py").is_file() {
            return Some(dir);
        }
    }
    None
}

fn resolve_runtime_paths(app: &AppHandle) -> Result<RuntimePaths, String> {
    let raw_data_dir = match std::env::var_os("BDF_STUDIO_DATA_DIR")
        .filter(|v| !v.is_empty())
    {
        Some(custom) => PathBuf::from(custom),
        None => {
            let local_base = app
                .path()
                .app_local_data_dir()
                .map_err(|e| format!("Failed to resolve AppData dir: {e}"))?;
            local_base.join("BDFStudioData")
        }
    };
    let data_dir = strip_windows_verbatim_prefix(raw_data_dir);
    let log_dir = strip_windows_verbatim_prefix(data_dir.join("logs"));
    fs::create_dir_all(&log_dir).map_err(|e| format!("Failed to create log directory: {e}"))?;

    if let Ok(raw_resource_dir) = app.path().resource_dir() {
        let resource_dir = strip_windows_verbatim_prefix(raw_resource_dir);
        for runtime_dir in [
            resource_dir.join("resources").join("runtime"),
            resource_dir.join("runtime"),
        ] {
            #[cfg(target_os = "windows")]
            let bundled_python = strip_windows_verbatim_prefix(runtime_dir.join("python").join("python.exe"));
            #[cfg(not(target_os = "windows"))]
            let bundled_python = runtime_dir.join("python").join("bin").join("python3");

            let bundled_app = strip_windows_verbatim_prefix(runtime_dir.join("app"));
            if bundled_runtime_is_valid(&bundled_python, &bundled_app) {
                let ffmpeg_dir = strip_windows_verbatim_prefix(runtime_dir.join("ffmpeg").join("bin"));
                return Ok(RuntimePaths {
                    python_exe: bundled_python,
                    app_root: bundled_app,
                    ffmpeg_bin: ffmpeg_dir.is_dir().then_some(ffmpeg_dir),
                    data_dir,
                    log_dir,
                });
            }
        }
    }

    if allow_dev_repo_fallback() {
        if let Some(raw_repo_root) = find_repo_root_fallback() {
            let repo_root = strip_windows_verbatim_prefix(raw_repo_root);
            #[cfg(target_os = "windows")]
            let venv_python = strip_windows_verbatim_prefix(repo_root.join(".venv").join("Scripts").join("python.exe"));
            #[cfg(not(target_os = "windows"))]
            let venv_python = repo_root.join(".venv").join("bin").join("python");

            let python_exe = if venv_python.is_file() {
                venv_python
            } else {
                #[cfg(target_os = "windows")]
                {
                    PathBuf::from("python")
                }
                #[cfg(not(target_os = "windows"))]
                {
                    PathBuf::from("python3")
                }
            };
            return Ok(RuntimePaths {
                python_exe,
                app_root: repo_root,
                ffmpeg_bin: None,
                data_dir,
                log_dir,
            });
        }
    }

    Err("Embedded Python runtime or bundled UI assets (frontend/dist/index.html) were not found. Reinstall BDF Studio using BDFStudio-Setup-x64.exe.".to_string())
}

fn allow_dev_repo_fallback() -> bool {
    cfg!(debug_assertions)
        || matches!(
            std::env::var("BDF_STUDIO_DEV_FALLBACK").ok().as_deref(),
            Some("1" | "true" | "TRUE")
        )
}

fn bundled_runtime_is_valid(bundled_python: &Path, bundled_app: &Path) -> bool {
    bundled_python.is_file()
        && bundled_app.join("bdf_studio").is_dir()
        && bundled_app.join("frontend").join("dist").join("index.html").is_file()
}

fn terminate_child_process(mut child: Child) {
    let pid = child.id();
    #[cfg(target_os = "windows")]
    {
        let mut tk = Command::new("taskkill");
        tk.args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW);
        let _ = tk.status();
        let _ = child.kill();
        let _ = child.wait();
    }
    #[cfg(not(target_os = "windows"))]
    {
        let pgid_target = format!("-{pid}");
        let _ = Command::new("kill")
            .args(["-TERM", &pgid_target])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let _ = Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let deadline = Instant::now() + Duration::from_millis(1500);
        let mut exited = false;
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                exited = true;
                break;
            }
            thread::sleep(Duration::from_millis(50));
        }
        if !exited {
            let _ = Command::new("kill")
                .args(["-KILL", &pgid_target])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status();
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn kill_child_process(shared: &SharedState) {
    let child = {
        let mut guard = match shared.child.lock() {
            Ok(g) => g,
            Err(_) => return,
        };
        guard.take()
    };
    if let Some(child) = child {
        terminate_child_process(child);
    }
}

fn stream_child_pipe<R: Read>(pipe: R, shared: Arc<SharedState>, log_file: PathBuf) {
    let mut reader = BufReader::new(pipe);
    let mut buf: Vec<u8> = Vec::with_capacity(512);
    loop {
        buf.clear();
        let n = match reader
            .by_ref()
            .take((MAX_PIPE_LINE_BYTES + 1) as u64)
            .read_until(b'\n', &mut buf)
        {
            Ok(0) => break,
            Ok(n) => n,
            Err(_) => break,
        };
        let mut truncated = false;
        if n > MAX_PIPE_LINE_BYTES && !buf.ends_with(b"\n") {
            buf.truncate(MAX_PIPE_LINE_BYTES);
            truncated = true;
            // Discard remaining bytes on this oversized line until the next newline or EOF.
            loop {
                match reader.fill_buf() {
                    Ok(b) if b.is_empty() => break,
                    Ok(b) => {
                        if let Some(nl_pos) = b.iter().position(|&c| c == b'\n') {
                            reader.consume(nl_pos + 1);
                            break;
                        }
                        let len = b.len();
                        reader.consume(len);
                    }
                    Err(_) => break,
                }
            }
        }
        let mut line = String::from_utf8_lossy(&buf)
            .trim_end_matches(['\r', '\n'])
            .to_string();
        if truncated {
            line.push_str(" [truncated]");
        }
        push_log(&shared, line, Some(&log_file));
    }
}

fn force_exit_app(app: &AppHandle, shared: &Arc<SharedState>) {
    shared.allow_main_close.store(true, Ordering::SeqCst);
    kill_child_process(shared);
    let app_handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        for (label, win) in app_handle.webview_windows() {
            if label != "main" {
                let _ = win.destroy();
            }
        }
        if let Some(main_win) = app_handle.get_webview_window("main") {
            let _ = main_win.destroy();
        }
        app_handle.exit(0);
    });
}

fn should_force_exit_on_double_click(has_unsaved_changes: bool, close_prompt_acked: bool) -> bool {
    !has_unsaved_changes && !close_prompt_acked
}

fn trigger_main_close_flow(app: AppHandle, shared: Arc<SharedState>) {
    if let Ok(mut guard) = shared.last_close_request.lock() {
        let double_click = guard
            .as_ref()
            .map(|prev| prev.elapsed() < Duration::from_secs(4))
            .unwrap_or(false);
        if shared.close_prompt_acked.load(Ordering::SeqCst) {
            return;
        }
        let dirty = shared.has_unsaved_changes.load(Ordering::SeqCst);
        if double_click && !shared.close_prompt_acked.load(Ordering::SeqCst) && should_force_exit_on_double_click(dirty, false) {
            *guard = None;
            drop(guard);
            force_exit_app(&app, &shared);
            return;
        }
        *guard = Some(Instant::now());
    }
    shared.close_prompt_acked.store(false, Ordering::SeqCst);
    let app_for_eval = app.clone();
    thread::spawn(move || {
        let app_handle = app_for_eval.clone();
        let _ = app_for_eval.run_on_main_thread(move || {
            if let Some(main_win) = app_handle.get_webview_window("main") {
                let _ = main_win.eval(CLOSE_REQUEST_HOOK_JS);
            }
        });
        let dirty = shared.has_unsaved_changes.load(Ordering::SeqCst);
        let wait_ticks = if dirty { 60 } else { 25 };
        for _ in 0..wait_ticks {
            if shared.allow_main_close.load(Ordering::SeqCst)
                || shared.close_prompt_acked.load(Ordering::SeqCst)
            {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        if !shared.allow_main_close.load(Ordering::SeqCst)
            && !shared.close_prompt_acked.load(Ordering::SeqCst)
            && should_force_exit_after_close_timeout(shared.has_unsaved_changes.load(Ordering::SeqCst))
        {
            force_exit_app(&app, &shared);
        }
    });
}

fn should_force_exit_after_close_timeout(has_unsaved_changes: bool) -> bool {
    !has_unsaved_changes
}

fn validate_health_response(raw: &str, expected_nonce: Option<&str>) -> bool {
    if !(raw.starts_with("HTTP/1.1 200") || raw.starts_with("HTTP/1.0 200")) {
        return false;
    }
    let Some(nonce) = expected_nonce.filter(|n| !n.trim().is_empty()) else {
        return true;
    };
    let body = raw
        .split_once("\r\n\r\n")
        .map(|(_, b)| b)
        .or_else(|| raw.split_once("\n\n").map(|(_, b)| b))
        .unwrap_or("");
    let Ok(parsed) = serde_json::from_str::<serde_json::Value>(body.trim()) else {
        return false;
    };
    parsed.get("ok").and_then(|v| v.as_bool()) == Some(true)
        && parsed.get("service").and_then(|v| v.as_str()) == Some("bdf-studio")
        && parsed.get("health_nonce").and_then(|v| v.as_str()) == Some(nonce)
}

fn probe_health_with_nonce(port: u16, expected_nonce: Option<&str>) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect_timeout(
        &match addr.parse() {
            Ok(a) => a,
            Err(_) => return false,
        },
        Duration::from_millis(400),
    ) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(2000)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(1000)));
    let req = format!("GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut response = Vec::with_capacity(512);
    let mut buf = [0u8; 1024];
    while response.len() < 4096 {
        match stream.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => response.extend_from_slice(&buf[..n]),
            Err(_) => break,
        }
    }
    if response.is_empty() {
        return false;
    }
    let text = String::from_utf8_lossy(&response);
    validate_health_response(&text, expected_nonce)
}

fn probe_health(port: u16) -> bool {
    probe_health_with_nonce(port, None)
}

fn set_status(shared: &SharedState, ready: bool, progress: f32, message: &str, error: &str, port: u16) {
    if let Ok(mut st) = shared.status.lock() {
        st.ready = ready;
        st.progress = progress;
        st.message = message.to_string();
        st.error = if error.is_empty() {
            String::new()
        } else {
            redact_log_line(error)
        };
        st.port = port;
        st.base_url = if port > 0 {
            format!("http://127.0.0.1:{port}")
        } else {
            String::new()
        };
    }
}

fn open_file_handoff_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("runtime").join("open_file_handoff")
}

fn enqueue_open_file_handoff(data_dir: &Path, file_path: &str) -> Result<PathBuf, String> {
    let dir = open_file_handoff_dir(data_dir);
    fs::create_dir_all(&dir).map_err(|e| format!("failed to create handoff dir: {e}"))?;
    let nonce = generate_desktop_token_checked()?;
    let pid = std::process::id();
    let tmp_path = dir.join(format!(".handoff-{pid}-{nonce}.tmp"));
    let final_path = dir.join(format!("open-{pid}-{nonce}.req"));
    fs::write(&tmp_path, file_path.as_bytes()).map_err(|e| format!("failed to write handoff request: {e}"))?;
    fs::rename(&tmp_path, &final_path).map_err(|e| {
        let _ = fs::remove_file(&tmp_path);
        format!("failed to publish handoff request: {e}")
    })?;
    Ok(final_path)
}

fn drain_open_file_handoff(data_dir: &Path) -> Vec<String> {
    let dir = open_file_handoff_dir(data_dir);
    let Ok(entries) = fs::read_dir(&dir) else {
        return Vec::new();
    };
    let mut files: Vec<PathBuf> = entries
        .filter_map(|e| e.ok().map(|entry| entry.path()))
        .filter(|p| p.extension().and_then(|s| s.to_str()) == Some("req"))
        .collect();
    files.sort();
    let mut paths = Vec::new();
    for req_path in files {
        if let Ok(raw) = fs::read_to_string(&req_path) {
            let trimmed = raw.trim();
            if !trimmed.is_empty() {
                paths.push(trimmed.to_string());
            }
        }
        let _ = fs::remove_file(&req_path);
    }
    paths
}

fn spawn_open_file_handoff_watcher(app: AppHandle, shared: Arc<SharedState>, data_dir: PathBuf) {
    thread::spawn(move || {
        loop {
            thread::sleep(Duration::from_millis(350));
            if shared.allow_main_close.load(Ordering::SeqCst) {
                break;
            }
            let requests = drain_open_file_handoff(&data_dir);
            if requests.is_empty() {
                continue;
            }
            for file_path in requests {
                if let Ok(mut g) = shared.open_file_arg.lock() {
                    *g = Some(file_path.clone());
                }
                let app_handle = app.clone();
                let payload_json = serde_json::to_string(&file_path).unwrap_or_else(|_| "\"\"".to_string());
                let _ = app.run_on_main_thread(move || {
                    if let Some(main_win) = app_handle.get_webview_window("main") {
                        let _ = main_win.unminimize();
                        let _ = main_win.show();
                        let _ = main_win.set_focus();
                        let js = format!(
                            "try {{ window.dispatchEvent(new CustomEvent('bdf-desktop-open-file', {{ detail: {{ path: {payload_json} }} }})); }} catch (_e) {{}}"
                        );
                        let _ = main_win.eval(&js);
                    }
                });
            }
        }
    });
}

fn spawn_backend_supervisor(app: AppHandle, shared: Arc<SharedState>) {
    thread::spawn(move || {
        let generation = match shared.generation.lock() {
            Ok(mut g) => {
                *g += 1;
                *g
            }
            Err(_) => return,
        };

        kill_child_process(&shared);
        set_status(&shared, false, 0.12, "正在准备声音工作站环境… / Preparing audio workstation…", "", 0);

        let paths = match resolve_runtime_paths(&app) {
            Ok(p) => p,
            Err(err) => {
                set_status(&shared, false, 0.12, "无法找到本地引擎运行时 / Runtime missing", &err, 0);
                return;
            }
        };

        if let Ok(mut d) = shared.data_dir.lock() {
            *d = Some(paths.data_dir.clone());
        }
        if let Ok(mut l) = shared.log_dir.lock() {
            *l = Some(paths.log_dir.clone());
        }

        let log_file = paths.log_dir.join("desktop_sidecar.log");
        let mut acquired_fresh_lock = false;
        if let Ok(mut lock_guard) = shared.instance_lock.lock() {
            if lock_guard.is_none() {
                let lock_path = paths.data_dir.join("runtime").join("tauri_instance.lock");
                match InstanceLockGuard::acquire(lock_path) {
                    Ok(guard) => {
                        *lock_guard = Some(guard);
                        acquired_fresh_lock = true;
                    }
                    Err(err) => {
                        // Forward file-association open request to the running primary instance (TAURI-01).
                        let forwarded_file = shared.open_file_arg.lock().ok().and_then(|mut g| g.take());
                        if let Some(file_path) = forwarded_file {
                            match enqueue_open_file_handoff(&paths.data_dir, &file_path) {
                                Ok(_) => {
                                    push_log(
                                        &shared,
                                        format!("[BDF Studio] Forwarded file open request to running instance: {file_path}"),
                                        Some(&log_file),
                                    );
                                    force_exit_app(&app, &shared);
                                    return;
                                }
                                Err(handoff_err) => {
                                    push_log(&shared, format!("[BDF Studio] Handoff failed: {handoff_err}"), Some(&log_file));
                                }
                            }
                        }
                        push_log(&shared, &err, Some(&log_file));
                        set_status(
                            &shared,
                            false,
                            0.12,
                            "已有另一个 BDF Studio 窗口正在运行 / Another BDF Studio instance is running",
                            &err,
                            0,
                        );
                        return;
                    }
                }
            }
        }
        if acquired_fresh_lock {
            spawn_open_file_handoff_watcher(app.clone(), Arc::clone(&shared), paths.data_dir.clone());
        }

        push_log(
            &shared,
            format!(
                "[BDF Studio] Starting sidecar python={} app_root={} data_dir={}",
                paths.python_exe.display(),
                paths.app_root.display(),
                paths.data_dir.display()
            ),
            Some(&log_file),
        );

        let port = pick_free_port();
        let health_nonce = match generate_desktop_token_checked() {
            Ok(nonce) => nonce,
            Err(err) => {
                push_log(&shared, &err, Some(&log_file));
                set_status(&shared, false, 0.35, "安全令牌生成失败 / CSPRNG failed", &err, 0);
                return;
            }
        };
        set_status(&shared, false, 0.35, "正在静默拉起本地音频引擎… / Starting local audio engine…", "", port);

        let mut cmd = Command::new(&paths.python_exe);
        cmd.current_dir(&paths.app_root)
            .args(["-m", "bdf_studio.server.app", "--host", "127.0.0.1", "--port", &port.to_string()])
            .env("PYTHONPATH", &paths.app_root)
            .env("PYTHONNOUSERSITE", "1")
            .env_remove("PYTHONHOME")
            .env("BDF_STUDIO_PORT", port.to_string())
            .env("BDF_STUDIO_HOST", "127.0.0.1")
            .env("BDF_STUDIO_DATA_DIR", &paths.data_dir)
            .env("BDF_STUDIO_FRONTEND_DIST", paths.app_root.join("frontend").join("dist"))
            .env("BDF_STUDIO_DESKTOP_SHELL", "tauri")
            .env("BDF_STUDIO_DESKTOP_TOKEN", &shared.desktop_token)
            .env("BDF_STUDIO_HEALTH_NONCE", &health_nonce)
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if let Some(ff_bin) = &paths.ffmpeg_bin {
            let prev = std::env::var_os("PATH").unwrap_or_default();
            let mut joined = std::ffi::OsString::from(ff_bin.as_os_str());
            #[cfg(target_os = "windows")]
            joined.push(";");
            #[cfg(not(target_os = "windows"))]
            joined.push(":");
            joined.push(prev);
            cmd.env("PATH", joined);
        }

        #[cfg(target_os = "windows")]
        cmd.creation_flags(CREATE_NO_WINDOW);
        #[cfg(not(target_os = "windows"))]
        cmd.process_group(0);

        if shared.allow_main_close.load(Ordering::SeqCst)
            || shared.generation.lock().map(|g| *g != generation).unwrap_or(true)
        {
            return;
        }

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(err) => {
                let msg = format!("Failed to spawn BDF Studio sidecar: {err}");
                push_log(&shared, &msg, Some(&log_file));
                set_status(&shared, false, 0.35, "本地引擎启动失败 / Engine launch failed", &msg, port);
                return;
            }
        };

        #[cfg(target_os = "windows")]
        if let Ok(mut job_guard) = shared.sidecar_job.lock() {
            if job_guard.is_none() {
                *job_guard = SidecarJobObject::new().ok();
            }
            if let Some(job) = job_guard.as_ref() {
                if let Err(err) = job.assign_child(&child) {
                    push_log(
                        &shared,
                        format!("[BDF Studio] Warning: failed to bind sidecar to Job Object: {err}"),
                        Some(&log_file),
                    );
                }
            }
        }

        if let Some(stdout) = child.stdout.take() {
            let s_clone = Arc::clone(&shared);
            let log_clone = log_file.clone();
            thread::spawn(move || {
                stream_child_pipe(stdout, s_clone, log_clone);
            });
        }
        if let Some(stderr) = child.stderr.take() {
            let s_clone = Arc::clone(&shared);
            let log_clone = log_file.clone();
            thread::spawn(move || {
                stream_child_pipe(stderr, s_clone, log_clone);
            });
        }

        let (superseded, replaced_child) = match shared.generation.lock() {
            Ok(g) if *g == generation && !shared.allow_main_close.load(Ordering::SeqCst) => {
                let prev = shared.child.lock().ok().and_then(|mut guard| guard.replace(child));
                (false, prev)
            }
            _ => (true, Some(child)),
        };
        if let Some(stale) = replaced_child {
            terminate_child_process(stale);
        }
        if superseded {
            return;
        }

        let start = Instant::now();
        let timeout = Duration::from_secs(60);
        let mut became_ready = false;
        let mut splash_url: Option<tauri::Url> = None;
        while start.elapsed() < timeout {
            if shared.allow_main_close.load(Ordering::SeqCst) {
                kill_child_process(&shared);
                return;
            }
            if shared.generation.lock().map(|g| *g != generation).unwrap_or(true) {
                return;
            }
            if let Ok(mut guard) = shared.child.lock() {
                if let Some(c) = guard.as_mut() {
                    if let Ok(Some(exit_status)) = c.try_wait() {
                        let tail = shared
                            .logs
                            .lock()
                            .map(|q| q.iter().rev().take(6).cloned().collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join(" | "))
                            .unwrap_or_default();
                        let err = format!("Sidecar exited early ({exit_status}). {tail}");
                        push_log(&shared, &err, Some(&log_file));
                        set_status(&shared, false, 0.5, "引擎意外退出 / Sidecar exited", &err, port);
                        return;
                    }
                }
            }
            if probe_health_with_nonce(port, Some(&health_nonce)) {
                if shared.allow_main_close.load(Ordering::SeqCst) {
                    kill_child_process(&shared);
                    return;
                }
                if shared.generation.lock().map(|g| *g != generation).unwrap_or(true) {
                    return;
                }
                set_status(&shared, true, 1.0, "工作站已就绪，正在进入 BDF Studio… / Ready!", "", port);
                let target_str = format!("http://127.0.0.1:{port}/?desktop=1&shell=tauri&chrome=frameless");
                if let Ok(url) = tauri::Url::parse(&target_str) {
                    if let Some(main_win) = app.get_webview_window("main") {
                        if let Ok(current_url) = main_win.url() {
                            if current_url.scheme() == "tauri" || current_url.host_str() == Some("tauri.localhost") {
                                splash_url = Some(current_url);
                            }
                        }
                        let _ = main_win.navigate(url);
                    }
                }
                became_ready = true;
                break;
            }
            let frac = 0.42 + 0.50 * (start.elapsed().as_secs_f32() / 15.0).min(1.0);
            set_status(&shared, false, frac, "正在加载工作站模块… / Loading workstation modules…", "", port);
            thread::sleep(Duration::from_millis(250));
        }

        if !became_ready {
            let timeout_msg = "Timed out waiting 60s for local BDF Studio engine health check.";
            kill_child_process(&shared);
            push_log(&shared, timeout_msg, Some(&log_file));
            set_status(&shared, false, 0.9, "启动超时，可展开技术日志排查 / Startup timed out", timeout_msg, port);
            return;
        }

        // Post-ready liveness watch: detect unexpected sidecar crashes instead of leaving a dead UI.
        loop {
            thread::sleep(Duration::from_secs(2));
            if shared.allow_main_close.load(Ordering::SeqCst) {
                kill_child_process(&shared);
                return;
            }
            if shared.generation.lock().map(|g| *g != generation).unwrap_or(true) {
                return;
            }
            let exited_status = {
                let Ok(mut guard) = shared.child.lock() else {
                    return;
                };
                match guard.as_mut() {
                    Some(c) => match c.try_wait() {
                        Ok(Some(status)) => {
                            let _ = guard.take();
                            Some(status)
                        }
                        Ok(None) => None,
                        Err(_) => None,
                    },
                    None => return,
                }
            };
            if let Some(exit_status) = exited_status {
                let tail = shared
                    .logs
                    .lock()
                    .map(|q| q.iter().rev().take(6).cloned().collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join(" | "))
                    .unwrap_or_default();
                let err = format!("Sidecar exited unexpectedly after startup ({exit_status}). {tail}");
                push_log(&shared, &err, Some(&log_file));
                set_status(
                    &shared,
                    false,
                    0.0,
                    "本地引擎意外退出，请重试启动 / Local engine exited unexpectedly",
                    &err,
                    port,
                );
                let fallback_splash = if cfg!(target_os = "windows") {
                    "http://tauri.localhost/index.html"
                } else {
                    "tauri://localhost/index.html"
                };
                if let Some(recovery_url) = splash_url.clone().or_else(|| tauri::Url::parse(fallback_splash).ok()) {
                    if let Some(main_win) = app.get_webview_window("main") {
                        let _ = main_win.navigate(recovery_url);
                    }
                }
                for (win_label, win) in app.webview_windows() {
                    if win_label.starts_with("sub_") {
                        let _ = win.destroy();
                    }
                }
                return;
            }
        }
    });
}

fn parse_filter_extensions(patterns: &[String]) -> Vec<String> {
    let mut exts: Vec<String> = Vec::new();
    for raw in patterns {
        let mut cursor = raw.as_str();
        while let Some(idx) = cursor.find("*.") {
            let rest = &cursor[idx + 2..];
            let token_len = rest
                .find(|c: char| !c.is_ascii_alphanumeric() && c != '_' && c != '-')
                .unwrap_or(rest.len());
            let ext = &rest[..token_len];
            if !ext.is_empty() && !exts.iter().any(|e| e.eq_ignore_ascii_case(ext)) {
                exts.push(ext.to_ascii_lowercase());
            }
            cursor = &rest[token_len..];
        }
    }
    exts
}

fn subwindow_spec(kind: &str) -> (&'static str, f64, f64) {
    match kind {
        "mixer" => ("BDF Studio Mixer", 980.0, 560.0),
        "video" => ("BDF Studio Video Monitor", 860.0, 620.0),
        "setup" => ("BDF Studio AI Engine Setup", 560.0, 680.0),
        "jobs" => ("BDF Studio Render Jobs", 540.0, 620.0),
        _ => ("BDF Studio", 800.0, 600.0),
    }
}

#[tauri::command]
fn get_backend_status(state: State<'_, Arc<SharedState>>) -> BackendStatusPayload {
    state
        .status
        .lock()
        .map(|s| s.clone())
        .unwrap_or_else(|_| BackendStatusPayload {
            ready: false,
            progress: 0.0,
            message: "State unavailable".to_string(),
            error: "Internal state lock error".to_string(),
            port: 0,
            base_url: String::new(),
        })
}

#[tauri::command]
fn get_startup_logs(state: State<'_, Arc<SharedState>>) -> Vec<String> {
    state
        .logs
        .lock()
        .map(|q| q.iter().map(|line| redact_log_line(line)).collect())
        .unwrap_or_default()
}

#[tauri::command]
fn retry_backend_start(app: AppHandle, state: State<'_, Arc<SharedState>>) {
    spawn_backend_supervisor(app, Arc::clone(state.inner()));
}

#[tauri::command]
async fn open_startup_log_dir(app: AppHandle, state: State<'_, Arc<SharedState>>) -> Result<(), String> {
    let dir = state
        .log_dir
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .ok_or_else(|| "Log directory unavailable".to_string())?;
    app.opener()
        .open_path(dir.to_string_lossy().to_string(), None::<&str>)
        .map_err(|e| e.to_string())
}

#[tauri::command]
fn take_initial_open_file(state: State<'_, Arc<SharedState>>) -> Option<String> {
    state.open_file_arg.lock().ok().and_then(|mut g| g.take())
}

#[tauri::command]
fn get_desktop_token(state: State<'_, Arc<SharedState>>) -> String {
    state.desktop_token.clone()
}

#[tauri::command]
fn desktop_set_dirty(state: State<'_, Arc<SharedState>>, dirty: bool) {
    state.has_unsaved_changes.store(dirty, Ordering::SeqCst);
    if !dirty {
        state.close_prompt_acked.store(false, Ordering::SeqCst);
        if let Ok(mut guard) = state.last_close_request.lock() {
            *guard = None;
        }
    }
}

#[tauri::command]
fn desktop_ack_close_prompt(state: State<'_, Arc<SharedState>>) {
    state.close_prompt_acked.store(true, Ordering::SeqCst);
}

#[tauri::command]
fn desktop_start_dragging(window: tauri::WebviewWindow) -> Result<(), String> {
    window.start_dragging().map_err(|e| e.to_string())
}

#[tauri::command]
fn desktop_set_zoom(window: tauri::WebviewWindow, zoom: f64) -> Result<f64, String> {
    let clamped = if zoom.is_finite() { zoom.clamp(0.75, 2.0) } else { 1.0 };
    window.set_zoom(clamped).map_err(|e| e.to_string())?;
    Ok(clamped)
}

#[tauri::command]
fn desktop_window_state(window: tauri::WebviewWindow) -> WindowControlResult {
    let minimized = window.is_minimized().ok();
    let maximized = window.is_maximized().ok();
    WindowControlResult {
        ok: true,
        error: None,
        minimized,
        maximized,
        frameless: Some(true),
        closed: Some(false),
    }
}

#[tauri::command]
fn desktop_minimize(window: tauri::WebviewWindow) -> WindowControlResult {
    if let Err(err) = window.minimize() {
        return WindowControlResult {
            ok: false,
            error: Some(err.to_string()),
            minimized: None,
            maximized: None,
            frameless: Some(true),
            closed: None,
        };
    }
    WindowControlResult {
        ok: true,
        error: None,
        minimized: Some(true),
        maximized: window.is_maximized().ok(),
        frameless: Some(true),
        closed: Some(false),
    }
}

#[tauri::command]
fn desktop_toggle_maximize(window: tauri::WebviewWindow) -> WindowControlResult {
    let was_max = window.is_maximized().unwrap_or(false);
    let res = if was_max { window.unmaximize() } else { window.maximize() };
    if let Err(err) = res {
        return WindowControlResult {
            ok: false,
            error: Some(err.to_string()),
            minimized: None,
            maximized: Some(was_max),
            frameless: Some(true),
            closed: None,
        };
    }
    WindowControlResult {
        ok: true,
        error: None,
        minimized: Some(false),
        maximized: Some(!was_max),
        frameless: Some(true),
        closed: Some(false),
    }
}

#[tauri::command]
fn desktop_close(
    app: AppHandle,
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
) -> WindowControlResult {
    if window.label() == "main" {
        let ready = state.status.lock().map(|s| s.ready).unwrap_or(false);
        let dirty = state.has_unsaved_changes.load(Ordering::SeqCst);
        if ready && dirty && !state.allow_main_close.load(Ordering::SeqCst) {
            trigger_main_close_flow(app, Arc::clone(state.inner()));
            return WindowControlResult {
                ok: true,
                error: None,
                minimized: None,
                maximized: None,
                frameless: Some(true),
                closed: Some(false),
            };
        }
        let shared_clone = Arc::clone(state.inner());
        let app_clone = app.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(60));
            force_exit_app(&app_clone, &shared_clone);
        });
        return WindowControlResult {
            ok: true,
            error: None,
            minimized: None,
            maximized: None,
            frameless: Some(true),
            closed: Some(true),
        };
    }
    let _ = window.destroy();
    WindowControlResult {
        ok: true,
        error: None,
        minimized: None,
        maximized: None,
        frameless: Some(true),
        closed: Some(true),
    }
}

#[tauri::command]
fn desktop_set_title(window: tauri::WebviewWindow, title: String) -> Result<(), String> {
    window.set_title(&title).map_err(|e| e.to_string())
}

#[tauri::command]
async fn desktop_open_subwindow(
    app: AppHandle,
    state: State<'_, Arc<SharedState>>,
    kind: String,
    project_id: Option<String>,
) -> Result<bool, String> {
    let normalized_kind = kind.trim().to_ascii_lowercase();
    if !matches!(normalized_kind.as_str(), "mixer" | "video" | "setup" | "jobs") {
        return Err(format!("Unsupported subwindow kind: {kind}"));
    }
    let label = format!("sub_{normalized_kind}");
    let (ready, port) = state.status.lock().map(|s| (s.ready, s.port)).unwrap_or((false, 0));
    if !ready || port == 0 {
        return Err("Backend is not ready yet".to_string());
    }
    let (title, width, height) = subwindow_spec(&normalized_kind);
    let mut url = tauri::Url::parse(&format!("http://127.0.0.1:{port}/")).map_err(|e| e.to_string())?;
    {
        let mut qp = url.query_pairs_mut();
        qp.append_pair("desktop", "1");
        qp.append_pair("shell", "tauri");
        qp.append_pair("chrome", "frameless");
        qp.append_pair("window", &normalized_kind);
        if let Some(pid) = project_id.as_deref().map(str::trim).filter(|p| !p.is_empty()) {
            qp.append_pair("project", pid);
        }
    }
    if let Some(existing) = app.get_webview_window(&label) {
        let requested_project = project_id
            .as_deref()
            .map(str::trim)
            .filter(|p| !p.is_empty());
        let existing_url = existing.url().ok();
        let port_changed = existing_url.as_ref().and_then(|u| u.port()) != Some(port);
        let existing_project = existing_url.as_ref().and_then(|u| {
            u.query_pairs()
                .find(|(k, _)| k == "project")
                .map(|(_, v)| v.into_owned())
        });
        let project_changed = existing_project.as_deref() != requested_project;
        if port_changed || project_changed {
            let _ = existing.navigate(url);
        }
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        return Ok(true);
    }
    let builder = WebviewWindowBuilder::new(&app, label, WebviewUrl::External(url))
        .title(title)
        .inner_size(width, height)
        .center()
        .decorations(false)
        .shadow(true)
        .zoom_hotkeys_enabled(true)
        .on_navigation(|nav_url| is_allowed_navigation_url(nav_url));
    #[cfg(target_os = "windows")]
    let builder = apply_optional_cdp_options(builder);
    builder.build().map_err(|e| e.to_string())?;
    Ok(true)
}

#[cfg(target_os = "windows")]
fn apply_optional_cdp_options<'a, R: tauri::Runtime, M: Manager<R>>(
    mut builder: WebviewWindowBuilder<'a, R, M>,
) -> WebviewWindowBuilder<'a, R, M> {
    if let Some(cdp_port) = std::env::var("BDF_STUDIO_WEBVIEW2_CDP_PORT")
        .ok()
        .and_then(|v| v.trim().parse::<u16>().ok())
        .filter(|p| *p >= 1024)
    {
        builder = builder.additional_browser_args(&format!(
            "--disable-features=msWebOOUI,msPdfOOUI --remote-debugging-port={cdp_port}"
        ));
        if let Some(dir) = std::env::var_os("BDF_STUDIO_WEBVIEW2_DATA_DIR")
            .filter(|v| !v.is_empty())
        {
            builder = builder.data_directory(PathBuf::from(dir));
        }
    }
    builder
}

#[tauri::command]
async fn desktop_close_subwindow(app: AppHandle, kind: String) -> Result<(), String> {
    let label = format!("sub_{}", kind.trim().to_ascii_lowercase());
    if let Some(win) = app.get_webview_window(&label) {
        let _ = win.close();
    }
    Ok(())
}

#[tauri::command]
async fn desktop_open_file_dialog(app: AppHandle, payload: FileDialogRequestPayload) -> FileDialogResultPayload {
    let mut dialog = app.dialog().file();
    if let Some(dir) = payload.directory.as_deref().filter(|d| !d.trim().is_empty()) {
        dialog = dialog.set_directory(dir);
    }
    if let Some(types) = payload.file_types.as_deref() {
        let exts = parse_filter_extensions(types);
        if !exts.is_empty() {
            let ext_refs: Vec<&str> = exts.iter().map(String::as_str).collect();
            dialog = dialog.add_filter("Supported Files", &ext_refs);
        }
    }
    if payload.allow_multiple.unwrap_or(false) {
        let selected = dialog.blocking_pick_files();
        let paths: Vec<String> = selected
            .unwrap_or_default()
            .into_iter()
            .map(|p| p.to_string())
            .collect();
        return FileDialogResultPayload {
            ok: true,
            canceled: paths.is_empty(),
            path: paths.first().cloned(),
            paths,
            error: None,
        };
    }
    let selected = dialog.blocking_pick_file().map(|p| p.to_string());
    let paths = selected.iter().cloned().collect::<Vec<_>>();
    FileDialogResultPayload {
        ok: true,
        canceled: paths.is_empty(),
        path: selected,
        paths,
        error: None,
    }
}

#[tauri::command]
async fn desktop_open_folder_dialog(app: AppHandle, payload: FileDialogRequestPayload) -> FileDialogResultPayload {
    let mut dialog = app.dialog().file();
    if let Some(dir) = payload.directory.as_deref().filter(|d| !d.trim().is_empty()) {
        dialog = dialog.set_directory(dir);
    }
    let selected = dialog.blocking_pick_folder().map(|p| p.to_string());
    let paths = selected.iter().cloned().collect::<Vec<_>>();
    FileDialogResultPayload {
        ok: true,
        canceled: paths.is_empty(),
        path: selected,
        paths,
        error: None,
    }
}

#[tauri::command]
async fn desktop_save_file_dialog(app: AppHandle, payload: FileDialogRequestPayload) -> FileDialogResultPayload {
    let mut dialog = app.dialog().file();
    if let Some(dir) = payload.directory.as_deref().filter(|d| !d.trim().is_empty()) {
        dialog = dialog.set_directory(dir);
    }
    if let Some(name) = payload.save_filename.as_deref().filter(|n| !n.trim().is_empty()) {
        dialog = dialog.set_file_name(name);
    }
    if let Some(types) = payload.file_types.as_deref() {
        let exts = parse_filter_extensions(types);
        if !exts.is_empty() {
            let ext_refs: Vec<&str> = exts.iter().map(String::as_str).collect();
            dialog = dialog.add_filter("Export Files", &ext_refs);
        }
    }
    let selected = dialog.blocking_save_file().map(|p| p.to_string());
    let paths = selected.iter().cloned().collect::<Vec<_>>();
    FileDialogResultPayload {
        ok: true,
        canceled: paths.is_empty(),
        path: selected,
        paths,
        error: None,
    }
}

#[tauri::command]
async fn desktop_reveal_path(app: AppHandle, path: String) -> RevealResultPayload {
    let target = PathBuf::from(&path);
    if target.is_dir() {
        match app.opener().open_path(path.as_str(), None::<&str>) {
            Ok(()) => RevealResultPayload {
                ok: true,
                path,
                mode: "folder".to_string(),
                error: None,
            },
            Err(err) => RevealResultPayload {
                ok: false,
                path,
                mode: "folder".to_string(),
                error: Some(err.to_string()),
            },
        }
    } else {
        match app.opener().reveal_item_in_dir(&target) {
            Ok(()) => RevealResultPayload {
                ok: true,
                path,
                mode: "select".to_string(),
                error: None,
            },
            Err(err) => RevealResultPayload {
                ok: false,
                path,
                mode: "select".to_string(),
                error: Some(err.to_string()),
            },
        }
    }
}

#[tauri::command]
async fn desktop_resolve_close(
    app: AppHandle,
    state: State<'_, Arc<SharedState>>,
    action: String,
) -> Result<serde_json::Value, String> {
    let normalized = action.trim().to_ascii_lowercase();
    match normalized.as_str() {
        "cancel" => {
            state.allow_main_close.store(false, Ordering::SeqCst);
            state.close_prompt_acked.store(false, Ordering::SeqCst);
            if let Ok(mut guard) = state.last_close_request.lock() {
                *guard = None;
            }
            Ok(serde_json::json!({ "ok": true, "cancelled": true }))
        }
        "close" | "exit" | "exit_without_saving" | "discard" => {
            state.allow_main_close.store(true, Ordering::SeqCst);
            let shared_clone = Arc::clone(state.inner());
            let app_clone = app.clone();
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(60));
                force_exit_app(&app_clone, &shared_clone);
            });
            Ok(serde_json::json!({ "ok": true }))
        }
        _ => Ok(serde_json::json!({ "ok": false, "error": format!("unsupported close action: {action}") })),
    }
}

fn normalize_open_file_arg(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() || trimmed.starts_with('-') {
        return None;
    }
    let path = Path::new(trimmed);
    if !path.exists() {
        return None;
    }
    let resolved = fs::canonicalize(path)
        .or_else(|_| std::env::current_dir().map(|cwd| cwd.join(path)))
        .unwrap_or_else(|_| path.to_path_buf());
    Some(strip_windows_verbatim_prefix(resolved).to_string_lossy().to_string())
}

pub fn run() {
    let shared = Arc::new(SharedState::default());
    if let Some(arg) = std::env::args().nth(1) {
        if let Some(normalized) = normalize_open_file_arg(&arg) {
            if let Ok(mut g) = shared.open_file_arg.lock() {
                *g = Some(normalized);
            }
        }
    }

    let app = tauri::Builder::default()
        .manage(Arc::clone(&shared))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .invoke_handler(tauri::generate_handler![
            get_backend_status,
            get_startup_logs,
            retry_backend_start,
            open_startup_log_dir,
            take_initial_open_file,
            get_desktop_token,
            desktop_set_dirty,
            desktop_ack_close_prompt,
            desktop_start_dragging,
            desktop_set_zoom,
            desktop_window_state,
            desktop_minimize,
            desktop_toggle_maximize,
            desktop_close,
            desktop_set_title,
            desktop_open_subwindow,
            desktop_close_subwindow,
            desktop_open_file_dialog,
            desktop_open_folder_dialog,
            desktop_save_file_dialog,
            desktop_reveal_path,
            desktop_resolve_close,
        ])
        .on_window_event(|window, event| {
            if window.label() == "main" {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    let state = window.state::<Arc<SharedState>>();
                    let ready = state.status.lock().map(|s| s.ready).unwrap_or(false);
                    let dirty = state.has_unsaved_changes.load(Ordering::SeqCst);
                    if !state.allow_main_close.load(Ordering::SeqCst) && ready && dirty {
                        api.prevent_close();
                        trigger_main_close_flow(window.app_handle().clone(), Arc::clone(state.inner()));
                    } else {
                        state.allow_main_close.store(true, Ordering::SeqCst);
                        for (label, win) in window.app_handle().webview_windows() {
                            if label != "main" {
                                let _ = win.destroy();
                            }
                        }
                    }
                }
            }
        })
        .setup(|app| {
            let win_cfg = app
                .config()
                .app
                .windows
                .first()
                .cloned()
                .ok_or_else(|| std::io::Error::new(std::io::ErrorKind::NotFound, "missing main window config"))?;
            let main_builder = WebviewWindowBuilder::from_config(app.handle(), &win_cfg)?
                .on_navigation(|nav_url| is_allowed_navigation_url(nav_url));
            #[cfg(target_os = "windows")]
            let main_builder = apply_optional_cdp_options(main_builder);
            main_builder.build()?;
            let state = app.state::<Arc<SharedState>>();
            spawn_backend_supervisor(app.handle().clone(), Arc::clone(state.inner()));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building BDF Studio desktop application");

    let exit_shared = Arc::clone(&shared);
    app.run(move |_app_handle, event| {
        if let RunEvent::Exit = event {
            exit_shared.allow_main_close.store(true, Ordering::SeqCst);
            if let Ok(mut gen_guard) = exit_shared.generation.lock() {
                *gen_guard = gen_guard.wrapping_add(1);
            }
            kill_child_process(&exit_shared);
            if let Ok(mut lock_guard) = exit_shared.instance_lock.lock() {
                *lock_guard = None;
            }
        }
    });
}

#[cfg(test)]
mod tests {
    #[test]
    fn desktop_commands_and_window_controls_are_allowed_for_localhost_and_local_origins() {
        let mut ctx: tauri::Context<tauri::Wry> = tauri::generate_context!();
        let authority = ctx.runtime_authority_mut();

        let local_origin = tauri::ipc::Origin::Local;
        let remote_main = tauri::ipc::Origin::Remote {
            url: tauri::Url::parse("http://127.0.0.1:54321/?desktop=1&shell=tauri&chrome=frameless")
                .expect("valid loopback main url"),
        };
        let remote_sub = tauri::ipc::Origin::Remote {
            url: tauri::Url::parse(
                "http://127.0.0.1:54321/?desktop=1&shell=tauri&chrome=frameless&window=setup&project=p1",
            )
            .expect("valid loopback subwindow url"),
        };
        let untrusted = tauri::ipc::Origin::Remote {
            url: tauri::Url::parse("https://evil.example.com/").expect("valid untrusted url"),
        };

        let custom_commands = [
            "get_backend_status",
            "get_startup_logs",
            "retry_backend_start",
            "open_startup_log_dir",
            "take_initial_open_file",
            "get_desktop_token",
            "desktop_set_dirty",
            "desktop_ack_close_prompt",
            "desktop_start_dragging",
            "desktop_set_zoom",
            "desktop_window_state",
            "desktop_minimize",
            "desktop_toggle_maximize",
            "desktop_close",
            "desktop_set_title",
            "desktop_open_subwindow",
            "desktop_close_subwindow",
            "desktop_open_file_dialog",
            "desktop_open_folder_dialog",
            "desktop_save_file_dialog",
            "desktop_reveal_path",
            "desktop_resolve_close",
        ];

        for cmd in custom_commands {
            assert!(
                authority.resolve_access(cmd, "main", "main", &local_origin).is_some(),
                "{cmd} should be allowed for local splash origin"
            );
            assert!(
                authority.resolve_access(cmd, "main", "main", &remote_main).is_some(),
                "{cmd} should be allowed for localhost main origin"
            );
            assert!(
                authority
                    .resolve_access(cmd, "sub_setup", "sub_setup", &remote_sub)
                    .is_some(),
                "{cmd} should be allowed for localhost subwindow origin"
            );
            assert!(
                authority.resolve_access(cmd, "main", "main", &untrusted).is_none(),
                "{cmd} must be denied for untrusted remote origin"
            );
        }

        for core_cmd in [
            "plugin:window|start_dragging",
            "plugin:window|internal_toggle_maximize",
            "plugin:window|toggle_maximize",
            "plugin:window|minimize",
            "plugin:window|close",
            "plugin:webview|set_webview_zoom",
        ] {
            assert!(
                authority.resolve_access(core_cmd, "main", "main", &remote_main).is_some(),
                "{core_cmd} should be allowed for localhost main origin"
            );
        }
    }

    #[test]
    fn strip_windows_verbatim_str_handles_cjk_unc_normal_and_long_paths() {
        let cjk = r"\\?\C:\Users\李家华\AppData\Local\BDF Studio\resources\runtime\python\python.exe";
        assert_eq!(
            super::strip_windows_verbatim_str(cjk),
            r"C:\Users\李家华\AppData\Local\BDF Studio\resources\runtime\python\python.exe"
        );

        let unc = r"\\?\UNC\server\share\dir";
        assert_eq!(super::strip_windows_verbatim_str(unc), r"\\server\share\dir");

        let normal = r"C:\Users\Alice\AppData\Local\BDF Studio";
        assert_eq!(super::strip_windows_verbatim_str(normal), normal);

        let long_rest = format!(r"C:\{}\python.exe", "a".repeat(250));
        let long_verbatim = format!(r"\\?\{long_rest}");
        assert_eq!(super::strip_windows_verbatim_str(&long_verbatim), long_verbatim);
    }

    struct TempDir {
        path: std::path::PathBuf,
    }

    impl TempDir {
        fn new(tag: &str) -> Self {
            use std::sync::atomic::{AtomicU64, Ordering};
            static NEXT_ID: AtomicU64 = AtomicU64::new(0);
            let seq = NEXT_ID.fetch_add(1, Ordering::SeqCst);
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            let path = std::env::temp_dir().join(format!(
                "bdf_studio_unit_{tag}_{}_{seq}_{nanos}",
                std::process::id()
            ));
            std::fs::create_dir_all(&path).expect("create isolated test temp dir");
            Self { path }
        }

        fn path(&self) -> &std::path::Path {
            &self.path
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            for _ in 0..10 {
                if std::fs::remove_dir_all(&self.path).is_ok() || !self.path.exists() {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(20));
            }
        }
    }

    fn spawn_health_stub(status_line: &'static str) -> (u16, std::thread::JoinHandle<String>) {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind health stub");
        let port = listener.local_addr().expect("health stub addr").port();
        listener
            .set_nonblocking(true)
            .expect("make health stub nonblocking");
        let handle = std::thread::spawn(move || {
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
            loop {
                match listener.accept() {
                    Ok((mut stream, _)) => {
                        let _ = stream.set_nonblocking(false);
                        let _ = stream.set_read_timeout(Some(std::time::Duration::from_secs(2)));
                        let mut request_bytes = Vec::new();
                        let mut req_buf = [0u8; 512];
                        while request_bytes.len() < 1024 {
                            match stream.read(&mut req_buf) {
                                Ok(0) => break,
                                Ok(read) => {
                                    request_bytes.extend_from_slice(&req_buf[..read]);
                                    if request_bytes.windows(4).any(|w| w == b"\r\n\r\n") {
                                        break;
                                    }
                                }
                                Err(_) => break,
                            }
                        }
                        let request = String::from_utf8_lossy(&request_bytes).to_string();
                        let response = format!(
                            "{status_line}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                        );
                        let _ = stream.write_all(response.as_bytes());
                        let _ = stream.flush();
                        return request;
                    }
                    Err(err) if err.kind() == std::io::ErrorKind::WouldBlock => {
                        if std::time::Instant::now() >= deadline {
                            panic!("health stub timed out waiting for probe_health connection");
                        }
                        std::thread::sleep(std::time::Duration::from_millis(10));
                    }
                    Err(err) => panic!("health stub accept failed: {err}"),
                }
            }
        });
        (port, handle)
    }

    fn spawn_sleeping_child() -> std::process::Child {
        #[cfg(target_os = "windows")]
        let mut cmd = {
            let mut cmd = std::process::Command::new("ping");
            cmd.args(["-n", "30", "127.0.0.1"]);
            cmd
        };
        #[cfg(not(target_os = "windows"))]
        let mut cmd = {
            let mut cmd = std::process::Command::new("sleep");
            cmd.arg("30");
            cmd
        };
        cmd.stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(super::CREATE_NO_WINDOW);
        }
        cmd.spawn()
            .expect("spawn long-running dummy child process")
    }

    fn process_is_alive(pid: u32) -> bool {
        #[cfg(target_os = "windows")]
        {
            let filter = format!("PID eq {pid}");
            let output = std::process::Command::new("tasklist")
                .args(["/FI", &filter, "/NH"])
                .output()
                .expect("run tasklist");
            String::from_utf8_lossy(&output.stdout).contains(&pid.to_string())
        }
        #[cfg(not(target_os = "windows"))]
        {
            std::process::Command::new("kill")
                .args(["-0", &pid.to_string()])
                .status()
                .map(|status| status.success())
                .unwrap_or(false)
        }
    }

    struct FailingAfterFirstChunk {
        sent: bool,
    }

    impl std::io::Read for FailingAfterFirstChunk {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            if self.sent {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::Other,
                    "simulated sidecar pipe failure",
                ));
            }
            self.sent = true;
            let payload = "第一行正常\r\n残留未换行".as_bytes();
            let len = payload.len().min(buf.len());
            buf[..len].copy_from_slice(&payload[..len]);
            Ok(len)
        }
    }

    #[test]
    fn pick_free_port_avoids_occupied_ports_and_returns_bindable_port() {
        let mut listeners = Vec::new();
        let mut picked_ports = Vec::new();
        for _ in 0..4 {
            let blocker =
                std::net::TcpListener::bind("127.0.0.1:0").expect("occupy a loopback port");
            let blocked_port = blocker.local_addr().expect("blocker addr").port();
            let picked = super::pick_free_port();
            assert_ne!(picked, 0, "pick_free_port must return a usable port");
            assert_ne!(
                picked, blocked_port,
                "pick_free_port returned the already occupied port {blocked_port}"
            );
            assert!(
                !picked_ports.contains(&picked),
                "pick_free_port returned duplicate port {picked}"
            );
            let picked_listener = std::net::TcpListener::bind(("127.0.0.1", picked))
                .expect("picked port should be immediately bindable");
            picked_ports.push(picked);
            listeners.push(blocker);
            listeners.push(picked_listener);
        }
        drop(listeners);
    }

    #[test]
    fn probe_health_accepts_http_200_from_local_endpoint() {
        let (port, stub) = spawn_health_stub("HTTP/1.1 200 OK");
        assert!(
            super::probe_health(port),
            "HTTP 200 from /api/health must be treated as ready"
        );
        let request = stub.join().expect("health stub thread must not panic");
        assert!(
            request.starts_with("GET /api/health HTTP/1.1\r\n"),
            "unexpected health request: {request:?}"
        );
        assert!(
            request.contains(&format!("Host: 127.0.0.1:{port}\r\n")),
            "missing Host header for port {port}: {request:?}"
        );
    }

    #[test]
    fn probe_health_rejects_non_200_response_and_closed_port() {
        let (port, stub) = spawn_health_stub("HTTP/1.1 503 Service Unavailable");
        assert!(
            !super::probe_health(port),
            "non-200 health response must be rejected"
        );
        let request = stub.join().expect("health stub thread must not panic");
        assert!(
            request.starts_with("GET /api/health HTTP/1.1"),
            "unexpected health request: {request:?}"
        );

        let closed_listener =
            std::net::TcpListener::bind("127.0.0.1:0").expect("reserve a loopback port");
        let closed_port = closed_listener.local_addr().expect("reserved addr").port();
        drop(closed_listener);
        assert!(
            !super::probe_health(closed_port),
            "health probe must fail when no listener is bound"
        );
    }

    #[test]
    fn stream_child_pipe_splits_utf8_lines_and_writes_non_ascii_log_file() {
        let temp = TempDir::new("侧车_日志");
        let log_dir = temp.path().join("嵌套目录");
        std::fs::create_dir_all(&log_dir).expect("create nested non-ascii log dir");
        let log_file = log_dir.join("sidecar_日志.log");
        let shared = std::sync::Arc::new(super::SharedState::default());
        let payload = "第一行\r\nsecond line\n\n  最后一行".as_bytes().to_vec();

        super::stream_child_pipe(
            std::io::Cursor::new(payload),
            std::sync::Arc::clone(&shared),
            log_file.clone(),
        );

        let logs: Vec<String> = shared
            .logs
            .lock()
            .expect("logs lock")
            .iter()
            .cloned()
            .collect();
        assert_eq!(
            logs,
            vec![
                "第一行".to_string(),
                "second line".to_string(),
                "  最后一行".to_string()
            ]
        );
        let content = std::fs::read_to_string(&log_file).expect("read utf8 log file");
        assert_eq!(content, "第一行\nsecond line\n  最后一行\n");
    }

    #[test]
    fn stream_child_pipe_keeps_complete_lines_and_stops_on_read_error() {
        let temp = TempDir::new("pipe_error");
        let log_file = temp.path().join("pipe_error.log");
        let shared = std::sync::Arc::new(super::SharedState::default());

        super::stream_child_pipe(
            FailingAfterFirstChunk { sent: false },
            std::sync::Arc::clone(&shared),
            log_file.clone(),
        );

        let logs: Vec<String> = shared
            .logs
            .lock()
            .expect("logs lock")
            .iter()
            .cloned()
            .collect();
        assert_eq!(logs, vec!["第一行正常".to_string()]);
        let content = std::fs::read_to_string(&log_file).expect("read pipe error log");
        assert_eq!(content, "第一行正常\n");
    }

    #[test]
    fn push_log_evicts_oldest_entries_at_queue_limit_and_keeps_file_history() {
        let temp = TempDir::new("log_cap");
        let log_file = temp.path().join("cap.log");
        let shared = super::SharedState::default();
        let total = super::MAX_LOG_LINES + 17;

        for index in 0..total {
            super::push_log(&shared, format!("line-{index:03}\r\n"), Some(&log_file));
        }

        let last = format!("line-{:03}", total - 1);
        {
            let queue = shared.logs.lock().expect("logs lock");
            assert_eq!(queue.len(), super::MAX_LOG_LINES);
            assert_eq!(queue.front().map(String::as_str), Some("line-017"));
            assert_eq!(queue.back().map(String::as_str), Some(last.as_str()));
        }
        let file_text = std::fs::read_to_string(&log_file).expect("read log file");
        let file_lines: Vec<&str> = file_text.lines().collect();
        assert_eq!(file_lines.len(), total, "log file should keep full history");
        assert_eq!(file_lines.first().copied(), Some("line-000"));
        assert_eq!(file_lines.last().copied(), Some(last.as_str()));
    }

    #[test]
    fn push_log_handles_blank_lines_missing_log_dir_and_poisoned_queue() {
        let temp = TempDir::new("log_errors");
        let shared = super::SharedState::default();

        let blank_log = temp.path().join("blank.log");
        super::push_log(&shared, "", Some(&blank_log));
        super::push_log(&shared, "\r\n\n", Some(&blank_log));
        assert!(shared.logs.lock().expect("logs lock").is_empty());
        assert!(!blank_log.exists(), "blank lines must not create log files");

        let unwritable = temp.path().join("missing_parent").join("sidecar.log");
        super::push_log(&shared, "memory survives bad path", Some(&unwritable));
        {
            let logs = shared.logs.lock().expect("logs lock");
            assert_eq!(logs.len(), 1);
            assert_eq!(
                logs.front().map(String::as_str),
                Some("memory survives bad path")
            );
        }
        assert!(!unwritable.exists());

        let poisoned = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = shared.logs.lock().expect("logs lock before poison");
            panic!("intentional log queue lock poisoning");
        }));
        assert!(poisoned.is_err());
        assert!(shared.logs.is_poisoned());

        let fallback_file = temp.path().join("poisoned_file.log");
        super::push_log(
            &shared,
            "file still receives line after poison\r\n",
            Some(&fallback_file),
        );
        assert_eq!(
            std::fs::read_to_string(&fallback_file).expect("read fallback log"),
            "file still receives line after poison\n"
        );
        assert!(
            shared.logs.lock().is_err(),
            "poisoned queue stays unavailable without panicking"
        );
    }

    #[test]
    fn kill_child_process_terminates_running_child_and_clears_slot() {
        let child = spawn_sleeping_child();
        let pid = child.id();
        assert!(process_is_alive(pid), "dummy child should be running");
        let shared = super::SharedState::default();
        *shared.child.lock().expect("child lock") = Some(child);

        super::kill_child_process(&shared);

        assert!(
            shared.child.lock().expect("child lock").is_none(),
            "child slot must be cleared after kill"
        );
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while process_is_alive(pid) && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        assert!(
            !process_is_alive(pid),
            "killed sidecar child process {pid} is still alive"
        );
    }

    #[test]
    fn kill_child_process_handles_absent_and_poisoned_child_slot() {
        let shared = super::SharedState::default();
        super::kill_child_process(&shared);
        assert!(shared.child.lock().expect("child lock").is_none());

        let poison_result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = shared.child.lock().expect("child lock before poison");
            panic!("intentional child slot lock poisoning");
        }));
        assert!(poison_result.is_err());
        assert!(shared.child.is_poisoned());

        super::kill_child_process(&shared);
        assert!(
            shared.child.lock().is_err(),
            "kill_child_process must return cleanly on a poisoned mutex"
        );
    }

    #[test]
    fn set_status_updates_shared_state_and_handles_zero_port_and_poisoned_lock() {
        let shared = super::SharedState::default();
        {
            let initial = shared.status.lock().expect("status lock");
            assert!(!initial.ready);
            assert_eq!(initial.port, 0);
            assert!(initial.base_url.is_empty());
        }

        super::set_status(&shared, true, 1.0, "Ready / 就绪", "", 51234);
        {
            let status = shared.status.lock().expect("status lock");
            assert!(status.ready);
            assert_eq!(status.progress, 1.0);
            assert_eq!(status.message, "Ready / 就绪");
            assert!(status.error.is_empty());
            assert_eq!(status.port, 51234);
            assert_eq!(status.base_url, "http://127.0.0.1:51234");
        }

        super::set_status(&shared, false, 0.5, "Engine exited", "boom", 0);
        {
            let status = shared.status.lock().expect("status lock");
            assert!(!status.ready);
            assert_eq!(status.progress, 0.5);
            assert_eq!(status.message, "Engine exited");
            assert_eq!(status.error, "boom");
            assert_eq!(status.port, 0);
            assert!(
                status.base_url.is_empty(),
                "port 0 must not produce a base_url"
            );
        }

        let poisoned = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let _guard = shared.status.lock().expect("status lock before poison");
            panic!("intentional status lock poisoning");
        }));
        assert!(poisoned.is_err());
        super::set_status(&shared, true, 1.0, "ignored", "", 9999);
        assert!(shared.status.is_poisoned());
    }

    #[test]
    fn strip_windows_verbatim_prefix_handles_non_ascii_unc_and_length_boundary() {
        let cjk_rest = "C:\\用户\\李家华\\AppData\\Local\\BDF Studio\\音频数据";
        let cjk_verbatim = format!("\\\\?\\{cjk_rest}");
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(&cjk_verbatim)),
            std::path::PathBuf::from(cjk_rest)
        );

        let cjk_long_rest = format!("C:\\用户\\{}", "音".repeat(300));
        let cjk_long_verbatim = format!("\\\\?\\{cjk_long_rest}");
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(&cjk_long_verbatim)),
            std::path::PathBuf::from(&cjk_long_verbatim),
            "verbatim paths over the safe limit must stay verbatim"
        );

        let boundary_below = "a".repeat(super::WINDOWS_SAFE_PATH_THRESHOLD - 1);
        let below = format!("\\\\?\\{boundary_below}");
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(&below)),
            std::path::PathBuf::from(&boundary_below)
        );

        let boundary_at = "a".repeat(super::WINDOWS_SAFE_PATH_THRESHOLD);
        let at = format!("\\\\?\\{boundary_at}");
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(&at)),
            std::path::PathBuf::from(&at),
            "the exact safe-length boundary must not be stripped"
        );

        let unc_tail = format!("服务器\\共享\\资料\\{}", "文".repeat(250));
        let overlong_unc = format!("\\\\?\\UNC\\{unc_tail}");
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(&overlong_unc)),
            std::path::PathBuf::from(&overlong_unc),
            "overlong UNC verbatim paths must stay verbatim"
        );

        let short_unc = r"\\?\unc\服务器\共享\音频";
        assert_eq!(
            super::strip_windows_verbatim_prefix(std::path::PathBuf::from(short_unc)),
            std::path::PathBuf::from(r"\\服务器\共享\音频")
        );

        #[cfg(target_os = "windows")]
        {
            use std::ffi::OsString;
            use std::os::windows::ffi::OsStringExt;
            let wide: Vec<u16> = vec![
                '\\' as u16,
                '\\' as u16,
                '?' as u16,
                '\\' as u16,
                'C' as u16,
                ':' as u16,
                '\\' as u16,
                0xD800,
            ];
            let non_utf8 = std::path::PathBuf::from(OsString::from_wide(&wide));
            assert_eq!(
                super::strip_windows_verbatim_prefix(non_utf8.clone()),
                non_utf8,
                "paths that are not valid UTF-16/UTF-8 must pass through unchanged"
            );
        }
    }

    #[test]
    fn parse_filter_extensions_handles_empty_multi_pattern_and_dedup() {
        let empty: Vec<String> = Vec::new();
        assert!(super::parse_filter_extensions(&empty).is_empty());

        let patterns = vec![
            "Audio (*.WAV;*.mp3)".to_string(),
            "*.wav, *.Flac".to_string(),
            "no extension here".to_string(),
            "*.a-b_1;*.tar.gz;*.".to_string(),
        ];
        let parsed = super::parse_filter_extensions(&patterns);
        assert_eq!(
            parsed.iter().map(String::as_str).collect::<Vec<_>>(),
            vec!["wav", "mp3", "flac", "a-b_1", "tar"]
        );
    }

    #[test]
    fn bundled_runtime_is_valid_requires_python_package_and_frontend_dist() {
        let temp = TempDir::new("运行时_校验");
        let python = temp.path().join("python").join("python.exe");
        let app = temp.path().join("app");
        std::fs::create_dir_all(python.parent().unwrap()).expect("create python dir");
        std::fs::write(&python, b"stub").expect("create stub python");
        std::fs::create_dir_all(app.join("bdf_studio")).expect("create bdf_studio dir");

        assert!(
            !super::bundled_runtime_is_valid(&python, &app),
            "bundle missing frontend/dist/index.html must be rejected"
        );

        let dist = app.join("frontend").join("dist");
        std::fs::create_dir_all(&dist).expect("create dist dir");
        std::fs::write(dist.join("index.html"), b"<!doctype html>").expect("create index.html");
        assert!(
            super::bundled_runtime_is_valid(&python, &app),
            "complete bundle with python, bdf_studio, and frontend/dist/index.html must be valid"
        );

        std::fs::remove_file(&python).expect("remove stub python");
        assert!(
            !super::bundled_runtime_is_valid(&python, &app),
            "bundle missing python executable must be rejected"
        );
    }

    #[test]
    fn validate_health_response_enforces_status_service_and_nonce() {
        let valid = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\":true,\"service\":\"bdf-studio\",\"health_nonce\":\"abc123\"}";
        assert!(super::validate_health_response(valid, Some("abc123")));
        assert!(super::validate_health_response(valid, None));
        assert!(
            !super::validate_health_response(valid, Some("wrong-nonce")),
            "mismatched nonce must be rejected"
        );

        let foreign = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\":true,\"service\":\"other-app\",\"health_nonce\":\"abc123\"}";
        assert!(
            !super::validate_health_response(foreign, Some("abc123")),
            "foreign service identity must be rejected"
        );

        let not_ok = "HTTP/1.1 503 Service Unavailable\r\n\r\n{\"ok\":true,\"service\":\"bdf-studio\",\"health_nonce\":\"abc123\"}";
        assert!(!super::validate_health_response(not_ok, Some("abc123")));
    }

    #[test]
    fn instance_lock_guard_blocks_live_pid_recovers_stale_lock_and_cleans_up_on_drop() {
        let temp = TempDir::new("instance_lock");
        let lock_path = temp.path().join("runtime").join("tauri_instance.lock");

        // Stale dead PID must be cleaned up and acquired cleanly.
        std::fs::create_dir_all(lock_path.parent().unwrap()).expect("create runtime dir");
        std::fs::write(&lock_path, "99999999\n").expect("write stale pid");
        {
            let _guard = super::InstanceLockGuard::acquire(lock_path.clone())
                .expect("stale lock must be recovered");
            assert!(lock_path.exists());
        }
        assert!(
            !lock_path.exists(),
            "lock file owned by current pid must be removed on drop"
        );

        // Live child PID must block a second instance.
        let mut child = spawn_sleeping_child();
        let child_pid = child.id();
        std::fs::write(&lock_path, format!("{child_pid}\n")).expect("write live child pid");
        let blocked = super::InstanceLockGuard::acquire(lock_path.clone());
        let _ = child.kill();
        let _ = child.wait();
        assert!(
            blocked.is_err(),
            "active child pid must block duplicate instance acquisition"
        );
    }

    #[test]
    fn dirty_close_timeout_never_forces_exit_while_unsaved_changes_exist() {
        assert!(!super::should_force_exit_after_close_timeout(true));
        assert!(super::should_force_exit_after_close_timeout(false));
    }

    #[test]
    fn dirty_double_click_close_never_forces_exit_while_unsaved_changes_exist() {
        assert!(!super::should_force_exit_on_double_click(true, false));
        assert!(!super::should_force_exit_on_double_click(true, true));
        assert!(!super::should_force_exit_on_double_click(false, true));
        assert!(super::should_force_exit_on_double_click(false, false));
    }

    #[test]
    fn open_file_handoff_enqueues_and_drains_in_order() {
        let temp = TempDir::new("open_file_handoff");
        let req_path = super::enqueue_open_file_handoff(temp.path(), "/tmp/demo.ustx")
            .expect("enqueue handoff request");
        assert!(req_path.exists());
        let drained = super::drain_open_file_handoff(temp.path());
        assert_eq!(drained, vec!["/tmp/demo.ustx".to_string()]);
        assert!(!req_path.exists(), "drained request file must be removed");
        assert!(super::drain_open_file_handoff(temp.path()).is_empty());
    }

    #[test]
    fn generate_desktop_token_fails_closed_on_csprng_error() {
        let ok = super::generate_desktop_token_checked().expect("os csprng token");
        assert_eq!(ok.len(), 64);
        assert!(ok.chars().all(|c| c.is_ascii_hexdigit()));
        let err = super::generate_desktop_token_from(|_| Err("entropy pool empty".to_string()));
        assert!(err.is_err());
    }

    #[test]
    fn redact_log_line_scrubs_tokens_tracebacks_and_paths() {
        let redacted = super::redact_log_line(
            "Leak ?token=SECRET123 Bearer BEARER456 X-BDF-Studio-Token: HDR789 token: BARE999 at C:\\Users\\John Doe\\音频\\secret.pt and /opt/cuda/lib64",
        );
        assert!(!redacted.contains("SECRET123"));
        assert!(!redacted.contains("BEARER456"));
        assert!(!redacted.contains("HDR789"));
        assert!(!redacted.contains("BARE999"));
        assert!(!redacted.contains("John"));
        assert!(!redacted.contains("Doe"));
        assert!(!redacted.contains("secret.pt"));
        assert!(!redacted.contains("/opt/cuda"));
        assert_eq!(
            super::redact_log_line("Traceback (most recent call last):"),
            "[redacted traceback]"
        );
        assert_eq!(
            super::redact_log_line("  File \"C:\\Users\\Alice\\app.py\", line 42, in run"),
            "[redacted stack frame]"
        );
        let exc_line = super::redact_log_line("RuntimeError: bad secret C:\\Users\\Alice\\x.pt");
        assert_eq!(exc_line, "RuntimeError: [redacted exception]");
        let lyric_line = super::redact_log_line("payload {\"lyric\": \"秘密歌词\", \"pitch\": 60} lyrics: hidden words");
        assert!(!lyric_line.contains("秘密歌词"));
        assert!(!lyric_line.contains("hidden words"));
        let mirror_line = super::redact_log_line("Mirror ready: https://hf-mirror.com/opt/models");
        assert!(mirror_line.contains("https://hf-mirror.com/opt/models"));
    }

    #[test]
    fn navigation_guard_allows_loopback_and_blocks_external_origins() {
        for allowed in [
            "http://127.0.0.1:54321/?desktop=1",
            "http://localhost:8000/",
            "http://[::1]:8000/",
            "http://tauri.localhost/index.html",
            "https://tauri.localhost/index.html",
            "tauri://localhost/index.html",
            "about:blank",
        ] {
            let url = tauri::Url::parse(allowed).expect("valid allowed url");
            assert!(
                super::is_allowed_navigation_url(&url),
                "expected allowed url: {allowed}"
            );
        }
        for blocked in [
            "https://evil.example.com/",
            "http://example.com/",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "https://127.0.0.1:8000/",
        ] {
            let url = tauri::Url::parse(blocked).expect("valid blocked url");
            assert!(
                !super::is_allowed_navigation_url(&url),
                "expected blocked url: {blocked}"
            );
        }
    }

    #[test]
    fn stream_child_pipe_caps_oversized_line_memory() {
        let temp = TempDir::new("pipe_cap");
        let log_file = temp.path().join("cap.log");
        let shared = std::sync::Arc::new(super::SharedState::default());
        let mut huge = vec![b'A'; super::MAX_PIPE_LINE_BYTES + 4096];
        huge.push(b'\n');
        huge.extend_from_slice(b"after-huge\n");
        super::stream_child_pipe(
            std::io::Cursor::new(huge),
            std::sync::Arc::clone(&shared),
            log_file,
        );
        let logs: Vec<String> = shared.logs.lock().expect("logs").iter().cloned().collect();
        assert_eq!(logs.len(), 2);
        assert!(logs[0].ends_with("[truncated]"));
        assert!(logs[0].len() <= super::MAX_PIPE_LINE_BYTES + 32);
        assert_eq!(logs[1], "after-huge");
    }

    #[test]
    fn instance_lock_guard_recovers_recycled_pid_with_mismatched_exe() {
        let temp = TempDir::new("recycled_pid");
        let lock_path = temp.path().join("runtime").join("tauri_instance.lock");
        std::fs::create_dir_all(lock_path.parent().unwrap()).expect("create runtime dir");
        let mut child = spawn_sleeping_child();
        let child_pid = child.id();
        // Simulate a recycled PID whose lock file claims it belonged to bdf-studio.exe
        std::fs::write(&lock_path, format!("{child_pid}\nbdf-studio-fake-owner.exe\n"))
            .expect("write mismatched exe lock");
        let acquired = super::InstanceLockGuard::acquire(lock_path.clone());
        let _ = child.kill();
        let _ = child.wait();
        assert!(
            acquired.is_ok(),
            "recycled PID belonging to a different executable must not block startup"
        );
    }

    #[test]
    fn rotate_log_if_oversized_rotates_file() {
        let temp = TempDir::new("log_rotate");
        let log_file = temp.path().join("desktop_sidecar.log");
        std::fs::write(&log_file, "x".repeat(256)).expect("seed oversized log");
        super::rotate_log_if_oversized(&log_file, 100);
        assert!(!log_file.exists());
        assert!(temp.path().join("desktop_sidecar.log.1").is_file());
    }
}
