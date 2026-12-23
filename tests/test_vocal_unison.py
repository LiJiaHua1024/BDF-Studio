import asyncio
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import Note, RenderMode, Track
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.core.unison import (
    add_unison_voice,
    configure_unison,
    duplicate_unison_voice,
    layer_positions,
    mix_unison_layers,
)
from bdf_studio.mcp_server import configure_vocal_unison, edit_vocal_unison
from bdf_studio.server.app import app
from bdf_studio.server.app import store as app_store
from bdf_studio.server.render_service import RenderService


def make_project(tmp_path):
    store = ProjectStore(tmp_path / 'projects')
    project = store.create('unison')
    track = project.add_track(Track(name='Lead'))
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric='你'))
    store.save(project)
    return store, project, track


def test_unison_configuration_and_validation(tmp_path):
    store, project, track = make_project(tmp_path)
    configure_unison(project, track.id, enabled=True, offset_ms=20, spread=0.75)
    assert len(track.unison_voices) == 1
    assert track.unison_voices[0].voice_id == track.voice_id
    voice = add_unison_voice(project, track.id, 'voice-b', '/tmp/ref-b.wav', 0.7)
    assert voice.gain == 0.7
    duplicate = duplicate_unison_voice(project, track.id, voice.id)
    assert duplicate.id != voice.id and duplicate.voice_id == voice.voice_id
    assert [item.id for item in track.unison_voices].index(duplicate.id) == [item.id for item in track.unison_voices].index(voice.id) + 1
    with pytest.raises(ValueError, match='0-50'):
        configure_unison(project, track.id, offset_ms=51)
    with pytest.raises(ValueError, match='gain'):
        add_unison_voice(project, track.id, 'bad', gain=2.1)
    configure_unison(project, track.id, enabled=False)
    assert track.unison_voices == []
    assert track.unison_offset_ms == 12.0
    assert track.unison_spread == 0.5


def test_unison_positions_and_mixing_are_centered_and_panned():
    assert layer_positions(3, 20.0) == pytest.approx([-10.0, 0.0, 10.0])
    sr = 1000
    impulse = np.zeros((100, 1), dtype=np.float32)
    impulse[10, 0] = 1.0
    layers = [impulse.copy(), impulse.copy(), impulse.copy()]
    mixed, out_sr = mix_unison_layers(layers, [sr, sr, sr], [1, 1, 1], offset_ms=20, spread=1.0)
    assert out_sr == sr
    # ±10 ms offsets move outer impulses five samples either side of the center impulse.
    positions = np.argmax(np.abs(mixed), axis=0)
    assert positions[0] == 0
    assert positions[1] == 20
    center = mixed[:, 0] + mixed[:, 1]
    assert center[10] > 0.4  # center layer contributes equally to both channels
    assert mixed[0, 0] > mixed[0, 1]  # first layer pans left
    assert mixed[20, 1] > mixed[20, 0]  # third layer pans right


def test_unison_render_independently_renders_and_mixes_layers(monkeypatch, tmp_path):
    monkeypatch.setenv('BDF_STUDIO_CI_SYNTH_FIXTURE', '1')
    store, project, track = make_project(tmp_path)
    configure_unison(project, track.id, enabled=True, offset_ms=12, spread=1.0)
    add_unison_voice(project, track.id, 'voice-b', '/tmp/ref-b.wav', 0.8)
    store.save(project)
    service = RenderService(store, tmp_path / 'renders')
    calls = []
    original = service.vocal_engine.render_score

    def counting_render(project_arg, track_arg, output_path, **kwargs):
        calls.append((track_arg.voice_id, track_arg.reference_voice_path, bool(track_arg.unison_enabled)))
        return original(project_arg, track_arg, output_path, **kwargs)

    service.vocal_engine.render_score = counting_render
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    result = asyncio.run(service.run_vocal_render(job.id))
    assert result.status == 'completed'
    assert len(calls) == 2
    assert calls[0][2] is False and calls[1][2] is False
    assert calls[1][0] == 'voice-b'
    out = Path(result.output_path)
    assert out.exists()
    assert (out.parent / 'unison_layer_1.wav').exists()
    assert (out.parent / 'unison_layer_2.wav').exists()
    audio, sr = read_audio(out)
    assert audio.shape[1] >= 1 and np.max(np.abs(audio)) > 0.01
    stored = store.get(project.id)
    stored_track = stored.track(track.id)
    assert stored_track.render_fingerprint == vocal_render_input_hash(stored, stored_track)
    before = stored_track.render_fingerprint
    stored_track.unison_offset_ms = 24
    assert vocal_render_input_hash(stored, stored_track) != before


