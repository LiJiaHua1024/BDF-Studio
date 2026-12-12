# OpenACE Parity Ledger Progress

> Living execution ledger for the v0.3 desktop/parity program described in `/home/lijiahua/tawd/DEVIN_OPENACE_PARITY_PROMPT.md`.
> Baseline: `main` / tag `v0.2.1` / commit `acab38c`. Work branch: `feat/v03-desktop-and-parity`.
> This file must record honest validation scope. In particular, this Linux workstation has no physical Windows desktop and no real Windows GPU/WebView2 host; Windows-native behavior is covered only by unit mocks/browser DOM tests until manually verified on Windows.

## Active milestone queue

| Item | Status | Commit | Validation evidence | Windows / GPU truth boundary |
|---|---|---|---|---|
| M1.1 Frameless dark desktop chrome, custom window controls, original icon | Implemented — automated Linux validation green | Pending implementation commit | Ruff green; frontend `npm test`/`tsc`/Vite build green; `tests/test_desktop_shell.py` unit/API tests green; `tests/test_desktop_chrome_e2e.py` Chromium frameless/native/subwindow/layout/control tests green; 71-test taskbook regression set green. Wheel inspection confirms `openace/resources/icons/openace.{svg,png,ico}` packaged. | Real Windows WebView2 drag, maximize/restore, close/taskbar/icon behavior is **not** physically verified on this Linux host and remains manual-checklist work. |
| M1.2 Silent Windows startup, rotating log, splash, shortcut installer | Not started | — | — | Requires real Windows manual verification. |
| M1.3 Window geometry/subwindow state persistence | Not started | — | — | Requires real Windows/multi-monitor manual verification. |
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

## M6 find/fix inbox

Empty. M6 starts only after M1–M5 are complete.
