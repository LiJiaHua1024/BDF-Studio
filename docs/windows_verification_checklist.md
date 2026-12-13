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

## M1.3 — window geometry and popped-out subwindow persistence

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux tests use fake pywebview windows plus pure multi-monitor rectangle validation. They cannot prove real WebView2 coordinate spaces, high-DPI scaling, native maximize restore rectangles, or physical monitor-removal behavior.

### Clean-exit geometry restoration pass

1. Delete or move aside `data\desktop_state.json` for a first-run baseline, then launch the desktop app normally.
2. Move and resize the main window to a clearly non-default rectangle. Open Mixer, Video Monitor, Setup, and Jobs; move/resize each to distinct recognizable positions.
3. Close one subwindow deliberately (for example Jobs), leave the other subwindows open, then close the main window cleanly.
4. Relaunch normally.
   - Expected: the main window returns close to its previous logical position/size; Mixer/Video/Setup return to their previous positions/sizes and reopen only after the local engine is healthy; Jobs remains closed because it was closed by the user before exit.
   - Expected: project-dependent Mixer/Video windows reopen against the same project id that was active when they were popped out, or fail visibly rather than silently binding to the wrong project.
5. Inspect `data\desktop_state.json` (or `%OPENACE_DATA_DIR%\desktop_state.json`).
   - Expected: UTF-8 schema-versioned JSON contains `main`, `subwindows`, normal-frame `x/y/width/height`, `maximized`, `open`, and relevant `project_id` fields. There must be no browser-localStorage dependency for native geometry.

### Maximized-window restore rectangle pass

1. Resize the main window to a known non-maximized rectangle, then maximize it.
2. Close while maximized and relaunch.
   - Expected: the window starts maximized.
3. Restore/unmaximize it.
   - Expected: it returns to the known pre-maximize rectangle, not to a full-screen-sized normal rectangle.
4. Repeat for at least the Mixer subwindow.
5. Also test minimize → restore and maximize → minimize → restore.
   - Expected: minimize itself is not persisted as a startup state, and maximizing/minimizing does not corrupt the normal restore rectangle.

### Multi-monitor, high-DPI, and monitor-removal pass

1. With at least two monitors, place the second monitor to the **left/above** the primary in Windows display settings so it uses negative logical coordinates. If possible, use different scaling factors such as 100% and 150%.
2. Move the main window and one subwindow onto that negative-coordinate monitor; close cleanly and relaunch while the monitor remains attached.
   - Expected: both windows return to the second monitor at usable positions and sizes without DPI doubling/offsets.
3. Close the app, disable or unplug the second monitor, then relaunch.
   - Expected: windows whose saved rectangles are no longer usefully visible are pulled back centered onto a remaining visible monitor. They must not open off-screen or with only an inaccessible one-pixel sliver; the frameless top drag strip must be grabbable.
4. Re-enable the second monitor and relaunch.
   - Expected: behavior remains sane. It is acceptable for the sanitized fallback rectangle to remain on the primary monitor; the hard requirement is only that windows never become unreachable.

### Optional subwindow restoration opt-out pass

1. Leave at least two subwindows open, close the app cleanly, then relaunch with `start.ps1 -NoRestoreSubwindows`, `start.bat --no-restore-subwindows`, or `OPENACE_RESTORE_SUBWINDOWS=0`.
   - Expected: no previously open subwindow is recreated automatically, but main-window geometry still restores.
2. Manually reopen Mixer or Video during that same session.
   - Expected: the subwindow still uses its last saved geometry even though automatic restoration was disabled.
3. Relaunch without the opt-out.
   - Expected: subwindows that were open at the previous exit once again restore automatically.

### Crash/forced-close best-effort pass

1. Move windows, wait at least two seconds so debounced state writes can flush, then terminate the desktop process from Task Manager rather than closing cleanly.
2. Relaunch.
   - Expected: the last flushed geometry is restored best-effort. Do not treat exact sub-millisecond crash-time positions as a hard failure; atomic state must never be truncated/corrupt JSON.

### Diagnostic evidence to collect for M1.3

- Screen recording of clean exit/relaunch restoration, maximize restore, user-closed versus open-at-exit subwindows, and monitor unplug fallback.
- Copies of `desktop_state.json` before closing and after relaunch for each pass.
- Windows display arrangement screenshot, per-monitor DPI percentages, Windows build, WebView2 version, and pywebview version.
- `data\logs\openace.log` lines covering startup, subwindow restoration, and shutdown.

## M1.4 — native file dialogs, reveal-in-folder, dirty-close protection, graceful shutdown, and update check

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation uses fake pywebview windows, FastAPI token/path tests, headless Chromium bridge mocks, and real ffmpeg-backed media regressions. It cannot prove real WinForms/WebView2 dialog parenting, Explorer selection, physical Alt+F4/taskbar close delivery, high-DPI modal behavior, or real network/update-service behavior.

### Native Open dialog import pass

1. Launch the desktop app normally and use the transport Import menu for each applicable type:
   - audio-to-MIDI audio file;
   - MIDI and MusicXML score;
   - USTX/plain `.zip` package and UFDATA project.
2. Expected: the Windows native Open dialog appears modal to the correct OpenACE window, uses the documented file-type filter, accepts Unicode/space-containing paths, and never uses a browser `<input type="file">` picker in desktop mode. Cancelling the dialog must not fall back to a browser picker or modify the project.
3. Import at least one file whose directory and filename contain Chinese characters and spaces.
   - Expected: the existing real importer creates the correct project/content; no silent placeholder or fake conversion occurs.
4. Import an audio file as an arrangement clip and import/replace a video-track file through their desktop buttons.
   - Expected: media is copied into the OpenACE media/uploads store, measured/probed truthfully, placed at the requested musical position, and survives reload. Invalid/corrupt files fail with a visible error and do not leave partial clips.
5. Repeat one import in ordinary browser mode.
   - Expected: browser file-input behavior is unchanged; this is the regression control for the desktop-only path API.

### Native Save dialog, export target, and Explorer reveal pass

1. Export at least one master format (for example WAV or MP3), one score format (MIDI or UFDATA), and if ffmpeg is installed one video export from desktop mode.
2. Expected: the Windows native Save dialog appears modal to the correct window with a project-derived safe filename and type filter. Cancelling it must not start an export or fall back to a browser download.
3. Choose a Unicode/space-containing target directory and omit the extension once.
   - Expected: OpenACE appends the correct extension, generates the same real artifact as the browser GET export pipeline, atomically copies it to the selected target, and reports the exported file in the UI.
4. Export over an existing file after Windows' overwrite confirmation.
   - Expected: the target is either the complete new artifact or the complete old artifact; no sibling `*.tmp` file remains after success.
5. Click **Reveal/Reveal in folder** for a completed render/export.
   - Expected: Explorer opens with the actual file selected (`explorer.exe /select,...`), not merely the parent directory and never a terminal/window deletion action. Missing files produce a truthful error.
6. Repeat one export in browser mode.
   - Expected: normal browser download behavior remains unchanged.

### Dirty-close protection pass

1. Open a project in the frameless desktop main window, edit the title or notes, and close the window within the debounced-autosave window using each of:
   - the custom frameless close button;
   - Alt+F4;
   - the taskbar/window close affordance.
2. Expected for every close path: the first native close is cancelled, a bilingual **Save and exit / Exit without saving / Cancel** modal appears in the main window, and the window is not destroyed before a decision.
3. Choose **Cancel**.
   - Expected: the modal closes, the app remains open, and normal editing/autosave continues. A later close request must show the modal again rather than being permanently swallowed.
4. Repeat and choose **Save and exit**.
   - Expected: the latest project is persisted before the native window is destroyed; if saving fails, the modal remains open with a truthful error and the user is not trapped.
5. Repeat and choose **Exit without saving**.
   - Expected: pending debounced autosave is suppressed best-effort, the window exits, and the discarded edit is absent on the next launch. If a save was already physically in flight before the choice, record that honestly rather than treating rollback as guaranteed.
6. Close while the project is clean.
   - Expected: no modal appears and the window closes promptly.
7. Close while the early Splash is still visible before the React close hook exists.
   - Expected: the app still closes as a fallback; the user must never be trapped by a missing/hung hook.
8. Close Mixer/Video/Setup/Jobs subwindows while the main project is dirty.
   - Expected: subwindows close exactly as before without invoking the main-window dirty-close modal.
9. After final exit, inspect Task Manager/processes.
   - Expected: no orphaned `pythonw.exe`/uvicorn desktop backend process remains.

### Graceful shutdown pass

1. Start a long render job and, if practical, a one-click AI-engine bootstrap install.
2. Close the main window cleanly while that work is active.
3. Expected: shutdown requests render-job cancellation, terminates cooperative local engine subprocess trees best-effort, requests bootstrap cancellation, logs the outcome, and exits within a bounded period. Do not treat instant termination of every third-party installer/model subprocess as guaranteed; the requirement is cooperative bounded cleanup with truthful logs.
4. Relaunch and inspect render/job state.
   - Expected: interrupted jobs are not incorrectly reported as successful; output artifacts are absent or complete, never silently half-adopted.

### Manual update-check pass

