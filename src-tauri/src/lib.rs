use serde::{Deserialize, Serialize};
use std::collections::{HashMap, VecDeque};
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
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
#[cfg(target_os = "windows")]
const DETACHED_PROCESS: u32 = 0x0000_0008;
#[cfg(target_os = "windows")]
const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
#[cfg(target_os = "windows")]
const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
const WINDOWS_SAFE_PATH_THRESHOLD: usize = 248;
const MAX_LOG_LINES: usize = 300;
const MAX_PIPE_LINE_BYTES: usize = 16 * 1024;
const MAX_SIDECAR_LOG_BYTES: u64 = 2 * 1024 * 1024;
const UI_ZOOM_MIN: f64 = 0.8;
const UI_ZOOM_MAX: f64 = 1.6;
const DESKTOP_STATE_VERSION: u32 = 1;
const MAIN_DEFAULT_WIDTH: f64 = 1440.0;
const MAIN_DEFAULT_HEIGHT: f64 = 900.0;
const MAIN_MIN_WIDTH: f64 = 1024.0;
const MAIN_MIN_HEIGHT: f64 = 680.0;
const MAX_WINDOW_DIMENSION: f64 = 20000.0;
const APP_IDENTIFIER: &str = "studio.bdf.workstation";
static HANDOFF_SEQ: AtomicU64 = AtomicU64::new(0);
static DESKTOP_STATE_WRITE_SEQ: AtomicU64 = AtomicU64::new(0);

fn clamp_ui_zoom(raw: f64) -> f64 {
    if !raw.is_finite() {
        return 1.0;
    }
    ((raw * 100.0).round() / 100.0).clamp(UI_ZOOM_MIN, UI_ZOOM_MAX)
}

fn now_epoch_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

fn default_desktop_state_version() -> u32 {
    DESKTOP_STATE_VERSION
}

fn default_true() -> bool {
    true
}