def test_unison_api_cli_mcp(tmp_path, monkeypatch):
    monkeypatch.setenv('BDF_STUDIO_DATA_DIR', str(tmp_path / 'data'))
    # API uses the process-global store; point it at this test's temporary root.
    monkeypatch.setattr(app_store, 'root', tmp_path / 'api-projects')
    client = TestClient(app)
    created = client.post('/api/projects', json={'title': 'api-unison'}).json()
    project_id = created['id']
    track = client.post(f'/api/projects/{project_id}/tracks', json={'name': 'Lead', 'type': 'vocal', 'language': 'zh'}).json()
    response = client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/configure", json={'enabled': True, 'offset_ms': 18, 'spread': 0.8})
    assert response.status_code == 200, response.text
    assert response.json()['unison_offset_ms'] == 18
    added = client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/voices", json={'voice_id': 'voice-b', 'reference_voice_path': '/tmp/b.wav', 'gain': 0.6})
    assert added.status_code == 200, added.text
    row = added.json()['id']
    duplicated = client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/voices/{row}/duplicate")
    assert duplicated.status_code == 200, duplicated.text
    assert duplicated.json()['id'] != row

    env = dict(__import__('os').environ)
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'data')
    created_cli = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'create-project', '--title', 'cli-unison'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert created_cli.returncode == 0, created_cli.stdout + created_cli.stderr
    cli_project_id = json.loads(created_cli.stdout)['id']
    added_track = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'add-track', cli_project_id, '--name', 'Lead', '--type', 'vocal'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert added_track.returncode == 0, added_track.stdout + added_track.stderr
    cli_track_id = json.loads(added_track.stdout)['id']
    cli = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison', cli_project_id, 'configure', '--track', cli_track_id, '--enabled', 'true', '--offset-ms', '22', '--spread', '0.7'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert cli.returncode == 0, cli.stderr + cli.stdout
    assert json.loads(cli.stdout)['unison_offset_ms'] == 22

    monkeypatch.setenv('BDF_STUDIO_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(mcp_module.store, 'root', tmp_path / 'data' / 'projects')
    payload = json.loads(configure_vocal_unison(cli_project_id, cli_track_id, enabled=True, offset_ms=15, spread=0.5))
    assert payload['unison_enabled'] is True
    added = json.loads(edit_vocal_unison(cli_project_id, cli_track_id, 'add', voice_id='voice-c', reference_voice_path='/tmp/c.wav', gain=0.9))
    assert added['voice_id'] == 'voice-c'
    duplicated = json.loads(edit_vocal_unison(cli_project_id, cli_track_id, 'duplicate', unison_voice_id=added['id']))
    assert duplicated['id'] != added['id'] and duplicated['voice_id'] == 'voice-c'
    deleted = json.loads(edit_vocal_unison(cli_project_id, cli_track_id, 'delete', unison_voice_id=added['id']))
    assert deleted['deleted'] is True


def test_unison_preset_library_snapshot_apply_and_validation(tmp_path):
    from bdf_studio.core.unison import apply_unison_preset, unison_preset_snapshot
    from bdf_studio.core.voice_library import VoiceLibrary

    store, project, track = make_project(tmp_path)
    configure_unison(project, track.id, enabled=True, offset_ms=21, spread=0.72)
    source_voice = add_unison_voice(project, track.id, 'voice-b', '/tmp/ref-b.wav', 0.66)
    library = VoiceLibrary(tmp_path / 'voices')
    snapshot = unison_preset_snapshot(project, track.id)
    preset = library.save_unison_preset('Choir stack', ['lead', 'wide', 'lead'], 'mixed', snapshot['offset_ms'], snapshot['spread'], snapshot['voices'])
    assert preset.storage_scope == 'local'
    assert preset.tags == ['lead', 'wide']
    assert preset.language == 'mixed'
    assert len(preset.voices) == 2

    second = project.add_track(Track(name='Second vocal'))
    applied = apply_unison_preset(project, second.id, preset)
    assert applied.unison_enabled is True
    assert applied.unison_offset_ms == pytest.approx(21)
    assert applied.unison_spread == pytest.approx(0.72)
    assert [(item.voice_id, item.reference_voice_path, item.gain) for item in applied.unison_voices] == [
        (track.voice_id, track.reference_voice_path, 1.0),
        ('voice-b', '/tmp/ref-b.wav', 0.66),
    ]
    assert source_voice.id not in {item.id for item in applied.unison_voices}

    updated = library.update_unison_preset(preset.id, name='Renamed stack', tags=[' choir ', 'lead'], language='zh')
    assert updated.name == 'Renamed stack'
    assert updated.tags == ['choir', 'lead']
    assert updated.language == 'zh'
    assert library.get_unison_preset(preset.id).name == 'Renamed stack'
    deleted = library.delete_unison_preset(preset.id)
    assert deleted.id == preset.id
    assert library.list_unison_presets() == []

    with pytest.raises(ValueError, match='name'):
        library.save_unison_preset('', [], 'zh', 12, 0.5, snapshot['voices'])
    with pytest.raises(ValueError, match='language'):
        library.save_unison_preset('bad', [], 'ja', 12, 0.5, snapshot['voices'])
    with pytest.raises(ValueError, match='1-8'):
        library.save_unison_preset('bad', [], 'zh', 12, 0.5, [])
    with pytest.raises(ValueError, match='gain'):
        library.save_unison_preset('bad', [], 'zh', 12, 0.5, [{'voice_id': 'x', 'gain': 2.1}])
    third = project.add_track(Track(name='Third vocal'))
    with pytest.raises(ValueError, match='enable vocal unison'):
        unison_preset_snapshot(project, third.id)


def test_unison_preset_api_cli_mcp(tmp_path, monkeypatch):
    import os

    import bdf_studio.server.app as app_module
    from bdf_studio.core.voice_library import VoiceLibrary
    from bdf_studio.mcp_server import (
        apply_unison_preset_to_track,
        delete_unison_preset,
        list_unison_presets,
        save_unison_preset,
        update_unison_preset,
    )

    monkeypatch.setenv('BDF_STUDIO_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(app_store, 'root', tmp_path / 'api-projects')
    api_library = VoiceLibrary(tmp_path / 'api-voices')
    monkeypatch.setattr(app_module, 'voice_library', api_library)
    client = TestClient(app)
    created = client.post('/api/projects', json={'title': 'api-unison-presets'}).json()
    project_id = created['id']
    track = client.post(f'/api/projects/{project_id}/tracks', json={'name': 'Lead', 'type': 'vocal', 'language': 'zh'}).json()
    assert client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/configure", json={'enabled': True, 'offset_ms': 19, 'spread': 0.8}).status_code == 200
    ref_b = tmp_path / 'b.wav'
    ref_b.write_bytes(b'RIFF0000WAVEfmt ')
    assert client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/voices", json={'voice_id': 'voice-b', 'reference_voice_path': str(ref_b), 'gain': 0.6}).status_code == 200
    saved = client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/presets", json={'name': 'API stack', 'tags': ['wide'], 'language': 'mixed'})
    assert saved.status_code == 200, saved.text
    preset = saved.json()
    assert preset['storage_scope'] == 'local'
    assert len(client.get('/api/unison-presets').json()) == 1
    patched = client.patch(f"/api/unison-presets/{preset['id']}", json={'name': 'API renamed', 'tags': ['choir'], 'language': 'zh'})
    assert patched.status_code == 200, patched.text
    assert patched.json()['name'] == 'API renamed'
    assert client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/configure", json={'enabled': False}).status_code == 200
    applied = client.post(f"/api/projects/{project_id}/tracks/{track['id']}/unison/apply-preset", json={'preset_id': preset['id']})
    assert applied.status_code == 200, applied.text
    assert applied.json()['track']['unison_enabled'] is True
    assert len(applied.json()['track']['unison_voices']) == 2

    env = dict(os.environ)
    env['BDF_STUDIO_DATA_DIR'] = str(tmp_path / 'cli-data')
    created_cli = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'create-project', '--title', 'cli-unison-presets'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    cli_project_id = json.loads(created_cli.stdout)['id']
    added_track = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'add-track', cli_project_id, '--name', 'Lead', '--type', 'vocal'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    cli_track_id = json.loads(added_track.stdout)['id']
    configure = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison', cli_project_id, 'configure', '--track', cli_track_id, '--enabled', 'true', '--offset-ms', '17', '--spread', '0.7'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert configure.returncode == 0, configure.stderr
    save = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison-preset', 'save', '--project', cli_project_id, '--track', cli_track_id, '--name', 'CLI stack', '--tags', 'wide, choir', '--language', 'mixed'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert save.returncode == 0, save.stderr + save.stdout
    cli_preset = json.loads(save.stdout)
    assert cli_preset['tags'] == ['wide', 'choir']
    listed = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison-preset', 'list'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert any(item['id'] == cli_preset['id'] for item in json.loads(listed.stdout))
    apply = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison-preset', 'apply', '--project', cli_project_id, '--track', cli_track_id, '--preset-id', cli_preset['id']], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert apply.returncode == 0, apply.stderr + apply.stdout
    assert json.loads(apply.stdout)['track']['unison_offset_ms'] == 17
    update = subprocess.run([sys.executable, '-m', 'bdf_studio.cli', 'unison-preset', 'update', '--preset-id', cli_preset['id'], '--name', 'CLI renamed'], cwd=Path(__file__).parents[1], env=env, capture_output=True, encoding="utf-8")
    assert update.returncode == 0, update.stderr
    assert json.loads(update.stdout)['name'] == 'CLI renamed'

    monkeypatch.setattr(mcp_module, 'DATA', tmp_path / 'mcp-data')
    monkeypatch.setattr(mcp_module.store, 'root', tmp_path / 'mcp-data' / 'projects')
    mcp_project = mcp_module.store.create('mcp-unison-presets')
    mcp_track = mcp_project.add_track(Track(name='Lead'))
    mcp_module.store.save(mcp_project)
    configure_vocal_unison(mcp_project.id, mcp_track.id, enabled=True, offset_ms=16, spread=0.6)
    mcp_saved = json.loads(save_unison_preset(mcp_project.id, mcp_track.id, 'MCP stack', ['wide'], 'mixed'))
    assert mcp_saved['name'] == 'MCP stack'
    assert json.loads(list_unison_presets())[0]['id'] == mcp_saved['id']
    mcp_applied = json.loads(apply_unison_preset_to_track(mcp_project.id, mcp_track.id, mcp_saved['id']))
    assert mcp_applied['track']['unison_enabled'] is True
    mcp_updated = json.loads(update_unison_preset(mcp_saved['id'], name='MCP renamed'))
    assert mcp_updated['name'] == 'MCP renamed'
    assert json.loads(delete_unison_preset(mcp_saved['id']))['ok'] is True


def test_unison_preset_invalid_apply_rolls_back_and_frontend_contract(tmp_path):
    from bdf_studio.core.unison import apply_unison_preset

    store, project, track = make_project(tmp_path)
    configure_unison(project, track.id, enabled=True, offset_ms=21, spread=0.72)
    before = track.model_dump(mode='json')
    bad = {
        'offset_ms': 51,
        'spread': 0.5,
        'voices': [{'voice_id': 'voice-b', 'gain': 1.0}],
    }
    with pytest.raises(ValueError, match='offset'):
        apply_unison_preset(project, track.id, bad)
    assert track.model_dump(mode='json')['unison_offset_ms'] == before['unison_offset_ms']
    assert track.model_dump(mode='json')['unison_voices'] == before['unison_voices']

    root = Path(__file__).parents[1]
    render_panel = (root / 'frontend/src/components/RenderPanel.tsx').read_text(encoding="utf-8")
    api_source = (root / 'frontend/src/api.ts').read_text(encoding="utf-8")
    assert "Voice Library" in render_panel and "<strong>{t('Unison')}</strong>" in render_panel
    assert 'unison-preset-library' in render_panel
    assert 'saveUnisonPreset' in api_source and 'applyUnisonPreset' in api_source
    assert 'storage_scope' in (root / 'frontend/src/types.ts').read_text(encoding="utf-8")