1. Open Setup / Runtime Diagnostics while monitoring network access if practical.
   - Expected: merely launching OpenACE or opening the panel does not contact GitHub before the user clicks the update button; only the local status is shown.
2. Click **Check for updates** with network access.
   - Expected: the UI remains responsive, at most one overlapping check runs, and a successful result shows only the current version/update hint plus the official OpenACE GitHub Releases link.
3. Disable networking or block GitHub, then check again.
   - Expected: failure is silent/unavailable without crashing the server, freezing the UI, or displaying a fake “up to date” result.
4. Click the release link when an update is available.
   - Expected: it opens the real `https://github.com/LiJiaHua1024/OpenACE/releases` location in the external browser, not a lookalike host and preferably not by navigating away inside the WebView.

### Diagnostic evidence to collect for M1.4

- Screen recordings of native Open/Save dialogs, cancellation behavior, Unicode/space import/export, Explorer file selection, and all three dirty-close choices.
- Copies or hashes of exported files before/after overwrite plus proof that no temporary sibling remains.
- `data\logs\openace.log` for startup, close, render/bootstrap shutdown, and process-exit evidence.
- Windows build, WebView2 Runtime version, pywebview version, monitor DPI, and exact close method used (custom button/Alt+F4/taskbar).
- Network/firewall state and update-check outcome screenshots for online and offline passes.

## M2.1 — first-run template wizard and portable template packages

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers browser upload/download, mocked desktop native-dialog wiring, token-protected FastAPI path endpoints, CLI/MCP atoms, malicious archive rejection, and headless Chromium first-run behavior. It cannot prove real WinForms/WebView2 dialog ownership/modality, high-DPI rendering, Windows filename edge behavior, or shell download semantics.

### First-run wizard pass

1. Launch the desktop app with a completely empty OpenACE data directory.
   - Expected: exactly one compact non-blocking first-run card appears after the automatically created blank project loads. It offers **Open Studio Demo**, **Start blank project**, and the four original starter templates in the current UI language. The main canvas/transport remain usable; there is no modal backdrop.
2. Choose **Start blank project**.
   - Expected: the existing untouched blank project is used rather than duplicate blank projects being spammed; the card disappears and does not return after reload/relaunch.
3. Reset the local UI preference or use a fresh data directory, then choose each built-in template in English and at least one in Chinese.
   - Expected: a normal editable project is created with the bilingual title, correct tracks/chords/notes, original/CC0-style provenance metadata, and no community/cloud wording. The starter content must be editable and must not be represented as copied ACE content.
4. Close the card with its X button/Escape without choosing anything.
   - Expected: it does not nag again in that browser/profile. Existing nonblank workspaces must never show it.

### Native template-package export pass

1. Create a project containing at least one audio clip and one custom zero-shot reference voice whose paths contain Chinese characters and spaces; save it as a local song template.
2. Click the template row **Export** in desktop mode.
   - Expected: a Windows native Save dialog appears modal to the correct OpenACE window, uses the template-package filter, and suggests `<name>.openace-template.zip`. Cancelling must not export or fall back to a browser download.
3. Choose a Unicode/space-containing target directory; once omit the extension and once type a plain `.zip` name.
   - Expected: the final target ends exactly in `.openace-template.zip` without surprising duplicate plain-zip suffixes, and the desktop token-protected endpoint writes either the complete package or no replacement at all.
4. Inspect the exported archive.
   - Expected: it contains `openace-template.json`, `template.json`, `project.openace.json`, and flat `assets/` members only; no host absolute paths appear in the project/metadata JSON; voice-reference metadata names/licenses/origins are present without leaking the original path; referenced media matches the recorded SHA-256 hashes.
5. Repeat one export in ordinary browser mode.
   - Expected: normal browser download behavior remains unchanged and the downloaded filename ends in `.openace-template.zip`.

### Native template-package import pass

1. Click **Import package** in desktop mode and cancel the native Open dialog.
   - Expected: nothing changes and no browser file picker appears.
2. Import the valid exported package through the native dialog.
   - Expected: the template appears once in Project Library, can be instantiated into an independent project, copied media/reference files exist under OpenACE-managed instance storage, and deleting the imported template does not delete already instantiated assets.
3. Attempt to import a corrupted package and a package with a wrong extension.
   - Expected: both fail with visible truthful errors; no partial hidden `.import-*` directory or visible template row remains.
4. Import the same package while the source template still exists.
   - Expected: OpenACE allocates a collision-free new template id rather than overwriting the existing template.
5. Repeat one import in ordinary browser mode using the file input.
   - Expected: browser upload behavior uses the same validation and works without the desktop token because it never accepts an arbitrary local filesystem path.

### Diagnostic evidence to collect for M2.1

- Screen recordings of the first-run card in English/Chinese, template creation, native Save/Open cancellation, and successful template-package roundtrip.
- Windows build, WebView2 Runtime version, pywebview version, monitor DPI, exact filenames used, and screenshots of any Windows filename normalization prompts.
- A sample exported `.openace-template.zip` plus extracted JSON/hash evidence (do not attach private voice/audio content; use synthetic test media).
- `data\logs\openace.log` and browser console output for any failed import/export.

## M2.2 — pronunciation quick selection and harmony generation

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers FastAPI/CLI/MCP atoms, headless Chromium Mandarin/Cantonese candidate selection, fingerprint staleness/reset, deterministic harmony creation, undo/redo, ordinary note editing, persistence, Chinese copy, and popover geometry. It cannot prove physical WebView2 high-DPI rendering, Windows keyboard-hook interactions, native trackpad/wheel nested scrolling, or real GPU vocal-render output.

### Pronunciation picker pass

1. On Windows, open a project with one Mandarin note whose lyric is `行` and one Cantonese (`yue`) note whose lyric is `行` at several monitor DPI scales (100%, 150%, 200%).
   - Expected: right-click → **Phonemes…** and selecting a note then pressing `Alt+P` both open the same picker. Mandarin shows real readings such as `xíng/xing2`, `háng/hang2`, `héng/heng2`; Cantonese shows attested rime-cantonese alternatives such as `hong6`, `hang4`, and `haang4`. The automatic/default reading is marked truthfully.
2. Inspect the floating panel at the bottom and edges of a small clip-editor window.
   - Expected: the Apply/Reset controls remain inside the visible piano-roll area, candidate overflow is scrollable, and the panel does not clip through the bottom automation lane or trigger canvas/note clicks underneath.
3. Select a reading that is not marked **no token** on a track with a matching fresh render.
   - Expected: exactly one syllable-level `zh_*`/`yue_*` override is written, the stale-render indicator appears through the normal fingerprint path, and **Reset auto** restores the automatic reading and clears staleness when the render input again matches.
4. Confirm that readings marked **no token** remain disabled.
   - Expected: OpenACE does not write a token that the pinned/live SoulX phoneset cannot represent. On a machine with a real GPU/SoulX installation, render one selected override and record whether the audible reading changes truthfully; do not treat fixture audio as neural validation.

### Harmony generation pass

1. Create/select a vocal track with notes and a chord track, then right-click it and choose **Create harmony…** in English and Chinese.
   - Expected: the dialog offers upper/lower third, upper/lower fifth, and octave up/down; voice delay, harmony volume, fallback key, and scale controls are usable with mouse and keyboard at high DPI. Copy must say that the source is never overwritten and that this is deterministic OpenACE writing aid rather than hidden ACE/AI arranging.
2. Generate an upper-third harmony with a small nonzero delay and reduced volume.
   - Expected: exactly one normal editable vocal track appears immediately after the source, with fresh note/clip IDs, copied lyrics/phonemes/voice/reference/effects/unison/control settings, cleared render provenance, delayed note/automation/breath timing, and no change to the source melody. Chord-covered notes use chord-scale interval quality; uncovered notes use the selected fallback scale.
3. Edit the generated notes, undo/redo generation, reload the project, and render on a real GPU machine if available.
   - Expected: the harmony behaves as ordinary editable vocal data, undo removes the whole generation as one transaction and redo restores it, persistence survives reload, and neural rendering uses the generated notes without copying stale source audio.

### Diagnostic evidence to collect for M2.2

- Screen recordings of English/Chinese picker and harmony dialogs at the smallest supported window size and at least one high-DPI scale.
- Windows build, WebView2 Runtime version, pywebview version, keyboard layout/input method, monitor DPI, and whether Alt+P was intercepted by any IME or system shortcut.
- A test project before/after pronunciation override and harmony generation, plus render fingerprints or logs proving stale/reset behavior.
- If a Windows NVIDIA GPU host is available, neural-render inputs/outputs for one Mandarin `háng` and one Cantonese `haang4` override; clearly label any CI fixture audio as non-neural.

## M2.3 — clip render progress, rendered waveforms, and shortcut center

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers durable per-clip job metadata, monotonic/cache/fallback/recovery behavior, production-browser overlay geometry, decoded waveform replacement, PianoRoll pill hit-testing, remapping/persistence/conflict/reset/search/category behavior, Chinese copy, narrow layout, and the expanded regression suite. It cannot prove physical WebView2 keyboard-hook/IME interactions, Windows-reserved shortcut interception, high-DPI hit-testing, native GPU render duration, or real Windows audio-decoder behavior.

### Render progress and waveform pass

