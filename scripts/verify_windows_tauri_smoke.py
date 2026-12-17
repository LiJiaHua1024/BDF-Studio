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


def run_smoke(exe: Path, data_dir: Path, cdp_port: int, timeout: float) -> None:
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
    env.pop("OPENACE_CI_SYNTH_FIXTURE", None)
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

            # 1. Clean titlebar brand without long project-name dash
            title_text = page.locator(".desktop-window-brand .desktop-window-title").first.inner_text().strip()
            assert title_text == "BDF Studio", f"Expected clean 'BDF Studio' titlebar brand, got {title_text!r}"

            # 2. Brand child elements must pass pointer events through to drag region
            pointer_events = page.evaluate(
                """() => {
                  const title = document.querySelector('.desktop-window-brand .desktop-window-title')
                  const svg = document.querySelector('.desktop-window-brand svg')
                  return {
                    title: title ? getComputedStyle(title).pointerEvents : null,
                    svg: svg ? getComputedStyle(svg).pointerEvents : null,
                  }
                }"""
            )
            assert pointer_events == {"title": "none", "svg": "none"}, (
                f"Expected brand children pointerEvents=='none' for dragging, got {pointer_events}"
            )

            # 3. Real Tauri v2 Remote ACL allows desktop_window_state over http://127.0.0.1
            win_state = page.evaluate(
                "async () => await window.__TAURI_INTERNALS__.invoke('desktop_window_state')"
            )
            assert win_state and win_state.get("ok") is True and win_state.get("frameless") is True, (
                f"Unexpected desktop_window_state: {win_state}"
            )

            # 4. Real Tauri drag.js double-click on brand region maximizes window, then button restores it
            max_btn = page.locator(".transport-bar .desktop-window-control-maximize")
            page.locator(".desktop-window-brand").first.dblclick()
            _wait_maximized(page, True, "Double-clicking .desktop-window-brand did not maximize via drag.js")
            max_btn.click()
            _wait_maximized(page, False, "Restore button did not unmaximize after brand double-click")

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

            # 6. Real 'Install AI Vocal' nudge opens inline Setup card instead of vanishing silently
            nudge_btn = page.locator(".oa-setup-nudge button.is-primary")
            nudge_btn.wait_for(state="visible", timeout=10000)
            nudge_btn.click()
            page.locator(".sys-install-card").wait_for(state="visible", timeout=6000)

            # 7. Zero Tauri IPC / ACL denial console errors
            bad_ipc = [
                err
                for err in console_errors
                if "[BDF Studio Tauri IPC]" in err or "not allowed" in err.lower()
            ]
            assert not bad_ipc, f"Tauri IPC / ACL errors detected: {bad_ipc}"

            # 8. Real Close (X) button exits app cleanly without force kill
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
    args = parser.parse_args()
    run_smoke(Path(args.exe), Path(args.data_dir), args.cdp_port, args.timeout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
