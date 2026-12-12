# OpenACE Parity Ledger Progress

> Living execution ledger for the v0.3 desktop/parity program described in `/home/lijiahua/tawd/DEVIN_OPENACE_PARITY_PROMPT.md`.
> Baseline: `main` / tag `v0.2.1` / commit `acab38c`. Work branch: `feat/v03-desktop-and-parity`.
> This file must record honest validation scope. In particular, this Linux workstation has no physical Windows desktop and no real Windows GPU/WebView2 host; Windows-native behavior is covered only by unit mocks/browser DOM tests until manually verified on Windows.

## Active milestone queue

| Item | Status | Commit | Validation evidence | Windows / GPU truth boundary |
|---|---|---|---|---|
| M1.1 Frameless dark desktop chrome, custom window controls, original icon | Implemented — automated Linux validation green | `c1adc88` | Ruff green; frontend `npm test`/`tsc`/Vite build green; `tests/test_desktop_shell.py` unit/API tests green; `tests/test_desktop_chrome_e2e.py` Chromium frameless/native/subwindow/layout/control tests green; 71-test taskbook regression set green. Wheel inspection confirms `openace/resources/icons/openace.{svg,png,ico}` packaged. | Real Windows WebView2 drag, maximize/restore, close/taskbar/icon behavior is **not** physically verified on this Linux host and remains manual-checklist work. |
| M1.2 Silent Windows startup, rotating log, splash, shortcut installer | Implemented — automated Linux validation green; Windows manual pass pending | `5495b26` | Ruff green; frontend `npm test`/`tsc`/Vite build green; desktop runtime/shell/API/browser regression selection green; wheel inspection confirms runtime modules/icons/entry point packaged. | Real Windows `pythonw.exe` console suppression, WebView2 first-frame timing/drag, Explorer/Start Menu shortcut rendering, taskbar behavior, and file-manager opening are **not** physically verified on this Linux host and remain manual-checklist work. |
| M1.3 Window geometry/subwindow state persistence | Implemented — automated Linux validation green; Windows manual pass pending | M1.3 implementation commit on this branch | Ruff green; frontend `npm test`/`tsc`/Vite build green; desktop state/shell/runtime/browser/Windows-portability regression selection green; wheel inspection confirms the state module is packaged. | Real Windows WebView2 logical-coordinate behavior, multi-monitor/high-DPI geometry, native maximized restore rectangles, minimized-coordinate filtering, and physical monitor-removal behavior are **not** physically verified on this Linux host and remain manual-checklist work. |
| M1.4 Native dialogs, reveal-in-folder, dirty-close guard, update check | Not started | — | — | Requires real Windows manual verification. |
| M2.1–M5.2 | Not started | — | — | See milestone-specific rows when opened. |

## M1.1 implementation specification (opened 2026-12-12)

**Observed baseline gap.** `openace/desktop.py` already creates pywebview main/sub-windows and applies Windows dark DWM attributes, but windows always use native chrome; the web UI has no current-window minimize/maximize/close bridge, no pywebview drag region, no frameless/native fallback URL contract, and no original icon resources.

**Intended behavior.**

1. `openace-desktop` defaults to frameless pywebview windows (`frameless=True`, `easy_drag=False`) and passes an explicit `chrome=frameless` query parameter to the React shell. `--native-frame` or `OPENACE_NATIVE_FRAME=1` retains the existing native frame + dark DWM fallback and passes `chrome=native`.
2. The desktop JS bridge exposes current-window state plus minimize, maximize/restore toggle, and close methods for the exact window whose bridge object is invoked (main window or one sub-window), without confusing those methods with the existing manager-level named-subwindow close API.
3. `TransportBar` uses the existing compact top row in frameless desktop mode: original OpenACE vector mark, project-aware title, a `.pywebview-drag-region` drag/double-click maximize area, narrow-screen accommodations, and minimize/maximize-or-restore/close controls. Browser mode remains visually unchanged except for the shared original brand mark.
4. `SubWindowApp` gets a unified 40px frameless top strip for mixer/video/setup/jobs with the same drag/control behavior; legacy in-content close buttons remain only for non-frameless browser popup fallback.
5. Add clean-room original icon resources under `openace/resources/icons/` (SVG, PNG, Windows ICO). They must not imitate ACE Studio or any commercial logo.
6. Add/update bilingual labels for all new controls and prove `?lang=zh` has no English-only labels for the added chrome.

**Acceptance tests planned.**

