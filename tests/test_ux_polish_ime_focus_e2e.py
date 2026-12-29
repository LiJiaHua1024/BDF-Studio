from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import (
    default_browser_executable,
    loopback_auth_headers,
    open_studio_tab,
    show_global_lanes,
)

ROOT = Path(__file__).resolve().parent.parent


def unused_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(base: str) -> None:
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def _write_minimal_diffsinger_ready_bank(data_dir: Path) -> None:
    vb = data_dir / "diffsinger" / "voicebanks" / "UXTestBank"
    voc = vb / "vocoder"
    voc.mkdir(parents=True, exist_ok=True)
    (vb / "character.yaml").write_text(yaml.safe_dump({"name": "UX Test Bank"}), encoding="utf-8")
    (vb / "phonemes.json").write_text(json.dumps({"SP": 0, "AP": 1, "zh/a": 2}), encoding="utf-8")
    (vb / "languages.json").write_text(json.dumps({"zh": 1}), encoding="utf-8")
    (vb / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({"symbols": [{"symbol": "zh/a", "type": "vowel"}], "entries": [{"grapheme": "a", "phonemes": ["zh/a"]}]}),
        encoding="utf-8",
    )
    (vb / "acoustic.onnx").write_bytes(b"FAKE_ONNX")
    (voc / "model.onnx").write_bytes(b"FAKE_VOC")
    (voc / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "UXTestVocoder",
            "model": "model.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )
    (vb / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "vocoder": "vocoder",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 128,
            "mel_base": "e",
        }),
        encoding="utf-8",
    )


def _serious_errors(errors: list[str]) -> list[str]:
    return [
        err
        for err in errors
        if "/api/events" not in err and "favicon" not in err
    ]


