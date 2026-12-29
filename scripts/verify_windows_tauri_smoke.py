#!/usr/bin/env python3
"""Real Windows Tauri v2 + WebView2 CDP smoke verification against an installed BDF Studio binary."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx


def _kill_process_tree(proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _wait_cdp_ready(cdp_port: int, proc: subprocess.Popen[str], timeout: float) -> str:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{cdp_port}/json/list"
    last_error = ""
    while time.time() < deadline:
        rc = proc.poll()
        if rc is not None:
            raise RuntimeError(f"Installed BDF Studio process exited prematurely with code {rc}")
        try:
            resp = httpx.get(url, timeout=3.0)
            if resp.status_code == 200:
                targets = resp.json()
                for target in targets:
                    if target.get("type") == "page":
                        page_url = str(target.get("url") or "")
                        if page_url.startswith("http://127.0.0.1:") and "shell=tauri" in page_url:
                            return page_url
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        time.sleep(0.35)
    raise TimeoutError(f"Timed out waiting {timeout:.0f}s for WebView2 CDP target at {url} ({last_error})")


def _wait_maximized(page, expected: bool, err_msg: str, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        last_state = page.evaluate(
            "async () => await window.__TAURI_INTERNALS__.invoke('desktop_window_state')"
        )
        if last_state.get("maximized") is expected:
            return
        time.sleep(0.1)
    raise AssertionError(f"{err_msg}; state={last_state}")


def _dump_diagnostics(data_dir: Path, console_errors: list[str], page_errors: list[str]) -> None:
    log_path = data_dir / "data" / "logs" / "desktop_sidecar.log"
    if log_path.is_file():
        print(f"--- Sidecar log ({log_path}) ---", file=sys.stderr)
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines[-80:]:
            print(line, file=sys.stderr)
    else:
        print(f"Sidecar log not found at {log_path}", file=sys.stderr)
    if console_errors:
        print("--- Captured console errors ---", file=sys.stderr)
        for err in console_errors:
            print(err, file=sys.stderr)
    if page_errors:
        print("--- Captured page errors ---", file=sys.stderr)
        for err in page_errors:
            print(err, file=sys.stderr)


def run_smoke(
    exe: Path,
    data_dir: Path,
    cdp_port: int,
    timeout: float,
    screenshot_dir: Path | None = None,
) -> None:
    from playwright.sync_api import sync_playwright

    if not exe.is_file():
        raise FileNotFoundError(f"Executable not found: {exe}")

    data_dir.mkdir(parents=True, exist_ok=True)
    app_data_dir = data_dir / "data"
    wv2_dir = data_dir / "wv2"
    app_data_dir.mkdir(parents=True, exist_ok=True)
    wv2_dir.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    env["BDF_STUDIO_WEBVIEW2_CDP_PORT"] = str(cdp_port)
    env["BDF_STUDIO_WEBVIEW2_DATA_DIR"] = str(wv2_dir)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(wv2_dir)
    env["BDF_STUDIO_DATA_DIR"] = str(app_data_dir)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.Popen(
        [str(exe)],
        cwd=exe.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )

    console_errors: list[str] = []
    page_errors: list[str] = []
    browser = None
    try:
        target_url = _wait_cdp_ready(cdp_port, proc, timeout)
        print(f"Connected to real Tauri WebView2 target: {target_url}")

        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            page = None
            for ctx in browser.contexts:
                for candidate in ctx.pages:
                    if "shell=tauri" in candidate.url:
                        page = candidate
                        break
                if page is not None:
                    break
            if page is None:
                raise RuntimeError("Could not locate main Tauri workstation page in CDP contexts")

            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.wait_for_selector(".transport-bar .desktop-window-controls", timeout=25000)

            welcome_close = page.locator(".first-run-welcome-close")
            if welcome_close.count() > 0 and welcome_close.first.is_visible():
                welcome_close.first.click()
                page.wait_for_selector(".first-run-welcome", state="detached", timeout=5000)

            # 1. Clean titlebar brand without long project-name dash & native cursor (default, NOT move)
            title_text = page.locator(".desktop-window-brand .desktop-window-title").first.inner_text().strip()
            assert title_text == "BDF Studio", f"Expected clean 'BDF Studio' titlebar brand, got {title_text!r}"

            chrome_styles = page.evaluate(
                """() => {
                  const brand = document.querySelector('.desktop-window-brand')
                  const fill = document.querySelector('.desktop-window-drag-fill')
                  const bar = document.querySelector('header.transport-bar')
                  const title = document.querySelector('.desktop-window-brand .desktop-window-title')
                  const svg = document.querySelector('.desktop-window-brand svg')
                  return {
                    brandCursor: brand ? getComputedStyle(brand).cursor : null,
                    fillCursor: fill ? getComputedStyle(fill).cursor : null,
                    barCursor: bar ? getComputedStyle(bar).cursor : null,
                    barHasDragRegion: Boolean(bar?.hasAttribute('data-tauri-drag-region')),
                    titlePointerEvents: title ? getComputedStyle(title).pointerEvents : null,
                    svgPointerEvents: svg ? getComputedStyle(svg).pointerEvents : null,
                  }
                }"""
            )
            assert chrome_styles["brandCursor"] == "default", (
                f"Expected native cursor 'default' on titlebar brand, got {chrome_styles['brandCursor']!r}"
            )
            assert chrome_styles["fillCursor"] == "default", (
                f"Expected native cursor 'default' on drag fill, got {chrome_styles['fillCursor']!r}"
            )
            assert chrome_styles["barCursor"] == "default", (
                f"Expected native cursor 'default' on transport bar, got {chrome_styles['barCursor']!r}"
            )
            assert chrome_styles["barHasDragRegion"] is True, (
                "Expected <header.transport-bar> to expose data-tauri-drag-region"
            )
            assert chrome_styles["titlePointerEvents"] == "none" and chrome_styles["svgPointerEvents"] == "none", (
                f"Expected brand children pointerEvents=='none' for dragging, got {chrome_styles}"
            )

            # 2. Sidecar log & live /api/system/diagnostics must contain ZERO Win32 \\?\ verbatim paths
            sidecar_log = data_dir / "data" / "logs" / "desktop_sidecar.log"
            assert sidecar_log.is_file(), f"Missing sidecar log at {sidecar_log}"
            sidecar_lines = [
                line for line in sidecar_log.read_text(encoding="utf-8", errors="replace").splitlines()
                if "Starting sidecar python=" in line
            ]
            assert sidecar_lines, "Expected 'Starting sidecar python=' line in desktop_sidecar.log"
            assert not any("\\\\?\\" in line for line in sidecar_lines), (
                f"Win32 verbatim prefix \\\\?\\ leaked into sidecar launch paths: {sidecar_lines}"
            )
            diag_payload = page.evaluate(
                """async () => {
                  const token = window.sessionStorage?.getItem('bdf_studio_api_token') || ''
                  const headers = token ? { 'X-BDF-Studio-Token': token } : {}
                  const resp = await fetch('/api/system/diagnostics', { headers })
                  if (!resp.ok) return { error: resp.status }
                  return await resp.json()
                }"""
            )
            assert diag_payload and not diag_payload.get("error"), f"Diagnostics API failed: {diag_payload}"
            py_exe_reported = str((diag_payload.get("platform") or {}).get("python_executable") or "")
            ff_exe_reported = str((diag_payload.get("ffmpeg") or {}).get("ffmpeg_path") or "")
            assert py_exe_reported and not py_exe_reported.startswith("\\\\?\\"), (
                f"Reported python_executable still has verbatim prefix: {py_exe_reported!r}"
            )
            assert not ff_exe_reported.startswith("\\\\?\\"), (
                f"Reported ffmpeg_path still has verbatim prefix: {ff_exe_reported!r}"
            )

            # 3. Real Tauri v2 Remote ACL allows desktop_window_state over http://127.0.0.1
            win_state = page.evaluate(
                "async () => await window.__TAURI_INTERNALS__.invoke('desktop_window_state')"
            )
            assert win_state and win_state.get("ok") is True and win_state.get("frameless") is True, (
                f"Unexpected desktop_window_state: {win_state}"
            )

            # 4. Double-clicking brand region AND exposed middle/right top-bar blank area maximizes & restores
            max_btn = page.locator(".transport-bar .desktop-window-control-maximize")
            page.locator(".desktop-window-brand").first.dblclick()
            _wait_maximized(page, True, "Double-clicking .desktop-window-brand did not maximize via drag.js")
            max_btn.click()
            _wait_maximized(page, False, "Restore button did not unmaximize after brand double-click")

            blank_point = page.evaluate(
                """() => {
                  const bar = document.querySelector('header.transport-bar')
                  if (!bar) return null
                  const rect = bar.getBoundingClientRect()
                  const sampleYs = [
                    Math.round(rect.top + rect.height / 2),
                    Math.round(rect.top + 4),
                    Math.round(rect.top + rect.height - 4),
                  ]
                  const ranges = [
                    [Math.floor(rect.left + rect.width * 0.55), Math.floor(rect.right - 120)],
                    [Math.floor(rect.left + rect.width * 0.30), Math.floor(rect.right - 120)],
                  ]
                  for (const [minX, maxX] of ranges) {
                    for (const y of sampleYs) {
                      for (let x = minX; x <= maxX; x += 6) {
                        const el = document.elementFromPoint(x, y)
                        if (!el || !el.hasAttribute('data-tauri-drag-region')) continue
                        if (el.closest('button, input, select, textarea, a, .daw-select-wrap, .transport-meter-wrap, .desktop-window-controls, .desktop-window-brand')) continue
                        return { x, y, tag: el.tagName, cls: el.className }
                      }
                    }
                  }
                  return null
                }"""
            )
            assert blank_point is not None, "Expected an exposed blank drag point in middle/right of .transport-bar"
            page.mouse.dblclick(float(blank_point["x"]), float(blank_point["y"]))
            _wait_maximized(
                page,
                True,
                f"Double-clicking middle/right blank transport point {blank_point} did not maximize window",
            )
            page.mouse.dblclick(float(blank_point["x"]), float(blank_point["y"]))
            _wait_maximized(
                page,
                False,
                "Second double-click on middle/right blank transport point did not restore window",
            )

            # 5. Real Maximize / Restore buttons work
            max_btn.click()
            _wait_maximized(page, True, "Maximize button did not maximize window")
            max_btn.click()
            _wait_maximized(page, False, "Restore button did not restore window")

            # 6. Real WebView2 zoom via Ctrl+Shift++ actually changes viewport metrics, then Ctrl+0 resets
            page.evaluate(
                "() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur(); document.body.focus(); }"
            )
            initial_width = float(page.evaluate("() => window.innerWidth"))
            page.keyboard.press("Control+Shift+Equal")
            page.wait_for_selector(".ui-zoom-toast", timeout=4000)
            zoom_deadline = time.time() + 5.0
            zoomed_width = initial_width
            while time.time() < zoom_deadline:
                zoomed_width = float(page.evaluate("() => window.innerWidth"))
                if zoomed_width < initial_width - 20:
                    break
                time.sleep(0.1)
            assert zoomed_width < initial_width - 20, (
                f"WebView2 zoom did not resize viewport (initial={initial_width}, zoomed={zoomed_width})"
            )

            page.keyboard.press("Control+0")
            reset_deadline = time.time() + 5.0
            reset_width = zoomed_width
            while time.time() < reset_deadline:
                reset_width = float(page.evaluate("() => window.innerWidth"))
                if abs(reset_width - initial_width) <= 4:
                    break
                time.sleep(0.1)
            assert abs(reset_width - initial_width) <= 4, (
                f"Ctrl+0 did not reset zoom cleanly (initial={initial_width}, reset={reset_width})"
            )

            # 6b. Real Windows beginner drawing, autosave sync, clip double-click & Play/Pause smoke
            page.wait_for_selector(".piano-roll-canvas", timeout=15000)
            piano_box = page.locator(".piano-roll-canvas").bounding_box()
            assert piano_box is not None, "Expected visible .piano-roll-canvas"
            assert piano_box["height"] >= 135, f"Expected usable piano roll canvas height, got {piano_box}"
            dy1 = max(36.0, min(58.0, float(piano_box["height"]) - 74.0))
            dy2 = max(36.0, min(86.0, float(piano_box["height"]) - 62.0))
            page.keyboard.press("b")
            page.wait_for_timeout(80)
            for dx, dy in ((176, dy1), (290, dy2)):
                sx = piano_box["x"] + dx
                sy = piano_box["y"] + dy
                page.mouse.move(sx, sy)
                page.mouse.down()
                page.mouse.move(sx + 28, sy, steps=3)
                page.mouse.up()
                page.wait_for_timeout(80)
                if page.locator(".lyric-editor").count() > 0:
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(60)

            def _fetch_projects() -> list[dict]:
                return page.evaluate(
                    """async () => {
                      const token = window.sessionStorage?.getItem('bdf_studio_api_token') || ''
                      const headers = token ? { 'X-BDF-Studio-Token': token } : {}
                      const listResp = await fetch('/api/projects', { headers })
                      if (!listResp.ok) return []
                      const summaries = await listResp.json()
                      const out = []
                      for (const item of summaries) {
                        const r = await fetch(`/api/projects/${item.id}`, { headers })
                        if (r.ok) out.push(await r.json())
                      }
                      return out
                    }"""
                )

            draw_deadline = time.time() + 10.0
            synced_track = None
            while time.time() < draw_deadline:
                projs = _fetch_projects()
                if projs and projs[0].get("tracks"):
                    candidate_track = projs[0]["tracks"][0]
                    if (
                        len(candidate_track.get("notes") or []) >= 2
                        and len(candidate_track.get("vocal_clips") or []) >= 1
                        and all(n.get("clip_id") for n in candidate_track["notes"])
                        and all((n.get("lyric") or "").strip() for n in candidate_track["notes"])
                    ):
                        synced_track = candidate_track
                        break
                time.sleep(0.2)
            assert synced_track is not None, (
                f"Drawn notes did not autosave with vocal_clips/clip_id/default lyrics: {_fetch_projects()}"
            )

            arr_box = page.locator(".arrangement-view canvas").bounding_box()
            assert arr_box is not None, "Expected visible .arrangement-view canvas"
            page.mouse.dblclick(arr_box["x"] + 210.0, arr_box["y"] + 45.0)
            page.wait_for_timeout(400)
            assert page.locator(".conflict-banner").count() == 0, "Unexpected conflict banner after Arrangement double-click"
            after_arr = _fetch_projects()
            assert len(after_arr[0]["tracks"][0].get("notes") or []) >= 2, (
                "Notes disappeared after ArrangementView double-click"
            )
            page.keyboard.press("Space")
            page.wait_for_timeout(250)
            page.keyboard.press("Space")
            page.wait_for_timeout(150)

            # 7. Switch to zh-CN, capture main window screenshot, open Setup drawer & verify universal DOM overflow
            lang_btn = page.locator(".lang-toggle").first
            if lang_btn.get_attribute("data-locale") != "zh-CN":
                lang_btn.click()
                page.wait_for_selector('.lang-toggle[data-locale="zh-CN"]', timeout=5000)
            if screenshot_dir is not None:
                screenshot_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(screenshot_dir / "win_main_zh.png"))

            nudge_btn = page.locator(".bdf-setup-nudge button.is-primary")
            nudge_btn.wait_for(state="visible", timeout=10000)
            nudge_btn.click()
            page.locator(".sys-install-card").wait_for(state="visible", timeout=6000)
            page.locator('.sys-diag-panel [data-catalog-install-id]').first.wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(300)

            overflow_issues = page.evaluate(
                """() => {
                  const bad = []
                  const targets = document.querySelectorAll(
                    '.transport-bar button, .sys-diag-panel button, .sys-diag-panel .sys-diag-status-chip, .sys-diag-panel .sys-diag-pill, .sys-diag-panel .sys-catalog-meta-pill'
                  )
                  for (const el of targets) {
                    const style = getComputedStyle(el)
                    if (style.display === 'none' || style.visibility === 'hidden') continue
                    const rect = el.getBoundingClientRect()
                    if (rect.width < 2 || rect.height < 2) continue
                    if (el.scrollWidth > el.clientWidth + 2 || el.scrollHeight > el.clientHeight + 2) {
                      bad.push({
                        tag: el.tagName,
                        cls: el.className,
                        text: (el.textContent || '').trim().slice(0, 60),
                        scrollWidth: el.scrollWidth,
                        clientWidth: el.clientWidth,
                        scrollHeight: el.scrollHeight,
                        clientHeight: el.clientHeight,
                      })
                    }
                  }
                  return bad
                }"""
            )
            assert not overflow_issues, f"UI button/chip text overflow detected in zh-CN: {overflow_issues}"

            topbar_invariants = page.evaluate(
                """() => {
                  const isVisible = el => {
                    const st = getComputedStyle(el)
                    if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false
                    const r = el.getBoundingClientRect()
                    return r.width >= 2 && r.height >= 2
                  }
                  const emptyButtons = []
                  for (const btn of document.querySelectorAll('header.transport-bar button')) {
                    if (!isVisible(btn)) continue
                    if (btn.classList.contains('save-state')) {
                      const dot = btn.querySelector('.save-dot')
                      if (dot && isVisible(dot)) continue
                    }
                    const text = (btn.innerText || btn.textContent || '').trim()
                    const visibleSvg = Array.from(btn.querySelectorAll('svg')).some(svg => {
                      const st = getComputedStyle(svg)
                      if (st.display === 'none' || st.visibility === 'hidden') return false
                      const r = svg.getBoundingClientRect()
                      return r.width >= 6 && r.height >= 6
                    })
                    if (!text && !visibleSvg) {
                      emptyButtons.push({ cls: btn.className, aria: btn.getAttribute('aria-label') || '' })
                    }
                  }
                  const controls = Array.from(
                    document.querySelectorAll(
                      'header.transport-bar button, header.transport-bar input, header.transport-bar .position-readout, header.transport-bar .desktop-window-brand'
                    )
                  ).filter(isVisible)
                  const overlaps = []
                  for (let i = 0; i < controls.length; i += 1) {
                    const a = controls[i]
                    const ra = a.getBoundingClientRect()
                    for (let j = i + 1; j < controls.length; j += 1) {
                      const b = controls[j]
                      if (a.contains(b) || b.contains(a)) continue
                      const rb = b.getBoundingClientRect()
                      if (ra.left < rb.right - 1 && ra.right > rb.left + 1 && ra.top < rb.bottom - 1 && ra.bottom > rb.top + 1) {
                        overlaps.push({
                          a: a.className || a.tagName,
                          aRect: [Math.round(ra.left), Math.round(ra.right)],
                          b: b.className || b.tagName,
                          bRect: [Math.round(rb.left), Math.round(rb.right)],
                        })
                      }
                    }
                  }
                  return { emptyButtons, overlaps }
                }"""
            )
            assert not topbar_invariants["emptyButtons"], (
                f"Empty visible top-bar button(s) detected: {topbar_invariants['emptyButtons']}"
            )
            assert not topbar_invariants["overlaps"], (
                f"Overlapping top-bar control(s) detected: {topbar_invariants['overlaps']}"
            )

            if screenshot_dir is not None:
                page.screenshot(path=str(screenshot_dir / "win_setup_drawer_zh.png"))
                page.evaluate(
                    """() => {
                      const catalogBtn = document.querySelector('.sys-diag-panel [data-catalog-install-id]')
                      if (catalogBtn) catalogBtn.scrollIntoView({ block: 'center' })
                    }"""
                )
                page.wait_for_timeout(200)
                page.screenshot(path=str(screenshot_dir / "win_setup_catalog_zh.png"))

            # 8. Copyability invariant: user-select: text and Ctrl+C NOT hijacked by PianoRoll while text selected
            # Pick the disclosure by its command blocks: the summary text is translated in zh-CN.
            setup_commands = page.locator(".sys-diag-panel .sys-diag-details").filter(
                has=page.locator(".sys-diag-cmd-code")
            )
            details_summary = setup_commands.locator(".bdf-disclosure-summary")
            details_summary.scroll_into_view_if_needed()
            details_summary.click()
            page.locator(".sys-diag-panel .sys-diag-cmd-code").first.wait_for(state="visible", timeout=5000)

            copy_check = page.evaluate(
                """() => {
                  const codeEl = document.querySelector('.sys-diag-panel .sys-diag-cmd-code')
                  const logBtn = document.querySelector('.sys-diag-panel .sys-diag-sub')
                  const codeSelect = codeEl ? getComputedStyle(codeEl).userSelect : null
                  const subSelect = logBtn ? getComputedStyle(logBtn).userSelect : null
                  window.__bdfCopyDefaultPrevented = null
                  window.addEventListener('copy', event => {
                    window.__bdfCopyDefaultPrevented = event.defaultPrevented
                  }, { once: true })
                  const sel = window.getSelection()
                  sel.removeAllRanges()
                  const range = document.createRange()
                  range.selectNodeContents(codeEl)
                  sel.addRange(range)
                  return {
                    codeSelect,
                    subSelect,
                    selected: sel.toString().trim(),
                  }
                }"""
            )
            assert copy_check["codeSelect"] == "text", f"Expected cmd code userSelect=='text', got {copy_check}"
            assert copy_check["selected"], "Failed to highlight command text in Setup drawer"
            page.keyboard.press("Control+c")
            page.wait_for_timeout(150)
            after_copy = page.evaluate(
                """() => ({
                  selected: window.getSelection()?.toString().trim() || '',
                  defaultPrevented: window.__bdfCopyDefaultPrevented,
                })"""
            )
            assert after_copy["selected"], "Selection disappeared on Ctrl+C"
            assert after_copy["defaultPrevented"] is False, (
                f"Expected Ctrl+C copy event NOT to be defaultPrevented by DAW shortcut handler, got {after_copy}"
            )

            # 9. Zero JS pageerror, zero Tauri IPC / ACL denial, and zero unexpected console errors
            assert not page_errors, f"Uncaught JS pageerror(s) detected in WebView2: {page_errors}"
            bad_ipc = [
                err
                for err in console_errors
                if "[BDF Studio Tauri IPC]" in err or "not allowed" in err.lower()
            ]
            assert not bad_ipc, f"Tauri IPC / ACL errors detected: {bad_ipc}"
            unexpected_console = [
                err
                for err in console_errors
                if "/api/events" not in err and "favicon" not in err.lower()
            ]
            assert not unexpected_console, f"Unexpected browser console error(s): {unexpected_console}"

            # 10. Real Close (X) button exits app cleanly without force kill
            page.locator(".transport-bar .desktop-window-control-close").click()
            exit_code = proc.wait(timeout=15)
            assert exit_code == 0, f"Expected clean exit code 0 on close button click, got {exit_code}"
            print("Real Windows Tauri v2 + WebView2 smoke test passed all assertions.")
    except Exception:
        _dump_diagnostics(data_dir, console_errors, page_errors)
        raise
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        _kill_process_tree(proc)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, help="Path to installed bdf-studio.exe")
    parser.add_argument("--data-dir", required=True, help="Temporary data directory for smoke run")
    parser.add_argument("--cdp-port", type=int, default=9222, help="WebView2 CDP port")
    parser.add_argument("--timeout", type=float, default=90.0, help="Startup wait timeout in seconds")
    parser.add_argument("--screenshot-dir", default="", help="Optional directory to save real Windows zh-CN screenshots")
    args = parser.parse_args()
    shot_dir = Path(args.screenshot_dir) if args.screenshot_dir else None
    run_smoke(Path(args.exe), Path(args.data_dir), args.cdp_port, args.timeout, shot_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