1. On Windows, create a vocal track with at least two separated durable clips and render it on a GPU machine if available; otherwise use a clearly labeled fixture only for UI timing validation.
   - Expected: each active clip shows a passive overlay exactly inside its arrangement clip rectangle. The currently rendering clip reports a truthful nonzero percentage; not-yet-started clips are quiet/queued rather than pretending to be neural-active. Overlays never intercept clip dragging, marquee selection, context menus, zoom, or scroll.
2. Watch the Piano Roll while rendering with one clip open.
   - Expected: the vocal-status pill remains inside the visible toolbar without clipping or occlusion, uses the current clip's progress when the job exposes it, caps incomplete rounded percentages below 100%, and opens the Jobs drawer when clicked.
3. Let the job complete and inspect arrangement clips without opening the Jobs drawer.
   - Expected: progress overlays disappear after the real decoded waveform is available; each clip-local render appears as a solid waveform at the exact clip position with documented pre-roll trimmed. Note thumbnails remain only where no rendered output exists; disabled clips remain visually disabled.
4. Edit only the second clip and render again on a machine where cache reuse is possible.
   - Expected: unchanged clips reach completion through truthful cache reuse rather than claims of fresh neural work; the edited clip rerenders, fingerprints/revisioned waveform cache keys update, and no stale waveform remains after reload.
5. Restart the backend during a render if practical.
   - Expected: interrupted jobs do not retain stale per-clip percentages; recoverable jobs requeue cleanly, and already integrated output is adopted without inventing new per-clip neural work.

### Shortcut reference and customization pass

1. Press `?` (including the physical shifted-key form produced by the active Windows keyboard layout/IME) and click the transport shortcut-help button in English and Chinese.
   - Expected: the same bilingual shortcut center opens, category filtering and keyboard-accessible tab semantics work, search matches labels/action ids/default/custom chords (including `Ctrl+Alt+L` style input), reference-only rows are visibly badged, and narrow/high-DPI layouts have no horizontal clipping.
2. Remap Loop to `Ctrl+Alt+L` and Mixer to `Ctrl+Alt+M` using real physical keys.
   - Expected: capture does not trigger the underlying transport/mixer actions, Apply succeeds only when there is no hard conflict, transport/menu tooltips update immediately, defaults no longer trigger the remapped actions, the new chords do, and both mappings survive reload/restart of the same desktop profile.
3. Attempt to assign conflicts such as arrangement copy to `Ctrl+Z`, MIDI cut to `Ctrl+V`, or a piano tool to an arrow key.
   - Expected: the conflicting action is named, Apply remains blocked, and no partial override is written. Reset the individual row and Reset-all; defaults return immediately and localStorage is cleared when empty.
4. Verify reference-only boundaries.
   - Expected: browser/system paste, mouse gestures, arrow-key nudging, and virtual-piano note letters are documented but not falsely customizable. While the virtual MIDI keyboard is enabled, its note letters still take precedence as documented; while a modal/editor input is focused, remapped plain letters do not trigger global transport or undo actions.
5. Test Windows/OS/browser-reserved chords deliberately.
   - Expected: OpenACE does not claim it can override system shortcuts. Desktop suppression of browser-dangerous chords still applies, and the footer accurately frames custom shortcuts as local to the current browser/desktop profile.

### Diagnostic evidence to collect for M2.3

- Screen recordings of two-clip render progress at 100% and at least one high-DPI scale, cache reuse, waveform replacement, and overlay/passive-hit behavior.
- Windows build, WebView2 Runtime version, browser keyboard layout/IME, monitor DPI, physical key chords used, and whether any system/IME shortcut intercepted them.
- A screen recording of remap → reload → reset in English and Chinese, including one blocked conflict and one virtual-keyboard precedence check.
- `data\logs\openace.log`, browser console output, and job JSON excerpts proving final `clip_progress` keys/values for successful, cache-reuse, fallback, failed/cancelled, and restarted jobs where practical.

## M2.4 — popup layer dismissal, media-drop feedback, edge autoscroll, and track-name affordance

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers the shared layer coordinator, editable-canvas click consumption, nested/topmost Escape behavior, imperative native HTML5 media-drop feedback, exact Alt versus snapped placement, stationary vertical/horizontal edge autoscroll, release stop behavior, and English/Chinese long-track-name layout in production Chromium. It cannot prove physical WebView2 pointer capture, Windows native HTML5 drag delivery, trackpad/inertial scrolling, high-DPI edge-hit feel, or native tooltip rendering.

### Popup dismissal and click-through pass

1. Open an arrangement context menu, then open the shortcut-center modal without using the mouse (for example with the physical `?` shortcut).
   - Expected: the arrangement menu remains underneath. The first Escape closes only the modal; a second Escape closes the arrangement menu. No lower arrangement/editor shortcut fires while either layer is active.
2. Reopen an arrangement context menu and click once on an empty piano-roll canvas position.
   - Expected: the menu closes and that click does not create/select/move a note. A second ordinary click in the same place still uses the active piano tool normally, proving only the dismissal click was consumed.
3. Repeat with the unpinned Studio drawer over the piano roll and with nested Voice Library → custom select menus.
   - Expected: opening/interacting with the portal select does not close its parent. Escape closes the select first and the parent second. Clicking an ordinary non-canvas control outside a layer may both close the layer and activate that control, matching normal desktop-menu behavior.
4. While recording a shortcut in the shortcut center, press Escape with focus both inside and outside the capture control.
   - Expected: Escape never closes the whole modal accidentally or leaks into lower arrangement/editor shortcuts; use the explicit Cancel control to exit capture.

### Media-drop feedback and edge-autoscroll pass

1. Drag a media-library audio row into an audio/accompaniment lane using a shallow lower-diagonal path while holding Alt, without releasing immediately.
   - Expected: the cyan insertion line is visible before mouseup at the exact terminal position. Alt placement preserves the unsnapped tick; the equivalent non-Alt drag remains snapped to the active musical grid. Drop and leave-without-drop both clear the indicator, with no stale line after `dragend`.
2. Create enough tracks to overflow vertically and zoom/scroll so the arrangement also has horizontal runway. Drag a clip toward the right edge and hold the pointer stationary.
   - Expected: horizontal autoscroll is smooth/eased rather than a jump, the dragged clip continues advancing truthfully instead of merely sliding away from the pointer, and releasing the mouse stops scrolling immediately without runaway movement.
3. Start a marquee or compatible cross-track drag and hold near the lower arrangement edge.
   - Expected: the real arrangement viewport scrolls vertically while the gesture remains active and stops on pointerup/cancel. Playback position, follow-playhead state, snapping, and clip collision semantics are not changed by autoscroll.
4. Repeat at 100% and at least one high-DPI scale with a mouse and, if available, a precision trackpad.
   - Expected: the edge zone is neither dead nor uncontrollably fast, and pointer capture continues correctly when the cursor leaves the arrangement bounds.

### Long-track-name pass

1. Give an audio track a very long English name and reload in English and Chinese.
   - Expected: the rail input remains compact/directly editable (about 60px wide), selection and keyboard editing still work, the full native accessible tooltip/title exposes the complete name, and no custom overlay blocks adjacent controls.
2. Edit the name again while it is clipped.
   - Expected: the hover/title text updates to the new full value and persists with the project.

### Diagnostic evidence to collect for M2.4

- Screen recordings of the nested Escape sequence, canvas click-through prevention followed by a successful second click, and Voice Library/select interaction at 100% and high DPI.
- Screen recordings or frame captures of an Alt lower-diagonal media drag with the indicator visible before release, plus project JSON proving exact unsnapped versus snapped tick placement.
- Screen recordings of stationary right-edge clip dragging and lower-edge marquee autoscroll, including pointer release; note mouse/trackpad type, monitor scale, WebView2 Runtime version, and Windows build.
- Browser console output and `data\logs\openace.log` if any native drag, pointer-capture, tooltip, or scrolling behavior differs from the Linux Chromium validation.

## M3.1 — mixer bus/send routing, realtime DAG, and routing-aware latency

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers durable schema/validation, atomic FastAPI rejection, numerical offline export, production-Chromium realtime WebAudio routing, nested bus meters, live routing rebuilds, cycle prevention/activation warnings, undo/redo, two-step deletion cleanup, popped-out Mixer creation/deletion/undo/redo/mirrored meters, and Chinese layout. It cannot prove physical WebView2 AudioWorklet/device latency, Windows audio-output synchronization, native popup BroadcastChannel behavior across WebView2 windows, high-DPI rotary-knob feel, or perceptual clickless alignment.

### Bus routing and realtime playback pass

1. On Windows, create a project with a short audible audio clip, then add two buses in the Mixer. Rename the first bus, route it into the second, route the source track into the first, and add a parallel send to the second.
   - Expected: all controls remain usable at 100% and at least one high-DPI scale; the output selector offers exactly Master plus valid buses; self/cyclic/duplicate destinations are disabled; send rotary knobs are keyboard- and mouse-operable; no arrangement-track rows or geometry change.
2. Add real reverb/EQ and a limiter to one bus, then start playback.
   - Expected: both source and nested bus meters show signal in the main Mixer; muting a bus during playback audibly/visually blocks all signal through it without stopping transport; unmuting rebuilds the graph cleanly. The result should remain free of repeated restart clicks or runaway delay beyond the documented small limiter-alignment latency.
