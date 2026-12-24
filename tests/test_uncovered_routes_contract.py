"""Contract tests for 22 previously uncovered REST routes.

Covers:
- 10 DELETE routes (create -> delete -> verify state -> repeat delete returns 404)
- 9 /api/internal/*-updated loopback SSE relay routes (200 + event_bus publish + 400 validation)
- 3 /api/handoff/* export routes (unconfigured 422 + configured real-file output)

Runs cleanly with BDF_STUDIO_CI_SYNTH_FIXTURE=0 (no synthesis fixtures required).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.handoff import HandoffService
from bdf_studio.core.instrument_unison import add_instrument_unison_layer
from bdf_studio.core.instruments import create_ai_instrument_track
from bdf_studio.core.midi_clips import create_midi_clip
from bdf_studio.core.models import AudioClip, Note, Project, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import record_pool_entry
from bdf_studio.core.templates import LocalTemplateLibrary
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.server import app as app_module


def _write_tone_wav(path: Path, sr: int = 24000, seconds: float = 1.0, amplitude: float = 0.2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(sr * seconds)) / sr
    wave = (np.sin(2 * np.pi * 440.0 * t) * amplitude).astype(np.float32)
    sf.write(path, np.column_stack([wave, wave]), sr, subtype="PCM_24")
    return path


@pytest.fixture()
def isolated_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate all server-global stores and services inside tmp_path."""
    data_dir = tmp_path / "data"
    projects_dir = data_dir / "projects"
    voices_dir = data_dir / "voices"
    templates_dir = data_dir / "templates"
    template_instances_dir = data_dir / "template_instances"
    template_exports_dir = data_dir / "template_exports"
    diffsinger_dir = data_dir / "diffsinger"
    for directory in (
        projects_dir,
        voices_dir,
        templates_dir,
        template_instances_dir,
        template_exports_dir,
        diffsinger_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    isolated_store = ProjectStore(projects_dir)
    isolated_voices = VoiceLibrary(voices_dir)
    isolated_templates = LocalTemplateLibrary(templates_dir, template_instances_dir, projects_root=projects_dir)
    isolated_handoff = HandoffService(data_dir, event_callback=app_module._publish_handoff_event)
    isolated_ds_lib = DiffSingerLibrary(diffsinger_dir)

    monkeypatch.setattr(app_module, "DATA", data_dir)
    monkeypatch.setattr(app_module, "PROJECTS", projects_dir)
    monkeypatch.setattr(app_module, "TEMPLATE_EXPORTS", template_exports_dir)
    monkeypatch.setattr(app_module, "store", isolated_store)
    monkeypatch.setattr(app_module, "voice_library", isolated_voices)
    monkeypatch.setattr(app_module, "template_library", isolated_templates)
    monkeypatch.setattr(app_module, "handoff_service", isolated_handoff)
    monkeypatch.setattr(app_module.render_service, "diffsinger_library", isolated_ds_lib)

    published: list[tuple[str, dict]] = []
    original_publish = app_module.event_bus.publish

    def _recording_publish(event_type: str, data: dict):
        published.append((event_type, data))
        return original_publish(event_type, data)

    monkeypatch.setattr(app_module.event_bus, "publish", _recording_publish)

    client = TestClient(app_module.app)
    return {
        "client": client,
        "data_dir": data_dir,
        "store": isolated_store,
        "ds_lib": isolated_ds_lib,
        "published": published,
        "tmp_path": tmp_path,
    }


# ---------------------------------------------------------------------------
# 1-10: Previously uncovered DELETE endpoints
# ---------------------------------------------------------------------------


def test_delete_master_effect_route(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "MasterFX Delete"}).json()["id"]
    added = client.post(f"/api/projects/{pid}/master-effects", json={"type": "studio_reverb"})
    assert added.status_code == 200, added.text
    eid = added.json()["id"]

    deleted = client.delete(f"/api/projects/{pid}/master-effects/{eid}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"deleted": True, "effect": eid}

    missing = client.delete(f"/api/projects/{pid}/master-effects/{eid}")
    assert missing.status_code == 404


def test_delete_template_route(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Template Source"}).json()["id"]
    created = client.post(
        f"/api/projects/{pid}/templates",
        json={"name": "Contract Template", "description": "temp", "tags": ["test"]},
    )
    assert created.status_code == 200, created.text
    tid = created.json()["id"]

    deleted = client.delete(f"/api/templates/{tid}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"ok": True}

    missing = client.delete(f"/api/templates/{tid}")
    assert missing.status_code == 404


def test_delete_unison_voice_and_unison_preset_routes(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Unison Delete"}).json()["id"]
    track = client.post(
        f"/api/projects/{pid}/tracks",
        json={"name": "Lead", "type": "vocal", "language": "zh"},
    ).json()
    tid = track["id"]

    cfg = client.post(
        f"/api/projects/{pid}/tracks/{tid}/unison/configure",
        json={"enabled": True, "offset_ms": 15, "spread": 0.6},
    )
    assert cfg.status_code == 200, cfg.text

    voice_res = client.post(
        f"/api/projects/{pid}/tracks/{tid}/unison/voices",
        json={"voice_id": "voice-alt", "reference_voice_path": "/tmp/ref.wav", "gain": 0.75},
    )
    assert voice_res.status_code == 200, voice_res.text
    voice_row_id = voice_res.json()["id"]

    preset_res = client.post(
        f"/api/projects/{pid}/tracks/{tid}/unison/presets",
        json={"name": "Contract Unison Preset", "tags": ["choir"], "language": "zh"},
    )
    assert preset_res.status_code == 200, preset_res.text
    preset_id = preset_res.json()["id"]

    del_voice = client.delete(f"/api/projects/{pid}/tracks/{tid}/unison/voices/{voice_row_id}")
    assert del_voice.status_code == 200, del_voice.text
    assert del_voice.json() == {"ok": True}
    assert client.delete(f"/api/projects/{pid}/tracks/{tid}/unison/voices/{voice_row_id}").status_code == 404

    del_preset = client.delete(f"/api/unison-presets/{preset_id}")
    assert del_preset.status_code == 200, del_preset.text
    assert del_preset.json()["ok"] is True
    assert del_preset.json()["deleted"]["id"] == preset_id
    assert client.delete(f"/api/unison-presets/{preset_id}").status_code == 404


def test_delete_instrument_unison_layer_and_midi_clip_routes(isolated_api):
    client = isolated_api["client"]
    store = isolated_api["store"]
    pid = client.post("/api/projects", json={"title": "Instrument & MIDI Delete"}).json()["id"]
    midi_track_res = client.post(f"/api/projects/{pid}/midi-tracks", json={"name": "Keys"})
    assert midi_track_res.status_code == 200, midi_track_res.text
    midi_tid = midi_track_res.json()["track"]["id"]

    project = store.get(pid)
    ai_track = create_ai_instrument_track(project, "violin", name="Solo Violin")
    layer = add_instrument_unison_layer(project, ai_track.id, "viola", gain=0.8)
    clip = create_midi_clip(project, midi_tid, 0, 960)
    store.save(project)

    del_layer = client.delete(f"/api/projects/{pid}/tracks/{ai_track.id}/instrument-unison/layers/{layer.id}")
    assert del_layer.status_code == 200, del_layer.text
    assert del_layer.json()["deleted"] is True
    assert client.delete(f"/api/projects/{pid}/tracks/{ai_track.id}/instrument-unison/layers/{layer.id}").status_code == 404

    del_clip = client.delete(f"/api/projects/{pid}/midi-clips/{clip.id}")
    assert del_clip.status_code == 200, del_clip.text
    assert del_clip.json()["deleted"]
    assert client.delete(f"/api/projects/{pid}/midi-clips/{clip.id}").status_code == 404


def test_delete_note_and_vocal_clip_routes(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Vocal Clip & Note Delete"}).json()["id"]
    track = client.post(
        f"/api/projects/{pid}/tracks",
        json={"name": "Lead", "type": "vocal", "language": "zh"},
    ).json()
    tid = track["id"]

    note_res = client.post(
        f"/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你"},
    )
    assert note_res.status_code == 200, note_res.text
    note_id = note_res.json()["id"]

    # Delete the note via DELETE route
    del_note = client.delete(f"/api/projects/{pid}/tracks/{tid}/notes/{note_id}")
    assert del_note.status_code == 200, del_note.text
    assert del_note.json() == {"ok": True}
    assert client.delete(f"/api/projects/{pid}/tracks/{tid}/notes/{note_id}").status_code == 404

    # Add a second note so a vocal clip is materialized, then delete the vocal clip
    note_res2 = client.post(
        f"/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 62, "lyric": "好"},
    )
    assert note_res2.status_code == 200, note_res2.text
    proj_after = client.get(f"/api/projects/{pid}").json()
    vocal_track = next(t for t in proj_after["tracks"] if t["id"] == tid)
    assert vocal_track["vocal_clips"], "expected vocal clip to be created for note"
    clip_id = vocal_track["vocal_clips"][0]["id"]

    del_clip = client.delete(f"/api/projects/{pid}/tracks/{tid}/vocal-clips/{clip_id}")
    assert del_clip.status_code == 200, del_clip.text
    assert client.delete(f"/api/projects/{pid}/tracks/{tid}/vocal-clips/{clip_id}").status_code == 404


def test_delete_sound_pool_entry_route(isolated_api):
    client = isolated_api["client"]
    data_dir = isolated_api["data_dir"]
    tmp_path = isolated_api["tmp_path"]
    pid = client.post("/api/projects", json={"title": "Sound Pool Delete"}).json()["id"]
    wav_path = _write_tone_wav(tmp_path / "sound_pool_src.wav")
    entry = record_pool_entry(data_dir, pid, wav_path, {"name": "Pool Tone", "prompt": "sine"})
    entry_id = entry["id"]

    deleted = client.delete(f"/api/projects/{pid}/sound-pool/{entry_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"deleted": True}
    assert client.delete(f"/api/projects/{pid}/sound-pool/{entry_id}").status_code == 404


def test_delete_diffsinger_vocoder_route(isolated_api):
    client = isolated_api["client"]
    ds_lib: DiffSingerLibrary = isolated_api["ds_lib"]

    voc_dir = ds_lib.vocoders_dir / "contract_test_vocoder"
    voc_dir.mkdir(parents=True, exist_ok=True)
    (voc_dir / "vocoder.yaml").write_text(
        "name: ContractTestVocoder\nmodel: model.onnx\nsample_rate: 44100\n",
        encoding="utf-8",
    )
    (voc_dir / "model.onnx").write_bytes(b"fake-onnx-header")
    ds_lib.invalidate_cache()

    vocoders = ds_lib.list_vocoders()
    assert len(vocoders) == 1
    voc_id = vocoders[0].id

    deleted = client.delete(f"/api/diffsinger/vocoders/{voc_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"ok": True, "vocoder_id": voc_id}
    assert not voc_dir.exists()

    missing = client.delete(f"/api/diffsinger/vocoders/{voc_id}")
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# 11-19: Previously uncovered /api/internal/*-updated routes
# ---------------------------------------------------------------------------


def test_internal_updated_routes_publish_sse_events(isolated_api):
    client = isolated_api["client"]
    published = isolated_api["published"]
    project = Project(title="Internal Relay Test")
    isolated_api["store"].save(project)

    # 11. /api/internal/project-updated
    res = client.post("/api/internal/project-updated", json=project.model_dump(mode="json"))
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 12. /api/internal/sound-pool-updated (400 validation + 200 happy path)
    assert client.post("/api/internal/sound-pool-updated", json={}).status_code == 400
    res = client.post(
        "/api/internal/sound-pool-updated",
        json={"project_id": project.id, "action": "created", "entry_id": "sp-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 13. /api/internal/template-library-updated
    res = client.post(
        "/api/internal/template-library-updated",
        json={"action": "created", "template_id": "tpl-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 14. /api/internal/fx-library-updated
    res = client.post(
        "/api/internal/fx-library-updated",
        json={"action": "saved", "effect_type": "reverb", "chain_id": "chain-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 15. /api/internal/sample-library-updated
    res = client.post(
        "/api/internal/sample-library-updated",
        json={"action": "created", "sample_id": "smp-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 16. /api/internal/speech-storyboard-updated (400 validation + 200 happy path)
    assert client.post("/api/internal/speech-storyboard-updated", json={"project_id": project.id}).status_code == 400
    res = client.post(
        "/api/internal/speech-storyboard-updated",
        json={"project_id": project.id, "rows": [{"id": "row-1", "text": "hello"}]},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 17. /api/internal/media-updated
    res = client.post(
        "/api/internal/media-updated",
        json={"action": "created", "media": {"id": "media-1"}},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 18. /api/internal/voice-library-updated
    res = client.post(
        "/api/internal/voice-library-updated",
        json={"action": "updated", "voice_id": "voice-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    # 19. /api/internal/instrument-library-updated
    res = client.post(
        "/api/internal/instrument-library-updated",
        json={"action": "updated", "instrument_id": "inst-1"},
    )
    assert res.status_code == 200 and res.json() == {"ok": True}

    event_types = {ev_type for ev_type, _ in published}
    for expected in (
        "project_updated",
        "sound_pool",
        "template_library",
        "fx_library",
        "sample_library",
        "speech_storyboard",
        "media_library",
        "voice_library",
        "instrument_library",
    ):
        assert expected in event_types, f"missing SSE publish for {expected}; got {event_types}"


# ---------------------------------------------------------------------------
# 20-22: Previously uncovered /api/handoff/* routes
# ---------------------------------------------------------------------------


def test_handoff_package_stems_and_rendered_vocal_routes(isolated_api):
    client = isolated_api["client"]
    store = isolated_api["store"]
    tmp_path = isolated_api["tmp_path"]

    bgm_wav = _write_tone_wav(tmp_path / "bgm.wav", seconds=1.0, amplitude=0.2)
    vocal_wav = _write_tone_wav(tmp_path / "rendered_vocal.wav", seconds=1.0, amplitude=0.2)

    project = Project(title="Handoff Route Contract", bpm=120)
    bgm = project.add_track(Track(name="BGM", type=TrackType.ACCOMPANIMENT))
    bgm.clips.append(AudioClip(path=str(bgm_wav), start_ticks=0, duration_ticks=480))
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL))
    vocal.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你好"))
    vocal.render_path = str(vocal_wav)
    store.save(project)

    # Before configuring a handoff directory, all 3 endpoints must return 422
    assert client.post("/api/handoff/package", json={"project_id": project.id}).status_code == 422
    assert client.post("/api/handoff/stems", json={"project_id": project.id}).status_code == 422
    assert (
        client.post(
            "/api/handoff/rendered-vocal",
            json={"project_id": project.id, "track_id": vocal.id},
        ).status_code
        == 422
    )

    # Configure and enable an isolated handoff directory
    handoff_dir = tmp_path / "daw_handoff_out"
    handoff_dir.mkdir()
    cfg = client.put(
        "/api/handoff/settings",
        json={"enabled": True, "directory": str(handoff_dir), "watch_enabled": False},
    )
    assert cfg.status_code == 200, cfg.text

    # 20. POST /api/handoff/package
    pkg = client.post("/api/handoff/package", json={"project_id": project.id})
    assert pkg.status_code == 200, pkg.text
    pkg_body = pkg.json()
    assert Path(pkg_body["primary_path"]).is_dir()
    assert {"master_wav", "project_midi", "lyrics_lrc", "manifest"} <= {f["role"] for f in pkg_body["files"]}

    # 21. POST /api/handoff/stems
    stems = client.post("/api/handoff/stems", json={"project_id": project.id})
    assert stems.status_code == 200, stems.text
    stems_path = Path(stems.json()["primary_path"])
    assert stems_path.is_file() and stems_path.suffix == ".zip"

    # 22. POST /api/handoff/rendered-vocal
    rendered = client.post(
        "/api/handoff/rendered-vocal",
        json={"project_id": project.id, "track_id": vocal.id},
    )
    assert rendered.status_code == 200, rendered.text
    rendered_path = Path(rendered.json()["primary_path"])
    assert rendered_path.is_file() and rendered_path.suffix == ".wav"
