"""Contract tests for the remaining 21 previously uncovered REST routes.

Together with tests/test_uncovered_routes_contract.py (22 routes), this brings
coverage of all 43 previously uncovered REST endpoints from 0% to 100%.

Runs cleanly with BDF_STUDIO_CI_SYNTH_FIXTURE=0 (no synthesis fixtures required).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio.core.instrument_unison import add_instrument_unison_layer
from bdf_studio.core.instruments import create_ai_instrument_track
from bdf_studio.core.models import VideoClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sound_pool import record_pool_entry
from bdf_studio.core.voice_library import VoiceLibrary
from bdf_studio.server import app as app_module

MINIMAL_MUSICXML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 3.1 Partwise//EN"
  "http://www.musicxml.org/dtds/partwise.dtd">
<score-partwise version="3.1">
  <part-list>
    <score-part id="P1"><part-name>Vocal</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes>
        <divisions>1</divisions>
        <time><beats>4</beats><beat-type>4</beat-type></time>
      </attributes>
      <note>
        <pitch><step>C</step><octave>4</octave></pitch>
        <duration>1</duration>
        <type>quarter</type>
        <lyric number="1"><text>la</text></lyric>
      </note>
    </measure>
  </part>
</score-partwise>
"""


def _write_tone_wav(path: Path, sr: int = 24000, seconds: float = 0.5, amplitude: float = 0.18) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(sr * seconds)) / sr
    wave = (np.sin(2 * np.pi * 440.0 * t) * amplitude).astype(np.float32)
    sf.write(path, np.column_stack([wave, wave]), sr, subtype="PCM_16")
    return path


@pytest.fixture()
def isolated_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    projects_dir = data_dir / "projects"
    voices_dir = data_dir / "voices"
    for directory in (projects_dir, voices_dir):
        directory.mkdir(parents=True, exist_ok=True)

    isolated_store = ProjectStore(projects_dir)
    isolated_voices = VoiceLibrary(voices_dir)

    monkeypatch.setattr(app_module, "DATA", data_dir)
    monkeypatch.setattr(app_module, "PROJECTS", projects_dir)
    monkeypatch.setattr(app_module, "store", isolated_store)
    monkeypatch.setattr(app_module.render_service, "store", isolated_store)
    monkeypatch.setattr(app_module, "voice_library", isolated_voices)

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
        "published": published,
        "tmp_path": tmp_path,
    }


# ---------------------------------------------------------------------------
# 1-6: System, Desktop File Dialogs, DiffSinger Catalog Install, Flash Wake
# ---------------------------------------------------------------------------