3. If practical, compare a parallel direct-plus-send path against a nested limiter path using a transient/metronome-like click.
   - Expected: direct, send, and nested-bus arrivals remain musically aligned; the common downstream Master chain is not double-compensated. Perceptual alignment is a manual boundary because Linux headless Chromium cannot prove physical Windows output latency.
4. Create a zero-level parked send that would become cyclic only when raised, then try to raise it.
   - Expected: the parked state is allowed, activation is refused with the explicit cycle warning, the durable project remains at zero, and undo/redo/history is not polluted by a fake successful edit.
5. Play a project containing chord-track audio and an embedded-video audio track while buses use limiter lookahead.
   - Expected: chord/video remain fixed direct-Master sources and stay aligned with routed material; they do not become assignable bus inputs in this slice.

### Mixer management, persistence, and popped-out-window pass

1. Rename a bus with Enter, blur, and Escape-cancel cases; reload/restart the project.
   - Expected: committed nonempty names persist, Escape restores the prior name without leaking into global undo/cancel behavior, and empty/overlong names are rejected or reverted truthfully.
2. Delete a downstream bus using the explicit two-step control after routing tracks/buses into it.
   - Expected: the first click only arms confirmation, the second deletes once; direct outputs return to Master and sends to the deleted bus disappear in the same undoable mutation. Undo restores the bus and prior references exactly; redo reapplies cleanup.
3. Pop out the Mixer as a native WebView2 subwindow while audio is playing.
   - Expected: the popup shows the same bus strips and routing controls, live mirrored meters continue moving, Add/Delete Bus works, popup Undo/Redo buttons and the customized `Mod+Z`/`Mod+Y` bindings work, and closing/reopening the popup does not disturb main-window playback. If WebView2 does not deliver BroadcastChannel meter messages across native windows, record that as a defect rather than treating static/zero meters as acceptable.
4. Edit bus volume/pan/send levels with mouse wheel/drag/keyboard at high DPI.
   - Expected: controls do not jump, clip outside the strip, or accidentally select text; continuous adjustments coalesce into sensible undo steps rather than hundreds of entries.

### Export/API truthfulness pass

1. Export a master WAV for direct-to-Master, direct-to-bus, nested-bus, and parallel-send variants.
   - Expected: offline export follows the same audible DAG as playback: direct-to-bus is not also direct-to-Master, send level scales only the sent copy, muted buses block throughput, and bus inserts/tails are included. Master effects remain downstream.
2. Export stems for the same routed project and inspect `manifest.json`.
   - Expected: stems remain per-source/pre-bus and the manifest explicitly says send, bus, and master processing are excluded; no hidden bus print is present.
3. If comfortable using developer tools or a local HTTP client, send an invalid routing patch/save (missing target, duplicate send target, self-target, out-of-range level, or active cycle).
   - Expected: the response is HTTP 422 and the previously saved project is unchanged; no partial mutation appears after reload.

### Chinese/localization and layout pass

1. Switch the UI to Chinese and repeat bus creation, rename, routing, send-level adjustment, cycle-warning activation, FX editing, and two-step deletion at narrow width/high DPI.
   - Expected: controls use real Chinese copy without untranslated routing residue; the compact bus dock and routing drawer do not overflow horizontally; technical units such as dB/% may remain symbolic.
2. Confirm long bilingual bus names.
   - Expected: names are editable/persistent within the documented length limit and clipped visually without covering meter/fader/FX/Out/delete controls.

### Diagnostic evidence to collect for M3.1

- Screen recordings of nested bus playback with visible main/popup meters, live mute/unmute rebuilds, send adjustment, cycle-disabled choices, and the parked-send activation warning.
- The test project JSON before/after delete → undo → redo, popup create/undo/redo/delete, and reload persistence.
- Exported master/stem files plus the stem manifest for at least one routed project.
- Windows build, WebView2 Runtime version, audio device/sample rate, monitor DPI, pywebview version, and whether AudioWorklet/limiter playback produced any console or runtime-log warnings.
- Notes on perceived latency/alignment and any audible clicks. Do not treat fixture tones as proof of commercial ACE routing or DSP parity; they validate only the documented OpenACE DAG semantics.

## M3.2 — track Freeze/Unfreeze and Bounce-in-Place

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers additive schema/backward compatibility, source/context hash locking, atomic API validation, real PCM24 cache/bounce output, numerical master/stem equality without double-printed effects, mono-versus-stereo center-pan preservation, fallback for stale/corrupt caches, template asset relocation, API/CLI/MCP surfaces, production-Chromium freeze/re-freeze/unfreeze/bounce/undo/reload/playback-meter behavior, and Chinese copy. It cannot prove physical WebView2 audio-device latency, native audio output glitches, high-DPI menu feel, or perceptual parity with ACE's proprietary freeze/bounce workflow.

### Freeze, lock, and live-mixer pass

1. On Windows, create or open a project with a short MIDI clip, or an AI-instrument/vocal track that already has a fresh render. Freeze the track from the track menu.
   - Expected: the arrangement representation becomes the baked waveform cache with a snowflake/frozen badge; the original score is not deleted; the operation persists after reload; the generated WAV is visible as real media rather than embedded project data.
2. Try to edit/delete the frozen score or cache representation, then try ordinary mixer operations.
   - Expected: source/effect/cache mutation is refused with a truthful frozen-track message and the saved project is unchanged; mute/solo, volume/pan, sends/output routing, and volume/pan automation remain editable live downstream controls.
3. Play the frozen track while watching the Mixer meter.
   - Expected: the cache audibly/visually plays through the normal downstream mix path once. There should be no doubled dry+processed sound, silence, or transport failure.
4. Change project tempo or room context after freezing.
   - Expected: the frozen badge/state becomes stale rather than pretending the old PCM still matches; playback falls back honestly to the live source path. Re-freezing uses the preserved source and returns to a fresh state. OpenACE does not time-stretch or rewrite frozen PCM in this bounded slice.
5. Unfreeze the track.
   - Expected: the original notes/clips/lyrics/automation become editable again, the cache clip disappears in the same undoable project mutation, and no duplicate source/cache pair remains active.

### Bounce-in-place and destination-track pass

1. Bounce one non-overlapping MIDI/audio clip in place from its arrangement menu.
   - Expected: exactly that clip becomes a measured editable PCM audio clip at the same position/duration; overlapping unselected source material is not silently printed; the result can enter the normal audio editor and be split/faded/warped/processed.
2. Bounce a whole source track in place and then to a new audio track.
   - Expected: no original bounced notes/clips remain active in parallel with the PCM copy. New-track mode creates a real adjacent Audio track and copies the live fader/pan/mute/solo/room/insert/routing chain needed to keep downstream processing single, not doubled.
3. Compare the audible result before/after bounce on a project using insert effects and a non-default fader/pan.
   - Expected: clip gain/fades/crossfades and source/instrument audio are printed, but track room/insert effects and fader/pan/routing are not baked into the PCM; they remain live so the project does not double-process. Processing history on the clip states this boundary explicitly.
4. Exercise Undo and Redo after freeze, unfreeze, selected bounce, and whole-track/new-track bounce, then reload.
   - Expected: each server-adopted operation is one coherent undoable project mutation; redo/reload state matches what the UI shows.
5. Export master WAV and stems for fresh-frozen and bounced projects.
   - Expected: offline export matches the playback routing decision, applies downstream routing/master processing once, and stems remain truthful per-source/pre-bus PCM. Mono source material must not become louder merely because freeze/bounce wrote a stereo file.

### Chinese/localization and layout pass

1. Switch the UI to Chinese and repeat freeze, stale/re-freeze, unfreeze, inspect frozen source, selected bounce, and whole-track/new-track bounce at narrow width/high DPI.
   - Expected: menu/action/state copy is real Chinese, compact track/arrangement menus do not overflow, symbolic technical terms such as PCM may remain untranslated.
2. Use the frozen-source inspection action.
   - Expected: the preserved MIDI/vocal source opens in the real clip editor for inspection; the baked PCM is not misrepresented as editable score data.

### Diagnostic evidence to collect for M3.2

- Screen recordings of freeze → locked-edit refusal → live fader/mute edit → playback meter → tempo stale badge → re-freeze → unfreeze at 100% and at least one high-DPI scale.
- Project JSON before/after freeze, bounce replace/new-track, undo, redo, and reload, plus the generated PCM media filenames.
- Exported master/stem files for at least one frozen project and one bounced project; note sample rates/channel counts and any perceived level change.
- Windows build, WebView2 Runtime version, audio device/sample rate, monitor DPI, pywebview version, browser console output, and `data\logs\openace.log` if playback or menu behavior differs from Linux Chromium validation.
- Notes on audible clicks, level changes, or latency. Do not treat deterministic fixture audio as evidence of commercial ACE neural-render quality or proprietary freeze/bounce internals.

