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
const CLOSE_REQUEST_HOOK_JS: &str = "if (window.__bdfStudioCloseRequested) { window.__bdfStudioCloseRequested(); } else if (window.__TAURI__ && window.__TAURI__.core) { window.__TAURI__.core.invoke('desktop_resolve_close', { action: 'close' }); } else if (window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke) { window.__TAURI_INTERNALS__.invoke('desktop_resolve_close', { action: 'close' }); }";

fn generate_desktop_token() -> String {
    let mut bytes = [0u8; 32];
    if getrandom::getrandom(&mut bytes).is_err() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        for (idx, chunk) in bytes.chunks_mut(16).enumerate() {
            let val = nanos ^ ((std::process::id() as u128) << (32 + idx * 16));
            chunk.copy_from_slice(&val.to_le_bytes());
        }
    }
    let mut hex = String::with_capacity(64);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    hex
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

struct SharedState {
    status: Mutex<BackendStatusPayload>,
    logs: Mutex<VecDeque<String>>,
    child: Mutex<Option<Child>>,
    #[cfg(target_os = "windows")]
    sidecar_job: Mutex<Option<SidecarJobObject>>,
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
            data_dir: Mutex::new(None),
            log_dir: Mutex::new(None),
            generation: Mutex::new(0),
            open_file_arg: Mutex::new(None),
            desktop_token: generate_desktop_token(),
            allow_main_close: AtomicBool::new(false),
            has_unsaved_changes: AtomicBool::new(false),
            close_prompt_acked: AtomicBool::new(false),
            last_close_request: Mutex::new(None),
        }
    }
}

fn push_log(shared: &SharedState, line: impl AsRef<str>, log_file: Option<&Path>) {
    let text = line.as_ref().trim_end_matches(&['\r', '\n'][..]).to_string();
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
        .or_else(|| std::env::var_os("OPENACE_DATA_DIR").filter(|v| !v.is_empty()))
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
    let _ = fs::create_dir_all(&log_dir);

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
            if bundled_python.is_file() && bundled_app.join("bdf_studio").is_dir() {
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

    Err("Embedded Python runtime was not found. Reinstall BDF Studio using BDFStudio-Setup-x64.exe.".to_string())
}

fn kill_child_process(shared: &SharedState) {
    let mut guard = match shared.child.lock() {
        Ok(g) => g,
        Err(_) => return,
    };
    if let Some(mut child) = guard.take() {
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
}

fn stream_child_pipe<R: Read>(pipe: R, shared: Arc<SharedState>, log_file: PathBuf) {
    let mut reader = BufReader::new(pipe);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(_) => {
                let line = String::from_utf8_lossy(&buf)
                    .trim_end_matches(['\r', '\n'])
                    .to_string();
                push_log(&shared, line, Some(&log_file));
            }
            Err(_) => break,
        }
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

fn trigger_main_close_flow(app: AppHandle, shared: Arc<SharedState>) {
    if let Ok(mut guard) = shared.last_close_request.lock() {
        let double_click = guard
            .as_ref()
            .map(|prev| prev.elapsed() < Duration::from_secs(4))
            .unwrap_or(false);
        if double_click {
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
        for _ in 0..25 {
            if shared.allow_main_close.load(Ordering::SeqCst)
                || shared.close_prompt_acked.load(Ordering::SeqCst)
            {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        if !shared.allow_main_close.load(Ordering::SeqCst)
            && !shared.close_prompt_acked.load(Ordering::SeqCst)
        {
            force_exit_app(&app, &shared);
        }
    });
}

fn probe_health(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect_timeout(
        &match addr.parse() {
            Ok(a) => a,
            Err(_) => return false,
        },
        Duration::from_millis(250),
    ) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let req = format!("GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 512];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

fn set_status(shared: &SharedState, ready: bool, progress: f32, message: &str, error: &str, port: u16) {
    if let Ok(mut st) = shared.status.lock() {
        st.ready = ready;
        st.progress = progress;
        st.message = message.to_string();
        st.error = error.to_string();
        st.port = port;
        st.base_url = if port > 0 {
            format!("http://127.0.0.1:{port}")
        } else {
            String::new()
        };
    }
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

        if let Ok(mut guard) = shared.child.lock() {
            *guard = Some(child);
        }

        let start = Instant::now();
        let timeout = Duration::from_secs(60);
        while start.elapsed() < timeout {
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
            if probe_health(port) {
                set_status(&shared, true, 1.0, "工作站已就绪，正在进入 BDF Studio… / Ready!", "", port);
                let target_str = format!("http://127.0.0.1:{port}/?desktop=1&shell=tauri&chrome=frameless");
                if let Ok(url) = tauri::Url::parse(&target_str) {
                    if let Some(main_win) = app.get_webview_window("main") {
                        let _ = main_win.navigate(url);
                    }
                }
                return;
            }
            let frac = 0.42 + 0.50 * (start.elapsed().as_secs_f32() / 15.0).min(1.0);
            set_status(&shared, false, frac, "正在加载工作站模块… / Loading workstation modules…", "", port);
            thread::sleep(Duration::from_millis(250));
        }

        let timeout_msg = "Timed out waiting 60s for local BDF Studio engine health check.";
        push_log(&shared, timeout_msg, Some(&log_file));
        set_status(&shared, false, 0.9, "启动超时，可展开技术日志排查 / Startup timed out", timeout_msg, port);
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
        .map(|q| q.iter().cloned().collect())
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
            thread::sleep(Duration::from_millis(15));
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
    let label = format!("sub_{}", kind.trim().to_ascii_lowercase());
    if let Some(existing) = app.get_webview_window(&label) {
        let _ = existing.unminimize();
        let _ = existing.set_focus();
        return Ok(true);
    }
    let port = state.status.lock().map(|s| s.port).unwrap_or(0);
    if port == 0 {
        return Err("Backend port is not ready yet".to_string());
    }
    let (title, width, height) = subwindow_spec(&kind);
    let mut url_str = format!("http://127.0.0.1:{port}/?desktop=1&shell=tauri&chrome=frameless&window={kind}");
    if let Some(pid) = project_id.filter(|p| !p.trim().is_empty()) {
        url_str.push_str(&format!("&project={pid}"));
    }
    let url = tauri::Url::parse(&url_str).map_err(|e| e.to_string())?;
    let builder = WebviewWindowBuilder::new(&app, label, WebviewUrl::External(url))
        .title(title)
        .inner_size(width, height)
        .center()
        .decorations(false)
        .shadow(true)
        .zoom_hotkeys_enabled(true);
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
            "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection --remote-debugging-port={cdp_port}"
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
                thread::sleep(Duration::from_millis(20));
                force_exit_app(&app_clone, &shared_clone);
            });
            Ok(serde_json::json!({ "ok": true }))
        }
        _ => Ok(serde_json::json!({ "ok": false, "error": format!("unsupported close action: {action}") })),
    }
}

pub fn run() {
    let shared = Arc::new(SharedState::default());
    if let Some(arg) = std::env::args().nth(1) {
        if !arg.starts_with('-') && Path::new(&arg).exists() {
            if let Ok(mut g) = shared.open_file_arg.lock() {
                *g = Some(arg);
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
            let main_builder = WebviewWindowBuilder::from_config(app.handle(), &win_cfg)?;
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
            kill_child_process(&exit_shared);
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
}