def test_soundfonts_and_diffsinger_catalog_install_routes(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client = isolated_api["client"]
    published = isolated_api["published"]
    installer = app_module.render_service.catalog_installer

    # Missing item -> 404 on both endpoints
    assert client.post("/api/system/soundfonts/install", json={"item_id": "nonexistent-sf2", "wait": True}).status_code == 404
    assert client.post("/api/diffsinger/catalog/install", json={"item_id": "nonexistent-ds", "wait": True}).status_code == 404

    fake_items = {
        "sf_gm_test": SimpleNamespace(id="sf_gm_test", category="gm_soundfont", recommended_vocoder_id=None),
        "ds_voc_test": SimpleNamespace(id="ds_voc_test", category="diffsinger_vocoder", recommended_vocoder_id=None),
    }

    def _fake_get_item(item_id: str):
        if item_id not in fake_items:
            raise KeyError(item_id)
        return fake_items[item_id]

    def _fake_install_item(item_id: str, **kwargs):
        return {"ok": True, "item_id": item_id, "installed": True}

    monkeypatch.setattr(installer, "get_item", _fake_get_item)
    monkeypatch.setattr(installer, "install_item", _fake_install_item)

    # Category mismatch -> 422
    assert client.post("/api/system/soundfonts/install", json={"item_id": "ds_voc_test", "wait": True}).status_code == 422
    assert client.post("/api/diffsinger/catalog/install", json={"item_id": "sf_gm_test", "wait": True}).status_code == 422

    # Valid installs -> 200 + SSE publish
    sf_res = client.post("/api/system/soundfonts/install", json={"item_id": "sf_gm_test", "wait": True})
    assert sf_res.status_code == 200, sf_res.text
    assert sf_res.json()["ok"] is True

    ds_res = client.post("/api/diffsinger/catalog/install", json={"item_id": "ds_voc_test", "wait": True})
    assert ds_res.status_code == 200, ds_res.text
    assert ds_res.json()["ok"] is True

    channels = {ev for ev, _ in published}
    assert "soundfont_library" in channels
    assert "diffsinger_library" in channels


def test_system_install_cancel_and_flash_wake_routes(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client = isolated_api["client"]

    # 2. POST /api/system/install/cancel
    cancel_res = client.post("/api/system/install/cancel")
    assert cancel_res.status_code == 200, cancel_res.text
    assert isinstance(cancel_res.json(), dict)

    # 6. POST /api/flash/wake
    wake_calls: list[object] = []

    def _fake_wake(vram=None):
        wake_calls.append(vram)
        return {"ok": True, "ready": True, "status": "awake"}

    monkeypatch.setattr(app_module.flash_client, "wake", _fake_wake)
    wake_res = client.post("/api/flash/wake")
    assert wake_res.status_code == 200, wake_res.text
    assert wake_res.json()["ready"] is True
    assert len(wake_calls) == 1


def test_desktop_file_open_folder_and_save_routes(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client = isolated_api["client"]

    class _FakeDesktopManager:
        security_token = "contract-desktop-token"

        def open_folder_dialog(self, payload: dict) -> dict:
            return {"ok": True, "cancelled": False, "path": "C:/temp/picked_folder", "directory": payload.get("directory")}

        def save_file_dialog(self, payload: dict) -> dict:
            return {"ok": True, "cancelled": False, "path": "C:/temp/out.wav", "save_filename": payload.get("save_filename")}

    monkeypatch.setattr(app_module, "_desktop_window_manager", _FakeDesktopManager())
    headers = {app_module.DESKTOP_FILE_TOKEN_HEADER: "contract-desktop-token"}

    # Missing token must be rejected
    assert client.post("/api/desktop/files/open-folder", json={"directory": ""}).status_code in {401, 403}
    assert client.post("/api/desktop/files/save", json={"save_filename": "mix.wav"}).status_code in {401, 403}

    # Valid desktop token -> 200
    folder_res = client.post("/api/desktop/files/open-folder", json={"directory": ""}, headers=headers)
    assert folder_res.status_code == 200, folder_res.text
    assert folder_res.json()["path"] == "C:/temp/picked_folder"

    save_res = client.post(
        "/api/desktop/files/save",
        json={"save_filename": "mix.wav", "file_types": ["WAV (*.wav)"]},
        headers=headers,
    )
    assert save_res.status_code == 200, save_res.text
    assert save_res.json()["path"] == "C:/temp/out.wav"


# ---------------------------------------------------------------------------
# 7-10: Unison & Instrument-Unison Mutations
# ---------------------------------------------------------------------------


def test_unison_voice_patch_and_reorder_routes(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Unison Patch Reorder"}).json()["id"]
    tid = client.post(f"/api/projects/{pid}/tracks", json={"name": "Lead", "type": "vocal", "language": "zh"}).json()["id"]

    client.post(f"/api/projects/{pid}/tracks/{tid}/unison/configure", json={"enabled": True, "offset_ms": 12, "spread": 0.5})
    v1 = client.post(
        f"/api/projects/{pid}/tracks/{tid}/unison/voices",
        json={"voice_id": "voice-1", "reference_voice_path": "/tmp/v1.wav", "gain": 0.7},
    ).json()["id"]
    v2 = client.post(
        f"/api/projects/{pid}/tracks/{tid}/unison/voices",
        json={"voice_id": "voice-2", "reference_voice_path": "/tmp/v2.wav", "gain": 0.6},
    ).json()["id"]

    # 7. PATCH unison voice
    patched = client.patch(f"/api/projects/{pid}/tracks/{tid}/unison/voices/{v1}", json={"gain": 0.45})
    assert patched.status_code == 200, patched.text
    assert patched.json()["gain"] == pytest.approx(0.45)

    # 8. POST reorder unison voice
    reordered = client.post(f"/api/projects/{pid}/tracks/{tid}/unison/voices/{v2}/reorder", json={"direction": -1})
    assert reordered.status_code == 200, reordered.text
    assert reordered.json() == {"ok": True}

    proj = client.get(f"/api/projects/{pid}").json()
    track = next(t for t in proj["tracks"] if t["id"] == tid)
    ids = [row["id"] for row in track["unison_voices"]]
    assert ids.index(v2) < ids.index(v1)


def test_instrument_unison_layer_duplicate_and_move_routes(isolated_api):
    client = isolated_api["client"]
    store = isolated_api["store"]
    pid = client.post("/api/projects", json={"title": "Inst Unison Dup Move"}).json()["id"]

    project = store.get(pid)
    ai_track = create_ai_instrument_track(project, "violin", name="Strings")
    layer = add_instrument_unison_layer(project, ai_track.id, "viola", gain=0.8)
    store.save(project)

    # 9. POST duplicate layer
    dup = client.post(f"/api/projects/{pid}/tracks/{ai_track.id}/instrument-unison/layers/{layer.id}/duplicate")
    assert dup.status_code == 200, dup.text
    dup_id = dup.json()["layer"]["id"]
    assert dup_id != layer.id

    # 10. POST move layer
    moved = client.post(
        f"/api/projects/{pid}/tracks/{ai_track.id}/instrument-unison/layers/{dup_id}/move",
        json={"direction": -1},
    )
    assert moved.status_code == 200, moved.text
    track = next(t for t in moved.json()["project"]["tracks"] if t["id"] == ai_track.id)
    assert track["instrument_unison_layers"][0]["id"] == dup_id


# ---------------------------------------------------------------------------
# 11-16: Vocal Clips, Vocal Range, Chord Track, Ripple Delete, Phoneme Timing
# ---------------------------------------------------------------------------


def test_vocal_clip_duplicate_and_vocal_range_move_delete_routes(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Vocal Clip & Range"}).json()["id"]
    tid = client.post(f"/api/projects/{pid}/tracks", json={"name": "Lead", "type": "vocal", "language": "zh"}).json()["id"]

    n1 = client.post(
        f"/api/projects/{pid}/tracks/{tid}/notes",
        json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "你"},
    )
    assert n1.status_code == 200, n1.text

    proj = client.get(f"/api/projects/{pid}").json()
    clip_id = next(t for t in proj["tracks"] if t["id"] == tid)["vocal_clips"][0]["id"]

    # 11. POST duplicate vocal clip
    dup = client.post(f"/api/projects/{pid}/tracks/{tid}/vocal-clips/{clip_id}/duplicate", json={"start_ticks": 1920})
    assert dup.status_code == 200, dup.text
    track_after_dup = next(t for t in dup.json()["project"]["tracks"] if t["id"] == tid)
    assert len(track_after_dup["vocal_clips"]) == 2

    # 12. POST vocal-range/move
    moved = client.post(
        f"/api/projects/{pid}/tracks/{tid}/vocal-range/move",
        json={"start_ticks": 0, "end_ticks": 960, "delta_ticks": 480},
    )
    assert moved.status_code == 200, moved.text
    track_after_move = next(t for t in moved.json()["project"]["tracks"] if t["id"] == tid)
    assert any(note["start_ticks"] == 480 for note in track_after_move["notes"])

    # 13. POST vocal-range/delete
    deleted = client.post(
        f"/api/projects/{pid}/tracks/{tid}/vocal-range/delete",
        json={"start_ticks": 480, "end_ticks": 960},
    )
    assert deleted.status_code == 200, deleted.text
    track_after_del = next(t for t in deleted.json()["project"]["tracks"] if t["id"] == tid)
    assert not any(note["start_ticks"] == 480 for note in track_after_del["notes"])


def test_chord_insert_ripple_delete_and_phonemes_time_routes(isolated_api):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Chord Ripple Phoneme"}).json()["id"]
    tid = client.post(f"/api/projects/{pid}/tracks", json={"name": "Lead", "type": "vocal", "language": "zh"}).json()["id"]

    # 14. POST chord-track/clips/{clip_id}/chords
    clip_res = client.post(f"/api/projects/{pid}/chord-track/clips", json={"start_ticks": 0})
    assert clip_res.status_code == 200, clip_res.text
    chord_clip_id = clip_res.json()["clip"]["id"]
    first_chord_id = clip_res.json()["clip"]["chords"][0]["id"]

    inserted = client.post(
        f"/api/projects/{pid}/chord-track/clips/{chord_clip_id}/chords",
        json={"after_chord_id": first_chord_id},
    )
    assert inserted.status_code == 200, inserted.text
    assert inserted.json()["chord"]["id"] != first_chord_id

    # 15. POST editing/ripple-delete-range
    client.post(f"/api/projects/{pid}/tracks/{tid}/notes", json={"start_ticks": 0, "duration_ticks": 480, "pitch": 60, "lyric": "一"})
    client.post(f"/api/projects/{pid}/tracks/{tid}/notes", json={"start_ticks": 960, "duration_ticks": 480, "pitch": 62, "lyric": "二"})
    ripple = client.post(
        f"/api/projects/{pid}/editing/ripple-delete-range",
        json={"start_ticks": 0, "end_ticks": 480},
    )
    assert ripple.status_code == 200, ripple.text
    proj_after = client.get(f"/api/projects/{pid}").json()
    notes_after = next(t for t in proj_after["tracks"] if t["id"] == tid)["notes"]
    assert len(notes_after) == 1
    assert notes_after[0]["start_ticks"] == 480

    # 16. POST /api/phonemes/time
    timed = client.post("/api/phonemes/time", json={"symbols": ["n", "i"], "duration_ms": 400})
    assert timed.status_code == 200, timed.text
    items = timed.json()
    assert len(items) == 2
    assert all(item["duration_ms"] > 0 for item in items)
    assert items[-1]["start_ms"] + items[-1]["duration_ms"] == pytest.approx(400.0)


# ---------------------------------------------------------------------------
# 17-21: Insert-Video Sample, Import Vocal MusicXML, Extract Stem, Sound Pool Audio, Speech Preview
# ---------------------------------------------------------------------------


def test_insert_video_sample_and_import_vocal_musicxml_routes(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client = isolated_api["client"]
    pid = client.post("/api/projects", json={"title": "Video & MusicXML"}).json()["id"]

    # 17. POST samples/{sample_id}/insert-video (404 missing + 200 happy path)
    assert client.post(f"/api/projects/{pid}/samples/missing-vid/insert-video", json={"start_ticks": 0}).status_code == 404

    def _fake_insert_video(project, sample_id: str, start_ticks: int):
        clip = VideoClip(path="C:/temp/sample.mp4", name="sample.mp4", start_ticks=start_ticks, duration_ticks=960, duration_s=1.0)
        project.video_track.clip = clip
        return {"clip": clip}

    monkeypatch.setattr(app_module.sample_library, "insert_video_sample", _fake_insert_video)
    vid_res = client.post(f"/api/projects/{pid}/samples/vid-1/insert-video", json={"start_ticks": 480})
    assert vid_res.status_code == 200, vid_res.text
    assert vid_res.json()["kind"] == "video"
    assert vid_res.json()["clip"]["start_ticks"] == 480

    # 18. POST import-vocal-musicxml (400 bad ext + 200 valid .musicxml)
    bad = client.post(
        f"/api/projects/{pid}/import-vocal-musicxml",
        files={"file": ("not_score.txt", b"hello", "text/plain")},
    )
    assert bad.status_code == 400

    good = client.post(
        f"/api/projects/{pid}/import-vocal-musicxml",
        files={"file": ("melody.musicxml", MINIMAL_MUSICXML.encode("utf-8"), "application/xml")},
    )
    assert good.status_code == 200, good.text
    assert good.json()["project"]["id"] == pid


def test_extract_stem_sound_pool_audio_and_speech_preview_routes(isolated_api, monkeypatch: pytest.MonkeyPatch):
    client = isolated_api["client"]
    data_dir = isolated_api["data_dir"]
    tmp_path = isolated_api["tmp_path"]
    pid = client.post("/api/projects", json={"title": "Stem Pool Speech"}).json()["id"]
    wav_path = _write_tone_wav(tmp_path / "source.wav")

    # 19. POST /api/projects/{project_id}/render/extract-stem
    enqueued: list[str] = []
    monkeypatch.setattr(app_module.render_service, "enqueue_job", lambda job_id: enqueued.append(job_id))
    stem_res = client.post(
        f"/api/projects/{pid}/render/extract-stem",
        json={"source_audio": str(wav_path), "music_track": "vocals"},
    )
    assert stem_res.status_code == 200, stem_res.text
    assert stem_res.json()["mode"] == "extract_stem"
    assert enqueued == [stem_res.json()["id"]]

    # 20. GET /api/projects/{project_id}/sound-pool/{entry_id}/audio
    entry = record_pool_entry(data_dir, pid, wav_path, {"name": "Audition Tone", "prompt": "sine"})
    audio_res = client.get(f"/api/projects/{pid}/sound-pool/{entry['id']}/audio")
    assert audio_res.status_code == 200
    assert audio_res.headers["content-type"].startswith("audio/")
    assert audio_res.content[:4] == b"RIFF"
    assert client.get(f"/api/projects/{pid}/sound-pool/nonexistent-id/audio").status_code == 404

    # 21. POST /api/projects/{project_id}/speech/preview-line
    def _fake_synthesize_storyboard(target_path: Path, rows):
        _write_tone_wav(Path(target_path), seconds=0.2)
        return Path(target_path)

    monkeypatch.setattr(app_module.render_service.speech_engine, "synthesize_storyboard", _fake_synthesize_storyboard)
    assert client.post(f"/api/projects/{pid}/speech/preview-line", json={"voice": "zh_CN-huayan-medium", "text": ""}).status_code == 422

    preview_res = client.post(
        f"/api/projects/{pid}/speech/preview-line",
        json={"voice": "zh_CN-huayan-medium", "text": "你好世界", "speed": 1.0, "pitch": 0.0},
    )
    assert preview_res.status_code == 200, preview_res.text
    assert preview_res.headers["content-type"].startswith("audio/wav")
    assert preview_res.content[:4] == b"RIFF"
