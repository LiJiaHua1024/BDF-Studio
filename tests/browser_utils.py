"""Shared browser executable discovery for Playwright end-to-end tests."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from bdf_studio.core.service_discovery import loopback_request_headers


def default_chromium_launch_args(*extra: str) -> list[str]:
    """Return headless-safe Chromium launch arguments with audio muted."""
    args = ["--no-sandbox", "--mute-audio"]
    for item in extra:
        if item and item not in args:
            args.append(item)
    return args


def loopback_auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return loopback auth headers with X-BDF-Studio-Token when configured (without clobbering Content-Type)."""
    headers: dict[str, str] = {}
    token = (loopback_request_headers().get("X-BDF-Studio-Token") or "").strip()
    if token:
        headers["X-BDF-Studio-Token"] = token
    if extra:
        headers.update(extra)
    return headers


def default_browser_executable() -> str:
    """Return an installed Chrome/Edge executable path, or a non-existent sentinel."""
    names = ("chrome", "google-chrome", "google-chrome-stable", "chromium", "msedge") if os.name != "nt" else ("chrome.exe", "msedge.exe")
    for name in names:
        found = shutil.which(name)
        if found:
            return found

    candidates: list[Path] = []
    if os.name == "nt":
        roots = (
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        )
        for root in filter(None, roots):
            base = Path(root)
            candidates.extend((
                base / "Google" / "Chrome" / "Application" / "chrome.exe",
                base / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ))
    elif sys.platform == "darwin":
        candidates.extend((
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ))
    else:
        candidates.extend((
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path.home() / ".local" / "bin" / "google-chrome-stable",
            Path.home() / ".local" / "bin" / "google-chrome",
        ))

    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(candidates[-1]) if candidates else "browser-not-found"


def wait_for_clip_error(page, text: str, timeout_ms: int = 5000):
    page.wait_for_function(
        """expected => ((document.querySelector('.clip-tool-error')?.textContent || document.querySelector('.audio-tool-toast')?.textContent || '').includes(expected))""",
        arg=text,
        timeout=timeout_ms,
    )


def undo_depth(page) -> int:
    value = page.locator('[data-testid="undo-button"]').first.get_attribute("data-undo-depth")
    return int(value or 0)


def wait_for_undo_ready(page, minimum_depth: int = 1, timeout_ms: int = 5000):
    """Wait until the async edit transaction has rendered into the real undo control."""
    page.wait_for_function(
        """minimum => {
          const button = document.querySelector('[data-testid="undo-button"]')
          return Boolean(button && !button.disabled && Number(button.dataset.undoDepth || 0) >= minimum)
        }""",
        arg=minimum_depth,
        timeout=timeout_ms,
    )
    page.wait_for_timeout(100)


def open_studio_tab(page, tab: str, timeout_ms: int = 5000):
    """Open a Studio Inspector tab through the visible V2 dock/nav user path."""
    labels = {
        "voice": ("Voice & Render", "人声与渲染"),
        "ai": ("AI Tools", "AI 工具"),
        "library": ("Sample & Media Library", "样本与媒体库"),
    }
    nav_names = {
        "voice": "Voice",
        "lyrics": "Lyrics",
        "ai": "AI",
        "library": "Library",
        "jobs": "Jobs",
        "export": "Export",
        "system": "Setup",
    }
    drawer = page.locator(".studio-drawer")
    if drawer.count() == 0:
        candidates = labels.get(tab, ("Toggle Studio Drawer",))
        for label in candidates:
            trigger = page.get_by_label(label, exact=True).first
            if trigger.count():
                trigger.click(timeout=timeout_ms)
                break
        else:
            page.get_by_label(candidates[0], exact=True).first.click(timeout=timeout_ms)
    if drawer.count() == 0 or drawer.locator("nav button.active").inner_text(timeout=timeout_ms) != nav_names[tab]:
        drawer.locator("nav button", has_text=nav_names[tab]).first.click(timeout=timeout_ms)
    return drawer


def open_midi_clip_actions(page, timeout_ms: int = 3000):
    """Open the V2 MIDI clip actions popover when it is currently closed."""
    trigger = page.get_by_label("MIDI clip actions", exact=True)
    if trigger.count() == 0:
        raise AssertionError("MIDI clip actions trigger is not available")
    if trigger.get_attribute("aria-expanded") != "true":
        trigger.click(timeout=timeout_ms)
        page.wait_for_selector(".v2-editor-actions-popover", timeout=timeout_ms)
    return page.locator(".v2-editor-actions-popover")


def open_clip_editor_actions(page, timeout_ms: int = 3000):
    """Open the V2 vocal clip-editor actions popover when it is currently closed."""
    trigger = page.get_by_label("Clip editor actions", exact=True)
    if trigger.count() == 0:
        raise AssertionError("Clip editor actions trigger is not available")
    if trigger.get_attribute("aria-expanded") != "true":
        trigger.click(timeout=timeout_ms)
        page.wait_for_selector(".v2-editor-actions-popover", timeout=timeout_ms)
    return page.locator(".v2-editor-actions-popover")


def click_tempo_signature_toggle(page, timeout_ms: int = 3000):
    """Toggle the global tempo and signature lanes through the pills above the track rail."""
    pills = page.locator(".global-lane-pill")
    pills.nth(0).click(timeout=timeout_ms)
    pills.nth(1).click(timeout=timeout_ms)


def show_global_lanes(page):
    """The tempo, signature and chord lanes start collapsed; open them unless the test has toggled them since."""
    page.add_init_script(
        "for (const key of ['bdf_studio_tempo_lane', 'bdf_studio_signature_lane', 'bdf_studio_chord_lane'])"
        " if (localStorage.getItem(key) === null) localStorage.setItem(key, 'on')"
    )


def dismiss_first_run_welcome(page):
    """Mark the first-run dialog as already seen; it is modal and covers the workspace."""
    page.add_init_script("localStorage.setItem('bdf_studio_first_run_template_welcome_dismissed', '1')")
