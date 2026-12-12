# Windows Real-Machine Verification Checklist

> Required manual companion to automated Linux tests. Do **not** mark these items as passed from this Linux/headless environment.
> Suggested evidence directory on the Windows machine: `data/logs/` plus screenshots/screen recordings saved outside the repository or under a local scratch folder.

## Environment preparation

1. Use a real Windows 10/11 machine with WebView2 Runtime installed.
2. Install OpenACE from the work branch/release artifact according to `README.md`; if testing source, use the same Python version as the packaged app.
3. Before each pass, set aside the exact commit hash and build artifact hash. Record GPU driver/model if audio/ML inference is also being tested.
4. Baseline log paths to inspect:
   - Canonical desktop/server runtime log: `data/logs/openace.log` (rotated as `openace.log.1`, `.2`, …)
   - Browser/WebView console only when launched with `--debug`
   - Windows Event Viewer only if the process terminates before Python logging initializes

## M1.1 — frameless desktop chrome and native-frame fallback

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux automated mock/browser tests passed, but they are not evidence of real WebView2/native-window behavior.

### Frameless default pass

1. Launch `openace-desktop` normally from a console for the first diagnostic pass.
2. Expected: main window has no native Windows caption/buttons; the top OpenACE transport row remains a compact dark strip with the original OpenACE mark, project-aware title, minimize, maximize/restore, and close buttons.
3. Drag the empty top-strip area (the element using pywebview's drag-region contract).
   - Expected: window moves smoothly; clicking/dragging transport buttons, inputs, sliders, popovers, and canvas controls must not accidentally move the window.
4. Double-click the empty top-strip drag area.
   - Expected: window maximizes; double-click again restores the previous size. The middle control icon/state changes accordingly.
5. Click minimize/maximize/close controls.
   - Expected: minimize goes to taskbar; maximize toggles restore; close closes the application. Reopen after close to ensure the server process did not linger.
6. Open Mixer, Video Monitor, Setup, and Jobs sub-windows from the main window.
   - Expected: each native sub-window has the same frameless OpenACE strip and controls; closing one sub-window closes only that window; closing the main window cleans up all sub-windows.
7. Resize the main window near its minimum width.
   - Expected: controls remain visible, the transport does not overlap them, and no horizontal document overflow appears.
8. Windows taskbar/about: verify the application icon is the new original dark OpenACE icon, not a stock Python/WebView icon and not any commercial ACE asset.

### Native-frame fallback pass

1. Launch `openace-desktop --native-frame`, use `start.ps1 -NativeFrame`, or set `OPENACE_NATIVE_FRAME=1` before launch.
2. Expected: standard Windows native titlebar/frame returns and uses the existing dark DWM caption treatment; custom in-WebView window controls must not appear. The React page URL should contain `chrome=native` when inspectable in debug mode.
3. Confirm resizing/maximize/restore/minimize still use normal Windows behavior and no regression versus `v0.2.1` occurs.

### Diagnostic evidence to collect

- Exact Windows version/build, WebView2 Runtime version, and installed `pywebview` version (expected floor: 6.2+).
- `openace-desktop` command used and whether `--native-frame` was set.
- Screen recording of drag, double-click maximize/restore, subwindow close, and main-window close cleanup.
- Any Python traceback, console output, or `%APPDATA%/pywebview` WebView cache anomaly.

## M1.2 — silent startup, rotating runtime log, Splash, and shortcuts

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux unit/API/browser tests validate structure and behavior with fake windows/real uvicorn, but they cannot prove real Windows console suppression, WebView2 visual timing, Explorer integration, or shortcut icon rendering.

### Silent desktop startup and Splash pass

1. Ensure `.venv` and `frontend\dist` are already built, then launch `start.ps1` or `start.bat` with no `--console` / `-Console` option.
   - Expected: startup uses `.venv\Scripts\pythonw.exe`; no persistent black Python console appears. If the launcher script itself was started from an existing terminal, that terminal may print launcher status and return, but the app must not keep a Python console window open.
2. Measure/observe the first window.
   - Expected: a dark OpenACE Studio Splash appears quickly instead of a blank white WebView. It shows the original OpenACE mark, “正在初始化本地引擎与界面…”, a spinner, a draggable frameless surface, and a working close button while initialization is still in progress.
3. Wait for backend health.
   - Expected: the same window navigates seamlessly to the normal frameless workstation URL (`/?desktop=1&chrome=frameless`) without opening a second window and without a prolonged white flash.
4. Optional native-frame combination: repeat with `-NativeFrame` / `--native-frame` and confirm the Splash still appears inside the native-framed window before navigation.

### Runtime logging and diagnostics pass

1. After startup, inspect `data\logs\openace.log` with a UTF-8-capable editor.
   - Expected: startup, port/chrome mode, backend-health navigation, warnings/errors, and shutdown lines are present with timestamps; Chinese/UTF-8 text is not mojibake. `openace.log.1` and later files are reserved for rotation as size grows.
2. Launch `start.ps1 -Console` or `start.bat --console`.
   - Expected: logs are also mirrored into the foreground console for diagnosis; closing the window exits cleanly.
3. Open Setup / Runtime Diagnostics in the workstation.
   - Click **View runtime log**. Expected: the tail of `openace.log` appears inside the panel, long logs are explicitly truncated rather than freezing the UI, and a missing log is reported truthfully.
   - Click **Open log directory**. Expected: Explorer opens `data\logs` (or the configured `OPENACE_DATA_DIR\logs`). If Explorer cannot be opened, the UI reports the error instead of failing silently.

### Shortcut installer pass

1. Run `start.ps1 -InstallShortcut` or `.venv\Scripts\python.exe scripts\install_desktop_shortcut.py`.
   - Expected: command exits zero and prints JSON containing `uses_pythonw: true` (unless pythonw is genuinely absent), the icon path, working directory, and created shortcut paths.
2. Inspect both `%USERPROFILE%\Desktop\OpenACE Studio.lnk` and `%APPDATA%\Microsoft\Windows\Start Menu\Programs\OpenACE Studio.lnk`.
   - Expected: both use the original multi-size OpenACE ICO, target `.venv\Scripts\pythonw.exe`, use arguments equivalent to `-m openace.desktop --host 127.0.0.1 --port 8787`, and have the repository/application directory as working directory.
3. Launch from the Desktop shortcut.
   - Expected: no black console appears, Splash shows, the workstation loads, taskbar/icon branding is correct, and closing the main window exits the pythonw/background server process.

### Diagnostic evidence to collect for M1.2

- Screen recording from double-click/shortcut launch through Splash → workstation navigation.
- `data\logs\openace.log` plus any rotated files after a normal launch, a `-Console` launch, and an intentional failure launch.
- Screenshots of both shortcut property sheets (Target, Start in, Icon) and the shortcuts as rendered in Explorer/Start Menu.
- Exact PowerShell/batch command, Windows version/build, and whether terminal startup itself was visible.
