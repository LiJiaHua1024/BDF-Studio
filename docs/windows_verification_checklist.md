# Windows Real-Machine Verification Checklist

> Required manual companion to automated Linux tests. Do **not** mark these items as passed from this Linux/headless environment.
> Suggested evidence directory on the Windows machine: `data/logs/` plus screenshots/screen recordings saved outside the repository or under a local scratch folder.

## Environment preparation

1. Use a real Windows 10/11 machine with WebView2 Runtime installed.
2. Install OpenACE from the work branch/release artifact according to `README.md`; if testing source, use the same Python version as the packaged app.
3. Before each pass, set aside the exact commit hash and build artifact hash. Record GPU driver/model if audio/ML inference is also being tested.
4. Baseline log paths to inspect:
   - Desktop/server runtime log once M1.2 lands: `data/logs/openace.log`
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