- Python unit tests for manager creation kwargs/URL chrome mode/capabilities, bridge current-window control routing, CLI native-frame override, icon file validity, and preservation of the existing dark-DWM fallback.
- Node structural tests for `desktopBridge` query parsing and window-control helper behavior.
- Headless Chromium DOM/layout test for explicit `chrome=frameless` main-window and subwindow pages, including `.pywebview-drag-region`, three controls, bilingual labels, and zero horizontal overflow.
- Gate commands from the task file: Ruff, frontend `npm test && npx tsc --noEmit && npm run build`, targeted pytest desktop shell plus related browser/i18n suites.


## M1.1 completion evidence (2026-12-12)

Implemented pieces:

- `openace/desktop.py` now defaults desktop windows to pywebview frameless mode with `easy_drag=False`, explicit main/subwindow `chrome=frameless` URLs, `--native-frame` plus `OPENACE_NATIVE_FRAME` fallback to `chrome=native`, per-window bridge instances, window-state/minimize/maximize-restore/close methods, and runtime icon selection. The desktop optional dependency floor is `pywebview>=6.2` because that line contains the WinForms custom-icon support needed for the bundled ICO.
- `frontend/src/components/DesktopWindowChrome.tsx` provides the original OpenACE vector mark, compact drag/title strip, double-click maximize/restore, custom minimize/maximize/restore/close glyphs, state polling for OS-initiated window state changes, and delayed pywebview API injection tolerance. Main transport and all four subwindow kinds use it only for explicit frameless desktop URLs; native/browser pages keep the legacy layout.
- Clean-room `openace.svg`, 256px `openace.png`, and multi-size `openace.ico` assets were generated locally from the committed vector geometry; no ACE Studio/commercial artwork is used. The browser favicon and boot/top-brand mark now use the same original geometry.
- Chinese translations cover minimize/maximize/restore/close; subwindow titles were already translated.

Automated validation run on this Linux host:

- `.venv/bin/ruff check openace scripts tests` — passed.
- `cd frontend && npm test && npx tsc --noEmit && npm run build` — passed (16 Node structural tests total across the package scripts; production Vite build succeeded).
- `tests/test_desktop_shell.py` — unit/API tests passed under the taskbook Chromium environment (the standalone browser-sync test skips only when `OPENACE_CHROME` is not supplied).
- `tests/test_desktop_chrome_e2e.py` — passed after production build: controls call mocked per-window bridge methods in the exact order, drag-region double-click toggles maximize, narrow layouts at 1400×900, 1120×800, and minimum 1060×720 have zero horizontal overflow, native mode omits custom controls, Chinese labels render, and the Jobs subwindow replaces the legacy close strip.
- Taskbook regression command covering desktop shell/chrome, bootstrap install API, Windows portability, runtime diagnostics, Studio demo, visual alignment, i18n, and voice-library canvas — **71 passed** in 80.09s.
- `uv build --wheel` inspection confirmed all three icon resources are included in the wheel.
- pywebview 6.2.1 was inspected locally: `create_window` accepts `frameless`/`easy_drag`, `start` accepts `icon`, and its frameless drag-region script uses delegated `document.body` handling that re-queries `.pywebview-drag-region` on each mousedown, so React-rendered drag regions are still covered when `easy_drag=False` disables whole-window dragging.

Truth boundary: this host has no display backend and no Windows/WebView2 runtime. Native drag movement, native taskbar/icon behavior, real maximize/minimize/restore events, high-DPI Windows rendering, and actual subwindow cleanup must be manually verified with `docs/windows_verification_checklist.md` before being claimed as Windows-passed.

## M1.2 implementation specification (opened and completed 2026-12-12)

**Observed baseline gap.** Desktop mode was launched through console Python from both Windows launchers, so a persistent black console could remain visible; stdout/stderr and startup failures had no canonical durable rotating log; the main window was created directly at the final URL and could expose a blank/white WebView while uvicorn and the frontend were still initializing; startup failure details could vanish entirely under `pythonw.exe`; and no per-user shortcut installer existed for the new OpenACE icon.

**Intended behavior.**

