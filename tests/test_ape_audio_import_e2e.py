import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from bdf_studio.core.models import Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from tests.browser_utils import default_browser_executable, loopback_auth_headers

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / 'artifacts/e2e_screenshots/ape_audio_import_qa'
FIXTURE = ROOT / 'tests/fixtures/bdf-studio-sine.ape'


def wait_health(base):
    end = time.time() + 10
    while time.time() < end:
        try:
            if httpx.get(base + '/api/health', timeout=0.5, headers=loopback_auth_headers()).status_code == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError('server did not start')


def drop_script():
    return """({files,x,y})=>{
      const decode=v=>Uint8Array.from(atob(v),c=>c.charCodeAt(0))
      const transfer=new DataTransfer()
      for(const item of files)transfer.items.add(new File([decode(item.b64)],item.name,{type:item.type}))
      const canvas=document.querySelector('.arrangement-content')
      const rect=canvas.getBoundingClientRect()
      const init={bubbles:true,cancelable:true,dataTransfer:transfer,clientX:rect.left+x,clientY:rect.top+y}
      canvas.dispatchEvent(new DragEvent('dragover',init));canvas.dispatchEvent(new DragEvent('drop',init))
    }"""


@pytest.mark.skipif(not (ROOT / 'frontend/dist/index.html').exists(), reason='frontend production build required')
def test_ape_drag_import_decodes_for_browser_waveform_and_playback_url(tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    chrome = Path((os.environ.get("BDF_STUDIO_CHROME") or os.environ.get("BDF_STUDIO_CHROME")) or default_browser_executable())
    if not chrome.exists():
        pytest.skip('system Chrome not available')
    data = tmp_path / 'data'
    project = Project(title='APE drag QA', ppq=480)
    project.add_track(Track(name='Vocal', type=TrackType.VOCAL, language='en'))
    store = ProjectStore(data / 'projects')
    store.save(project)
    env = os.environ.copy()
    env['BDF_STUDIO_DATA_DIR'] = str(data)
    env['BDF_STUDIO_PORT'] = '8849'
    server = subprocess.Popen([sys.executable, '-m', 'bdf_studio.server.app'], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = 'http://127.0.0.1:8849'
    try:
        wait_health(base)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(chrome), args=['--no-sandbox', "--mute-audio"])
            page = browser.new_page(viewport={'width': 1400, 'height': 900})
            errors = []
            decoded = []
            page.on('console', lambda m: errors.append(m.text) if m.type == 'error' else None)
            page.on('response', lambda r: decoded.append((r.status, r.url)) if '/decoded-audio' in r.url else None)
            page.add_init_script("""(() => {
              window.__decodedAudioFetches=[]
              const originalFetch=window.fetch.bind(window)
              window.fetch=(...args)=>{
                const url=String(args[0]?.url || args[0] || '')
                if(url.includes('/decoded-audio'))window.__decodedAudioFetches.push(url)
                return originalFetch(...args)
              }
            })()""")
            page.goto(base + '/?qa=ape-audio', wait_until='networkidle')
            page.wait_for_selector('.arrangement-view canvas', timeout=5000)
            page.wait_for_timeout(700)
            payload = [{'b64': base64.b64encode(FIXTURE.read_bytes()).decode(), 'name': 'bdf-studio-sine.ape', 'type': 'audio/ape'}]
            page.evaluate(drop_script(), {'files': payload, 'x': 224, 'y': 140})
            end = time.time() + 7
            while time.time() < end:
                saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
                if len(saved['tracks']) == 2:
                    break
                time.sleep(0.15)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert [t['name'] for t in saved['tracks']] == ['Vocal', 'Audio — bdf-studio-sine']
            clip = saved['tracks'][1]['clips'][0]
            assert clip['start_ticks'] == 960
            assert clip['duration_ticks'] == 355
            assert clip['path'].endswith('bdf-studio-sine.ape') and Path(clip['path']).exists()
            page.wait_for_selector('input[value="Audio — bdf-studio-sine"]', timeout=5000)
            # The same render URL used by transport audio is transformed to a cached PCM decode;
            # waveform decoding must consume it successfully because Chrome cannot decode APE natively.
            media_name = clip['path'].replace(chr(92), '/').split('/uploads/')[-1]
            decoded_url = base + '/api/uploads/' + media_name + '/decoded-audio'
            end = time.time() + 5
            while time.time() < end:
                resource_hit = page.evaluate("() => window.__decodedAudioFetches.length > 0")
                if resource_hit:
                    break
                time.sleep(0.1)
            assert resource_hit, 'frontend waveform/playback layer did not request decoded audio'
            decode_info = page.evaluate(
                """async url => {
              const response=await fetch(url)
              const bytes=await response.arrayBuffer()
              const context=new AudioContext()
              const buffer=await context.decodeAudioData(bytes.slice(0))
              await context.close()
              return {status:response.status,bytes:bytes.byteLength,duration:buffer.duration,sampleRate:buffer.sampleRate,channels:buffer.numberOfChannels}
            }""",
                decoded_url,
            )
            assert decode_info['status'] == 200
            assert decode_info['bytes'] > 44
            assert abs(decode_info['duration'] - 0.37) < 0.01
            assert decode_info['sampleRate'] == 44100
            assert decode_info['channels'] == 1
            page.wait_for_timeout(700)
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(ARTIFACTS / '01_ape_waveform.png'), full_page=True)
            page.reload(wait_until='networkidle')
            page.wait_for_timeout(900)
            saved = httpx.get(f"{base}/api/projects/{project.id}", headers=loopback_auth_headers()).json()
            assert len(saved['tracks']) == 2 and len(saved['tracks'][1]['clips']) == 1
            assert page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth") == 0
            page.screenshot(path=str(ARTIFACTS / '02_ape_reloaded.png'), full_page=True)
            media = httpx.get(base + '/api/media', headers=loopback_auth_headers()).json()
            item = next(x for x in media if x['name'] == 'bdf-studio-sine.ape')
            assert abs(item['duration_seconds'] - 0.37) < 0.002
            (ARTIFACTS / 'results.json').write_text(json.dumps({'clip': clip, 'decoded_audio_responses': decoded, 'browser_decode': decode_info, 'media_duration': item['duration_seconds'], 'console_errors': errors}, indent=2))
            assert not errors, errors[:3]
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=4)
        except subprocess.TimeoutExpired:
            server.kill()
