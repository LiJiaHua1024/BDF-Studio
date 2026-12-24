import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent


def unused_port():
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_health(base):
    end = time.time() + 10
    while time.time() < end:
        try:
            if httpx.get(base + '/api/health', timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError('server did not start')


@pytest.mark.skipif(not (ROOT / 'frontend/dist/index.html').exists(), reason='frontend production build required')
def test_volume_automation_lane_reaches_track_gain_domain_browser(tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip('system Chrome not available')

    port = unused_port()
    env = os.environ.copy()
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'data')
    env['BDF_STUDIO_PORT'] = str(port)
    server = subprocess.Popen([sys.executable, '-m', 'bdf_studio.server.app'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f'http://127.0.0.1:{port}'
    try:
        wait_health(base)
        project = httpx.post(base + '/api/projects', json={'title': 'Mix automation QA'}, headers=loopback_auth_headers()).json()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=['--no-sandbox', "--mute-audio"])
            try:
                page = browser.new_page(viewport={'width': 1400, 'height': 900})
                errors = []
                page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
                page.goto(base + '/?qa=mix-automation-volume', wait_until='networkidle')
                page.wait_for_selector('.automation-panel', timeout=8000)
                page.wait_for_timeout(700)
                page.locator('.automation-panel .param-tab', has_text='Volume').first.click()
                canvas = page.locator('.automation-canvas-wrap canvas')
                box = canvas.bounding_box()
                assert box
                # The positive lane maximum is at y=18 by the lane's own mapping.
                # Drawing there must be able to represent the same +6 dB/2x gain
                # ceiling as the track fader and browser playback scheduler.
                page.mouse.click(box['x'] + 64 + 112, box['y'] + 20)
                page.wait_for_timeout(1000)
                state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
                points = state['tracks'][0]['automation']['volume']
                assert len(points) == 1
                assert points[0]['value'] == pytest.approx(2.0, abs=0.02), (
                    'the volume automation lane must reach the same absolute 0–2 gain domain as the mixer fader; '
                    f'got {points[0]["value"]}'
                )
                serious = [error for error in errors if '/api/events' not in error and 'favicon' not in error]
                assert serious == []
            finally:
                browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=8)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
