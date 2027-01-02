import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Note, Project, Track
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable

ROOT = Path(__file__).resolve().parent.parent


def create_project(data):
    store = ProjectStore(data / "projects")
    project = Project(title="Validate Agent")
    track = Track(name="Lead", language="en")
    note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="hello")
    track.add_note(note)
    project.add_track(track)
    store.save(project)
    return project, track, note


def run_cli(data, *args):
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", *args],
        cwd=ROOT,
        env=env,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_health(base):
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=2.5).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.12)
    raise RuntimeError("server did not start")


def _wait_for(predicate, timeout=8, interval=0.15, message="condition timed out"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError(message)


@pytest.mark.asyncio
async def test_mcp_validate_project_roundtrip(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    data = tmp_path / "data"
    project, track, note = create_project(data)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert "validate_project" in {tool.name for tool in tools.tools}
            result = await session.call_tool("validate_project", {"project_id": project.id})
            payload = json.loads(result.content[0].text)
            assert payload["project"] == project.id
            assert payload["tracks"] == [{"track": track.id, "notes": 1, "anchors": 1}]
            stored = ProjectStore(data / "projects").get(project.id).track(track.id).note(note.id)
            assert [item.symbol for item in stored.phonemes] == ["h", "ə", "l", "oʊ"]


@pytest.mark.skipif(not (ROOT / "frontend/dist/index.html").exists(), reason="frontend production build required")
def test_cli_validate_phoneme_mutation_synchronizes_open_editor_without_reload(tmp_path):
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip("system Chrome not available")

    data = tmp_path / "data"
    project, track, note = create_project(data)
    port = _free_port()
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    from bdf_studio.core.platform_utils import subprocess_no_window_kwargs

    server = subprocess.Popen([sys.executable, "-m", "bdf_studio.server.app"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **subprocess_no_window_kwargs())
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_health(base)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=["--no-sandbox", "--mute-audio"])
            try:
                page = browser.new_page(viewport={"width": 1400, "height": 900})
                page.add_init_script("localStorage.setItem('bdf_studio_ui_locale', 'en');")
                errors = []
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                page.goto(base + "/?qa=validate-sync&lang=en", wait_until="networkidle")
                page.wait_for_selector(".piano-roll-canvas", timeout=8000)
                assert not ProjectStore(data / "projects").get(project.id).track(track.id).note(note.id).phonemes

                result = run_cli(data, "validate", project.id)
                assert result["tracks"] == [{"track": track.id, "notes": 1, "anchors": 1}]
                stored = ProjectStore(data / "projects").get(project.id).track(track.id).note(note.id)
                assert [item.symbol for item in stored.phonemes] == ["h", "ə", "l", "oʊ"]

                box = page.locator(".piano-roll-canvas").bounding_box()
                assert box
                x = box["x"] + 90
                y = box["y"] + 315
                page.mouse.click(x, y)
                page.mouse.click(x, y, button="right")
                page.locator(".piano-context-menu button", has_text="Phonemes").click()
                page.wait_for_selector(".phoneme-editor input", timeout=5000)
                _wait_for(
                    lambda: page.locator(".phoneme-editor input").input_value() == "h ə l oʊ",
                    message="CLI-validated phonemes did not synchronize into the open manual phoneme editor",
                )
                assert errors == [], "browser console errors: " + repr(errors)
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