## M3.3 — realtime EBU R128 loudness monitoring and popup synchronization

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers the real AudioWorklet numerical core, gated Integrated loudness, interpolated approximate True Peak, transport/full-Mixer displays, cross-window BroadcastChannel synchronization and reset, worklet epoch plus cross-window reset-confirmation race protection, unavailable fallback without BroadcastChannel, Chinese copy, narrow-width collapse, production-Chromium playback behavior, and regression evidence that reset creates no project/undo mutation. It cannot prove physical WebView2 AudioWorklet behavior, native Windows audio-device sample rate/latency, native multi-window BroadcastChannel delivery, audible output quality, or certified measurement compliance.

### Realtime measurement and reset pass

1. On Windows, play a project with continuous audible program material and open the Mixer loudness panel.
   - Expected: the transport loudness pill shows live `I` and `TP≈`; the full panel shows live `M`, `S`, `I`, maximum short-term, `TP≈`, and the history graph. Values move during playback and decay honestly during silence rather than freezing at a fake zero.
2. Compare the monitor before/after changing master volume, master insert effects, mute/solo, and bus routing.
   - Expected: the meter reflects the same post-master-effect/post-master-fader monitor signal the user hears. It must not add a second audible path, extra gain, transport restart, or routing delay.
3. Click the compact transport pill and then the full-panel Reset button in separate runs, both while paused and while playback continues.
   - Expected: current/peak/integrated/history state clears once and then re-accumulates from new audio. Reset must not create an undo step, dirty the project, or change the saved project JSON.
4. If the Windows audio device runs at a non-48 kHz host rate, inspect the unit labels.
   - Expected: the UI explicitly uses `LUFS≈`/approximate copy rather than presenting the fixed 48 kHz K-weighting coefficients as exact certified measurement.
5. Resize the window through wide, approximately 1366 px, and narrow widths at 100% and high DPI.
   - Expected: while visible, the compact pill does not overlap tempo/transport/project controls or create page-level horizontal overflow; at narrow widths it collapses cleanly while the full Mixer panel remains available. In frameless desktop chrome it may remain collapsed below very wide desktop widths rather than overlapping the native-window title/transport controls.

### Popped-out Mixer synchronization pass

1. Pop out the Mixer as a native WebView2 subwindow while playback is running.
   - Expected: the popup loudness panel mirrors the main-window live M/S/I/max/TP≈ readings and history rather than showing a static decorative copy.
2. Reset from the popup, then repeat playback and reset from the main-window transport pill.
   - Expected: in both directions the main audio owner clears the worklet measurement and both windows subsequently reflect the reset. There should be no reset echo loop, stale pre-reset values reappearing, or duplicated undo/project mutations.
3. If WebView2 does not deliver BroadcastChannel messages across native windows, or if the channel is unavailable in an embedded host, record exact browser/runtime versions.
   - Expected: the popup must remain truthfully unavailable/static. Any apparently live motion or plausible nonzero values would be fabricated and are defects, not acceptable fallback behavior.
4. Focus the popup and leave the main window visible but unfocused for at least 30 seconds.
   - Expected: popup/main loudness painting continues through the interval fallback even if requestAnimationFrame is throttled; meter motion does not require constant focus switching.

### Offline-export boundary and Chinese pass

1. Export a master WAV for the same project and compare the export workflow with the realtime monitor.
   - Expected: offline ffmpeg loudnorm behavior is unchanged and remains the export-compliance authority. The realtime `TP≈` pill/panel is only a monitoring aid and must not claim to certify the exported file.
2. Switch the UI to Chinese and repeat playback, reset, popup synchronization, and narrow-width layout checks.
   - Expected: loudness panel/reset/transport tooltip copy is real Chinese without untranslated explanatory residue; technical symbols such as LUFS, M/S/I, LU, and TP≈ may remain symbolic.

### Diagnostic evidence to collect for M3.3

- Screen recordings of continuous playback with the transport pill and full Mixer panel visible, reset while paused/playing, popup synchronization, reset in both directions, and narrow-width collapse at 100% and at least one high-DPI scale.
- Windows audio device sample rate, output device type, WebView2 Runtime version, Windows build, monitor DPI, pywebview version, browser console output, and `data\logs\openace.log` if AudioWorklet or BroadcastChannel behavior differs from Linux Chromium validation.
- Project JSON/undo depth before and after reset if investigating persistence behavior; the expected result is byte-for-byte project equality and unchanged undo depth.
- Notes on audible artifacts, added latency, or output-level changes. The monitor is passive, so any audible difference caused merely by opening it is a defect.
- A clear record that realtime browser evidence is not certified EBU R128 measurement evidence. Use the ffmpeg export measurement path for export compliance claims.

## M3.4 — acoustic loopback recording-latency calibration

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers the real TypeScript FFT/cross-correlation DSP, irregularly spaced varied chirp generation, direct-path versus reflection handling, silence/noise/out-of-range rejection, shared-clock AudioContext/AudioWorklet capture, raw-input constraints, explicit apply semantics, cancellation/resource cleanup, Chinese copy, narrow layout, and a production-Chromium digital loopback harness. That harness is browser-pipeline evidence only; it cannot prove physical speaker/microphone acoustics, Windows audio-driver latency, WebView2 `AudioWorklet`/media-permission behavior, Bluetooth/device sample-rate behavior, or perceptual overdub alignment.

### Physical acoustic measurement pass

1. On Windows, use the real speakers/output path and microphone/input device normally used for overdub recording. Open Recording Preferences and choose **Measure acoustically…**.
   - Expected: the preparation dialog explains the real monitoring path, microphone placement, quiet-room requirement, audible chirps, and raw capture processing. Cancel closes it without microphone capture, playback, or compensation change.
2. Start the measurement with the microphone close to the speakers and the room quiet.
   - Expected: several short varied chirps are audible; the microphone itself is not audibly monitored through OpenACE; progress completes within a few seconds. If WebView2 or the OS blocks microphone permission, the wizard fails with a visible localized error and leaves compensation unchanged.
3. Inspect a successful result before clicking Apply.
   - Expected: measured roundtrip is shown with sub-millisecond detail, plus integer applied precision, confidence, correlation SNR, peak ratio, and host sample rate. The existing manual compensation input and `openace_record_latency_comp_ms` do not change merely because analysis succeeded.
4. Click **Apply compensation**, close the wizard, and reopen Recording Preferences.
   - Expected: the manual input equals the rounded integer result, the acoustic-measurement history is shown truthfully, and the browser-only Auto-estimate remains separately labeled as non-acoustic.
5. Repeat the measurement two or three times without moving the devices.
   - Expected: repeated results should normally cluster within a few milliseconds. Large variance, medium/low confidence, or a low peak ratio means the acoustic setup is ambiguous; the user is warned rather than being told the number is certified.

### Failure, routing, and recording-behavior pass

1. Mute the speakers or move the microphone away and run the wizard with a known pre-existing manual compensation value.
   - Expected: the result is no usable signal or low confidence, Apply is disabled, no spurious latency is presented as an applied precision value, and the pre-existing compensation remains unchanged.
2. Select a non-default input device on an audio/accompaniment track and, where supported, a numeric input channel. Run the wizard with that track armed.
   - Expected: the measurement request uses the same exact device/channel path. A missing device/channel fails visibly rather than silently falling back to another microphone.
3. Apply a successful measurement, then record a short percussive overdub or MIDI performance while listening to a metronome/reference clip.
   - Expected: future audio PCM and MIDI note timing use the existing compensation path (leading PCM trim / earlier note onsets); the measurement itself creates no project edit, undo entry, render job, or autosave mutation. Do not expect already-recorded clips to move.
4. Compare against the legacy **Auto-estimate** result.
   - Expected: Auto-estimate still reports browser input/output latency breakdown and is not renamed or misrepresented as acoustic calibration. Differences from the acoustic result are plausible because drivers, aggregation, processing, and acoustic path differ; neither value is certified universal truth.
5. Repeat the wizard in Chinese and at narrow width/high DPI.
   - Expected: preparation, progress, confidence, failure, and apply copy is real Chinese; technical units such as ms, dB, Hz, and SNR may remain symbolic; the modal does not create horizontal overflow or cover critical transport controls after closing.

### Diagnostic evidence to collect for M3.4

- Screen recording of preparation → audible chirps → result → before/after Apply, plus one muted/no-signal failure at 100% and at least one high-DPI scale.
- Windows build, WebView2 Runtime version, pywebview version, speaker/output device, microphone/input device, input channel, sample rates, Bluetooth/USB/analog device type, monitor DPI, browser console output, and `data\logs\openace.log` if media capture or AudioWorklet behavior differs from Linux Chromium validation.
- The measured/confidence values from repeated runs and the exact before/after compensation values. Include microphone distance and whether echo cancellation or vendor input processing was enabled outside OpenACE.
- A short recorded audio/MIDI alignment example if investigating perceptual overdub timing. Treat this as practical device-specific evidence, not proof of ACE proprietary calibration internals.
- A clear record that Linux acceptance used a browser digital loopback plus synthetic DSP fixtures, not physical acoustic loopback evidence.

## M4.1 — independent Add a Layer workflow

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers the production-Chromium panel, exact arrangement-selection display, backing-lyric derivation, full-project/selection-only context rendering, repaint-region/crop arguments, durable candidate grouping, non-mutating completion, in-place WebAudio audition injection, exact commit placement with undo/redo/recommit, reload persistence, Chinese copy, narrow layout, CLI/MCP atoms, and restart recovery — all with the deterministic synthesis fixture. It cannot prove physical GPU neural musical quality, arbitrary custom-instrument fidelity, WebView2 media decode/audio-path behavior, native pointer precision, or ACE proprietary cloud/candidate internals.

