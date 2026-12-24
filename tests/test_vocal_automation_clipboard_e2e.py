import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / 'artifacts/e2e_screenshots/vocal_automation_clipboard_qa'


def wait_health(base):
    end = time.time() + 10
    while time.time() < end:
        try:
            if httpx.get(base + '/api/health', timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError('server did not start')


def payload_when_ready(page):
    end = time.time() + 3
    text = ''
    while time.time() < end:
        try:
            text = page.evaluate('() => navigator.clipboard.readText()')
            if 'bdf-studio-vocal-automation-clipboard' in text:
                return json.loads(text), text
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError('automation clipboard payload missing: ' + text[:100])


@pytest.mark.skipif(not (ROOT / 'frontend/dist/index.html').exists(), reason='frontend production build required')
def test_vocal_automation_clipboard_system_reload_validation_browser(tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip('system Chrome not available')
    env = os.environ.copy()
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'data')
    env['BDF_STUDIO_PORT'] = '8847'
    server = subprocess.Popen([sys.executable, '-m', 'bdf_studio.server.app'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = 'http://127.0.0.1:8847'
    try:
        wait_health(base)
        project = httpx.post(base + '/api/projects', json={'title': 'Automation clipboard QA'}, headers=loopback_auth_headers()).json()
        project = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
        project['tracks'][0]['automation']['dynamic'] = [{'ticks': 0, 'value': 0.2, 'curve': 'linear'}, {'ticks': 240, 'value': 0.8, 'curve': 'step'}, {'ticks': 480, 'value': 0.5, 'curve': 'linear'}]
        assert httpx.put(f"{base}/api/projects/{project['id']}", json=project, headers=loopback_auth_headers()).status_code == 200

        def dynamic():
            state = httpx.get(f"{base}/api/projects/{project['id']}", headers=loopback_auth_headers()).json()
            return sorted(state['tracks'][0]['automation']['dynamic'], key=lambda p: p['ticks'])

        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=['--no-sandbox', "--mute-audio"])
            context = browser.new_context(viewport={'width': 1400, 'height': 900}, permissions=['clipboard-read', 'clipboard-write'])
            page = context.new_page()
            errors = []
            page.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
            page.goto(base + '/?qa=automation-clipboard', wait_until='networkidle')
            page.wait_for_timeout(700)
            page.wait_for_selector('.automation-panel', timeout=5000)
            canvas = page.locator('.automation-canvas-wrap canvas')
            box = canvas.bounding_box()
            assert box
            piano = page.locator('.piano-roll-canvas')
            pbox = piano.bounding_box()
            assert pbox

            def x(tick):
                return box['x'] + 64 + (tick / 480) * 112

            def seek(tick):
                page.mouse.click(pbox['x'] + 58 + (tick / 480) * 112, pbox['y'] + 9)

            # Shift-drag selects 0..480; copy writes a versioned exact lane payload.
            page.keyboard.down('Shift')
            page.mouse.move(x(0), box['y'] + 80)
            page.mouse.down()
            page.mouse.move(x(480), box['y'] + 80, steps=6)
            page.mouse.up()
            page.keyboard.up('Shift')
            page.wait_for_timeout(250)
            page.keyboard.press('Control+c')
            payload, text = payload_when_ready(page)
            assert payload['application'] == 'bdf-studio' and payload['kind'] == 'bdf-studio-vocal-automation-clipboard' and payload['version'] == 1
            clip = payload['clipboard']
            assert clip['lane'] == 'dynamic' and clip['spanTicks'] == 480
            assert [(p['deltaTicks'], p['value'], p['curve']) for p in clip['points']] == [(0, 0.2, 'linear'), (240, 0.8, 'step'), (480, 0.5, 'linear')]
            # Unrelated text falls back internally; keyboard paste uses the real paste event.
            page.evaluate("() => navigator.clipboard.writeText('unrelated automation text')")
            seek(960)
            page.mouse.move(x(700), box['y'] + 80)
            page.keyboard.press('Control+v')
            end = time.time() + 5
            while time.time() < end and len(dynamic()) != 6:
                time.sleep(0.12)
            points = dynamic()
            assert len(points) == 6
            assert [(p['ticks'], p['value'], p['curve']) for p in points[3:]] == [(960, 0.2, 'linear'), (1200, 0.8, 'step'), (1440, 0.5, 'linear')]
            # Valid external payload wins and replaces the same target span.
            external = json.loads(text)
            external['clipboard']['points'] = [{'deltaTicks': 0, 'value': 0.9, 'curve': 'linear'}, {'deltaTicks': 240, 'value': 0.1, 'curve': 'step'}, {'deltaTicks': 480, 'value': 0.6, 'curve': 'linear'}]
            page.evaluate('(t)=>navigator.clipboard.writeText(t)', json.dumps(external))
            seek(960)
            page.locator('button[title*="Paste copied automation"]').click()
            end = time.time() + 5
            while time.time() < end and dynamic()[-1]['value'] != 0.6:
                time.sleep(0.12)
            points = dynamic()
            assert len(points) == 6
            assert [(p['ticks'], p['value']) for p in points[3:]] == [(960, 0.9), (1200, 0.1), (1440, 0.6)]
            # Reload restores browser-local clipboard; unrelated text falls back to it.
            page.reload(wait_until='networkidle')
            page.wait_for_timeout(800)
            page.wait_for_selector('.automation-panel', timeout=5000)
            canvas = page.locator('.automation-canvas-wrap canvas')
            box = canvas.bounding_box()
            pbox = piano.bounding_box()
            assert box and pbox
            page.evaluate("() => navigator.clipboard.writeText('plain text after reload')")
            seek(1920)
            page.locator('button[title*="Paste copied automation"]').click()
            end = time.time() + 5
            while time.time() < end and len(dynamic()) != 9:
                time.sleep(0.12)
            points = dynamic()
            assert [(p['ticks'], p['value']) for p in points[6:]] == [(1920, 0.2), (2160, 0.8), (2400, 0.5)]
            # Malformed marked payloads are loud no-ops.
            before = dynamic()
            page.evaluate("""() => navigator.clipboard.writeText(JSON.stringify({application:'bdf-studio',kind:'bdf-studio-vocal-automation-clipboard',version:1,clipboard:{lane:'dynamic',spanTicks:'bad',points:[]}}))""")
            page.locator('button[title*="Paste copied automation"]').click()
            page.wait_for_selector('.automation-clipboard-error', timeout=3000)
            assert 'invalid BDF Studio automation data' in page.locator('.automation-clipboard-error').inner_text()
            assert dynamic() == before
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / '01_automation_clipboard.png'), full_page=True)
            (ARTIFACTS / 'results.json').write_text(json.dumps({'copied_span': clip['spanTicks'], 'external_paste': [(p['ticks'], p['value']) for p in points[3:6]], 'reload_count': len(points), 'malformed_rejected': True, 'console_errors': errors}, indent=2))
            assert not [e for e in errors if 'favicon' not in e]
            context.close()
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