1. Canonical desktop runtime logging lives at `OPENACE_DATA_DIR/logs/openace.log` (default `data/logs/openace.log`), is UTF-8, rotates by size with bounded backups, captures stdout/stderr and uncaught main/thread exceptions, and mirrors to a console only in explicit diagnostic mode.
2. `start.ps1` / `start.bat` prefer `.venv\Scripts\pythonw.exe` once the environment is ready, while `start.ps1 -Console` and `start.bat --console` retain a foreground diagnostic console. `pythonw` absence falls back loudly to console Python rather than failing silently.
3. The first desktop window immediately displays a local branded dark Splash document. The shell waits for backend `/api/health` and for the inline Splash document's first load/paint opportunity before navigating the same window to the real workstation URL. Backend-thread failure, health timeout, navigation failure, and pre-window failures such as strict-port conflicts render an escaped bilingual error page with the log path instead of disappearing.
4. Setup / Runtime Diagnostics exposes truthful runtime-log tail viewing (bounded to avoid UI freezes) and a server-mediated button that opens only the canonical log directory in the platform file manager.
5. A Windows-only per-user shortcut installer creates Desktop and Start Menu `.lnk` files targeting `pythonw.exe -m openace.desktop`, using the original multi-size OpenACE ICO, correct working directory, Unicode/apostrophe-safe PowerShell quoting, encoded UTF-16LE PowerShell invocation, dry-run/JSON output, a source script wrapper, and the packaged `openace-install-shortcut` entry point.

## M1.2 completion evidence (2026-12-12)

Implemented pieces:

- `openace/core/desktop_logging.py` now owns the rotating UTF-8 runtime log session (2 MiB current file plus four rotating backups by default), line-buffered stdout/stderr capture, uncaught exception hooks, optional console mirroring, safe stream/handler restoration for embedding/tests, bounded log-tail reads, and shell-free platform directory opening. `openace.desktop` initializes this before startup work and enables console mirroring for `--console`, `--debug`, or an already-attached TTY.
- `openace/desktop.py` now creates the main window on an inline dark bilingual Splash using the original OpenACE vector mark, exposes a close control outside the pywebview drag ancestry, waits for uvicorn health before same-window navigation, waits briefly for initial document load/paint so a fast local backend cannot cancel the Splash before its first dark frame, and renders escaped startup/navigation failures with the canonical log path. Even strict-port/pre-window failures now keep the branded error window alive instead of vanishing under `pythonw`.
- `start.ps1` gained `-Console` and `-InstallShortcut`; when ready it launches hidden `pythonw.exe`, performs an early-exit check, prints the runtime-log path, and falls back to console Python with a warning. `start.bat` gained `--console`/`/console` detection, silent `pythonw.exe` launch, runtime-log path output, UTF-8-safe CRLF preservation, and the same console fallback.
- `/api/system/log` returns canonical log metadata plus at most a 64 KiB UTF-8 tail; `/api/system/log/open-directory` accepts no user path and opens only the configured log directory, returning actionable 503 errors when no file manager is available. The Setup diagnostics panel adds compact **View runtime log** / **Open log directory** actions, a scrollable truthfully truncated log view, Chinese translations, and no horizontal overflow in the 720px setup subwindow.
- `openace/core/desktop_shortcut.py`, `scripts/install_desktop_shortcut.py`, and the packaged `openace-install-shortcut` console script implement Windows COM shortcut creation through UTF-16LE-encoded PowerShell, prefer sibling `pythonw.exe`, use `openace.ico`, support Desktop/Start Menu toggles and dry-run JSON, fail loudly off Windows unless dry-run is requested, and cover Unicode/apostrophe path quoting.
- `README.md` documents silent startup, console diagnosis, runtime-log locations/UI actions, and shortcut installation; `docs/windows_verification_checklist.md` now has a real-machine M1.2 pass for silent startup, Splash timing, logging, diagnostics, shortcut properties, icons, and cleanup.

Automated validation run on this Linux host:

- `.venv/bin/ruff check openace scripts tests` — passed.
- `cd frontend && npm test && npx tsc --noEmit && npm run build` — passed (16 Node structural tests; production Vite build succeeded).
- Taskbook regression selection covering desktop runtime, desktop shell, desktop browser chrome/Splash/diagnostics, bootstrap install API, Windows portability, runtime diagnostics, Studio demo, visual alignment, i18n, and voice-library canvas — **87 passed** in 80.47s. The final expanded `tests/test_desktop_runtime.py` file (adding the explicit console-mirroring case) separately passed **11/11**.
- `tests/test_desktop_shell.py` includes a real in-process uvicorn health/navigation integration pass with a fake pywebview window; it verifies initial Splash HTML, same-window navigation to the frameless URL, and actual runtime-log lines. A separate strict-port/pre-window failure test verifies the error page and durable log rather than silent disappearance.
- `tests/test_desktop_chrome_e2e.py` verifies rendered Splash/error documents in headless Chromium with zero horizontal overflow, a drag region that does not contain close/error controls, runtime-log viewing in the 720px setup subwindow, and the existing frameless/native control regression.
- `tests/test_desktop_runtime.py` verifies UTF-8 rotation/stdio capture/restoration, explicit console mirroring, bounded Unicode log tails, API open-directory success/failure, shortcut dry-run/CLI JSON, encoded PowerShell roundtrips, fake-COM result parsing, off-Windows loud failure, and Unicode/apostrophe path escaping.
- `uv build --wheel` inspection confirmed `openace/core/desktop_logging.py`, `openace/core/desktop_shortcut.py`, the original SVG/ICO resources, and the `openace-install-shortcut` entry point are packaged.