### Panel and generation pass

1. On Windows, open a project with at least one audible vocal or audio clip. Alt-drag a 1–120 second arrangement time selection and open **Add a Layer** from the Studio floating dock.
   - Expected: the independent modal truthfully shows selection start/end/duration; layer type, style caption, candidate count, and context toggle are keyboard accessible; Chinese/English copy is complete; no horizontal overflow at the window widths normally used.
2. Choose Backing Vocals with the lyrics field left blank and generate two candidates.
   - Expected: if lyric-bearing vocal notes overlap the selection the jobs are created; otherwise the request fails with an actionable error and no jobs/project mutation. Queued/running progress and cancellation are visible per candidate.
3. Repeat with each fixed instrumental type and with Custom plus free instrument text.
   - Expected: fixed types reject custom text; instrumental types reject lyrics; control characters and over-length input are rejected before generation. Custom instrument text appears in candidate metadata truthfully.
4. Compare full-project context on versus off on a short selection.
   - Expected: full-context generation is visibly slower (model duration follows the full context) and the hint copy says so; both modes produce candidates whose audition starts exactly at the selection start.

### Audition, commit, and undo pass

1. Audition one completed candidate in place, then switch to another candidate while playing.
   - Expected: the candidate is heard together with normal project audio starting at the exact selection start through the master path; switching re-seeks to the selection start; stopping/closing the panel removes the temporary audition layer without any project edit or hidden persistent audio. This is a truthful local approximation, not seamless commercial crossfade switching.
2. Commit one candidate explicitly.
   - Expected: exactly one new `ACE-Step <Layer>` accompaniment track appears with one clip at the exact selection start; undo removes it, redo restores it, and no other track/clip changes. The committed candidate shows its committed state and its in-place audition is removed rather than doubling playback.
3. Undo the commit, then commit the same candidate again.
   - Expected: a fresh clip is created and the recommit is independently undoable. Committing two different candidates creates independent lanes.
4. If a GPU ACE-Step environment is available, listen critically to real neural output for one fixed type and one custom instrument.
   - Expected: record honestly whether the requested layer identity is audible. Do not treat fixture-based Linux validation as evidence of neural quality or custom-instrument fidelity.

### Diagnostic evidence to collect for M4.1

- Screen recording of selection → panel → generation progress → in-place audition switching → commit → undo/redo/recommit at 100% and at least one high-DPI scale, in both languages if possible.
- Windows build, WebView2 Runtime version, GPU model/driver if neural generation is exercised, monitor DPI, browser console output, and `data\logs\openace.log` if media decode, audition, or rendering behavior differs from Linux Chromium validation.
- The exact selection times shown in the panel versus the committed clip position, plus any audible timing offset noticed during in-place audition.
- A clear record that Linux acceptance used the deterministic synthesis fixture and production-Chromium harness, not physical GPU musical-quality evidence.

## M4.2 — Music Enhancer comparison workflow

Status: **Implemented on the work branch; not manually verified on Windows yet.** Linux validation covers the production-Chromium panel, exact arrangement-selection display, read-only BPM/key analysis preview, style presets/consistency control, key-override validation, non-mutating version completion, synchronized A/B source/enhanced audition, exact new-track/replace placement with undo/redo, drift rejection and recovery, reload persistence, Chinese copy, narrow layout, CLI/MCP atoms, and restart durability — all with the deterministic synthesis fixture. It cannot prove physical GPU neural enhancement quality, chroma key-detection accuracy on real mixed music, WebView2 media decode/audio-path behavior, native pointer precision, or ACE cloud/proprietary enhancer internals.

### Panel, conditioning, and generation pass

1. On Windows, open a project whose selection contains clearly tonal audible content. Alt-drag an arrangement time selection and open **Music Enhancer** (wand icon) from the Studio floating dock.
   - Expected: the independent modal truthfully shows selection start/end/duration; after a short analysis pause the preview line reports the detected key with confidence (or honestly reports no confident key) plus the project tempo-map BPM at the selection start; Chinese/English copy is complete; no horizontal overflow.
2. Attempt generation with an empty target style.
   - Expected: an actionable validation error appears and no job is created.
3. Use a style preset chip, edit the caption freely, move the consistency slider, and generate.
   - Expected: the completed job becomes a durable uncommitted version row showing exact range, BPM, detected/overridden key, and consistency; the arrangement is completely unchanged (no clips/tracks added or removed).
4. Type a key override such as `F# minor` and unicode accidentals such as `B♭ major`; also try malformed input.
   - Expected: valid overrides are accepted and marked as user-sourced in version metadata; malformed input produces an actionable error before generation.
5. On a project with a tempo map, generate from selections before and after a tempo change.
   - Expected: each version metadata row shows the exact tempo-map BPM at its own selection start.

### A/B audition and placement pass

6. Open **Compare A/B** on a completed version.
   - Expected: source mixture and enhanced result play sample-synchronized in a loop; the position readout advances; switching A/B never restarts or shifts the musical position; seeking works; closing the panel always stops the comparison audio.
7. Choose **Place as new track** on one version.
   - Expected: a fresh comparison track appears with the enhanced clip exactly at the selection start; the original arrangement is untouched; the version row gains a placed indicator; undo/redo removes/restores the placement exactly.
8. Choose **Replace selection** on another version generated over the same original content.
   - Expected: exactly the original contributing content inside the selection is removed (boundary clips split at exact selection edges, muted/disabled content untouched) and the enhanced mixture sits exactly at the selection start, all as one undoable step.
9. After a successful replacement, attempt **Replace selection** on a stale version whose snapshot no longer matches.
   - Expected: a loud actionable error explains the arrangement changed; nothing mutates; the same version can still be placed as a new comparison track.
10. If the selection contains looped chord clips, frozen tracks, or audible embedded video audio, attempt replacement.
    - Expected: replacement rejects with a specific actionable explanation rather than partially deleting content.

### Diagnostic evidence to collect for M4.2

- Screen recording of selection → analysis preview → generation → A/B switching while playing → both placement atoms → undo/redo → drift rejection at 100% and at least one high-DPI scale, in both languages if possible.
- Windows build, WebView2 Runtime version, GPU model/driver if neural generation is exercised, monitor DPI, browser console output, and `data\logs\openace.log` if media decode, playback synchronization, or rendering behavior differs from Linux Chromium validation.
- The detected key/confidence shown for known-tonal source material versus the listener's judgment, plus any cases where key detection should have abstained but did not.
- A clear record that Linux acceptance used the deterministic synthesis fixture and production-Chromium harness, not physical GPU musical-quality or transcription-accuracy evidence.

## M4.3 — Sound Generator loop/pool, Speech Storyboard, and Creative Library audio/video

Status: **Implemented on `feat/v03-desktop-and-parity`; not manually verified on Windows yet.** Linux validation covers the 85-test frontend suite, 11 core/API library/loop/storyboard tests, production-Chromium M4.3/Speech E2E runs with static `ffmpeg` and `OPENACE_CI_SYNTH_FIXTURE=1`, reload persistence, and Chinese copy. It cannot prove physical GPU ACE-Step loop audio quality, real Piper neural TTS voices per row, WebView2 HTML5 drag-and-drop placement, or Windows media decode.

### Sound Generator loop mode, duration presets, and history pool pass

1. Open **AI** tab → **Sound Generator** on Windows with an NVIDIA GPU (or `OPENACE_CI_SYNTH_FIXTURE=1` for UI smoke).
   - Expected: 4 / 8 / 16 beat duration preset chips work alongside Alt-selection mode; the truthful prompt-weighting disclosure note is legible in English and Chinese.
2. Enable **Loop-ready**, adjust crossfade ms, and generate a sound clip.
   - Expected: completed entry appears in the Sound Pool with loop badge, duration/beats, browser **Audition**, **Reuse at selection/playhead**, rename, delete, and HTML5 drag-onto-arrangement placement without re-running generation.

### Speech Generator multi-line storyboard pass

3. Expand `@mention` script import, enter two speakers (`@en_US-lessac-medium ... @zh_CN-huayan-medium ...`), and parse into storyboard rows.
   - Expected: rows show per-line voice, speed, pitch (`st`), pause (`ms`), single-line **Play** re-render audition, and delete/add controls.
4. Reload the project/window and reopen **AI** tab.
   - Expected: storyboard rows restore cleanly and **Generate speech at playhead** stays enabled immediately without re-editing; generated speech places at exact playhead ticks as one undoable clip.

### Creative Library audio/video clip slice pass

5. Save a trimmed slice from an audio track clip into **Creative Library**, filter by search/tags, audition it in the library, and click/drag to insert at a target track/playhead.
   - Expected: exact source slice inserts with undo/redo support. Save/insert a video sample slice when a Video Track clip is present, and confirm empty/occupied error states fail loudly without mutating the project.

### Diagnostic evidence to collect for M4.3

