import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import bdf_studio.mcp_server as mcp_server
from bdf_studio.core.models import TimedLyric
from bdf_studio.core.project_store import ProjectStore

ROOT = Path(__file__).resolve().parents[1]


def make_media(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.zeros(2400, dtype=np.float32), 24000)
    return path


def test_mcp_media_list_place_and_safe_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    media = make_media(tmp_path / "uploads" / "clip_test_agent.wav")
    listing = json.loads(mcp_server.list_media_files())
    assert listing[0]["file_name"] == media.name
    assert listing[0]["duration_seconds"] == 0.1

    project = store.create("MCP media")
    placed = json.loads(mcp_server.place_media(project.id, media.name, start_ticks=480))
    assert placed["clip"]["start_ticks"] == 480
    assert placed["track"]["type"] == "audio"
    try:
        mcp_server.delete_media(media.name)
        raise AssertionError("in-use delete should fail")
    except ValueError as exc:
        assert "used by arrangement clips" in str(exc)
    store.delete(project.id)
    deleted = json.loads(mcp_server.delete_media(media.name))
    assert deleted["deleted"] is True
    assert not media.exists()


def test_cli_media_list_place_and_delete(tmp_path):
    media = make_media(tmp_path / "uploads" / "clip_cli_media.wav")
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    listing = subprocess.run(cmd + ["list-media"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert listing.returncode == 0, listing.stderr
    assert json.loads(listing.stdout)[0]["file_name"] == media.name

    create = subprocess.run(cmd + ["create-project", "--title", "CLI media"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert create.returncode == 0, create.stderr
    project_id = json.loads(create.stdout)["id"]
    placed = subprocess.run(cmd + ["place-media-clip", project_id, media.name, "--start-ticks", "480"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert placed.returncode == 0, placed.stderr
    assert json.loads(placed.stdout)["clip"]["start_ticks"] == 480

    blocked = subprocess.run(cmd + ["delete-media", media.name], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert blocked.returncode != 0
    subprocess.run(cmd + ["delete-project", project_id], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    deleted = subprocess.run(cmd + ["delete-media", media.name], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert deleted.returncode == 0, deleted.stderr
    assert json.loads(deleted.stdout)["ok"] is True


def test_mcp_and_cli_media_rename_alias_roundtrip(tmp_path, monkeypatch):
    media = make_media(tmp_path / "uploads" / "clip_alias.wav")
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    renamed = json.loads(mcp_server.rename_media(media.name, "Agent vocal take"))
    assert renamed["name"] == "Agent vocal take"
    assert renamed["file_name"] == media.name
    assert json.loads(mcp_server.list_media_files())[0]["name"] == "Agent vocal take"

    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    cli_renamed = subprocess.run(cmd + ["rename-media", media.name, "CLI take"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert cli_renamed.returncode == 0, cli_renamed.stderr
    assert json.loads(cli_renamed.stdout)["name"] == "CLI take"
    listing = subprocess.run(cmd + ["list-media"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert json.loads(listing.stdout)[0]["name"] == "CLI take"
    cleared = subprocess.run(cmd + ["rename-media", media.name], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert cleared.returncode == 0, cleared.stderr
    assert json.loads(cleared.stdout)["name"] == media.name


def test_mcp_ripple_delete_range_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("MCP ripple")
    track = project.tracks[0]
    from bdf_studio.core.models import Note
    track.add_note(Note(start_ticks=0, duration_ticks=960, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好"))
    store.save(project)

    result = json.loads(mcp_server.ripple_delete_range(project.id, 480, 960))
    assert result["removed"]["notes"] >= 1
    stored = store.get(project.id)
    assert [(note.start_ticks, note.duration_ticks) for note in stored.tracks[0].notes] == [(0, 480), (960, 480)]
    try:
        mcp_server.ripple_delete_range(project.id, 960, 480)
        raise AssertionError("invalid range should fail")
    except ValueError as exc:
        assert "start_ticks" in str(exc)


def test_mcp_and_cli_audio_clip_process_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr // 2) / sr
    sf.write(uploads / "process_agent.wav", (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("clip process atoms")
    placed = json.loads(mcp_server.place_media(project.id, "process_agent.wav", start_ticks=0))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]

    processed = json.loads(mcp_server.process_clip(project.id, track_id, clip_id, "normalize"))
    assert processed["clip"]["processing_history"][-1]["operation"] == "normalize"
    assert processed["media"]["file_name"].endswith("_normalize.wav")
    assert store.get(project.id).tracks[-1].clips[0].path == processed["clip"]["path"]

    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    cli = subprocess.run(
        cmd + ["process-clip", project.id, track_id, clip_id, "formant_shift", "--formant-semitones", "2"],
        cwd=ROOT, env=env, encoding="utf-8", capture_output=True,
    )
    assert cli.returncode == 0, cli.stderr
    payload = json.loads(cli.stdout)
    assert payload["clip"]["processing_history"][-1]["operation"] == "formant_shift"
    assert payload["clip"]["processing_history"][-1]["semitones"] == 2
    assert payload["media"]["file_name"].endswith("_formant_shift.wav")
    stored = store.get(project.id)
    assert stored.tracks[-1].clips[0].path == payload["clip"]["path"]


def test_mcp_and_cli_clip_warp_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    samples = np.zeros(sr // 2, dtype=np.float32)
    center = int(0.2 * sr)
    samples[center:center + 48] = 0.7 * np.sin(2 * np.pi * 800 * np.arange(48) / sr)
    sf.write(uploads / "warp_agent.wav", samples, sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("warp atoms")
    placed = json.loads(mcp_server.place_media(project.id, "warp_agent.wav", start_ticks=0))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]
    original_path = placed["clip"]["path"]
    duration_seconds = placed["clip"]["duration_ticks"] / project.ppq / (project.bpm / 60)
    markers = [
        {"source_seconds": 0.0, "target_seconds": 0.0},
        {"source_seconds": 0.2, "target_seconds": min(duration_seconds - 0.02, 0.3)},
        {"source_seconds": duration_seconds, "target_seconds": duration_seconds},
    ]
    payload = json.loads(mcp_server.warp_clip(project.id, track_id, clip_id, markers=markers))
    assert payload["clip"]["warp_active"] is True
    assert payload["clip"]["path"] != original_path
    assert payload["clip"]["warp_source"]["path"] == original_path
    assert payload["clip"]["warp_markers"][1]["target_seconds"] == min(duration_seconds - 0.02, 0.3)
    assert payload["media"]["file_name"].endswith("_warp.wav")
    stored = store.get(project.id)
    assert stored.tracks[-1].clips[0].warp_active is True

    set_start = json.loads(mcp_server.warp_clip(project.id, track_id, clip_id, set_clip_start=0.1))
    assert set_start["clip"]["warp_active"] is True
    assert any(item["source_seconds"] < 0 and item["target_seconds"] < 0 for item in set_start["clip"]["warp_markers"])
    assert set_start["clip"]["warp_source"]["offset_ticks"] > 0
    assert any(item.get("operation") == "set_clip_start" for item in set_start["clip"]["processing_history"])

    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    cli = subprocess.run(cmd + ["warp-clip", project.id, track_id, clip_id, "--disabled"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert cli.returncode == 0, cli.stderr
    restored = json.loads(cli.stdout)["clip"]
    assert restored["warp_active"] is False
    assert restored["path"] == original_path
    assert len(restored["warp_markers"]) == 4


def test_mcp_and_cli_single_marker_slide_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    samples = np.zeros(sr, dtype=np.float32)
    center = int(0.4 * sr)
    samples[center:center + 48] = 0.7 * np.sin(2 * np.pi * 760 * np.arange(48) / sr)
    sf.write(uploads / "warp_slide_agent.wav", samples, sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("warp slide atoms")
    placed = json.loads(mcp_server.place_media(project.id, "warp_slide_agent.wav", start_ticks=0))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]
    enabled = json.loads(mcp_server.warp_clip(project.id, track_id, clip_id, enabled=True))
    assert enabled["clip"]["warp_active"] is True
    payload = json.loads(mcp_server.warp_clip(project.id, track_id, clip_id, slide=0.2))
    assert payload["clip"]["warp_slide_seconds"] == pytest.approx(0.2)
    assert payload["clip"]["duration_ticks"] == placed["clip"]["duration_ticks"]
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cli = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "warp-clip", project.id, track_id, clip_id, "--slide", "-0.1"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout)["clip"]["warp_slide_seconds"] == pytest.approx(-0.1)


def test_mcp_and_cli_clip_sync_project_warp_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    samples = np.zeros(sr * 4, dtype=np.float32)
    for at in (1.1, 3.1):
        center = int(at * sr)
        samples[center:center + 48] = 0.7 * np.sin(2 * np.pi * 820 * np.arange(48) / sr)
    sf.write(uploads / "warp_sync_agent.wav", samples, sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("warp sync atoms")
    placed = json.loads(mcp_server.place_media(project.id, "warp_sync_agent.wav", start_ticks=960))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]
    editable = store.get(project.id)
    stored_clip = editable.tracks[-1].clips[0]
    stored_clip.downbeat_times = [1.1, 3.1]
    store.save(editable)

    payload = json.loads(mcp_server.warp_clip(project.id, track_id, clip_id, sync_project=True))
    markers = payload["clip"]["warp_markers"]
    assert markers[1]["source_seconds"] == pytest.approx(1.1)
    assert markers[1]["target_seconds"] == pytest.approx(1.0, abs=0.002)
    assert markers[2]["source_seconds"] == pytest.approx(3.1)
    assert markers[2]["target_seconds"] == pytest.approx(3.0, abs=0.002)
    assert payload["clip"]["warp_active"] is True

    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cmd = [sys.executable, "-m", "bdf_studio.cli"]
    cli = subprocess.run(cmd + ["warp-clip", project.id, track_id, clip_id, "--sync-project"], cwd=ROOT, env=env, encoding="utf-8", capture_output=True)
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout)["clip"]["warp_markers"][1]["target_seconds"] == pytest.approx(1.0, abs=0.002)


def test_mcp_and_cli_clip_vocal_to_midi_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    t = np.arange(sr) / sr
    frequency = np.where(t < 0.5, 220.0, 261.63)
    phase = np.cumsum(frequency) / sr
    sf.write(uploads / "vocal_midi_agent.wav", (0.35 * np.sin(2 * np.pi * phase)).astype(np.float32), sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("vocal midi atoms")
    placed = json.loads(mcp_server.place_media(project.id, "vocal_midi_agent.wav", start_ticks=480))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]

    # MCP exercises the real extraction path but monkeypatches ASR at the importer boundary.
    import bdf_studio.importers.audio as audio_importer
    monkeypatch.setattr(audio_importer, "transcribe_lyric_words", lambda path: ([{"text": "ah", "start": 0.0, "end": 0.9}], "en"))
    result = json.loads(asyncio.run(mcp_server.clip_vocal_to_midi(project.id, track_id, clip_id)))
    assert result["track"]["type"] == "vocal"
    assert result["track"]["notes"]
    assert result["provenance"]["note_count"] == len(result["track"]["notes"])
    assert result["provenance"]["lyric_error"] in (None, "")
    assert min(note["start_ticks"] for note in result["track"]["notes"]) >= 480
    mcp_track_id = result["track"]["id"]

    # Once the user corrects the clip lyric row, downstream CLI conversion must prefer
    # that correction and never run a second ASR guess.
    stored_before_cli = store.get(project.id)
    source_clip = next(item for item in stored_before_cli.track(track_id).clips if item.id == clip_id)
    source_clip.transcribed_lyrics = [TimedLyric(text="corrected", start=0.0, end=0.9)]
    store.save(stored_before_cli)

    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "sitecustomize.py").write_text(
        "import bdf_studio.importers.audio as a\n"
        "a.transcribe_lyric_words=lambda path: (_ for _ in ()).throw(RuntimeError('cli test asr'))\n"
    )
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1", PYTHONPATH=str(shim) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "clip-vocal-to-midi", project.id, track_id, clip_id],
        cwd=ROOT, env=env, encoding="utf-8", capture_output=True, timeout=60,
    )
    assert cli.returncode == 0, cli.stderr
    payload = json.loads(cli.stdout)
    assert payload["track"]["type"] == "vocal"
    assert payload["provenance"]["lyric_source"] == "corrected_clip_words"
    assert payload["provenance"]["lyric_error"] in (None, "")
    assert any(note.get("lyric") == "corrected" for note in payload["track"]["notes"])
    stored = store.get(project.id)
    assert len(stored.metadata["vocal_midi_conversions"]) >= 2
    assert any(item.id == mcp_track_id for item in stored.tracks)


def test_mcp_and_cli_manual_clip_bpm_atoms(tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir(parents=True)
    sr = 24000
    sf.write(uploads / "manual_bpm.wav", np.zeros(sr // 2, dtype=np.float32), sr)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path)
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(mcp_server, "store", store)
    project = store.create("manual bpm atoms")
    placed = json.loads(mcp_server.place_media(project.id, "manual_bpm.wav", start_ticks=0))
    track_id = placed["track"]["id"]
    clip_id = placed["clip"]["id"]
    payload = json.loads(mcp_server.set_clip_bpm(project.id, track_id, clip_id, bpm=97.531))
    assert payload["clip"]["analyzed_bpm"] == 97.531
    assert store.get(project.id).tracks[-1].clips[0].analyzed_bpm == 97.531
    try:
        mcp_server.set_clip_bpm(project.id, track_id, clip_id, bpm=500)
        raise AssertionError("invalid MCP BPM accepted")
    except ValueError:
        pass
    env = dict(os.environ, BDF_STUDIO_DATA_DIR=str(tmp_path), BDF_STUDIO_CI_SYNTH_FIXTURE="1")
    cli = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "set-clip-bpm", project.id, track_id, clip_id, "--clear"],
        cwd=ROOT, env=env, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout)["clip"]["analyzed_bpm"] is None
    assert store.get(project.id).tracks[-1].clips[0].analyzed_bpm is None
