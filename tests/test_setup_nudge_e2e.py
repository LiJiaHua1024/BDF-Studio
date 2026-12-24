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
def test_setup_nudge_passive_body_does_not_capture_workspace_clicks_browser(tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip('system Chrome not available')

    port = unused_port()
    env = os.environ.copy()
    env.pop("BDF_STUDIO_CI_SYNTH_FIXTURE", None)
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'data')
    env['BDF_STUDIO_PORT'] = str(port)
    server = subprocess.Popen([sys.executable, '-m', 'bdf_studio.server.app'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f'http://127.0.0.1:{port}'
    try:
        wait_health(base)
        httpx.post(base + '/api/projects', json={'title': 'Setup nudge QA'}, headers=loopback_auth_headers()).raise_for_status()
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=['--no-sandbox', "--mute-audio"])
            try:
                page = browser.new_page(viewport={'width': 1400, 'height': 900})
                errors = []
                page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
                page.goto(base + '/?qa=setup-nudge-hit-test', wait_until='networkidle')
                nudge = page.locator('.bdf-setup-nudge')
                nudge.wait_for(state='visible', timeout=10000)
                box = nudge.bounding_box()
                assert box
                # Choose a passive text/header point away from the two action buttons.
                x = box['x'] + box['width'] * 0.5
                y = box['y'] + 18
                hit = page.evaluate(
                    """([x, y]) => {
                      const element = document.elementFromPoint(x, y)
                      return {
                        tag: element?.tagName || '',
                        className: String(element?.className || ''),
                        insideNudge: Boolean(element?.closest('.bdf-setup-nudge')),
                      }
                    }""",
                    [x, y],
                )
                assert not hit['insideNudge'], (
                    'passive setup-nudge text must not capture workspace clicks; '
                    f'elementFromPoint hit {hit["tag"]}.{hit["className"]}'
                )
                # Explicit actions remain interactive rather than becoming click-through too.
                page.locator('.bdf-setup-nudge button', has_text='Use Preview').click()
                page.wait_for_selector('.bdf-setup-nudge', state='detached', timeout=3000)

                # Clicking 'Install AI Vocal' on reload opens inline Setup card reliably even when desktop_capabilities advertises subwindows
                page.add_init_script(
                    """
                    window.__TAURI_INTERNALS__ = {
                      async invoke(cmd) {
                        if (cmd === 'get_desktop_token') return 'qa-token';
                        if (cmd === 'take_initial_open_file') return null;
                        if (cmd === 'desktop_window_state') return { ok: true, minimized: false, maximized: false, frameless: true };
                        return { ok: true };
                      }
                    };
                    """
                )
                page.route(
                    '**/api/desktop/capabilities',
                    lambda route: route.fulfill(
                        status=200,
                        content_type='application/json',
                        body='{"desktop_mode":true,"backend":"tauri","supports_subwindows":true,"frameless":true,"window_chrome":"frameless","open_windows":[],"available_kinds":["mixer","video","setup","jobs"]}',
                    ),
                )
                page.reload(wait_until='networkidle')
                page.locator('.bdf-setup-nudge button.is-primary').wait_for(state='visible', timeout=10000)
                page.locator('.bdf-setup-nudge button.is-primary').click()
                page.locator('.sys-install-card').wait_for(state='visible', timeout=5000)
                page.unroute('**/api/desktop/capabilities')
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