- Screen recording of Sound loop + pool reuse/drag, Speech storyboard parse/single-line audition/reload/generate, and Creative Library audio/video save/audition/insert at 100% and one high-DPI scale.
- Windows build, WebView2 Runtime version, real Piper/ACE-Step GPU/CPU timing logs (`data\logs\openace.log`), and confirmation of whether WebView2 HTML5 drag-drop onto the arrangement canvas succeeds reliably.

## M4.4 — Video picture transforms and zero-copyright dynamic lyric-MV templates

Status: **Implemented on `feat/v03-desktop-and-parity`; not manually verified on Windows yet.** Linux validation covers schema/API/CLI/MCP atoms, atomic invalid-patch rollback, replacement/stale-save preservation, exact ffmpeg pixel geometry, visual-fade phase, stream-copy versus re-encode boundaries, all four real ffmpeg template renders, real cover PNG generation, frontend structure/type/build gates, and production-Chromium transform/undo/reload/template/zh-CN narrow acceptance. It cannot prove Windows WebView2 media decode, native high-DPI interaction feel, platform font rasterization, physical GPU/neural audio quality, or perceptual template quality.

### Video transform editing, persistence, and popup pass

1. Import a real H.264/AAC MP4 into the Video Track on Windows. Open the compact picture-transform control in the video lane and change scale, horizontal/vertical offsets, visual fade-in, and visual fade-out.
   - Expected: values persist after autosave/reload; invalid combined visual fades are clamped by the UI or rejected by the server without partially applying other fields; one or coalesced undo/redo steps restore/redo the edit truthfully.
2. Open the floating Video Monitor and then pop it out as a native WebView2 `video` subwindow.
   - Expected: both windows render the same center-scaled/translated picture over a black clipping canvas, positive x moves the picture right and positive y down, alpha follows wall-clock visual fades while transport audio remains controlled by the normal audio engine, and a source that ends before its musical clip duration becomes black rather than freezing its last frame.
3. Replace the video with a different valid file.
   - Expected: timing/gain/audio fades and the new picture transform/visual fades are preserved as the documented OpenACE replacement interpretation; detached-audio linkage is not silently falsified.

### Export Video fast-path and filter-pass

4. With default transform/fade values, enable **Use source codecs when possible** and export the exact full-source-compatible Video Range.
   - Expected: the existing stream-copy fast path remains fast and the video packets are copied when codec/container/range conditions allow it.
5. Apply a non-default scale or visual fade and export the same range.
   - Expected: OpenACE really re-encodes rather than pretending transform state is invisible; the output uses even dimensions, scales about frame center, translates in normalized frame fractions, leaves outside-source canvas black, and preserves visual-fade phase for a mid-clip custom range rather than restarting alpha at zero.
6. Repeat with a source whose aspect ratio differs from the export resolution and with at least one MOV/WebM-compatible combination.
   - Expected: letter/pillar-boxed black areas remain clean without filter errors or unintended cropping; unsupported codec/container combinations remain honestly unavailable rather than silently falling back.

### Dynamic lyric-MV template and cover-preview pass

7. Open **Export → Karaoke video style** and apply each of Minimal Lyric Card, Vertical Karaoke 9:16, Vinyl Spectrum, and Live Stage Pulse.
   - Expected: the real cover preview refreshes as a PNG generated from project audio/lyrics (not a stock/placeholder image); template changes are undoable/persisted, and manual edits truthfully mark the scene custom.
8. Export short real MP4s for all four templates and inspect them in Windows media tooling.
   - Expected: landscape templates are 1920×1080; Vertical Karaoke is native 1080×1920; AAC audio is present and non-silent when the project master is non-silent; karaoke timing remains synchronized; vinyl/stage visuals move with actual audio content rather than looping independent fake meter imagery.
9. Change primary/accent colors, font size, and lyric position.
   - Expected: both cover preview and exported MP4 reflect the saved style draft faithfully. The preview is a bounded low-resolution static frame, not a full-quality export.
10. Use Chinese lyrics on a system with Microsoft YaHei, then compare with a Linux/CJK Noto environment if available.
    - Expected: font fallback is honest host-dependent rendering; missing fonts do not produce tofu without explanation. Record exact font substitutions rather than treating Linux rasterization as Windows proof.
11. Repeat the Export panel in zh-CN, narrow width, and at least one high-DPI scale.
    - Expected: all template names/cover copy are real Chinese, the eight template buttons and cover preview remain visible without horizontal overflow, and WebView2 video/image decode does not leave a blank preview.

### Diagnostic evidence to collect for M4.4

- Screen recording of lane/monitor/popped-window transform editing, undo/redo/reload, playback fade alpha, source-short-than-clip black behavior, and replacement preservation at 100% and at least one high-DPI scale.
- ffprobe/encoder evidence or timed file-size/creation evidence distinguishing default stream copy from transformed re-encode, plus one midclip fade-phase export example.
- Screen recordings or frames from all four lyric-MV templates, including vertical 1080×1920, color/font/position customization, Chinese lyrics, and real cover preview refresh.
- Windows build, WebView2 Runtime version, monitor DPI, GPU/model if neural audio is exercised, font substitution details, browser console output, and `data\logs\openace.log` if video decode, ffmpeg export, or cover rendering differs from Linux Chromium/static-ffmpeg validation.
- A clear record that Linux acceptance used validation-only static ffmpeg/ffprobe and production Chromium; it did not physically verify Windows/WebView2 media behavior, native high-DPI feel, platform font rasterization, or perceptual/neural musical quality.

## M5.1 — optional open-source VST3/AU native effect hosting

Status: **Implemented on `feat/v03-desktop-and-parity`; not manually verified with a real Windows `.vst3` yet.** Linux validation uses an explicitly labeled deterministic CI fixture plus real `pedalboard==0.9.26` import/load-error plumbing. It does **not** prove that any real third-party Windows VST3 loads, scans, renders correctly, or remains stable inside WebView2/desktop deployment. macOS Audio Unit behavior is completely unverified here.

### Missing-optional-host degradation pass

1. On a Windows source checkout, before installing the optional extra, confirm `pedalboard` is absent from the application Python environment.
2. Start OpenACE normally and open Mixer → track/bus/master FX → FX Library → **Native Plugins**.
   - Expected: the UI says the native host is unavailable, shows the exact actionable install hint (`pip install -e ".[plugins]"` for a source checkout), does not scan, and does not pretend that built-in effects are plug-ins.
3. Call `GET /api/plugins/capabilities` or CLI `openace plugins capabilities`.
   - Expected: `available:false`, `host:"pedalboard"`, truthful install hint/formats/limitations, and no server crash. Scanning/mounting/exporting an external insert must fail with actionable copy rather than silent bypass.
4. Confirm the base and desktop dependency sets did not install `pedalboard` merely by installing/running OpenACE. The `plugins` extra must remain opt-in.

### Real Windows `.vst3` scan and mount pass

1. Install the optional host in the same environment that runs OpenACE, for example from the source checkout:
   - `.venv\Scripts\python.exe -m pip install -e ".[plugins]"`
   - Restart the OpenACE backend/desktop app after installation.
2. Install or copy at least one real 64-bit Windows `.vst3` **audio effect** into a test folder. Prefer a simple gain/EQ/delay effect whose expected audible/DSP behavior you know. Do not use a cracked/unlicensed plug-in. Also test one multi-plugin `.vst3` bundle if available.
3. Put one copy in a custom folder and, if permissions permit, one in `%COMMONPROGRAMFILES%\VST3` or the machine's normal VST3 folder. Open **Native Plugins** and scan both the custom folder and default folders.
   - Expected: standard-folder presence is displayed truthfully; custom scanning accepts only absolute local directories; scan progress/errors are visible; malformed/incompatible plug-ins produce per-item errors without terminating the server or hiding valid plug-ins.
4. Inspect the scan results.
   - Expected: effect versus instrument type, name, vendor/category/version when exposed by the host, path/format, parameter names, ranges, defaults, units, discrete/boolean metadata, and multi-plugin bundle identities are shown truthfully. Unknown host fields must remain blank/unknown rather than invented.
5. Insert one real effect plug-in on a source track, one on a mixer bus, and one on Master.
   - Expected: insertion is atomic, instrument plug-ins are visible but cannot be inserted into audio insert chains, and reload/project reopen restores every insert with its static parameter snapshot.
6. Edit representative continuous, boolean, and discrete parameters through the metadata-driven controls; use undo/redo and reload.
   - Expected: invalid values are not written; undo/redo restores project state; no automation or native editor window is implied. Multi-plugin bundle inserts must reload the exact selected plug-in identity, not merely the first plug-in in the bundle.

### Real Windows offline-rendering and degradation pass

1. With a known non-silent project, render/export a short master WAV before inserting the plug-in and after setting an unmistakable parameter (for example a large gain reduction or obvious filter/delay). Compare the files in an audio editor or with measurements.
   - Expected: the exported audio really changed according to the plug-in; track, bus, and master positions behave in series. Stem export includes the track insert but remains pre-bus/master as documented.
2. Freeze a freeze-eligible track whose chain contains the native insert.
   - Expected: frozen PCM includes the real plug-in processing. Bounce-in-place must preserve OpenACE's source-only bounce architecture: it does not bake the insert, but the copied insert remains editable downstream and later Freeze/master/stem export renders it.