fn default_ui_zoom() -> f64 {
    1.0
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct LogicalRect {
    x: f64,
    y: f64,
    width: f64,
    height: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct ResolvedWindowGeometry {
    x: Option<f64>,
    y: Option<f64>,
    width: f64,
    height: f64,
    maximized: bool,
    used_fallback: bool,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq)]
struct PersistedWindowGeometry {
    #[serde(skip_serializing_if = "Option::is_none")]
    x: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    y: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    width: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    height: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    maximized: Option<bool>,
    #[serde(flatten)]
    extra: serde_json::Map<String, serde_json::Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
struct PersistedDesktopState {
    #[serde(default = "default_desktop_state_version")]
    version: u32,
    #[serde(default = "default_true")]
    restore_subwindows: bool,
    #[serde(default)]
    main: PersistedWindowGeometry,
    #[serde(default)]
    subwindows: serde_json::Map<String, serde_json::Value>,
    #[serde(default = "default_ui_zoom")]
    zoom: f64,
    #[serde(flatten)]
    extra: serde_json::Map<String, serde_json::Value>,
}

impl Default for PersistedDesktopState {
    fn default() -> Self {
        Self {
            version: DESKTOP_STATE_VERSION,
            restore_subwindows: true,
            main: PersistedWindowGeometry::default(),
            subwindows: serde_json::Map::new(),
            zoom: 1.0,
            extra: serde_json::Map::new(),
        }
    }
}

fn parse_json_bool(value: &serde_json::Value) -> Option<bool> {
    match value {
        serde_json::Value::Bool(b) => Some(*b),
        serde_json::Value::Number(n) => n.as_f64().filter(|v| v.is_finite()).map(|v| v != 0.0),
        serde_json::Value::String(s) => match s.trim().to_ascii_lowercase().as_str() {
            "true" | "1" | "yes" | "on" => Some(true),
            "false" | "0" | "no" | "off" | "" => Some(false),
            _ => None,
        },
        _ => None,
    }
}

fn parse_finite_f64(value: &serde_json::Value) -> Option<f64> {
    value.as_f64().filter(|v| v.is_finite())
}

fn parse_persisted_window_geometry(raw: &serde_json::Map<String, serde_json::Value>) -> PersistedWindowGeometry {
    let mut geom = PersistedWindowGeometry::default();
    for (k, v) in raw {
        match k.as_str() {
            "x" => {
                if let Some(n) = parse_finite_f64(v).filter(|n| n.abs() <= MAX_WINDOW_DIMENSION) {
                    geom.x = Some(n.round());
                }
            }
            "y" => {
                if let Some(n) = parse_finite_f64(v).filter(|n| n.abs() <= MAX_WINDOW_DIMENSION) {
                    geom.y = Some(n.round());
                }
            }
            "width" => {
                if let Some(n) = parse_finite_f64(v).filter(|n| *n > 0.0 && *n <= MAX_WINDOW_DIMENSION) {
                    geom.width = Some(n.round());
                }
            }
            "height" => {
                if let Some(n) = parse_finite_f64(v).filter(|n| *n > 0.0 && *n <= MAX_WINDOW_DIMENSION) {
                    geom.height = Some(n.round());
                }
            }
            "maximized" => {
                if let Some(b) = parse_json_bool(v) {
                    geom.maximized = Some(b);
                }
            }
            _ => {
                geom.extra.insert(k.clone(), v.clone());
            }
        }
    }
    geom
}

fn parse_persisted_desktop_state(raw: &serde_json::Value) -> PersistedDesktopState {
    let mut state = PersistedDesktopState::default();
    let Some(obj) = raw.as_object() else {
        return state;
    };
    for (k, v) in obj {
        match k.as_str() {
            "version" => {}
            "restore_subwindows" => {
                if let Some(b) = parse_json_bool(v) {
                    state.restore_subwindows = b;
                }
            }
            "main" => {
                if let Some(main_obj) = v.as_object() {
                    state.main = parse_persisted_window_geometry(main_obj);
                }
            }
            "subwindows" => {
                if let Some(subs) = v.as_object() {
                    state.subwindows = subs.clone();
                }
            }
            "zoom" => {
                if let Some(z) = parse_finite_f64(v) {
                    state.zoom = clamp_ui_zoom(z);
                }
            }
            _ => {
                state.extra.insert(k.clone(), v.clone());
            }
        }
    }
    state
}

fn load_persisted_desktop_state(path: &Path) -> PersistedDesktopState {
    let Ok(raw_text) = fs::read_to_string(path) else {
        return PersistedDesktopState::default();
    };
    let Ok(parsed) = serde_json::from_str::<serde_json::Value>(&raw_text) else {
        return PersistedDesktopState::default();
    };
    parse_persisted_desktop_state(&parsed)
}

fn save_persisted_desktop_state(path: &Path, state: &PersistedDesktopState) -> Result<(), String> {
    let parent = path
        .parent()
        .ok_or_else(|| "desktop_state.json has no parent directory".to_string())?;
    fs::create_dir_all(parent).map_err(|e| format!("failed to create desktop state dir: {e}"))?;
    let mut payload = serde_json::to_string_pretty(state)
        .map_err(|e| format!("failed to serialize desktop state: {e}"))?;
    payload.push('\n');
    let seq = DESKTOP_STATE_WRITE_SEQ.fetch_add(1, Ordering::SeqCst);
    let pid = std::process::id();
    let tmp_path = parent.join(format!(".desktop_state.{pid}.{seq}.tmp"));
    let write_res = (|| -> std::io::Result<()> {
        let mut f = fs::File::create(&tmp_path)?;
        f.write_all(payload.as_bytes())?;
        f.sync_all()?;
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!("failed to write temporary desktop state: {err}"));
    }
    if let Err(err) = fs::rename(&tmp_path, path) {
        let _ = fs::remove_file(&tmp_path);
        return Err(format!("failed to replace desktop state atomically: {err}"));
    }
    Ok(())
}

fn intersection_size(x: f64, y: f64, width: f64, height: f64, screen: LogicalRect) -> (f64, f64) {
    let overlap_w = (x + width).min(screen.x + screen.width) - x.max(screen.x);
    let overlap_h = (y + height).min(screen.y + screen.height) - y.max(screen.y);
    (overlap_w.max(0.0), overlap_h.max(0.0))
}

fn rectangle_has_usable_visibility(
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    screens: &[LogicalRect],
) -> bool {
    if screens.is_empty() {
        return false;
    }
    let req_w = (width * 0.25).clamp(40.0, 120.0);
    let req_h = (height * 0.25).clamp(32.0, 80.0);
    let strip_h = height.min(40.0);
    let strip_req_w = width.min(64.0);
    let strip_req_h = strip_h.min(12.0);
    for screen in screens {
        let (ov_w, ov_h) = intersection_size(x, y, width, height, *screen);
        let body_visible = ov_w >= req_w && ov_h >= req_h;
        let (strip_w, strip_ov_h) = intersection_size(x, y, width, strip_h, *screen);
        let strip_visible = strip_w >= strip_req_w && strip_ov_h >= strip_req_h;
        if body_visible && strip_visible {
            return true;
        }
    }
    false
}

fn centered_in_rect(width: f64, height: f64, screen: LogicalRect) -> (f64, f64) {
    let x = screen.x + ((screen.width - width) / 2.0).max(0.0);
    let y = screen.y + ((screen.height - height) / 2.0).max(0.0);
    (x.round(), y.round())
}

fn resolve_main_window_geometry(
    saved: &PersistedWindowGeometry,
    monitors: &[LogicalRect],
    primary: Option<LogicalRect>,
) -> ResolvedWindowGeometry {
    let mut width = saved
        .width
        .filter(|v| v.is_finite() && *v > 0.0)
        .unwrap_or(MAIN_DEFAULT_WIDTH)
        .clamp(MAIN_MIN_WIDTH, MAX_WINDOW_DIMENSION)
        .round();
    let mut height = saved
        .height
        .filter(|v| v.is_finite() && *v > 0.0)
        .unwrap_or(MAIN_DEFAULT_HEIGHT)
        .clamp(MAIN_MIN_HEIGHT, MAX_WINDOW_DIMENSION)
        .round();
    let maximized = saved.maximized.unwrap_or(false);
    let saved_pos = match (saved.x, saved.y) {
        (Some(x), Some(y))
            if x.is_finite()
                && y.is_finite()
                && x.abs() <= MAX_WINDOW_DIMENSION
                && y.abs() <= MAX_WINDOW_DIMENSION =>
        {
            Some((x.round(), y.round()))
        }
        _ => None,
    };

    if monitors.is_empty() {
        return match saved_pos {
            Some((x, y)) => ResolvedWindowGeometry {
                x: Some(x),
                y: Some(y),
                width,
                height,
                maximized,
                used_fallback: false,
            },
            None => ResolvedWindowGeometry {
                x: None,
                y: None,
                width,
                height,
                maximized,
                used_fallback: true,
            },
        };
    }

    if let Some((sx, sy)) = saved_pos {
        if rectangle_has_usable_visibility(sx, sy, width, height, monitors) {
            return ResolvedWindowGeometry {
                x: Some(sx),
                y: Some(sy),
                width,
                height,
                maximized,
                used_fallback: false,
            };
        }
    }

    let target = primary.unwrap_or(monitors[0]);
    if target.width.is_finite() && target.width > 0.0 {
        let min_safe_w = MAIN_MIN_WIDTH.min(target.width);
        width = width.min(target.width).max(min_safe_w).round();
    }
    if target.height.is_finite() && target.height > 0.0 {
        let min_safe_h = MAIN_MIN_HEIGHT.min(target.height);
        height = height.min(target.height).max(min_safe_h).round();
    }
    let (cx, cy) = centered_in_rect(width, height, target);
    ResolvedWindowGeometry {
        x: Some(cx),
        y: Some(cy),
        width,
        height,
        maximized,
        used_fallback: saved_pos.is_some(),
    }
}

fn monitor_work_area_logical(monitor: &tauri::Monitor) -> LogicalRect {
    let area = monitor.work_area();
    let scale = monitor.scale_factor();
    let safe_scale = if scale.is_finite() && scale > 0.0 { scale } else { 1.0 };
    let pos = area.position.to_logical::<f64>(safe_scale);
    let size = area.size.to_logical::<f64>(safe_scale);
    LogicalRect {
        x: pos.x,
        y: pos.y,
        width: size.width,
        height: size.height,
    }
}

fn collect_monitor_work_areas(app: &AppHandle) -> (Vec<LogicalRect>, Option<LogicalRect>) {
    let monitors: Vec<LogicalRect> = app
        .available_monitors()
        .unwrap_or_default()
        .into_iter()
        .map(|m| monitor_work_area_logical(&m))
        .filter(|r| r.width > 0.0 && r.height > 0.0)
        .collect();
    let primary = app
        .primary_monitor()
        .ok()
        .flatten()
        .map(|m| monitor_work_area_logical(&m))
        .filter(|r| r.width > 0.0 && r.height > 0.0);
    (monitors, primary)
}

fn close_request_hook_js(dirty: bool, dirty_subwindows: &[String]) -> String {
    let payload = serde_json::json!({
        "dirty": dirty,
        "dirtySubWindows": dirty_subwindows,
    });
    if !dirty && dirty_subwindows.is_empty() {
        format!(
            "if (window.__bdfStudioCloseRequested) {{ window.__bdfStudioCloseRequested({payload}); }} else if (window.__TAURI__ && window.__TAURI__.core) {{ window.__TAURI__.core.invoke('desktop_resolve_close', {{ action: 'close' }}); }} else if (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke) {{ window.__TAURI_INTERNALS__.invoke('desktop_resolve_close', {{ action: 'close' }}); }}"
        )
    } else {
        // Never silently force-close when dirty state exists and the close hook is missing.
        format!(
            "if (window.__bdfStudioCloseRequested) {{ window.__bdfStudioCloseRequested({payload}); }} else {{ console.warn('[BDF Studio] Close request blocked because unsaved changes exist and close hook is unavailable.'); }}"
        )
    }
}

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

fn is_hard_path_delimiter(b: u8) -> bool {
    matches!(
        b,
        b'"' | b'\r' | b'\n' | b',' | b';' | b')' | b']' | b'}' | b'<' | b'>'
    )
}

fn is_unquoted_apostrophe_in_path(bytes: &[u8], idx: usize) -> bool {
    bytes.get(idx) == Some(&b'\'')
        && idx > 0
        && idx + 1 < bytes.len()
        && !bytes[idx - 1].is_ascii_whitespace()
        && !bytes[idx + 1].is_ascii_whitespace()
        && !is_hard_path_delimiter(bytes[idx + 1])
}

fn is_path_delimiter_at(bytes: &[u8], idx: usize) -> bool {
    let b = bytes[idx];
    if b == b'\'' {
        return !is_unquoted_apostrophe_in_path(bytes, idx);
    }
    is_hard_path_delimiter(b)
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
    while j < bytes.len() && !is_path_delimiter_at(bytes, j) {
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
                && !is_path_delimiter_at(bytes, next_word_end)
            {
                next_word_end += 1;
            }
            let next_word = &input[j + 1..next_word_end];
            let next_word_is_kv = next_word.contains('=')
                && !next_word.contains('\\')
                && !next_word.contains('/');
            if !next_word_is_kv {
                while k < bytes.len() && !is_path_delimiter_at(bytes, k) && bytes[k] != b'\t' {
                    if bytes[k] == b'\\' || bytes[k] == b'/' {
                        saw_sep = true;
                        break;
                    }
                    if bytes[k] == b':' && k + 1 < bytes.len() && (bytes[k + 1] == b'\\' || bytes[k + 1] == b'/') {
                        break;
                    }
                    if bytes[k] == b'=' && !input[j + 1..k].contains('\\') && !input[j + 1..k].contains('/') {
                        break;
                    }
                    k += 1;
                }
            }
            if saw_sep {
                j += 1;
                continue;
            }
            // Also check if the space-separated final segment is a filename with extension or user-dir second token
            if next_word_end > j + 1 {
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
    is_bundled_runtime: bool,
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

#[derive(Default)]
struct WindowCloseState {
    dirty: bool,
    prompt_acked: bool,
    allow_close: bool,
    last_request: Option<Instant>,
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
    open_file_args: Mutex<VecDeque<String>>,
    watcher_started: AtomicBool,
    desktop_token: String,
    allow_main_close: AtomicBool,
    has_unsaved_changes: AtomicBool,
    close_prompt_acked: AtomicBool,
    last_close_request: Mutex<Option<Instant>>,
    window_close: Mutex<HashMap<String, WindowCloseState>>,
    desktop_state: Mutex<PersistedDesktopState>,
    desktop_state_path: Mutex<Option<PathBuf>>,
    desktop_state_dirty_seq: AtomicU64,
    desktop_state_saved_seq: AtomicU64,
    desktop_state_last_change_ms: AtomicU64,
    desktop_state_flush_lock: Mutex<()>,
    desktop_state_tracking_enabled: AtomicBool,
    desktop_state_writer_started: AtomicBool,
    pending_normal_rect: Mutex<Option<(f64, f64, f64, f64, u64)>>,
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
            open_file_args: Mutex::new(VecDeque::new()),
            watcher_started: AtomicBool::new(false),
            desktop_token: generate_desktop_token_checked()
                .expect("OS CSPRNG unavailable while generating desktop session token"),
            allow_main_close: AtomicBool::new(false),
            has_unsaved_changes: AtomicBool::new(false),
            close_prompt_acked: AtomicBool::new(false),
            last_close_request: Mutex::new(None),
            window_close: Mutex::new(HashMap::new()),
            desktop_state: Mutex::new(PersistedDesktopState::default()),
            desktop_state_path: Mutex::new(None),
            desktop_state_dirty_seq: AtomicU64::new(0),
            desktop_state_saved_seq: AtomicU64::new(0),
            desktop_state_last_change_ms: AtomicU64::new(0),
            desktop_state_flush_lock: Mutex::new(()),
            desktop_state_tracking_enabled: AtomicBool::new(false),
            desktop_state_writer_started: AtomicBool::new(false),
            pending_normal_rect: Mutex::new(None),
        }
    }
}

fn read_persisted_zoom(shared: &SharedState) -> f64 {
    shared
        .desktop_state
        .lock()
        .map(|s| clamp_ui_zoom(s.zoom))
        .unwrap_or(1.0)
}

fn persist_desktop_state_now(shared: &SharedState) {
    let Ok(_guard) = shared.desktop_state_flush_lock.lock() else {
        return;
    };
    let dirty_seq = shared.desktop_state_dirty_seq.load(Ordering::SeqCst);
    let saved_seq = shared.desktop_state_saved_seq.load(Ordering::SeqCst);
    if dirty_seq <= saved_seq {
        return;
    }
    let Some(path) = shared.desktop_state_path.lock().ok().and_then(|g| g.clone()) else {
        return;
    };
    let snapshot = match shared.desktop_state.lock() {
        Ok(g) => g.clone(),
        Err(_) => return,
    };
    if let Err(err) = save_persisted_desktop_state(&path, &snapshot) {
        let log_file = shared
            .log_dir
            .lock()
            .ok()
            .and_then(|g| g.clone())
            .map(|d| d.join("desktop_sidecar.log"));
        push_log(
            shared,
            format!("[BDF Studio] Warning: failed to persist desktop state: {err}"),
            log_file.as_deref(),
        );
        return;
    }
    shared.desktop_state_saved_seq.fetch_max(dirty_seq, Ordering::SeqCst);
}

fn persist_ui_zoom(shared: &SharedState, zoom: f64) {
    let clamped = clamp_ui_zoom(zoom);
    let mut changed = false;
    if let Ok(mut state) = shared.desktop_state.lock() {
        if (state.zoom - clamped).abs() > 1e-4 {
            state.zoom = clamped;
            changed = true;
        }
    }
    let file_missing = shared
        .desktop_state_path
        .lock()
        .ok()
        .and_then(|g| g.clone())
        .map(|p| !p.exists())
        .unwrap_or(false);
    if changed || file_missing {
        shared.desktop_state_dirty_seq.fetch_add(1, Ordering::SeqCst);
        shared.desktop_state_last_change_ms.store(now_epoch_millis(), Ordering::SeqCst);
        persist_desktop_state_now(shared);
    }
}

fn commit_pending_normal_rect(
    shared: &SharedState,
    is_maximized: bool,
    is_minimized: bool,
    now_ms: u64,
    force: bool,
) {
    if is_maximized || is_minimized {
        if let Ok(mut pending) = shared.pending_normal_rect.lock() {
            *pending = None;
        }
        return;
    }
    let candidate = {
        let Ok(mut pending) = shared.pending_normal_rect.lock() else {
            return;
        };
        match *pending {
            Some((x, y, w, h, ts)) if force || now_ms.saturating_sub(ts) >= 300 => {
                *pending = None;
                Some((x, y, w, h))
            }
            _ => None,
        }
    };
    let Some((x, y, w, h)) = candidate else {
        return;
    };
    let mut changed = false;
    if let Ok(mut state) = shared.desktop_state.lock() {
        if state.main.x != Some(x) {
            state.main.x = Some(x);
            changed = true;
        }
        if state.main.y != Some(y) {
            state.main.y = Some(y);
            changed = true;
        }
        if state.main.width != Some(w) {
            state.main.width = Some(w);
            changed = true;
        }
        if state.main.height != Some(h) {
            state.main.height = Some(h);
            changed = true;
        }
    }
    if changed {
        shared.desktop_state_dirty_seq.fetch_add(1, Ordering::SeqCst);
        shared.desktop_state_last_change_ms.store(now_ms, Ordering::SeqCst);
    }
}

fn record_main_window_geometry(shared: &SharedState, window: &tauri::Window) {
    if !shared.desktop_state_tracking_enabled.load(Ordering::SeqCst) {
        return;
    }
    if window.label() != "main" {
        return;
    }
    if window.is_minimized().unwrap_or(false) {
        commit_pending_normal_rect(shared, false, true, now_epoch_millis(), false);
        return;
    }
    let is_max = window.is_maximized().unwrap_or(false);
    let now_ms = now_epoch_millis();
    let mut changed = false;
    if let Ok(mut state) = shared.desktop_state.lock() {
        if state.main.maximized != Some(is_max) {
            state.main.maximized = Some(is_max);
            changed = true;
        }
    }
    if changed {
        shared.desktop_state_dirty_seq.fetch_add(1, Ordering::SeqCst);
        shared.desktop_state_last_change_ms.store(now_ms, Ordering::SeqCst);
    }
    if is_max {
        // Discard any transient Win32 resize/move frames emitted immediately before is_maximized flipped true.
        commit_pending_normal_rect(shared, true, false, now_ms, false);
        return;
    }

    let scale = window.scale_factor().unwrap_or(1.0);
    let safe_scale = if scale.is_finite() && scale > 0.0 { scale } else { 1.0 };
    if let (Ok(pos), Ok(size)) = (window.outer_position(), window.inner_size()) {
        let lpos = pos.to_logical::<f64>(safe_scale);
        let lsize = size.to_logical::<f64>(safe_scale);
        let x = lpos.x.round();
        let y = lpos.y.round();
        let w = lsize.width.round();
        let h = lsize.height.round();
        if x > -10000.0
            && y > -10000.0
            && x.abs() <= MAX_WINDOW_DIMENSION
            && y.abs() <= MAX_WINDOW_DIMENSION
            && (200.0..=MAX_WINDOW_DIMENSION).contains(&w)
            && (150.0..=MAX_WINDOW_DIMENSION).contains(&h)
        {
            if let Ok(mut pending) = shared.pending_normal_rect.lock() {
                *pending = Some((x, y, w, h, now_ms));
            }
        }
    }
}

fn spawn_desktop_state_writer(app: AppHandle, shared: Arc<SharedState>) {
    if shared
        .desktop_state_writer_started
        .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_err()
    {
        return;
    }
    thread::spawn(move || loop {
        thread::sleep(Duration::from_millis(150));
        let now_ms = now_epoch_millis();
        if let Some(main_win) = app.get_webview_window("main") {
            let is_max = main_win.is_maximized().unwrap_or(false);
            let is_min = main_win.is_minimized().unwrap_or(false);
            if is_max {
                let mut changed = false;
                if let Ok(mut state) = shared.desktop_state.lock() {
                    if state.main.maximized != Some(true) {
                        state.main.maximized = Some(true);
                        changed = true;
                    }
                }
                if changed {
                    shared.desktop_state_dirty_seq.fetch_add(1, Ordering::SeqCst);
                    shared.desktop_state_last_change_ms.store(now_ms, Ordering::SeqCst);
                }
            }
            commit_pending_normal_rect(&shared, is_max, is_min, now_ms, false);
        }
        let dirty_seq = shared.desktop_state_dirty_seq.load(Ordering::SeqCst);
        let saved_seq = shared.desktop_state_saved_seq.load(Ordering::SeqCst);
        if dirty_seq > saved_seq {
            let last_ms = shared.desktop_state_last_change_ms.load(Ordering::SeqCst);
            if now_ms.saturating_sub(last_ms) >= 250 {
                persist_desktop_state_now(&shared);
            }
        }
        if shared.allow_main_close.load(Ordering::SeqCst) {
            persist_desktop_state_now(&shared);
            break;
        }
    });
}

fn set_window_dirty(shared: &SharedState, label: &str, dirty: bool) {
    if label == "main" {
        shared.has_unsaved_changes.store(dirty, Ordering::SeqCst);
        if !dirty {
            shared.close_prompt_acked.store(false, Ordering::SeqCst);
            if let Ok(mut guard) = shared.last_close_request.lock() {
                *guard = None;
            }
        }
    }
    if let Ok(mut map) = shared.window_close.lock() {
        let entry = map.entry(label.to_string()).or_default();
        entry.dirty = dirty;
        if !dirty {
            entry.prompt_acked = false;
            entry.last_request = None;
        }
    }
}

fn is_window_dirty(shared: &SharedState, label: &str) -> bool {
    if label == "main" {
        return shared.has_unsaved_changes.load(Ordering::SeqCst);
    }
    shared
        .window_close
        .lock()
        .ok()
        .and_then(|map| map.get(label).map(|s| s.dirty))
        .unwrap_or(false)
}

fn is_window_close_allowed(shared: &SharedState, label: &str) -> bool {
    if label == "main" {
        return shared.allow_main_close.load(Ordering::SeqCst);
    }
    shared
        .window_close
        .lock()
        .ok()
        .and_then(|map| map.get(label).map(|s| s.allow_close))
        .unwrap_or(false)
}

fn set_window_close_allowed(shared: &SharedState, label: &str, allowed: bool) {
    if label == "main" {
        shared.allow_main_close.store(allowed, Ordering::SeqCst);
    }
    if let Ok(mut map) = shared.window_close.lock() {
        let entry = map.entry(label.to_string()).or_default();
        entry.allow_close = allowed;
    }
}

fn is_window_prompt_acked(shared: &SharedState, label: &str) -> bool {
    if label == "main" {
        return shared.close_prompt_acked.load(Ordering::SeqCst);
    }
    shared
        .window_close
        .lock()
        .ok()
        .and_then(|map| map.get(label).map(|s| s.prompt_acked))
        .unwrap_or(false)
}

fn set_window_prompt_acked(shared: &SharedState, label: &str, acked: bool) {
    if label == "main" {
        shared.close_prompt_acked.store(acked, Ordering::SeqCst);
    }
    if let Ok(mut map) = shared.window_close.lock() {
        let entry = map.entry(label.to_string()).or_default();
        entry.prompt_acked = acked;
    }
}

fn reset_window_close_state(shared: &SharedState, label: &str) {
    if label == "main" {
        shared.allow_main_close.store(false, Ordering::SeqCst);
        shared.close_prompt_acked.store(false, Ordering::SeqCst);
        shared.has_unsaved_changes.store(false, Ordering::SeqCst);
        if let Ok(mut guard) = shared.last_close_request.lock() {
            *guard = None;
        }
    }
    if let Ok(mut map) = shared.window_close.lock() {
        map.remove(label);
    }
}

fn active_dirty_subwindows(app: &AppHandle, shared: &SharedState) -> Vec<String> {
    let Ok(map) = shared.window_close.lock() else {
        return Vec::new();
    };
    let mut dirty: Vec<String> = map
        .iter()
        .filter(|(label, state)| {
            label.starts_with("sub_") && state.dirty && app.get_webview_window(label).is_some()
        })
        .map(|(label, _)| label.clone())
        .collect();
    dirty.sort();
    dirty
}

fn dirty_subwindows_changed_hook_js(dirty_subwindows: &[String]) -> String {
    let payload = serde_json::to_string(dirty_subwindows).unwrap_or_else(|_| "[]".to_string());
    format!(
        "if (typeof window.__bdfStudioDirtySubwindowsChanged === 'function') {{ window.__bdfStudioDirtySubwindowsChanged({payload}); }}"
    )
}

fn notify_main_dirty_subwindows(app: &AppHandle, shared: &SharedState) {
    let Some(main_win) = app.get_webview_window("main") else {
        return;
    };
    let dirty = active_dirty_subwindows(app, shared);
    let js = dirty_subwindows_changed_hook_js(&dirty);
    let _ = main_win.eval(&js);
}

fn reset_close_states_on_sidecar_crash(shared: &SharedState, subwindow_labels: &[String]) {
    reset_window_close_state(shared, "main");
    for label in subwindow_labels {
        if label.starts_with("sub_") {
            reset_window_close_state(shared, label);
        }
    }
    if let Ok(mut map) = shared.window_close.lock() {
        map.retain(|k, _| !k.starts_with("sub_"));
    }
}

fn normalize_project_param(raw: Option<&str>) -> Option<String> {
    raw.map(str::trim)
        .filter(|p| !p.is_empty())
        .map(str::to_string)
}

fn extract_project_from_url(url: &tauri::Url) -> Option<String> {
    url.query_pairs()
        .find(|(k, _)| k == "project")
        .and_then(|(_, v)| normalize_project_param(Some(v.as_ref())))
}

fn should_navigate_existing_subwindow(
    port_changed: bool,
    project_changed: bool,
    subwindow_dirty: bool,
) -> bool {
    port_changed || (project_changed && !subwindow_dirty)
}

fn resolve_data_dir_early() -> PathBuf {
    let raw_data_dir = match std::env::var_os("BDF_STUDIO_DATA_DIR").filter(|v| !v.is_empty()) {
        Some(custom) => PathBuf::from(custom),
        None => {
            #[cfg(target_os = "windows")]
            let base = std::env::var_os("LOCALAPPDATA")
                .filter(|v| !v.is_empty())
                .map(PathBuf::from)
                .or_else(|| {
                    std::env::var_os("USERPROFILE")
                        .filter(|v| !v.is_empty())
                        .map(|p| PathBuf::from(p).join("AppData").join("Local"))
                })
                .unwrap_or_else(std::env::temp_dir);
            #[cfg(target_os = "macos")]
            let base = std::env::var_os("HOME")
                .filter(|v| !v.is_empty())
                .map(|p| PathBuf::from(p).join("Library").join("Application Support"))
                .unwrap_or_else(std::env::temp_dir);
            #[cfg(all(not(target_os = "windows"), not(target_os = "macos")))]
            let base = std::env::var_os("XDG_DATA_HOME")
                .filter(|v| !v.is_empty())
                .map(PathBuf::from)
                .or_else(|| {
                    std::env::var_os("HOME")
                        .filter(|v| !v.is_empty())
                        .map(|p| PathBuf::from(p).join(".local").join("share"))
                })
                .unwrap_or_else(std::env::temp_dir);
            base.join(APP_IDENTIFIER).join("BDFStudioData")
        }
    };
    strip_windows_verbatim_prefix(raw_data_dir)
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
                    is_bundled_runtime: true,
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
                is_bundled_runtime: false,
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
    persist_desktop_state_now(shared);
    shared.allow_main_close.store(true, Ordering::SeqCst);
    kill_child_process(shared);
    // Release the single-instance lock only after the Python sidecar is stopped so a relaunched
    // instance cannot overlap with the exiting sidecar on the same BDFStudioData directory.
    if let Ok(mut lock_guard) = shared.instance_lock.lock() {
        let _ = lock_guard.take();
    }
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

/// Returns `Some(true)` to force-close on clean double-click, `Some(false)` to open the close hook,
/// or `None` when a close prompt is already acknowledged for this window.
fn begin_window_close_request(
    shared: &SharedState,
    label: &str,
    effective_dirty: bool,
) -> Option<bool> {
    let mut should_force = false;
    let mut already_acked = false;
    if let Ok(mut map) = shared.window_close.lock() {
        let entry = map.entry(label.to_string()).or_default();
        let dc = entry
            .last_request
            .as_ref()
            .map(|prev| prev.elapsed() < Duration::from_secs(4))
            .unwrap_or(false);
        let acked = if label == "main" {
            shared.close_prompt_acked.load(Ordering::SeqCst)
        } else {
            entry.prompt_acked
        };
        if acked {
            already_acked = true;
        } else if dc && should_force_exit_on_double_click(effective_dirty, false) {
            entry.last_request = None;
            should_force = true;
        } else {
            entry.last_request = Some(Instant::now());
        }
    }
    if already_acked {
        return None;
    }
    if label == "main" {
        if let Ok(mut guard) = shared.last_close_request.lock() {
            *guard = if should_force { None } else { Some(Instant::now()) };
        }
    }
    Some(should_force)
}

fn trigger_window_close_flow(app: AppHandle, label: String, shared: Arc<SharedState>) {
    let is_main = label == "main";
    let dirty_subs = if is_main {
        active_dirty_subwindows(&app, &shared)
    } else {
        Vec::new()
    };
    let effective_dirty = is_window_dirty(&shared, &label) || !dirty_subs.is_empty();
    let Some(double_click) = begin_window_close_request(&shared, &label, effective_dirty) else {
        return;
    };
    if double_click {
        if is_main {
            force_exit_app(&app, &shared);
        } else {
            let app_handle = app.clone();
            let lbl = label.clone();
            let shared_clone = Arc::clone(&shared);
            let _ = app.run_on_main_thread(move || {
                let was_dirty = lbl.starts_with("sub_") && is_window_dirty(&shared_clone, &lbl);
                set_window_close_allowed(&shared_clone, &lbl, true);
                reset_window_close_state(&shared_clone, &lbl);
                if was_dirty {
                    notify_main_dirty_subwindows(&app_handle, &shared_clone);
                }
                if let Some(win) = app_handle.get_webview_window(&lbl) {
                    let _ = win.destroy();
                }
            });
        }
        return;
    }
    set_window_prompt_acked(&shared, &label, false);
    let hook_js = close_request_hook_js(is_window_dirty(&shared, &label), &dirty_subs);
    let app_for_eval = app.clone();
    thread::spawn(move || {
        let app_handle = app_for_eval.clone();
        let target_label = label.clone();
        let _ = app_for_eval.run_on_main_thread(move || {
            if let Some(win) = app_handle.get_webview_window(&target_label) {
                let _ = win.eval(&hook_js);
            }
        });
        let wait_ticks = if effective_dirty { 60 } else { 25 };
        for _ in 0..wait_ticks {
            if is_window_close_allowed(&shared, &label)
                || is_window_prompt_acked(&shared, &label)
            {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let still_dirty_subs = if is_main {
            active_dirty_subwindows(&app, &shared)
        } else {
            Vec::new()
        };
        let still_dirty = is_window_dirty(&shared, &label) || !still_dirty_subs.is_empty();
        if !is_window_close_allowed(&shared, &label)
            && !is_window_prompt_acked(&shared, &label)
            && should_force_exit_after_close_timeout(still_dirty)
        {
            if is_main {
                force_exit_app(&app, &shared);
            } else {
                let app_handle = app.clone();
                let lbl = label.clone();
                let shared_clone = Arc::clone(&shared);
                let _ = app.run_on_main_thread(move || {
                    let was_dirty = lbl.starts_with("sub_") && is_window_dirty(&shared_clone, &lbl);
                    set_window_close_allowed(&shared_clone, &lbl, true);
                    reset_window_close_state(&shared_clone, &lbl);
                    if was_dirty {
                        notify_main_dirty_subwindows(&app_handle, &shared_clone);
                    }
                    if let Some(win) = app_handle.get_webview_window(&lbl) {
                        let _ = win.destroy();
                    }
                });
            }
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

#[cfg(test)]
fn probe_health(port: u16) -> bool {
    probe_health_with_nonce(port, None)
}

fn is_routine_http_access_log(line: &str) -> bool {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return true;
    }
    if let Some((_, after_proto)) = trimmed.split_once(" HTTP/1.").or_else(|| trimmed.split_once(" HTTP/2")) {
        let after_quote = after_proto
            .split_once('"')
            .map(|(_, rest)| rest.trim_start())
            .unwrap_or_else(|| after_proto.trim_start());
        let code: String = after_quote.chars().take_while(|c| c.is_ascii_digit()).collect();
        if matches!(
            code.as_str(),
            "200" | "201" | "202" | "204" | "206" | "301" | "302" | "304" | "307" | "308"
        ) {
            return true;
        }
    }
    false
}

fn is_error_sidecar_log(line: &str) -> bool {
    let upper = line.to_ascii_uppercase();
    upper.contains("ERROR")
        || upper.contains("CRITICAL")
        || upper.contains("TRACEBACK")
        || upper.contains("EXCEPTION")
        || upper.contains("FATAL")
        || upper.contains("PANIC")
}

fn summarize_sidecar_crash_logs(logs: &VecDeque<String>) -> String {
    let meaningful: Vec<String> = logs
        .iter()
        .rev()
        .filter(|line| !is_routine_http_access_log(line) && is_error_sidecar_log(line))
        .take(6)
        .cloned()
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect();
    if meaningful.is_empty() {
        "No error details recorded before exit. Open the log folder for full logs.".to_string()
    } else {
        meaningful.join(" | ")
    }
}

fn resolve_close_decision(
    label: &str,
    action: &str,
    ready: bool,
    window_dirty: bool,
    dirty_subwindows: &[String],
) -> Result<&'static str, String> {
    match action.trim().to_ascii_lowercase().as_str() {
        "cancel" => Ok("cancel"),
        "exit" => Ok("exit"),
        "close" => {
            if ready && (window_dirty || (label == "main" && !dirty_subwindows.is_empty())) {
                if label == "main" && !dirty_subwindows.is_empty() {
                    return Err("Unsaved or conflicting changes exist in open subwindow(s); resolve them or explicitly confirm exiting without saving.".to_string());
                }
                return Err("Unsaved changes exist; save first or explicitly confirm exiting without saving.".to_string());
            }
            Ok("close")
        }
        other => Err(format!("unsupported close action: {other}")),
    }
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
    let seq = HANDOFF_SEQ.fetch_add(1, Ordering::SeqCst);
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let tmp_path = dir.join(format!(".handoff-{millis:016}-{pid}-{seq:04}-{nonce}.tmp"));
    let final_path = dir.join(format!("open-{millis:016}-{pid}-{seq:04}-{nonce}.req"));
    fs::write(&tmp_path, file_path.as_bytes()).map_err(|e| format!("failed to write handoff request: {e}"))?;
    fs::rename(&tmp_path, &final_path).map_err(|e| {
        let _ = fs::remove_file(&tmp_path);
        format!("failed to publish handoff request: {e}")
    })?;
    Ok(final_path)
}

fn enqueue_focus_handoff(data_dir: &Path) -> Result<PathBuf, String> {
    let dir = open_file_handoff_dir(data_dir);
    fs::create_dir_all(&dir).map_err(|e| format!("failed to create handoff dir: {e}"))?;
    let nonce = generate_desktop_token_checked()?;
    let pid = std::process::id();
    let final_path = dir.join(format!("focus-{pid}-{nonce}.focus"));
    fs::write(&final_path, b"focus").map_err(|e| format!("failed to write focus request: {e}"))?;
    Ok(final_path)
}

fn drain_focus_handoff(data_dir: &Path) -> bool {
    let dir = open_file_handoff_dir(data_dir);
    let Ok(entries) = fs::read_dir(&dir) else {
        return false;
    };
    let mut found = false;
    for entry in entries.flatten() {
        let p = entry.path();
        if p.extension().and_then(|s| s.to_str()) == Some("focus") {
            found = true;
            let _ = fs::remove_file(&p);
        }
    }
    found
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

fn focus_main_window(app: &AppHandle) {
    let app_handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(main_win) = app_handle.get_webview_window("main") {
            let _ = main_win.unminimize();
            let _ = main_win.show();
            let _ = main_win.set_focus();
        }
    });
}

fn spawn_open_file_handoff_watcher(app: AppHandle, shared: Arc<SharedState>, data_dir: PathBuf) {
    thread::spawn(move || {
        loop {
            thread::sleep(Duration::from_millis(350));
            if shared.allow_main_close.load(Ordering::SeqCst) {
                break;
            }
            let focus_requested = drain_focus_handoff(&data_dir);
            let requests = drain_open_file_handoff(&data_dir);
            if requests.is_empty() {
                if focus_requested {
                    focus_main_window(&app);
                }
                continue;
            }
            let ready = shared.status.lock().map(|s| s.ready).unwrap_or(false);
            if !ready {
                if let Ok(mut g) = shared.open_file_args.lock() {
                    for file_path in requests {
                        g.push_back(file_path);
                    }
                }
                focus_main_window(&app);
                continue;
            }
            for file_path in requests {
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
        if let Ok(mut lock_guard) = shared.instance_lock.lock() {
            if lock_guard.is_none() {
                let lock_path = paths.data_dir.join("runtime").join("tauri_instance.lock");
                match InstanceLockGuard::acquire(lock_path) {
                    Ok(guard) => {
                        *lock_guard = Some(guard);
                    }
                    Err(err) => {
                        let pending_files: Vec<String> = shared
                            .open_file_args
                            .lock()
                            .ok()
                            .map(|mut q| q.drain(..).collect())
                            .unwrap_or_default();
                        if !pending_files.is_empty() {
                            for file_path in pending_files {
                                if let Err(handoff_err) = enqueue_open_file_handoff(&paths.data_dir, &file_path) {
                                    push_log(&shared, format!("[BDF Studio] Handoff failed: {handoff_err}"), Some(&log_file));
                                }
                            }
                            force_exit_app(&app, &shared);
                            return;
                        }
                        let _ = enqueue_focus_handoff(&paths.data_dir);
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
        if shared
            .watcher_started
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_ok()
        {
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

        if paths.is_bundled_runtime {
            cmd.env("BDF_STUDIO_RUNTIME_MODE", "bundled");
        } else {
            cmd.env_remove("BDF_STUDIO_RUNTIME_MODE");
        }

        if let Some(install_mode) = detect_install_mode_for_env() {
            cmd.env("BDF_STUDIO_INSTALL_MODE", install_mode);
        }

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
                            .map(|q| summarize_sidecar_crash_logs(&q))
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
                let saved_zoom = read_persisted_zoom(&shared);
                let target_str = format!(
                    "http://127.0.0.1:{port}/?desktop=1&shell=tauri&chrome=frameless&zoom={saved_zoom:.2}"
                );
                if let Ok(url) = tauri::Url::parse(&target_str) {
                    if let Some(main_win) = app.get_webview_window("main") {
                        if let Ok(current_url) = main_win.url() {
                            if current_url.scheme() == "tauri" || current_url.host_str() == Some("tauri.localhost") {
                                splash_url = Some(current_url);
                            }
                        }
                        let _ = main_win.navigate(url);
                        // Always re-apply the persisted zoom (even 1.0) so a
                        // stale WebView2 per-origin zoom from a previous run
                        // cannot override a user-reset 100% setting.
                        let _ = main_win.set_zoom(saved_zoom);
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
                    .map(|q| summarize_sidecar_crash_logs(&q))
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
                if let Some(main_win) = app.get_webview_window("main") {
                    let _ = main_win.set_title("BDF Studio");
                    if let Some(recovery_url) = splash_url.clone().or_else(|| tauri::Url::parse(fallback_splash).ok()) {
                        let _ = main_win.navigate(recovery_url);
                    }
                }
                let sub_windows: Vec<(String, tauri::WebviewWindow)> = app
                    .webview_windows()
                    .into_iter()
                    .filter(|(win_label, _)| win_label.starts_with("sub_"))
                    .collect();
                let sub_labels: Vec<String> = sub_windows.iter().map(|(label, _)| label.clone()).collect();
                reset_close_states_on_sidecar_crash(&shared, &sub_labels);
                for (_, win) in sub_windows {
                    let _ = win.destroy();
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
fn take_initial_open_file(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
) -> Result<Option<String>, String> {
    if window.label() != "main" {
        return Err("take_initial_open_file is restricted to the main window".to_string());
    }
    Ok(state.open_file_args.lock().ok().and_then(|mut g| g.pop_front()))
}

#[tauri::command]
fn get_desktop_token(state: State<'_, Arc<SharedState>>) -> String {
    state.desktop_token.clone()
}

#[tauri::command]
fn desktop_set_dirty(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
    dirty: bool,
) {
    let label = window.label();
    let is_sub = label.starts_with("sub_");
    let was_dirty = is_sub && is_window_dirty(state.inner(), label);
    set_window_dirty(state.inner(), label, dirty);
    if is_sub && was_dirty != dirty {
        notify_main_dirty_subwindows(window.app_handle(), state.inner());
    }
}

#[tauri::command]
fn desktop_ack_close_prompt(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
) {
    set_window_prompt_acked(state.inner(), window.label(), true);
}

#[tauri::command]
fn desktop_start_dragging(window: tauri::WebviewWindow) -> Result<(), String> {
    window.start_dragging().map_err(|e| e.to_string())
}

#[tauri::command]
fn desktop_set_zoom(
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
    zoom: f64,
) -> Result<f64, String> {
    let clamped = clamp_ui_zoom(zoom);
    window.set_zoom(clamped).map_err(|e| e.to_string())?;
    persist_ui_zoom(state.inner(), clamped);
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
    let label = window.label().to_string();
    let ready = state.status.lock().map(|s| s.ready).unwrap_or(false);
    let dirty_subs = if label == "main" {
        active_dirty_subwindows(&app, state.inner())
    } else {
        Vec::new()
    };
    let dirty = is_window_dirty(state.inner(), &label) || !dirty_subs.is_empty();
    let allow = is_window_close_allowed(state.inner(), &label);
    if ready && dirty && !allow {
        trigger_window_close_flow(app, label, Arc::clone(state.inner()));
        return WindowControlResult {
            ok: true,
            error: None,
            minimized: None,
            maximized: None,
            frameless: Some(true),
            closed: Some(false),
        };
    }
    if label == "main" {
        let shared_clone = Arc::clone(state.inner());
        let app_clone = app.clone();
        thread::spawn(move || {
            thread::sleep(Duration::from_millis(60));
            force_exit_app(&app_clone, &shared_clone);
        });
    } else {
        let was_dirty = label.starts_with("sub_") && is_window_dirty(state.inner(), &label);
        set_window_close_allowed(state.inner(), &label, true);
        reset_window_close_state(state.inner(), &label);
        if was_dirty {
            notify_main_dirty_subwindows(&app, state.inner());
        }
        let _ = window.destroy();
    }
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
    let saved_zoom = read_persisted_zoom(state.inner());
    let (title, width, height) = subwindow_spec(&normalized_kind);
    let mut url = tauri::Url::parse(&format!("http://127.0.0.1:{port}/")).map_err(|e| e.to_string())?;
    {
        let mut qp = url.query_pairs_mut();
        qp.append_pair("desktop", "1");
        qp.append_pair("shell", "tauri");
        qp.append_pair("chrome", "frameless");
        qp.append_pair("window", &normalized_kind);
        qp.append_pair("zoom", &format!("{saved_zoom:.2}"));
        if let Some(pid) = project_id.as_deref().map(str::trim).filter(|p| !p.is_empty()) {
            qp.append_pair("project", pid);
        }
    }
    if let Some(existing) = app.get_webview_window(&label) {
        let requested_project = normalize_project_param(project_id.as_deref());
        let existing_url = existing.url().ok();
        let port_changed = existing_url.as_ref().and_then(|u| u.port()) != Some(port);
        let existing_project = existing_url.as_ref().and_then(extract_project_from_url);
        let project_changed = existing_project.as_deref() != requested_project.as_deref();
        let subwindow_dirty = is_window_dirty(state.inner(), &label);
        if should_navigate_existing_subwindow(port_changed, project_changed, subwindow_dirty) {
            if port_changed {
                reset_window_close_state(state.inner(), &label);
                if subwindow_dirty {
                    notify_main_dirty_subwindows(&app, state.inner());
                }
            }
            let _ = existing.navigate(url);
        }
        let _ = existing.set_zoom(saved_zoom);
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        return Ok(true);
    }
    let sub_zoom_shared = Arc::clone(state.inner());
    let builder = WebviewWindowBuilder::new(&app, label, WebviewUrl::External(url))
        .title(title)
        .inner_size(width, height)
        .center()
        .decorations(false)
        .shadow(true)
        .zoom_hotkeys_enabled(true)
        .on_navigation(|nav_url| is_allowed_navigation_url(nav_url))
        .on_page_load(move |window, payload| {
            if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished) {
                // WebView2 restores a per-origin zoom from the profile when the
                // document loads, so re-apply the latest persisted zoom after load too.
                let latest_zoom = read_persisted_zoom(&sub_zoom_shared);
                let _ = window.set_zoom(latest_zoom);
            }
        });
    #[cfg(target_os = "windows")]
    let builder = apply_optional_cdp_options(builder);
    let sub_win = builder.build().map_err(|e| e.to_string())?;
    // Always apply the persisted zoom, including 1.0: WebView2 keeps a
    // per-origin zoom level in the profile, so a freshly created webview can
    // inherit a stale zoom (e.g. 1.5) from a previously closed subwindow.
    let _ = sub_win.set_zoom(saved_zoom);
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

fn is_default_ai_root_path(target: &Path) -> bool {
    let default_ai = strip_windows_verbatim_prefix(resolve_data_dir_early().join("ai"));
    let clean_target = strip_windows_verbatim_prefix(target.to_path_buf());
    #[cfg(target_os = "windows")]
    {
        let a = clean_target.to_string_lossy().trim_end_matches(['\\', '/']).to_ascii_lowercase();
        let b = default_ai.to_string_lossy().trim_end_matches(['\\', '/']).to_ascii_lowercase();
        a == b
    }
    #[cfg(not(target_os = "windows"))]
    {
        clean_target == default_ai
    }
}

#[tauri::command]
async fn desktop_reveal_path(app: AppHandle, path: String) -> RevealResultPayload {
    let target = PathBuf::from(&path);
    if !target.exists() && is_default_ai_root_path(&target) {
        let _ = fs::create_dir_all(&target);
    }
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
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
    action: String,
) -> Result<serde_json::Value, String> {
    let label = window.label().to_string();
    let ready = state.status.lock().map(|s| s.ready).unwrap_or(false);
    let dirty_subs = if label == "main" {
        active_dirty_subwindows(&app, state.inner())
    } else {
        Vec::new()
    };
    let window_dirty = is_window_dirty(state.inner(), &label);
    match resolve_close_decision(&label, &action, ready, window_dirty, &dirty_subs) {
        Ok("cancel") => {
            set_window_close_allowed(state.inner(), &label, false);
            set_window_prompt_acked(state.inner(), &label, false);
            if label == "main" {
                if let Ok(mut guard) = state.last_close_request.lock() {
                    *guard = None;
                }
            }
            if let Ok(mut map) = state.window_close.lock() {
                if let Some(entry) = map.get_mut(&label) {
                    entry.last_request = None;
                }
            }
            Ok(serde_json::json!({ "ok": true, "cancelled": true }))
        }
        Ok("close") | Ok("exit") => {
            if label == "main" {
                set_window_close_allowed(state.inner(), "main", true);
                let shared_clone = Arc::clone(state.inner());
                let app_clone = app.clone();
                thread::spawn(move || {
                    thread::sleep(Duration::from_millis(60));
                    force_exit_app(&app_clone, &shared_clone);
                });
            } else {
                set_window_close_allowed(state.inner(), &label, true);
                let app_clone = app.clone();
                let shared_clone = Arc::clone(state.inner());
                let lbl = label.clone();
                let _ = app.run_on_main_thread(move || {
                    let was_dirty = lbl.starts_with("sub_") && is_window_dirty(&shared_clone, &lbl);
                    reset_window_close_state(&shared_clone, &lbl);
                    if was_dirty {
                        notify_main_dirty_subwindows(&app_clone, &shared_clone);
                    }
                    if let Some(win) = app_clone.get_webview_window(&lbl) {
                        let _ = win.destroy();
                    }
                });
            }
            Ok(serde_json::json!({ "ok": true }))
        }
        Err(err) => Ok(serde_json::json!({
            "ok": false,
            "error": err,
            "dirty_subwindows": dirty_subs,
        })),
        Ok(_) => Ok(serde_json::json!({ "ok": false, "error": format!("unsupported close action: {action}") })),
    }
}

fn detect_install_mode_from_exe(exe_path: Option<&Path>) -> Option<String> {
    if let Ok(explicit) = std::env::var("BDF_STUDIO_INSTALL_MODE") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    #[cfg(target_os = "windows")]
    {
        let exe = exe_path?;
        let dir = exe.parent()?;
        if dir.join(".portable").exists() {
            return None;
        }
        if dir.join("unins000.exe").is_file() {
            return Some("windows_inno".to_string());
        }
        if dir.join("uninstall.exe").is_file() {
            return Some("windows_nsis".to_string());
        }
        let dir_lower = dir.to_string_lossy().to_ascii_lowercase();
        let is_cargo_target = dir_lower.contains(r"\target\debug") || dir_lower.contains(r"\target\release");
        if !is_cargo_target && dir.join("resources").join("runtime").is_dir() {
            return Some("windows_inno".to_string());
        }
        None
    }
    #[cfg(not(target_os = "windows"))]
    {
        let _ = exe_path;
        None
    }
}

fn detect_install_mode_for_env() -> Option<String> {
    let exe = std::env::current_exe().ok();
    detect_install_mode_from_exe(exe.as_deref())
}

fn validate_update_installer_path(raw_path: &str, data_dir: &Path) -> Result<PathBuf, String> {
    let trimmed = raw_path.trim();
    if trimmed.is_empty() {
        return Err("installer path is empty".to_string());
    }
    let cache_dir = data_dir.join("updates").join("cache");
    let canonical_cache = fs::canonicalize(&cache_dir)
        .map_err(|err| format!("update cache directory is unavailable: {err}"))?;
    let candidate = PathBuf::from(trimmed);
    let canonical_file = fs::canonicalize(&candidate)
        .map_err(|err| format!("installer file not found: {err}"))?;
    if !canonical_file.starts_with(&canonical_cache) {
        return Err("installer path must reside inside the BDF Studio update cache".to_string());
    }
    if !canonical_file.is_file() {
        return Err("installer path is not a regular file".to_string());
    }
    let file_name = canonical_file
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| "installer filename is invalid".to_string())?;
    let lower = file_name.to_ascii_lowercase();
    if !lower.starts_with("bdfstudio-") || !lower.ends_with(".exe") {
        return Err(format!("unexpected installer filename: {file_name}"));
    }
    Ok(canonical_file)
}

#[cfg(target_os = "windows")]
const WINDOWS_UPDATE_INSTALLER_ARGS: &[&str] = &[
    "/SILENT",
    "/SUPPRESSMSGBOXES",
    "/NORESTART",
    "/CLOSEAPPLICATIONS",
    "/FORCECLOSEAPPLICATIONS",
    "/BDF_AUTOSTART",
];

#[cfg(target_os = "windows")]
fn spawn_detached_update_installer(installer_path: &Path) -> Result<(), String> {
    let launch_path = strip_windows_verbatim_prefix(installer_path.to_path_buf());
    let args = WINDOWS_UPDATE_INSTALLER_ARGS;
    let mut cmd_breakaway = Command::new(&launch_path);
    cmd_breakaway
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB);
    if cmd_breakaway.spawn().is_ok() {
        return Ok(());
    }
    let mut cmd_detached = Command::new(&launch_path);
    cmd_detached
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    cmd_detached
        .spawn()
        .map(|_| ())
        .map_err(|err| format!("failed to start installer: {err}"))
}

#[cfg(not(target_os = "windows"))]
fn spawn_detached_update_installer(_installer_path: &Path) -> Result<(), String> {
    Err("in-app installer handoff is only supported on Windows".to_string())
}

#[tauri::command]
async fn desktop_launch_update_installer(
    app: AppHandle,
    window: tauri::WebviewWindow,
    state: State<'_, Arc<SharedState>>,
    installer_path: String,
    force_discard_subwindows: Option<bool>,
) -> Result<serde_json::Value, String> {
    if window.label() != "main" {
        return Ok(serde_json::json!({
            "ok": false,
            "error": "update installer launch is restricted to the main window",
        }));
    }
    if !force_discard_subwindows.unwrap_or(false) {
        let dirty_subs = active_dirty_subwindows(&app, state.inner());
        if !dirty_subs.is_empty() {
            return Ok(serde_json::json!({
                "ok": false,
                "dirty_subwindows": dirty_subs,
                "error": "Subwindow(s) have unsaved changes. Save or close them before updating.",
            }));
        }
    }
    let data_dir = state
        .data_dir
        .lock()
        .ok()
        .and_then(|d| d.clone())
        .ok_or_else(|| "desktop data directory is unavailable".to_string())?;
    let cache_dir = data_dir.join("updates").join("cache");
    let validated = match validate_update_installer_path(&installer_path, &data_dir) {
        Ok(p) => p,
        Err(err) => {
            return Ok(serde_json::json!({
                "ok": false,
                "error": err,
                "cache_dir": strip_windows_verbatim_prefix(cache_dir).to_string_lossy(),
            }));
        }
    };
    if let Err(err) = spawn_detached_update_installer(&validated) {
        return Ok(serde_json::json!({
            "ok": false,
            "error": err,
            "cache_dir": strip_windows_verbatim_prefix(cache_dir).to_string_lossy(),
        }));
    }
    set_window_close_allowed(state.inner(), "main", true);
    let shared_clone = Arc::clone(state.inner());
    let app_clone = app.clone();
    thread::spawn(move || {
        thread::sleep(Duration::from_millis(80));
        force_exit_app(&app_clone, &shared_clone);
    });
    Ok(serde_json::json!({
        "ok": true,
        "launched": strip_windows_verbatim_prefix(validated).to_string_lossy(),
    }))
}

fn is_flag_os_arg(raw: &std::ffi::OsStr) -> bool {
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::ffi::OsStrExt;
        return raw.encode_wide().next() == Some(b'-' as u16);
    }
    #[cfg(not(target_os = "windows"))]
    {
        use std::os::unix::ffi::OsStrExt;
        raw.as_bytes().first() == Some(&b'-')
    }
}

fn normalize_open_file_os_arg(raw: &std::ffi::OsStr) -> Option<String> {
    if raw.is_empty() || is_flag_os_arg(raw) {
        return None;
    }
    let path = Path::new(raw);
    if !path.exists() || !path.is_file() {
        return None;
    }
    let resolved = fs::canonicalize(path)
        .or_else(|_| std::env::current_dir().map(|cwd| cwd.join(path)))
        .unwrap_or_else(|_| path.to_path_buf());
    let cleaned = strip_windows_verbatim_prefix(resolved).to_string_lossy().trim().to_string();
    (!cleaned.is_empty()).then_some(cleaned)
}

fn collect_open_file_args_from<I>(args: I) -> Vec<String>
where
    I: IntoIterator<Item = OsString>,
{
    let mut collected = Vec::new();
    for raw in args {
        if let Some(normalized) = normalize_open_file_os_arg(&raw) {
            if !collected.iter().any(|existing: &String| existing == &normalized) {
                collected.push(normalized);
            }
        }
    }
    collected
}

const WEBVIEW2_RUNTIME_INSTALL_URL: &str = "https://developer.microsoft.com/microsoft-edge/webview2/";

/// Formats the concise user-facing desktop startup failure dialog. Kept as a
/// pure function so unit tests can verify the WebView2 and browser fallback
/// guidance without touching Win32.
fn format_desktop_startup_failure_message(detail: &str) -> String {
    let mut message = format!(
        "无法启动桌面窗口，可能缺少 Microsoft Edge WebView2 Runtime。\n\
         请安装 WebView2，或改用浏览器模式运行 bdf-server --open-browser。\n\
         \n\
         Could not open the desktop window (WebView2 Runtime may be missing).\n\
         Install WebView2, or run bdf-server --open-browser instead.\n\
         \n\
         {WEBVIEW2_RUNTIME_INSTALL_URL}"
    );
    let detail = detail.trim();
    if !detail.is_empty() {
        message.push_str("\n\nDetails: ");
        message.push_str(detail);
    }
    message
}

fn write_desktop_startup_failure_log(log_file: &Path, detail: &str) {
    let line = format!(
        "[BDF Studio] FATAL desktop startup failure (WebView2 Runtime missing or window creation failed): {detail}"
    );
    if let Some(parent) = log_file.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(log_file) {
        let _ = writeln!(file, "{line}");
    }
    eprintln!("{line}");
}

#[cfg(target_os = "windows")]
fn show_desktop_startup_failure_message_box(message: &str) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};
    let title: Vec<u16> = "BDF Studio"
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let body: Vec<u16> = message.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            body.as_ptr(),
            title.as_ptr(),
            MB_OK | MB_ICONERROR,
        );
    }
}

fn report_desktop_startup_failure(log_file: &Path, detail: &str) -> ! {
    write_desktop_startup_failure_log(log_file, detail);
    let message = format_desktop_startup_failure_message(detail);
    #[cfg(target_os = "windows")]
    show_desktop_startup_failure_message_box(&message);
    #[cfg(not(target_os = "windows"))]
    eprintln!("{message}");
    std::process::exit(1);
}
pub fn run() {
    let shared = Arc::new(SharedState::default());
    let file_args = collect_open_file_args_from(std::env::args_os().skip(1));
    let early_data_dir = resolve_data_dir_early();
    let early_log_dir = strip_windows_verbatim_prefix(early_data_dir.join("logs"));
    let _ = fs::create_dir_all(&early_log_dir);
    let early_log_file = early_log_dir.join("desktop_sidecar.log");

    // Acquire single-instance lock BEFORE building any WebView2 window so duplicate
    // launches sharing the same WEBVIEW2_USER_DATA_FOLDER forward cleanly and exit 0.
    let lock_path = early_data_dir.join("runtime").join("tauri_instance.lock");
    match InstanceLockGuard::acquire(lock_path) {
        Ok(guard) => {
            if let Ok(mut lock_guard) = shared.instance_lock.lock() {
                *lock_guard = Some(guard);
            }
            if let Ok(mut d) = shared.data_dir.lock() {
                *d = Some(early_data_dir.clone());
            }
            let state_path = early_data_dir.join("desktop_state.json");
            let loaded_state = load_persisted_desktop_state(&state_path);
            if let Ok(mut sp) = shared.desktop_state_path.lock() {
                *sp = Some(state_path);
            }
            if let Ok(mut ds) = shared.desktop_state.lock() {
                *ds = loaded_state;
            }
            if let Ok(mut l) = shared.log_dir.lock() {
                *l = Some(early_log_dir);
            }
            if let Ok(mut q) = shared.open_file_args.lock() {
                for p in file_args {
                    q.push_back(p);
                }
            }
        }
        Err(err) => {
            if !file_args.is_empty() {
                for p in &file_args {
                    match enqueue_open_file_handoff(&early_data_dir, p) {
                        Ok(_) => push_log(
                            &shared,
                            format!("[BDF Studio] Forwarded file open request to running instance: {p}"),
                            Some(&early_log_file),
                        ),
                        Err(handoff_err) => push_log(
                            &shared,
                            format!("[BDF Studio] Handoff failed: {handoff_err}"),
                            Some(&early_log_file),
                        ),
                    }
                }
            } else {
                let _ = enqueue_focus_handoff(&early_data_dir);
                push_log(
                    &shared,
                    format!("[BDF Studio] Focus forwarded to running instance ({err})"),
                    Some(&early_log_file),
                );
            }
            return;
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
            desktop_launch_update_installer,
        ])
        .on_window_event(|window, event| match event {
            WindowEvent::Resized(_) | WindowEvent::Moved(_) | WindowEvent::ScaleFactorChanged { .. } => {
                if window.label() == "main" {
                    let state = window.state::<Arc<SharedState>>();
                    record_main_window_geometry(state.inner(), window);
                }
            }
            WindowEvent::CloseRequested { api, .. } => {
                let label = window.label().to_string();
                let state = window.state::<Arc<SharedState>>();
                let ready = state.status.lock().map(|s| s.ready).unwrap_or(false);
                let allow = is_window_close_allowed(state.inner(), &label);
                if label == "main" {
                    record_main_window_geometry(state.inner(), window);
                    let dirty_subs = active_dirty_subwindows(window.app_handle(), state.inner());
                    let dirty = is_window_dirty(state.inner(), "main") || !dirty_subs.is_empty();
                    if !allow && ready && dirty {
                        api.prevent_close();
                        trigger_window_close_flow(window.app_handle().clone(), label, Arc::clone(state.inner()));
                    } else {
                        let is_max = window.is_maximized().unwrap_or(false);
                        let is_min = window.is_minimized().unwrap_or(false);
                        commit_pending_normal_rect(state.inner(), is_max, is_min, now_epoch_millis(), true);
                        persist_desktop_state_now(state.inner());
                        set_window_close_allowed(state.inner(), "main", true);
                        for (sub_label, win) in window.app_handle().webview_windows() {
                            if sub_label != "main" {
                                reset_window_close_state(state.inner(), &sub_label);
                                let _ = win.destroy();
                            }
                        }
                    }
                } else if label.starts_with("sub_") {
                    let dirty = is_window_dirty(state.inner(), &label);
                    if !allow && ready && dirty {
                        api.prevent_close();
                        trigger_window_close_flow(window.app_handle().clone(), label, Arc::clone(state.inner()));
                    } else {
                        reset_window_close_state(state.inner(), &label);
                        if dirty {
                            notify_main_dirty_subwindows(window.app_handle(), state.inner());
                        }
                    }
                }
            }
            WindowEvent::Destroyed => {
                let label = window.label().to_string();
                if label.starts_with("sub_") {
                    let state = window.state::<Arc<SharedState>>();
                    let was_dirty = is_window_dirty(state.inner(), &label);
                    reset_window_close_state(state.inner(), &label);
                    if was_dirty {
                        notify_main_dirty_subwindows(window.app_handle(), state.inner());
                    }
                }
            }
            _ => {}
        })
        .setup(|app| {
            let mut win_cfg = app
                .config()
                .app
                .windows
                .first()
                .cloned()
                .ok_or_else(|| std::io::Error::new(std::io::ErrorKind::NotFound, "missing main window config"))?;
            let state = app.state::<Arc<SharedState>>();
            let saved_main = state
                .desktop_state
                .lock()
                .map(|s| s.main.clone())
                .unwrap_or_default();
            let saved_zoom = read_persisted_zoom(state.inner());
            let (monitors, primary) = collect_monitor_work_areas(app.handle());
            let resolved = resolve_main_window_geometry(&saved_main, &monitors, primary);
            win_cfg.width = resolved.width;
            win_cfg.height = resolved.height;
            win_cfg.center = resolved.x.is_none() || resolved.y.is_none();
            let mut main_builder = WebviewWindowBuilder::from_config(app.handle(), &win_cfg)?
                .on_navigation(|nav_url| is_allowed_navigation_url(nav_url));
            if let (Some(x), Some(y)) = (resolved.x, resolved.y) {
                main_builder = main_builder.position(x, y);
            }
            if resolved.maximized {
                main_builder = main_builder.maximized(true);
            }
            let main_zoom_shared = Arc::clone(state.inner());
            main_builder = main_builder.on_page_load(move |window, payload| {
                if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished)
                    && payload
                        .url()
                        .query()
                        .map(|q| q.contains("shell=tauri"))
                        .unwrap_or(false)
                {
                    // Re-apply the latest persisted zoom once the main document loads;
                    // WebView2 otherwise restores a stale per-origin zoom from
                    // the profile (e.g. after the user reset zoom to 100%).
                    let latest_zoom = read_persisted_zoom(&main_zoom_shared);
                    let _ = window.set_zoom(latest_zoom);
                }
            });
            #[cfg(target_os = "windows")]
            let main_builder = apply_optional_cdp_options(main_builder);
            let _main_win = main_builder.build()?;
            let log_file = state
                .log_dir
                .lock()
                .ok()
                .and_then(|g| g.clone())
                .map(|d| d.join("desktop_sidecar.log"));
            push_log(
                state.inner(),
                format!(
                    "[BDF Studio] Restored main window geometry x={:?} y={:?} width={} height={} maximized={} fallback={} zoom={saved_zoom:.2}",
                    resolved.x, resolved.y, resolved.width, resolved.height, resolved.maximized, resolved.used_fallback
                ),
                log_file.as_deref(),
            );
            let tracking_shared = Arc::clone(state.inner());
            thread::spawn(move || {
                thread::sleep(Duration::from_millis(250));
                tracking_shared.desktop_state_tracking_enabled.store(true, Ordering::SeqCst);
            });
            spawn_desktop_state_writer(app.handle().clone(), Arc::clone(state.inner()));
            spawn_backend_supervisor(app.handle().clone(), Arc::clone(state.inner()));
            Ok(())
        })
        .build(tauri::generate_context!());
    let app = match app {
        Ok(app) => app,
        Err(err) => report_desktop_startup_failure(
            &early_log_file,
            &format!("error while building BDF Studio desktop application: {err}"),
        ),
    };

    let exit_shared = Arc::clone(&shared);
    let run_outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
        app.run(move |app_handle, event| match event {
        RunEvent::ExitRequested { api, .. } => {
            if !exit_shared.allow_main_close.load(Ordering::SeqCst) {
                let ready = exit_shared.status.lock().map(|s| s.ready).unwrap_or(false);
                let dirty_subs = active_dirty_subwindows(app_handle, &exit_shared);
                let dirty = is_window_dirty(&exit_shared, "main") || !dirty_subs.is_empty();
                if ready && dirty {
                    api.prevent_exit();
                    trigger_window_close_flow(
                        app_handle.clone(),
                        "main".to_string(),
                        Arc::clone(&exit_shared),
                    );
                }
            }
        }
        RunEvent::Exit => {
            persist_desktop_state_now(&exit_shared);
            exit_shared.allow_main_close.store(true, Ordering::SeqCst);
            if let Ok(mut gen_guard) = exit_shared.generation.lock() {
                *gen_guard = gen_guard.wrapping_add(1);
            }
            kill_child_process(&exit_shared);
            if let Ok(mut lock_guard) = exit_shared.instance_lock.lock() {
                *lock_guard = None;
            }
        }
        _ => {}
    });
    }));
    if let Err(payload) = run_outcome {
        let detail = if let Some(text) = payload.downcast_ref::<&str>() {
            (*text).to_string()
        } else if let Some(text) = payload.downcast_ref::<String>() {
            text.clone()
        } else {
            "unknown panic payload".to_string()
        };
        report_desktop_startup_failure(
            &early_log_file,
            &format!("error while running BDF Studio desktop application: {detail}"),
        );
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn desktop_startup_failure_message_mentions_webview2_and_web_fallback() {
        let message = super::format_desktop_startup_failure_message(
            "webview creation failed: 0x80070002 WebView2 runtime not found",
        );
        assert!(message.contains("WebView2"), "must mention WebView2: {message}");
        assert!(message.contains("Microsoft Edge WebView2 Runtime"));
        assert!(message.contains("bdf-server --open-browser"));
        assert!(message.contains(super::WEBVIEW2_RUNTIME_INSTALL_URL));
        assert!(message.contains("Details: webview creation failed: 0x80070002"));

        // Empty/whitespace detail must not leave a dangling section header.
        let without_detail = super::format_desktop_startup_failure_message("   ");
        assert!(without_detail.contains("WebView2"));
        assert!(without_detail.contains("bdf-server --open-browser"));
        assert!(!without_detail.contains("Details:"));
    }

    #[test]
    fn desktop_startup_failure_log_records_detail_under_data_dir() {
        let temp = TempDir::new("startup_failure_log");
        let log_file = temp.path().join("logs").join("desktop_sidecar.log");
        super::write_desktop_startup_failure_log(&log_file, "simulated missing WebView2");
        let content = std::fs::read_to_string(&log_file).expect("startup failure log must be written");
        assert!(content.contains("FATAL desktop startup failure"));
        assert!(content.contains("simulated missing WebView2"));
    }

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
            "desktop_launch_update_installer",
        ];

        let splash_only_cmds = [
            "get_backend_status",
            "get_startup_logs",
            "retry_backend_start",
            "open_startup_log_dir",
            "desktop_start_dragging",
            "desktop_close",
        ];
        let subwindow_allowed_cmds = [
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
            "desktop_reveal_path",
            "desktop_resolve_close",
        ];
        let subwindow_denied_cmds = [
            "take_initial_open_file",
            "get_backend_status",
            "get_startup_logs",
            "retry_backend_start",
            "open_startup_log_dir",
            "desktop_open_subwindow",
            "desktop_close_subwindow",
            "desktop_open_file_dialog",
            "desktop_open_folder_dialog",
            "desktop_save_file_dialog",
            "desktop_launch_update_installer",
        ];

        for cmd in custom_commands {
            assert!(
                authority.resolve_access(cmd, "main", "main", &remote_main).is_some(),
                "{cmd} should be allowed for localhost main origin"
            );
            assert!(
                authority.resolve_access(cmd, "main", "main", &untrusted).is_none(),
                "{cmd} must be denied for untrusted remote origin"
            );
            if splash_only_cmds.contains(&cmd) {
                assert!(
                    authority.resolve_access(cmd, "main", "main", &local_origin).is_some(),
                    "{cmd} should be allowed for local splash origin"
                );
            } else {
                assert!(
                    authority.resolve_access(cmd, "main", "main", &local_origin).is_none(),
                    "{cmd} must be denied for local splash origin"
                );
            }
            if subwindow_allowed_cmds.contains(&cmd) {
                assert!(
                    authority
                        .resolve_access(cmd, "sub_setup", "sub_setup", &remote_sub)
                        .is_some(),
                    "{cmd} should be allowed for localhost subwindow origin"
                );
            }
            if subwindow_denied_cmds.contains(&cmd) {
                assert!(
                    authority
                        .resolve_access(cmd, "sub_setup", "sub_setup", &remote_sub)
                        .is_none(),
                    "{cmd} must be denied for localhost subwindow origin"
                );
            }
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

        // Verify the 5th close-bypass channel (plugin:window|destroy) is completely closed for all frontend origins.
        assert!(
            authority
                .resolve_access("plugin:window|destroy", "main", "main", &remote_main)
                .is_none(),
            "plugin:window|destroy must be denied for localhost main origin"
        );
        assert!(
            authority
                .resolve_access("plugin:window|destroy", "main", "main", &local_origin)
                .is_none(),
            "plugin:window|destroy must be denied for local splash origin"
        );
        assert!(
            authority
                .resolve_access("plugin:window|destroy", "sub_setup", "sub_setup", &remote_sub)
                .is_none(),
            "plugin:window|destroy must be denied for localhost subwindow origin"
        );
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

    #[test]
    fn redact_log_line_scrubs_non_users_spaced_apostrophe_paths() {
        let raw = r"[BDF Studio] Starting sidecar python=C:\Temp\BDF 壳测试_日本語's dir 2B\py\python.exe data_dir=C:\Temp\BDF 壳测试_日本語's dir 2B\c1_default_nocdp\data";
        let redacted = super::redact_log_line(raw);
        assert!(!redacted.contains("壳测试"), "leaked CJK path tail: {redacted}");
        assert!(!redacted.contains("c1_default_nocdp"), "leaked tail dir: {redacted}");
        assert!(!redacted.contains("python.exe"), "leaked exe tail: {redacted}");
        assert!(redacted.contains("python=<redacted-path>"), "missing redacted python: {redacted}");
        assert!(redacted.contains("data_dir=<redacted-path>"), "missing redacted data_dir: {redacted}");
    }

    #[test]
    fn summarize_sidecar_crash_logs_filters_routine_http_access_lines() {
        let mut logs = std::collections::VecDeque::new();
        logs.push_back("INFO:     127.0.0.1:57201 - \"GET /api/system/diagnostics HTTP/1.1\" 200 OK".to_string());
        logs.push_back("INFO:     127.0.0.1:56750 - \"PUT /api/projects/p1 HTTP/1.1\" 200 OK".to_string());
        logs.push_back("INFO:     Started server process [12345]".to_string());
        logs.push_back("INFO:     Application startup complete.".to_string());
        logs.push_back("DeprecationWarning: on_event is deprecated".to_string());
        let empty_summary = super::summarize_sidecar_crash_logs(&logs);
        assert!(!empty_summary.contains("200 OK"));
        assert!(!empty_summary.contains("Started server process"));
        assert!(!empty_summary.contains("Application startup complete"));
        assert!(empty_summary.contains("No error details"));

        logs.push_back("ERROR:    audio worker aborted".to_string());
        logs.push_back("CRITICAL: unrecoverable sidecar crash".to_string());
        logs.push_back("[redacted traceback]".to_string());
        logs.push_back("RuntimeError: [redacted exception]".to_string());
        logs.push_back("INFO:     127.0.0.1:56750 - \"GET /api/jobs HTTP/1.1\" 304 Not Modified".to_string());
        let summary = super::summarize_sidecar_crash_logs(&logs);
        assert!(summary.contains("audio worker aborted"));
        assert!(summary.contains("CRITICAL: unrecoverable sidecar crash"));
        assert!(summary.contains("[redacted traceback]"));
        assert!(summary.contains("RuntimeError: [redacted exception]"));
        assert!(!summary.contains("200 OK"));
        assert!(!summary.contains("304 Not Modified"));
        assert!(!summary.contains("Started server process"));
    }

    #[test]
    fn desktop_state_roundtrip_and_offscreen_fallback_are_safe() {
        let temp = TempDir::new("desktop_state");
        let state_path = temp.path().join("desktop_state.json");
        let mut state = super::PersistedDesktopState::default();
        state.zoom = 1.25;
        state.main.x = Some(120.0);
        state.main.y = Some(80.0);
        state.main.width = Some(1280.0);
        state.main.height = Some(760.0);
        state.main.maximized = Some(true);
        super::save_persisted_desktop_state(&state_path, &state).expect("save state");
        let loaded = super::load_persisted_desktop_state(&state_path);
        assert_eq!(loaded.zoom, 1.25);
        assert_eq!(loaded.main.x, Some(120.0));
        assert_eq!(loaded.main.y, Some(80.0));
        assert_eq!(loaded.main.width, Some(1280.0));
        assert_eq!(loaded.main.height, Some(760.0));
        assert_eq!(loaded.main.maximized, Some(true));

        let primary = super::LogicalRect {
            x: 0.0,
            y: 0.0,
            width: 1920.0,
            height: 1032.0,
        };
        let offscreen = super::PersistedWindowGeometry {
            x: Some(4200.0),
            y: Some(2500.0),
            width: Some(1280.0),
            height: Some(760.0),
            maximized: Some(false),
            ..Default::default()
        };
        let resolved_offscreen = super::resolve_main_window_geometry(&offscreen, &[primary], Some(primary));
        assert!(resolved_offscreen.used_fallback);
        assert_eq!(resolved_offscreen.x, Some(320.0));
        assert_eq!(resolved_offscreen.y, Some(136.0));
        assert_eq!(resolved_offscreen.width, 1280.0);
        assert_eq!(resolved_offscreen.height, 760.0);

        let valid_secondary = super::LogicalRect {
            x: -1280.0,
            y: 0.0,
            width: 1280.0,
            height: 984.0,
        };
        let on_secondary = super::PersistedWindowGeometry {
            x: Some(-1200.0),
            y: Some(40.0),
            width: Some(1100.0),
            height: Some(700.0),
            maximized: Some(false),
            ..Default::default()
        };
        let resolved_secondary = super::resolve_main_window_geometry(
            &on_secondary,
            &[primary, valid_secondary],
            Some(primary),
        );
        assert!(!resolved_secondary.used_fallback);
        assert_eq!(resolved_secondary.x, Some(-1200.0));
        assert_eq!(resolved_secondary.y, Some(40.0));

        // Corrupt JSON and partial bad fields must degrade safely.
        std::fs::write(&state_path, "{broken json").expect("write corrupt");
        let corrupt = super::load_persisted_desktop_state(&state_path);
        assert_eq!(corrupt.zoom, 1.0);
        std::fs::write(
            &state_path,
            r#"{"version":1,"zoom":1.4,"main":{"x":"bad","width":400,"height":300,"maximized":"false"}}"#,
        )
        .expect("write partial");
        let partial = super::load_persisted_desktop_state(&state_path);
        assert_eq!(partial.zoom, 1.4);
        assert_eq!(partial.main.x, None);
        assert_eq!(partial.main.maximized, Some(false));
        let clamped = super::resolve_main_window_geometry(&partial.main, &[primary], Some(primary));
        assert_eq!(clamped.width, super::MAIN_MIN_WIDTH);
        assert_eq!(clamped.height, super::MAIN_MIN_HEIGHT);
        assert!(!clamped.maximized);
    }

    #[test]
    fn pending_normal_rect_is_discarded_on_maximize_and_committed_when_stable() {
        let shared = super::SharedState::default();
        {
            let mut state = shared.desktop_state.lock().unwrap();
            state.main.x = Some(140.0);
            state.main.y = Some(90.0);
            state.main.width = Some(1244.0);
            state.main.height = Some(771.0);
            state.main.maximized = Some(false);
        }
        // Transient maximize transition frame arrives before is_maximized() flips true.
        *shared.pending_normal_rect.lock().unwrap() = Some((-8.0, -8.0, 2560.0, 1392.0, 1000));
        super::commit_pending_normal_rect(&shared, true, false, 1050, false);
        assert!(shared.pending_normal_rect.lock().unwrap().is_none());
        let after_max = shared.desktop_state.lock().unwrap().main.clone();
        assert_eq!(after_max.x, Some(140.0));
        assert_eq!(after_max.width, Some(1244.0));

        // Real normal resize stabilizes past 300ms and commits.
        *shared.pending_normal_rect.lock().unwrap() = Some((200.0, 120.0, 1300.0, 800.0, 2000));
        super::commit_pending_normal_rect(&shared, false, false, 2100, false);
        assert_eq!(shared.desktop_state.lock().unwrap().main.width, Some(1244.0));
        super::commit_pending_normal_rect(&shared, false, false, 2350, false);
        let after_commit = shared.desktop_state.lock().unwrap().main.clone();
        assert_eq!(after_commit.x, Some(200.0));
        assert_eq!(after_commit.y, Some(120.0));
        assert_eq!(after_commit.width, Some(1300.0));
        assert_eq!(after_commit.height, Some(800.0));
    }

    #[test]
    fn close_request_hook_blocks_silent_force_close_when_dirty() {
        let dirty_js = super::close_request_hook_js(true, &[]);
        assert!(!dirty_js.contains("desktop_resolve_close"));
        assert!(dirty_js.contains("__bdfStudioCloseRequested"));

        let sub_dirty_js = super::close_request_hook_js(false, &["sub_mixer".to_string()]);
        assert!(!sub_dirty_js.contains("desktop_resolve_close"));
        assert!(sub_dirty_js.contains("sub_mixer"));

        let clean_js = super::close_request_hook_js(false, &[]);
        assert!(clean_js.contains("desktop_resolve_close"));
    }

    #[test]
    fn resolve_close_decision_enforces_allowed_actions_and_dirty_guard() {
        assert_eq!(super::resolve_close_decision("main", "cancel", true, true, &[]), Ok("cancel"));
        assert_eq!(super::resolve_close_decision("main", "exit", true, true, &["sub_mixer".to_string()]), Ok("exit"));
        assert_eq!(super::resolve_close_decision("main", "close", true, false, &[]), Ok("close"));
        assert!(super::resolve_close_decision("main", "close", true, true, &[]).is_err());
        assert!(super::resolve_close_decision("main", "close", true, false, &["sub_mixer".to_string()]).is_err());
        assert!(super::resolve_close_decision("sub_mixer", "close", true, true, &[]).is_err());
        assert_eq!(super::resolve_close_decision("sub_mixer", "close", true, false, &[]), Ok("close"));
        assert_eq!(super::resolve_close_decision("sub_mixer", "exit", true, true, &[]), Ok("exit"));
        for forbidden in ["discard", "exit_without_saving", "save_and_exit", "bogus"] {
            assert!(super::resolve_close_decision("main", forbidden, true, false, &[]).is_err());
        }
    }

    #[test]
    fn collect_open_file_args_preserves_multiple_files_and_skips_invalid_os_strings() {
        let temp = TempDir::new("multi_args");
        let f1 = temp.path().join("first.bdfproj");
        let f2 = temp.path().join("second 中文.bdfproj");
        std::fs::write(&f1, b"{}").expect("create f1");
        std::fs::write(&f2, b"{}").expect("create f2");
        let mut args = vec![
            std::ffi::OsString::from("--flag"),
            f1.clone().into_os_string(),
            f2.clone().into_os_string(),
            f1.clone().into_os_string(),
            temp.path().join("missing.bdfproj").into_os_string(),
        ];
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::ffi::OsStringExt;
            args.push(std::ffi::OsString::from_wide(&[b'C' as u16, b':' as u16, b'\\' as u16, 0xD800]));
        }
        let collected = super::collect_open_file_args_from(args);
        assert_eq!(collected.len(), 2);
        assert!(collected[0].ends_with("first.bdfproj"));
        assert!(collected[1].ends_with("second 中文.bdfproj"));
    }

    #[test]
    fn open_file_handoff_preserves_fifo_order_and_focus_signal() {
        let temp = TempDir::new("fifo_handoff");
        super::enqueue_open_file_handoff(temp.path(), "C:\\tmp\\first.bdfproj").expect("enqueue 1");
        super::enqueue_open_file_handoff(temp.path(), "C:\\tmp\\second.bdfproj").expect("enqueue 2");
        assert_eq!(
            super::drain_open_file_handoff(temp.path()),
            vec!["C:\\tmp\\first.bdfproj".to_string(), "C:\\tmp\\second.bdfproj".to_string()]
        );
        super::enqueue_focus_handoff(temp.path()).expect("enqueue focus");
        assert!(super::drain_focus_handoff(temp.path()));
        assert!(!super::drain_focus_handoff(temp.path()));
    }

    #[test]
    fn begin_window_close_request_handles_subwindow_without_deadlock() {
        let shared = super::SharedState::default();
        super::set_window_dirty(&shared, "sub_mixer", true);
        assert_eq!(super::begin_window_close_request(&shared, "sub_mixer", true), Some(false));
        assert_eq!(super::begin_window_close_request(&shared, "sub_mixer", true), Some(false));
        super::set_window_prompt_acked(&shared, "sub_mixer", true);
        assert_eq!(super::begin_window_close_request(&shared, "sub_mixer", true), None);
        super::set_window_dirty(&shared, "sub_mixer", false);
        assert_eq!(super::begin_window_close_request(&shared, "sub_mixer", false), Some(false));
        assert_eq!(super::begin_window_close_request(&shared, "sub_mixer", false), Some(true));
    }

    #[test]
    fn should_navigate_existing_subwindow_blocks_dirty_cross_project_overwrite() {
        // Clean subwindow: navigate only when project or port changed.
        assert!(!super::should_navigate_existing_subwindow(false, false, false));
        assert!(super::should_navigate_existing_subwindow(false, true, false));
        assert!(super::should_navigate_existing_subwindow(true, false, false));
        assert!(super::should_navigate_existing_subwindow(true, true, false));

        // Dirty subwindow: MUST NOT navigate on mere project_changed (prevents overwriting unsaved edits),
        // but MUST navigate when the backend sidecar port itself changed.
        assert!(!super::should_navigate_existing_subwindow(false, false, true));
        assert!(!super::should_navigate_existing_subwindow(false, true, true));
        assert!(super::should_navigate_existing_subwindow(true, false, true));
        assert!(super::should_navigate_existing_subwindow(true, true, true));

        let scheme = "http";
        let host = "127.0.0.1:8787";
        let url_with_proj = tauri::Url::parse(&format!("{scheme}://{host}/?desktop=1&window=mixer&project=proj_a")).unwrap();
        let url_empty_proj = tauri::Url::parse(&format!("{scheme}://{host}/?desktop=1&window=mixer&project=%20%20")).unwrap();
        let url_no_proj = tauri::Url::parse(&format!("{scheme}://{host}/?desktop=1&window=mixer")).unwrap();
        assert_eq!(super::extract_project_from_url(&url_with_proj).as_deref(), Some("proj_a"));
        assert_eq!(super::extract_project_from_url(&url_empty_proj), None);
        assert_eq!(super::extract_project_from_url(&url_no_proj), None);
        assert_eq!(super::normalize_project_param(Some("  proj_b  ")).as_deref(), Some("proj_b"));
        assert_eq!(super::normalize_project_param(Some("   ")), None);

        let hook_js = super::dirty_subwindows_changed_hook_js(&["sub_mixer".to_string()]);
        assert!(hook_js.contains("__bdfStudioDirtySubwindowsChanged"));
        assert!(hook_js.contains("\"sub_mixer\""));
    }

    #[test]
    fn sidecar_crash_recovery_resets_main_and_subwindow_dirty_states_simultaneously() {
        let shared = super::SharedState::default();
        super::set_window_dirty(&shared, "main", true);
        super::set_window_close_allowed(&shared, "main", true);
        super::set_window_prompt_acked(&shared, "main", true);
        *shared.last_close_request.lock().unwrap() = Some(std::time::Instant::now());

        super::set_window_dirty(&shared, "sub_mixer", true);
        super::set_window_prompt_acked(&shared, "sub_mixer", true);
        super::set_window_dirty(&shared, "sub_video", true);
        super::set_window_dirty(&shared, "sub_orphan", true);

        assert!(super::is_window_dirty(&shared, "main"));
        assert!(super::is_window_dirty(&shared, "sub_mixer"));
        assert!(super::is_window_dirty(&shared, "sub_video"));
        assert!(super::is_window_dirty(&shared, "sub_orphan"));

        super::reset_close_states_on_sidecar_crash(
            &shared,
            &["sub_mixer".to_string(), "sub_video".to_string()],
        );

        assert!(!super::is_window_dirty(&shared, "main"));
        assert!(!super::is_window_close_allowed(&shared, "main"));
        assert!(!super::is_window_prompt_acked(&shared, "main"));
        assert!(shared.last_close_request.lock().unwrap().is_none());
        assert!(!super::is_window_dirty(&shared, "sub_mixer"));
        assert!(!super::is_window_dirty(&shared, "sub_video"));
        assert!(!super::is_window_dirty(&shared, "sub_orphan"));
        assert!(shared.window_close.lock().unwrap().is_empty());
    }

    #[test]
    fn validate_update_installer_path_enforces_cache_root_and_filename() {
        let base = std::env::temp_dir().join(format!(
            "bdf-upd-test-{}",
            super::now_epoch_millis()
        ));
        let cache = base.join("updates").join("cache");
        std::fs::create_dir_all(&cache).unwrap();

        let good = cache.join("BDFStudio-0.2.0-Setup-x64.exe");
        std::fs::write(&good, b"MZfake").unwrap();
        let ok = super::validate_update_installer_path(good.to_str().unwrap(), &base);
        assert!(ok.is_ok(), "expected valid cached installer to pass: {ok:?}");

        let wrong_name = cache.join("evil.exe");
        std::fs::write(&wrong_name, b"MZfake").unwrap();
        assert!(super::validate_update_installer_path(wrong_name.to_str().unwrap(), &base).is_err());

        let outside = base.join("BDFStudio-0.2.0-Setup-x64.exe");
        std::fs::write(&outside, b"MZfake").unwrap();
        assert!(super::validate_update_installer_path(outside.to_str().unwrap(), &base).is_err());

        let _ = std::fs::remove_dir_all(&base);
    }

    #[cfg(target_os = "windows")]
    #[test]
    fn detect_install_mode_and_inno_update_args() {
        let base = std::env::temp_dir().join(format!(
            "bdf-instmode-test-{}",
            super::now_epoch_millis()
        ));
        let inno_dir = base.join("inno");
        let nsis_dir = base.join("nsis");
        let runtime_only_dir = base.join("runtime_only");
        let portable_dir = base.join("portable");
        let cargo_dir = base.join("target").join("release");
        std::fs::create_dir_all(&inno_dir).unwrap();
        std::fs::create_dir_all(&nsis_dir).unwrap();
        std::fs::create_dir_all(runtime_only_dir.join("resources").join("runtime")).unwrap();
        std::fs::create_dir_all(portable_dir.join("resources").join("runtime")).unwrap();
        std::fs::create_dir_all(cargo_dir.join("resources").join("runtime")).unwrap();

        let inno_exe = inno_dir.join("bdf-studio.exe");
        let nsis_exe = nsis_dir.join("bdf-studio.exe");
        let rt_exe = runtime_only_dir.join("bdf-studio.exe");
        let portable_exe = portable_dir.join("bdf-studio.exe");
        let cargo_exe = cargo_dir.join("bdf-studio.exe");
        for p in [&inno_exe, &nsis_exe, &rt_exe, &portable_exe, &cargo_exe] {
            std::fs::write(p, b"MZ").unwrap();
        }
        std::fs::write(inno_dir.join("unins000.exe"), b"MZ").unwrap();
        std::fs::write(nsis_dir.join("uninstall.exe"), b"MZ").unwrap();
        std::fs::write(portable_dir.join(".portable"), b"").unwrap();

        let prev_env = std::env::var_os("BDF_STUDIO_INSTALL_MODE");
        std::env::remove_var("BDF_STUDIO_INSTALL_MODE");

        assert_eq!(
            super::detect_install_mode_from_exe(Some(&inno_exe)).as_deref(),
            Some("windows_inno")
        );
        assert_eq!(
            super::detect_install_mode_from_exe(Some(&nsis_exe)).as_deref(),
            Some("windows_nsis")
        );
        assert_eq!(
            super::detect_install_mode_from_exe(Some(&rt_exe)).as_deref(),
            Some("windows_inno")
        );
        assert_eq!(super::detect_install_mode_from_exe(Some(&portable_exe)), None);
        assert_eq!(super::detect_install_mode_from_exe(Some(&cargo_exe)), None);

        if let Some(val) = prev_env {
            std::env::set_var("BDF_STUDIO_INSTALL_MODE", val);
        }

        assert!(super::WINDOWS_UPDATE_INSTALLER_ARGS.contains(&"/SILENT"));
        assert!(super::WINDOWS_UPDATE_INSTALLER_ARGS.contains(&"/SUPPRESSMSGBOXES"));
        assert!(super::WINDOWS_UPDATE_INSTALLER_ARGS.contains(&"/NORESTART"));
        assert!(super::WINDOWS_UPDATE_INSTALLER_ARGS.contains(&"/BDF_AUTOSTART"));

        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn default_ai_root_path_detection_matches_only_default_ai_dir() {
        let base = std::env::temp_dir().join(format!("bdf_ai_root_test_{}", std::process::id()));
        let _ = std::fs::create_dir_all(&base);
        let prev = std::env::var_os("BDF_STUDIO_DATA_DIR");
        std::env::set_var("BDF_STUDIO_DATA_DIR", &base);

        assert!(super::is_default_ai_root_path(&base.join("ai")));
        assert!(!super::is_default_ai_root_path(&base.join("other")));
        assert!(!super::is_default_ai_root_path(&base));

        if let Some(val) = prev {
            std::env::set_var("BDF_STUDIO_DATA_DIR", val);
        } else {
            std::env::remove_var("BDF_STUDIO_DATA_DIR");
        }
        let _ = std::fs::remove_dir_all(&base);
    }
}