Truth boundary: this host cannot physically verify a black-console-free Windows launch, WebView2 first-frame timing/compositor behavior, native Splash dragging/close hit-testing, taskbar/icon rendering, Explorer/Start Menu `.lnk` creation, or Windows file-manager opening. Those remain explicit manual items in `docs/windows_verification_checklist.md`; no Windows pass is claimed here.


## M1.3 implementation specification (opened 2026-12-12)

**Observed baseline gap.** Desktop windows are always created at hard-coded sizes and OS-chosen positions. `DesktopWindowManager` tracks only which subwindow kinds are open, does not remember their project URLs after exit, and does not observe pywebview `moved`/`resized`/`maximized`/`restored` events. Nothing validates saved coordinates against the currently attached monitor set, so a naive implementation could restore a window outside the visible desktop after an external monitor is unplugged.

**Intended behavior.**

1. Canonical desktop layout state lives in `<OPENACE_DATA_DIR or repo data>/desktop_state.json` as UTF-8 schema-versioned JSON, written atomically through the existing platform-safe atomic-write helpers. The file records `main.x/y/width/height/maximized`; each `mixer`/`video`/`setup`/`jobs` subwindow's normal-frame geometry, maximized flag, last project id when relevant, and whether it was open when the desktop shell exited; plus a persisted `restore_subwindows` preference defaulting to true.
2. Geometry capture is event-driven rather than polling: pywebview `shown` performs an exact public-property capture (`window.x/y/width/height`) so OS-cascaded initial positions are known, with a one-time post-create background capture for already-running child windows whose native `Shown` event can fire before Python can subscribe; `moved`/`resized` update only normal-frame geometry; `maximized`/`restored` update the maximized flag without overwriting the restore rectangle; minimize does not become a persisted startup state. Event handlers also keep pywebview's otherwise stale `window.maximized`/`window.minimized` attributes synchronized for the M1.1 custom controls.
3. Writes are debounced/coalesced during drag/resize and explicitly flushed on shell shutdown, with any write already in flight awaited before shell teardown completes. Closing individual subwindows persists their final geometry but marks only user-initiated closes as closed; shutdown cleanup must not erase the fact that they were open at exit. Corrupt or partially written state falls back to safe defaults without crashing the desktop.
4. Restoration happens at `create_window` time. Saved rectangles are interpreted in logical pywebview coordinates and validated against all currently reported screens, including negative-coordinate multi-monitor layouts. A rectangle with inadequate visible intersection or no visible top drag strip is discarded in favor of a centered visible fallback; if screen information is unavailable the saved position is treated as best-effort while size is still sanitized. Maximized windows restore maximized but retain their normal restore rectangle.
5. Subwindows recorded open at exit are recreated only after uvicorn health succeeds and the main window has navigated away from Splash, so restored children never race the backend. `OPENACE_RESTORE_SUBWINDOWS=0` or `--no-restore-subwindows` disables that optional child restoration without discarding geometry persistence. Manually reopened subwindows still use their last geometry even if automatic restoration is disabled.
6. Browser mode is unchanged. No geometry is stored in browser `localStorage`; native geometry remains shell-owned because only the native shell can observe native window events and must restore coordinates before page creation.

**Acceptance tests planned.**

- Focused state-store tests for atomic round trips, corrupt input, schema normalization, debounce/flush behavior, Unicode project ids, visible/on-screen validation, negative multi-monitor coordinates, off-screen fallback centering, and invalid type/range rejection.
- Fake-pywebview manager tests for creation-time main/subwindow restoration, event-driven normal-vs-maximized geometry tracking, synchronized maximize/minimize flags, user-close versus shutdown-open semantics, project-id restoration, optional-restore opt-out, and state flush.
- Existing desktop startup tests updated to prove child restoration occurs only after backend health navigation, plus regression gates for desktop shell/runtime and browser chrome.
- Manual Windows checklist entries for restore across reboot, maximized restore rectangle, unplugging an external monitor, negative-coordinate monitor layouts, high-DPI scaling, and crash/clean-exit subwindow semantics.


## M1.3 completion evidence (2026-12-12)

Implemented pieces:

- New `openace/core/desktop_state.py` owns canonical `<OPENACE_DATA_DIR or repo data>/desktop_state.json`: schema-versioned UTF-8 JSON, defensive corrupt-file fallback, Unicode project-id preservation, atomic sibling-temp-file replacement through the existing Windows share-safe helpers, finite integer/dimension validation, screen-rectangle normalization, visible-body plus grabbable-top-strip validation, negative-coordinate multi-monitor support, primary-monitor-centered fallback for unreachable rectangles, debounced/coalesced writes, revision-ordered overlapping-write protection, write-failure retry on flush, shutdown waiting for writes already in flight, and clean corruption-tolerant load/save. Focused pure tests cover round trips, timer/debounce/flush, failure retry, Unicode, invalid values, negative monitor coordinates, off-screen and hidden-drag-strip fallback, dimension clamping, maximized restore rectangles, and no-screen behavior.
- `DesktopWindowManager` now resolves creation-time main/subwindow geometry before calling `create_window`, passes restored `x/y/width/height/maximized`, tracks move/resize/maximize/restore/minimize events, performs exact shown/post-create public-property captures while the GUI loop is alive, and flushes only event-cached geometry after loop exit so GTK/macOS UI-thread marshalling cannot deadlock shutdown. WinForms-style maximized resize races are guarded with a best-effort native WindowState probe, minimized transient `-32000` coordinates/tiny sizes are ignored, normal restore rectangles survive maximize/minimize cycles, and pywebview's stale `window.maximized`/`window.minimized` attributes are synchronized for the custom M1.1 controls.
- Subwindow state records `open` and the last Unicode `project_id`. The synchronous `closing` notification marks user-initiated closes before the asynchronous `closed` event, explicit manager closes are also recorded, and shutdown cleanup explicitly preserves open-at-exit state. Previously open Mixer/Video/Setup/Jobs windows are restored in deterministic kind order only after `/api/health` succeeds and the main window navigates away from Splash; each recreated window uses screen-validated saved geometry/project URL. `--no-restore-subwindows`, `start.ps1 -NoRestoreSubwindows`, `start.bat --no-restore-subwindows`, or `OPENACE_RESTORE_SUBWINDOWS=0` disables automatic restoration for a launch without disabling geometry persistence. The schema also carries a `restore_subwindows` boolean for future persistent user-facing control.
- `README.md` documents state location, restoration, monitor validation, and opt-outs; `docs/windows_verification_checklist.md` now has explicit real-Windows clean-exit, maximize-restore, multi-monitor/high-DPI/monitor-removal, opt-out, and forced-close passes. `PARITY_MATRIX.md` records the conservative Linux-validated truth boundary. Frontend `DesktopCapabilities` typing documents the new persistence/restore capability fields without changing browser behavior.

Automated validation run on this Linux host:

- `.venv/bin/ruff check openace scripts tests` — passed; `git diff --check` clean.
- `cd frontend && npm test && npx tsc --noEmit && npm run build` — passed (16 Node structural tests; production Vite build succeeded with only the pre-existing large-chunk warning).
- Final desktop-state/shell/Chromium check: `tests/test_desktop_state.py tests/test_desktop_shell.py tests/test_desktop_chrome_e2e.py` — **37 passed** under the taskbook Chromium environment.
- Final taskbook regression selection covering desktop state, desktop runtime, desktop shell, desktop browser chrome/Splash/diagnostics, bootstrap install API, Windows portability, runtime diagnostics, Studio demo, visual alignment, i18n, and voice-library canvas — **107 passed** under `OPENACE_CHROME=/home/lijiahua/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome` with the required Playwright `LD_LIBRARY_PATH`.
- The shell suite includes a real in-process uvicorn startup/navigation pass and fake-pywebview restoration passes proving creation-time main geometry, negative-coordinate subwindow geometry/project URLs, post-health restoration order, opt-out behavior, user-close versus shutdown semantics, OS-cascade capture, maximized-race protection, minimized-coordinate filtering, shutdown-time restoration cancellation, and in-flight-write flush completion.
- `uv build --wheel` inspection confirmed `openace/core/desktop_state.py` is packaged alongside the existing desktop runtime/shortcut modules, icon assets, and console entry points.

Truth boundary: this host cannot physically verify Windows/WebView2 logical-vs-physical DPI coordinates, native multi-monitor arrangement behavior, real maximized restore rectangles, minimized-window coordinate reporting, taskbar/window-manager behavior, or unplugging a physical external monitor. Those remain explicit manual items in `docs/windows_verification_checklist.md`; no Windows pass is claimed here.


## M6 find/fix inbox

Empty. M6 starts only after M1–M5 are complete.
