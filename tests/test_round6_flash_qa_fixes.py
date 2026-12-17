from __future__ import annotations

import gc
import io
import json
from pathlib import Path
from types import SimpleNamespace

import mido
import numpy as np
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

import bdf_studio.server.app as server_app
from bdf_studio.core.editing import validate_project
from bdf_studio.core.models import Note, Project
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.acestep import ACEStepEngine
from bdf_studio.engines.soulx import SoulXSingerEngine
from bdf_studio.engines.vram import VRAMManager, vram_manager
from bdf_studio.importers.midi import import_midi
from bdf_studio.importers.svp import import_svp
from bdf_studio.importers.ustx import import_ustx


def _wav_bytes(seconds: float = 0.4, sr: int = 24000) -> bytes:
    buf = io.BytesIO()
    t = np.arange(int(seconds * sr)) / sr
    sf.write(buf, 0.1 * np.sin(2 * np.pi * 220 * t), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def test_engines_share_vram_singleton_and_evict_across_owners(monkeypatch, tmp_path: Path):
    soulx_default = SoulXSingerEngine(repo_path=tmp_path / "soulx")
    ace_default = ACEStepEngine(repo_path=tmp_path / "ace")
    try:
        assert soulx_default.vram is vram_manager
        assert ace_default.vram is vram_manager
    finally:
        soulx_default.shutdown()
        ace_default.shutdown()

    shared_vram = VRAMManager(budget_gb=12.0)
    monkeypatch.setattr(shared_vram, "available_gb", lambda: 12.0)

    eviction_events: list[str] = []

    soulx_a = SoulXSingerEngine(repo_path=tmp_path / "soulx", vram=shared_vram)
    soulx_b = SoulXSingerEngine(repo_path=tmp_path / "soulx", vram=shared_vram)
    ace_a = ACEStepEngine(repo_path=tmp_path / "ace", vram=shared_vram)

    soulx_a._worker._current_mode = "svs"  # type: ignore[attr-defined]
    soulx_a._worker._proc = SimpleNamespace(poll=lambda: None)  # type: ignore[attr-defined]
    soulx_b._worker._current_mode = "svs"  # type: ignore[attr-defined]
    soulx_b._worker._proc = SimpleNamespace(poll=lambda: None)  # type: ignore[attr-defined]
    monkeypatch.setattr(soulx_a._worker, "unload", lambda: (eviction_events.append("soulx_a"), True)[1])
    monkeypatch.setattr(soulx_b._worker, "unload", lambda: (eviction_events.append("soulx_b"), True)[1])
    monkeypatch.setattr(ace_a._worker, "unload", lambda: (eviction_events.append("ace_a"), True)[1])

    with soulx_b._acquire_vram("soulx-singer", 5.5, "svs"):
        assert "soulx_a" in eviction_events
        assert "ace_a" in eviction_events
        assert "soulx_b" not in eviction_events

    eviction_events.clear()
    with ace_a._acquire_vram(4.8, "text2music"):
        assert "soulx_b" in eviction_events
        assert "ace_a" not in eviction_events

    soulx_a.shutdown()
    assert "soulx-singer" in shared_vram.status()["resident_hooks"]
    soulx_b.shutdown()
    ace_a.shutdown()
    assert "soulx-singer" not in shared_vram.status()["resident_hooks"]
    assert "ace-step-1.5" not in shared_vram.status()["resident_hooks"]

    # Ephemeral GC'd instances must still be evicted and pruned cleanly.
    orphan_unloaded: list[bool] = []
    ephemeral = SoulXSingerEngine(repo_path=tmp_path / "soulx", vram=shared_vram)
    ephemeral._worker._current_mode = "svs"  # type: ignore[attr-defined]
    ephemeral._worker._proc = SimpleNamespace(poll=lambda: None)  # type: ignore[attr-defined]
    monkeypatch.setattr(ephemeral._worker, "unload", lambda: (orphan_unloaded.append(True), True)[1])
    del ephemeral
    gc.collect()
    shared_vram.evict_other_engines(keep_family="ace-step-1.5")
    assert orphan_unloaded == [True]
    assert "soulx-singer" not in shared_vram.status()["resident_hooks"]


def test_media_delete_blocks_when_original_file_referenced_via_warp_source(tmp_path: Path, monkeypatch):
    uploads = tmp_path / "uploads"
    projects_dir = tmp_path / "projects"
    uploads.mkdir()
    projects_dir.mkdir()
    monkeypatch.setattr(server_app, "DATA", tmp_path)
    monkeypatch.setattr(server_app, "UPLOADS", uploads)
    monkeypatch.setattr(server_app, "PROJECTS", projects_dir)
    store = ProjectStore(projects_dir)
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    upload = client.post(
        "/api/upload",
        files={"file": ("take.wav", _wav_bytes(0.6), "audio/wav")},
    )
    assert upload.status_code == 200
    orig_path = Path(upload.json()["path"])
    media_name = orig_path.name

    project = store.create("Warped Media Protection")
    placed = client.post(
        f"/api/projects/{project.id}/media/clip",
        json={"media_name": media_name, "start_ticks": 0},
    )
    assert placed.status_code == 200, placed.text
    audio_track_id = placed.json()["track"]["id"]
    clip_id = placed.json()["clip"]["id"]

    proxy_wav = uploads / "proxy_warp.wav"
    proxy_wav.write_bytes(_wav_bytes(0.6))
    saved = store.get(project.id)
    target_clip = saved.track(audio_track_id).clips[0]
    target_clip.warp_active = True
    target_clip.warp_source = {
        "path": str(orig_path),
        "offset_ticks": 0,
        "duration_ticks": target_clip.duration_ticks,
    }
    target_clip.path = str(proxy_wav)
    store.save(saved)

    blocked = client.delete(f"/api/media/{media_name}")
    assert blocked.status_code == 409
    assert orig_path.exists()

    unwarped = client.post(
        f"/api/projects/{project.id}/tracks/{audio_track_id}/clips/{clip_id}/warp",
        json={"enabled": False},
    )
    assert unwarped.status_code == 200, unwarped.text
    assert Path(unwarped.json()["clip"]["path"]).resolve() == orig_path.resolve()

    client.delete(f"/api/projects/{project.id}")
    assert client.delete(f"/api/media/{media_name}").status_code == 200


def test_importers_clamp_wide_pitch_cents_for_post_import_editing(tmp_path: Path):
    svp_payload = {
        "version": 153,
        "time": {"meter": [{"index": 0, "numerator": 4, "denominator": 4}], "tempo": [{"position": 0, "bpm": 120.0}]},
        "library": [],
        "tracks": [
            {
                "name": "Lead",
                "mainRef": {"groupID": "", "blickOffset": 0, "pitchOffset": 0, "isInstrumental": False},
                "mainGroup": {
                    "notes": [{"onset": 0, "duration": 705600000, "pitch": 60, "lyrics": "la"}],
                    "parameters": {
                        "pitchDelta": {"mode": "linear", "points": [0, 950.0, 705600000, -1100.0]},
                    },
                },
                "groups": [],
                "mixer": {"gainDecibel": 0.0, "pan": 0.0},
            }
        ],
    }
    svp_file = tmp_path / "wide.svp"
    svp_file.write_text(json.dumps(svp_payload), encoding="utf-8")
    p_svp = import_svp(svp_file)
    vals_svp = [pt.value for pt in p_svp.tracks[0].automation.pitch_cents]
    assert vals_svp == [600.0, -600.0]
    p_svp.tracks[0].add_note(Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="ba"))
    validate_project(p_svp)

    ustx_payload = {
        "name": "WideUSTX",
        "bpm": 120.0,
        "beat_per_bar": 4,
        "beat_unit": 4,
        "tracks": [{"phonemizer": "OpenUtau.Core.DefaultPhonemizer", "renderer_settings": {"renderer": "CLASSIC"}}],
        "voice_parts": [
            {
                "name": "P1",
                "track_no": 0,
                "position": 0,
                "notes": [{"position": 0, "duration": 480, "tone": 60, "lyric": "a"}],
                "curves": [{"abbr": "pitd", "xs": [0, 240], "ys": [1050.0, -980.0]}],
            }
        ],
        "wave_parts": [],
    }
    ustx_file = tmp_path / "wide.ustx"
    ustx_file.write_text(yaml.safe_dump(ustx_payload, sort_keys=False), encoding="utf-8")
    p_ustx = import_ustx(ustx_file)
    vals_ustx = [pt.value for pt in p_ustx.tracks[0].automation.pitch_cents]
    assert vals_ustx == [600.0, -600.0]
    server_app.validate_project_editing_invariants(p_ustx)

    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage("set_tempo", tempo=500000, time=0))
    tr.append(mido.Message("control_change", channel=0, control=101, value=0, time=0))
    tr.append(mido.Message("control_change", channel=0, control=100, value=0, time=0))
    tr.append(mido.Message("control_change", channel=0, control=6, value=12, time=0))
    tr.append(mido.Message("note_on", channel=0, note=60, velocity=96, time=0))
    tr.append(mido.Message("pitchwheel", channel=0, pitch=8191, time=120))
    tr.append(mido.Message("pitchwheel", channel=0, pitch=-8192, time=120))
    tr.append(mido.Message("note_off", channel=0, note=60, velocity=0, time=240))
    mid_file = tmp_path / "wide.mid"
    mid.save(str(mid_file))
    p_mid = import_midi(mid_file)
    vals_mid = [pt.value for pt in p_mid.tracks[0].automation.pitch_cents]
    assert vals_mid == [600.0, -600.0]
    p_mid.save(tmp_path / "mid_saved.openace.json")
    loaded = Project.load(tmp_path / "mid_saved.openace.json")
    validate_project(loaded)
