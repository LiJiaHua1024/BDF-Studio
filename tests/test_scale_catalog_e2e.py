import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / 'artifacts/e2e_screenshots/scale_catalog_qa'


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
def test_expanded_scale_catalog_highlight_and_persistence_browser(tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip('system Chrome not available')
    env = os.environ.copy()
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'data')
    env['BDF_STUDIO_PORT'] = '8848'
    server = subprocess.Popen([sys.executable, '-m', 'bdf_studio.server.app'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = 'http://127.0.0.1:8848'
    try:
        wait_health(base)
        project = httpx.post(base + '/api/projects', json={'title': 'Scale catalog QA'}, headers=loopback_auth_headers()).json()
        track = httpx.post(f"{base}/api/projects/{project['id']}/midi-tracks", json={'name': 'Keys'}, headers=loopback_auth_headers()).json()['track']
        httpx.post(f"{base}/api/projects/{project['id']}/midi-clips", json={'track_id': track['id'], 'start_ticks': 0, 'duration_ticks': 1920, 'name': 'Theme'}, headers=loopback_auth_headers())
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=['--no-sandbox', "--mute-audio"])
            page = browser.new_page(viewport={'width': 1400, 'height': 900})
            errors = []
            page.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
            page.goto(base + '/?qa=scale-catalog', wait_until='networkidle')
            page.wait_for_timeout(700)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector('.general-midi-editor', timeout=5000)
            page.wait_for_timeout(300)

            def pixel(selector, x, y):
                return page.evaluate("""([s,x,y])=>Array.from(document.querySelector(s).getContext('2d').getImageData(x,y,1,1).data)""", [selector, x, y])

            gm = '.general-midi-canvas-wrap canvas'
            # General MIDI rows: A4/G#4 are in A harmonic minor; G4 is not.
            a4 = (120, 212)
            gsharp4 = (120, 224)
            g4 = (120, 236)
            before = {k: pixel(gm, *v) for k, v in {'a': a4, 'gsharp': gsharp4, 'g': g4}.items()}
            page.locator('.general-midi-editor [aria-label="Scale background settings"]').click()
            root = page.locator('.general-midi-editor select[aria-label="Scale root"]')
            root.select_option('9')
            scale = page.locator('.general-midi-editor select[aria-label="Scale type"]')
            labels = scale.locator('option').all_inner_texts()
            for expected in ['Harmonic minor', 'Melodic minor (ascending)', 'Major pentatonic', 'Minor pentatonic', 'Minor blues', 'Dorian', 'Phrygian', 'Lydian', 'Mixolydian', 'Locrian']:
                assert expected in labels
            scale.select_option('harmonic_minor')
            page.locator('.general-midi-editor [aria-label="Scale background"]').click()
            page.wait_for_timeout(300)
            after = {k: pixel(gm, *v) for k, v in {'a': a4, 'gsharp': gsharp4, 'g': g4}.items()}
            assert after['a'] != before['a']
            assert after['gsharp'] != before['gsharp']
            assert after['g'] == before['g']
            assert page.locator('.general-midi-editor [aria-label="Scale background"]').inner_text() == 'A Harmonic minor'
            assert page.evaluate("localStorage.getItem('bdf_studio_scale_type')") == 'harmonic_minor'
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / '01_harmonic_minor_gm.png'), full_page=True)
            page.reload(wait_until='networkidle')
            page.wait_for_timeout(800)
            page.locator(f'[data-track-id="{track["id"]}"] .track-name').click()
            page.wait_for_selector('.general-midi-editor', timeout=5000)
            page.wait_for_timeout(300)
            assert page.locator('.general-midi-editor [aria-label="Scale background"]').inner_text() == 'A Harmonic minor'
            # A reloaded canvas can round the translucent highlight one unit differently
            # (e.g. [21, 35, 55] vs [20, 35, 54]), so prove persistence against the opaque
            # unhighlighted row colours instead: G# is still highlighted and G still is not.
            assert pixel(gm, *gsharp4) != before['gsharp']
            assert pixel(gm, *g4) == before['g']
            assert pixel(gm, *g4) == after['g']

            # The shared catalog is also real in the vocal editor. C Lydian contains F#5 but not F5.
            page.locator('.track-card').first.locator('.track-name').click()
            page.wait_for_selector('.piano-roll-canvas', timeout=5000)
            page.wait_for_timeout(300)
            page.locator('.piano-roll-shell [aria-label="Scale background"]').click()
            page.wait_for_timeout(200)
            vocal = '.piano-roll-canvas'
            fsharp5 = (120, 52)
            f5 = (120, 67)
            before = {k: pixel(vocal, *v) for k, v in {'fsharp': fsharp5, 'f': f5}.items()}
            page.locator('.piano-roll-shell [aria-label="Scale background settings"]').click()
            page.locator('.piano-roll-shell select[aria-label="Scale root"]').select_option('0')
            page.locator('.piano-roll-shell select[aria-label="Scale type"]').select_option('lydian')
            page.locator('.piano-roll-shell [aria-label="Scale background"]').click()
            page.wait_for_timeout(300)
            after = {k: pixel(vocal, *v) for k, v in {'fsharp': fsharp5, 'f': f5}.items()}
            assert after['fsharp'] != before['fsharp']
            assert after['f'] == before['f']
            assert page.locator('.piano-roll-shell [aria-label="Scale background"]').inner_text() == 'C Lydian'
            page.screenshot(path=str(ARTIFACTS / '02_lydian_vocal.png'), full_page=True)
            (ARTIFACTS / 'results.json').write_text(__import__('json').dumps({'gm_harmonic_minor': 'A/G# highlighted, G unchanged', 'vocal_lydian': 'F# highlighted, F unchanged', 'persisted': True, 'console_errors': errors}, indent=2))
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