def _poll_project(base: str, project_id: str, predicate, *, timeout: float = 4.0) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = httpx.get(f"{base}/api/projects/{project_id}", timeout=3, headers=loopback_auth_headers()).json()
        if predicate(last):
            return last
        time.sleep(0.1)
    return last


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_ux_ime_modal_focus_and_layered_dismissal_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project = Project(title="UX Polish QA", ppq=480)
    project.add_track(Track(name="Lead Vocal", type=TrackType.VOCAL, language="zh"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                show_global_lanes(page)
                console_errors: list[str] = []
                page_errors: list[str] = []
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))

                page.goto(f"{base}/?qa=ux-polish", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=5000)

                # Create vocal clip on track 1 and open PianoRoll + inline note + .lyric-editor
                arr = page.locator(".arrangement-view canvas").bounding_box()
                assert arr
                page.mouse.dblclick(arr["x"] + 300, arr["y"] + 41)
                piano_canvas = page.locator(".piano-roll-canvas")
                piano_canvas.wait_for(state="visible", timeout=5000)
                piano = piano_canvas.bounding_box()
                assert piano

                page.mouse.move(piano["x"] + 330, piano["y"] + 128)
                page.mouse.down()
                page.mouse.up()
                page.mouse.down()
                page.mouse.up()
                lyric_input = page.locator(".lyric-editor")
                lyric_input.wait_for(state="visible", timeout=5000)

                # 1. IME composition guard on Enter and Escape (isComposing / keyCode 229)
                lyric_input.fill("晚")
                lyric_input.evaluate(
                    """el => {
                      const fire = (key) => el.dispatchEvent(new KeyboardEvent('keydown', {
                        key,
                        keyCode: 229,
                        which: 229,
                        isComposing: true,
                        bubbles: true,
                        cancelable: true,
                      }))
                      fire('Enter')
                      fire('Escape')
                    }"""
                )
                page.wait_for_timeout(120)
                assert lyric_input.count() == 1, "IME Enter/Escape must not close inline .lyric-editor"

                # Normal Enter commits lyric cleanly
                lyric_input.press("Enter")
                lyric_input.wait_for(state="detached", timeout=3000)
                saved = _poll_project(
                    base,
                    project.id,
                    lambda d: len(d["tracks"][0]["notes"]) == 1 and d["tracks"][0]["notes"][0]["lyric"] == "晚",
                )
                assert len(saved["tracks"][0]["notes"]) == 1
                assert saved["tracks"][0]["notes"][0]["lyric"] == "晚"
                initial_pitch = saved["tracks"][0]["notes"][0]["pitch"]

                # Ensure brush tool is inactive before opening modal
                brush_btn = page.locator('.tool-group button[title*="Note Brush"]')
                assert "active" not in (brush_btn.get_attribute("class") or "")

                # 2. Modal focus isolation: open ShortcutHelp [role="dialog"], move focus to dialog tab button
                page.locator('[data-testid="shortcut-help-button"]').click()
                modal = page.locator('.shortcut-help-modal[role="dialog"]')
                modal.wait_for(state="visible", timeout=3000)
                modal.locator('[role="tab"]').first.focus()
                page.keyboard.press("Delete")
                page.keyboard.press("ArrowUp")
                page.keyboard.press("b")
                page.wait_for_timeout(200)
                after_modal_keys = httpx.get(f"{base}/api/projects/{project.id}", timeout=3, headers=loopback_auth_headers()).json()
                assert len(after_modal_keys["tracks"][0]["notes"]) == 1, "Delete inside dialog must not delete selected note"
                assert after_modal_keys["tracks"][0]["notes"][0]["pitch"] == initial_pitch, "ArrowUp inside dialog must not transpose selected note"
                assert "active" not in (brush_btn.get_attribute("class") or ""), "Shortcut key inside dialog must not switch piano roll tool"

                # Escape closes modal without closing PianoRoll underneath
                page.keyboard.press("Escape")
                modal.wait_for(state="detached", timeout=3000)
                assert piano_canvas.count() == 1

                # 3. Layered dismissal for .batch-lyric-editor (click-outside & Escape)
                page.locator('button[title*="Lyrics"]').click()
                batch_editor = page.locator(".batch-lyric-editor")
                batch_editor.wait_for(state="visible", timeout=3000)
                # Click outside onto timeline/piano key gutter
                page.mouse.click(piano["x"] + 20, piano["y"] + 20)
                batch_editor.wait_for(state="detached", timeout=3000)

                page.locator('button[title*="Lyrics"]').click()
                batch_editor.wait_for(state="visible", timeout=3000)
                page.keyboard.press("Escape")
                batch_editor.wait_for(state="detached", timeout=3000)
                assert piano_canvas.count() == 1, "Escape on .batch-lyric-editor must not dismiss clip editor"

                # 4. Layered dismissal for .chord-editor-panel (click-outside & Escape)
                chord_canvas = page.locator(".chord-lane canvas")
                chord_box = chord_canvas.bounding_box()
                assert chord_box
                page.mouse.dblclick(chord_box["x"] + 372, chord_box["y"] + 22)
                chord_panel = page.locator(".chord-editor-panel")
                chord_panel.wait_for(state="visible", timeout=3000)

                page.mouse.click(piano["x"] + 20, piano["y"] + 20)
                chord_panel.wait_for(state="detached", timeout=3000)

                page.mouse.click(chord_box["x"] + 372, chord_box["y"] + 22)
                chord_panel.wait_for(state="visible", timeout=3000)
                page.keyboard.press("Escape")
                chord_panel.wait_for(state="detached", timeout=3000)
                assert piano_canvas.count() == 1, "Escape on .chord-editor-panel must preserve open clip editor"

                # 5. zh-CN locale sanity check
                page.goto(f"{base}/?qa=ux-zh&lang=zh-CN", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=5000)
                assert page_errors == [], page_errors
                assert _serious_errors(console_errors) == [], _serious_errors(console_errors)
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cpu_diffsinger_ready_suppresses_setup_nudge_and_shows_catalog_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    chrome = Path(os.environ.get("BDF_STUDIO_CHROME") or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    _write_minimal_diffsinger_ready_bank(data)
    project = Project(title="DiffSinger CPU Ready QA", ppq=480)
    project.add_track(Track(name="Lead Vocal", type=TrackType.VOCAL, language="zh"))
    store = ProjectStore(data / "projects")
    store.save(project)

    port = unused_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        wait_health(base)
        diag = httpx.get(f"{base}/api/system/diagnostics", timeout=3, headers=loopback_auth_headers()).json()
        assert diag["fixture_mode"] is False
        assert diag["diffsinger"]["ready"] is True

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                console_errors: list[str] = []
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

                page.goto(f"{base}/?qa=cpu-diffsinger-ready", wait_until="networkidle")
                page.wait_for_selector(".arrangement-view canvas", timeout=5000)
                page.wait_for_timeout(600)

                assert page.locator(".bdf-setup-nudge").count() == 0, (
                    "Installed DiffSinger voicebank+vocoder on CPU must suppress missing-AI setup nudge"
                )

                drawer = open_studio_tab(page, "system")
                drawer.locator(".sys-diag-panel .sys-diag-card").first.wait_for(state="visible", timeout=8000)
                drawer.get_by_text("Vocal Engine Ready").wait_for(state="visible", timeout=8000)
                drawer.get_by_text("Keiro Revenant v170").first.wait_for(state="visible", timeout=8000)
                panel_text = drawer.locator(".sys-diag-panel").inner_text()
                assert "Vocal Engine Ready" in panel_text
                # Stage 4A dropped "(CPU / GPU Ready)" from the section title; readiness is the engine row's chip.
                assert "Open DiffSinger Voicebanks" in panel_text
                assert "DiffSinger (ONNX) Default Engine\nReady" in panel_text, panel_text
                assert "1 voicebank(s), 1 vocoder(s) ready" in panel_text, panel_text
                assert "Qixuan v2.7.0" in panel_text
                assert "Keiro Revenant v170" in panel_text
                assert "Nishiren DS v2.1" in panel_text
                assert _serious_errors(console_errors) == [], _serious_errors(console_errors)
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