3. During normal realtime browser/WebView playback, verify the UI disclosure.
   - Expected: native inserts are honestly bypassed live because WebAudio cannot execute VST3 code; there must be no fake compressor/reverb substitute. Freeze/offline export is the truthful audition path in this milestone.
4. Rename or remove the `.vst3` file, then export.
   - Expected: export fails visibly with the missing plug-in path/actionable error; it must not silently bypass the insert or export dry audio.
5. Uninstall/break the optional host or run without it, then attempt scan/mount/export.
   - Expected: operations fail closed with the install hint; existing projects still open with insert metadata visible honestly.
6. If a plug-in crashes or hangs during scanning, repeat with server logs visible.
   - Expected: per-candidate child-process isolation prevents the main server from hanging/crashing unchecked and produces a per-path error. Record any plug-in that still destabilizes the host; do not treat this as a complete malicious-code sandbox.

### Windows diagnostic evidence to collect for M5.1

- Exact Windows version/build, WebView2 Runtime version, Python version, OpenACE commit/artifact hash, installed `pedalboard` version, CPU architecture, and plug-in names/vendors/versions/architectures used.
- Screen recording of missing-host guidance, scan default/custom folders, per-error display, effect insertion on track/bus/master, instrument rejection, parameter editing, undo/redo, realtime-bypass disclosure, Freeze/Bounce behavior, reload persistence, and missing-plugin export failure.
- Exported before/after WAVs plus measurement notes proving real offline DSP for each insert position; include exact plug-in parameter snapshots.
- `data\logs\openace.log`, browser/WebView console output, and server tracebacks for any failed plug-in. Save scan JSON/capabilities JSON alongside the recording.
- A clear statement of which plug-ins were proprietary versus open-source and their licenses. Linux CI fixture evidence must not be cited as real Windows `.vst3` evidence; macOS AU requires a separate real-macOS checklist/pass.

## M5.2 — external DAW handoff, hotfolder watching, and Web MIDI Clock

Status: **Implemented on `feat/v03-desktop-and-parity`; not manually verified on Windows/WebView2, with physical MIDI hardware, or inside a real third-party DAW yet.** Linux validation used production Chromium, deterministic injected Web MIDI messages, temporary local audio/MIDI fixtures, and validation-only static ffmpeg/ffprobe. It did **not** prove Windows WebView2 DataTransfer drag-out, native folder-dialog/Reveal shell behavior, physical MIDI device timing, or Reaper/Cubase/FL Studio/Logic import compatibility.

### Handoff directory, package, and clip-artifact pass

1. Start the Windows desktop build and open Export → **DAW Handoff**. Use the native **Browse…** folder chooser to select a new empty folder on a normal user-writable drive.
   - Expected: the chooser is a real native folder dialog, cancellation does not change settings, and the selected absolute path persists after restarting OpenACE. Browser/manual path entry still works truthfully when native browsing is unavailable.
2. Try invalid directories: a relative path, URL-like path, file path, nonexistent path, overly long path, system root such as `C:\` or `C:\Windows`, and a path containing NUL if the UI/API permits it.
   - Expected: every invalid path is rejected with an actionable error; `data\handoff_settings.json` is not corrupted and no watcher starts for an invalid directory.
3. Enable the handoff directory and click **Handoff project package** on a non-silent project containing vocals, MIDI material, lyrics, audio, and—if available—a video clip.
   - Expected: one `<Project>_handoff` folder appears containing a real offline master WAV, project `.mid`, `.lrc`, and `handoff_manifest.json`. The manifest hashes/sizes match the files; timing/tempo metadata is present; no `.tmp`/partial files remain. The WAV is the real offline master mixdown, not merely copied source audio.
4. Prepare a stems ZIP and a latest rendered vocal. Then prepare one audio clip with trim/gain/manual fades and, if possible, a same-track overlap; one MIDI clip; one clip-local rendered vocal; and one video clip.
   - Expected: the audio artifact contains only the visible clip slice with clip gain/fades/automatic overlap envelopes. It must **not** contain track inserts, room effect, fader/pan, sends, bus, or master processing. Warped clips must come from the already rendered warp proxy. MIDI remains at project-timeline positions and disabled explicit clips still export their notes. Rendered-vocal copy fails loudly when no completed PCM exists. Video copy is source media only and does not claim baked trim/transform/timeline placement.
5. Use **Copy real path**, paste into Explorer/another application, and use **Reveal** for both the folder and an artifact.
   - Expected: the clipboard receives the exact absolute local path and Explorer opens/selects the real file or folder. Failure must be visible; copy remains the fallback.
6. Attempt to drag the artifact link into Explorer and into at least one installed DAW.
   - Expected: HTML5 `DownloadURL` drag-out is best-effort and host-dependent. If WebView2/Windows or the DAW ignores it, OpenACE must not report drag success; Reveal/copy path remain the truthful fallback. Record exactly which targets accepted or rejected the drag.

### Render/export mirroring and hotfolder pass

1. Enable **Mirror completed vocal renders** and **Mirror WAV/stem exports**. Complete a real vocal render and a normal master WAV/stems ZIP export.
   - Expected: semantic latest-output files appear atomically in the handoff folder with adjacent `.handoff.json` metadata. The original render/export completes normally even if the handoff directory later becomes unwritable; the failure is reported as a handoff event and does not silently invalidate the render/export.
2. Enable **Watch hotfolder (notification only)** before putting any audio in the folder, then restart OpenACE.
   - Expected: initial existing contents establish a baseline and do not flood the UI. The watcher is off unless explicitly enabled.
3. Copy a new WAV/MP3/FLAC into the folder from Explorer or another DAW. Also test a partially copied `.part`/`.tmp` file, a hidden file, a non-audio file, a nested file within depth two, and a file that continues changing size.
   - Expected: only stable supported audio produces one SSE/UI notification after repeated stable scans. Temporary/hidden/non-audio files are ignored, scanning is bounded/nonblocking, and nothing is imported or added to the project automatically.
4. Click **Import at playhead** for the incoming hint.
   - Expected: this explicit click is the only project-mutating import path; the clip lands at the playhead through the real audio-import pipeline. In desktop mode the native local-file atom is used rather than pretending browser drag semantics occurred.
5. Confirm OpenACE-written mirrors/package audio are not re-reported as external incoming audio on later scans. If a false positive appears, preserve the folder contents and metadata sidecars as diagnostic evidence.

### Physical MIDI Clock / DAW transport-following pass

1. Connect a real MIDI interface or controller capable of sending MIDI Clock, Start, Continue, Stop, and Song Position Pointer. On Windows, verify the device appears in the Web MIDI implementation used by WebView2; if WebView2 does not expose it, record that host limitation rather than treating it as an OpenACE sync failure.
2. Open the transport **CLK** popover without enabling sync.
   - Expected: unsupported Web MIDI or zero inputs produce explanatory degraded copy and normal OpenACE playback remains unaffected. Enabling sync is manual; it never turns on silently.
3. Select the specific input rather than Any where possible. Start the external clock at a tempo different from the OpenACE project tempo.
   - Expected: `0xFA` Start seeks OpenACE to song start before playback; `0xFB` Continue resumes from the stopped external position; `0xFC` stops truthfully; 24-PPQN pulses advance the external musical reference. OpenACE project BPM/tempo-map data must remain unchanged before/during/after sync.
4. Run for at least two minutes at a stable external tempo, then change tempo gradually and abruptly.
   - Expected: tempo estimation is bounded/smoothed; long-term drift is corrected only through bounded rate-limited seeks. Already-rendered audio is not time-stretched or repitched. The popover truthfully exposes running/clock-driven state, estimated BPM, drift, and corrective-seek count.
5. Send Song Position Pointer positions, including zero and a nonzero bar position.
   - Expected: SPP is interpreted in sixteenth-note MIDI beats and the next Start/Continue anchors at the corresponding project tick where representable. No project tempo or note data is rewritten.
6. Import the handoff WAV/MIDI/LRC package and at least one clip artifact into a real DAW.
   - Expected: document the exact DAW/version and what aligned correctly. MIDI project-timeline positions, tempo events, lyrics, WAV duration/sample rate, and clip slice boundaries should be inspected. Any DAW-specific import interpretation is a host limitation/remaining gap, not silent OpenACE parity.

### Windows diagnostic evidence to collect for M5.2

- Windows version/build, WebView2 Runtime version, OpenACE commit/artifact hash, MIDI interface/device/driver names, DAW names/versions, monitor DPI, and whether the test ran in desktop or browser mode.
- Screen recording of native folder selection, invalid-path rejection, package/stems/vocal/clip preparation, copy/Reveal, attempted drag-out success/failure, watcher notification, explicit import, and Chinese/narrow layout.
- The generated handoff folder tree, manifest, metadata sidecars, hashes, and at least one pair of source/artifact audio measurements proving exact visible-slice duration and envelope behavior.
- Screen recording or MIDI monitor log showing physical Start/Continue/Stop/SPP/Clock messages, OpenACE transport position, estimated BPM/drift/correction count, unchanged project tempo data, and stop behavior.
- `data\logs\openace.log`, WebView console output, and any scan/mirror errors. Clearly label injected-browser-message Linux evidence as distinct from physical MIDI hardware and real DAW ingestion evidence.
