from pathlib import Path

import numpy as np
import pytest

from bdf_studio.core.audio import read_audio, write_wav
from bdf_studio.core.consolidation import consolidate_project_clips, consolidate_track_clips
from bdf_studio.core.models import (
    AudioClip,
    EffectInstance,
    EQ3Band,
    EQ3Settings,
    Project,
    TimedLyric,
    Track,
    TrackType,
)


def tone(path, frequency=440.0, seconds=1.0, sample_rate=48000, amplitude=0.2):
    t = np.arange(int(seconds * sample_rate)) / sample_rate
    data = (amplitude * np.sin(2 * np.pi * frequency * t)).astype(np.float32)
    write_wav(path, np.stack([data, data], axis=1), sample_rate, normalize=False)
    return path


def rms(data):
    return float(np.sqrt(np.mean(np.square(data)))) if data.size else 0.0


def test_consolidate_preserves_gap_and_replaces_sources(tmp_path):
    project = Project(title="Consolidate", bpm=120)
    track = Track(name="Audio", type=TrackType.AUDIO)
    project.add_track(track)
    first = tone(tmp_path / "first.wav", 440)
    second = tone(tmp_path / "second.wav", 880)
    # At 120 BPM with 480ppq, 960 ticks are one second.
    clip1 = AudioClip(path=str(first), start_ticks=0, duration_ticks=960, label="first")
    clip2 = AudioClip(path=str(second), start_ticks=1440, duration_ticks=960, label="second")
    track.clips = [clip1, clip2]

    consolidated, output = consolidate_track_clips(project, track, [clip1.id, clip2.id], tmp_path / "out")

    assert output.exists()
    assert len(track.clips) == 1
    assert track.clips[0].id == consolidated.id
    assert consolidated.start_ticks == 0
    assert consolidated.duration_ticks == 2400
    assert consolidated.offset_ticks == 0
    assert consolidated.fade_in_ticks == 0
    assert consolidated.gain_db == 0
    data, sr = read_audio(output)
    assert sr == 48000
    assert len(data) == 120000
    assert rms(data[10000:40000]) > 0.05
    assert rms(data[54000:66000]) < 0.0002
    assert rms(data[74000:110000]) > 0.05
    assert consolidated.processing_history[0]["operation"] == "consolidate"
    assert consolidated.processing_history[0]["source_clip_ids"] == [clip1.id, clip2.id]


def test_consolidate_bakes_gain_and_fade_without_track_volume(tmp_path):
    project = Project(title="Consolidate gain", bpm=120)
    track = Track(name="Audio", type=TrackType.AUDIO, volume=0.25, pan=-1.0)
    project.add_track(track)
    source = tone(tmp_path / "source.wav", 440, amplitude=0.2)
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=960, gain_db=6.0, fade_in_ticks=480)
    track.clips = [clip]

    consolidated, output = consolidate_track_clips(project, track, [clip.id], tmp_path / "out")
    data, _ = read_audio(output)
    # Gain is baked (+6dB ≈ 2x), while low track volume/pan are not baked.
    assert float(np.max(np.abs(data[-48000:]))) > 0.35
    assert float(np.max(np.abs(data[-48000:, 0]))) == pytest.approx(float(np.max(np.abs(data[-48000:, 1]))), rel=1e-4)
    assert rms(data[1000:12000]) < rms(data[36000:47000]) * 0.45
    assert consolidated.processing_history[0]["not_baked"] == ["track_volume", "track_pan", "track_mix_automation", "track_insert_effects"]


def test_consolidate_does_not_double_bake_track_insert_effects(tmp_path):
    project = Project(title="Consolidate effects", bpm=120)
    track = Track(name="Audio", type=TrackType.AUDIO)
    track.effects.append(EffectInstance(eq3=EQ3Settings(low=EQ3Band(frequency_hz=440.0, gain_db=18.0, q=1.0))))
    project.add_track(track)
    source = tone(tmp_path / "source.wav", 440, amplitude=0.2)
    clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=960)
    track.clips = [clip]

    consolidated, output = consolidate_track_clips(project, track, [clip.id], tmp_path / "out")

    bounced, _ = read_audio(output)
    original, _ = read_audio(source)
    assert np.allclose(bounced[:len(original)], original, atol=2e-4)
    assert "track_insert_effects" in consolidated.processing_history[0]["not_baked"]


def test_consolidate_rejects_disabled_and_unselected_overlap(tmp_path):
    project = Project(title="Consolidate validation", bpm=120)
    track = Track(name="Audio", type=TrackType.AUDIO)
    project.add_track(track)
    source = tone(tmp_path / "source.wav")
    selected = AudioClip(path=str(source), start_ticks=0, duration_ticks=960)
    track.clips = [selected]

    selected.disabled = True
    with pytest.raises(ValueError, match="disabled"):
        consolidate_track_clips(project, track, [selected.id], tmp_path / "out")
    selected.disabled = False

    other = AudioClip(path=str(source), start_ticks=480, duration_ticks=960)
    track.clips.append(other)
    with pytest.raises(ValueError, match="unselected"):
        consolidate_track_clips(project, track, [selected.id], tmp_path / "out")

    other.duration_ticks = None
    with pytest.raises(ValueError, match="unselected"):
        consolidate_track_clips(project, track, [selected.id], tmp_path / "out")


def test_consolidate_remaps_trimmed_lyrics_into_baked_clip_time(tmp_path):
    project = Project(title="Consolidate lyrics", bpm=120)
    track = Track(name="Audio", type=TrackType.AUDIO)
    project.add_track(track)
    source = tone(tmp_path / "two-second.wav", 440, seconds=2.0)
    other_source = tone(tmp_path / "other.wav", 660)
    trimmed = AudioClip(
        path=str(source),
        start_ticks=0,
        duration_ticks=960,
        offset_ticks=960,
        transcribed_lyrics=[TimedLyric(text="trimmed", start=1.1, end=1.3), TimedLyric(text="outside", start=0.1, end=0.2)],
    )
    later = AudioClip(
        path=str(other_source),
        start_ticks=1440,
        duration_ticks=960,
        transcribed_lyrics=[TimedLyric(text="later", start=0.1, end=0.15)],
    )
    track.clips = [trimmed, later]

    consolidated, _output = consolidate_track_clips(project, track, [trimmed.id, later.id], tmp_path / "out")

    assert [(item.text, item.start, item.end) for item in consolidated.transcribed_lyrics] == [
        ("trimmed", 0.1, 0.3),
        ("later", 1.6, 1.65),
    ]


def test_consolidate_simultaneous_multi_track_selection_is_per_track_and_atomic(tmp_path):
    project = Project(title="Consolidate multi-track", bpm=120)
    first_track = project.add_track(Track(name="Audio A", type=TrackType.AUDIO))
    second_track = project.add_track(Track(name="Audio B", type=TrackType.ACCOMPANIMENT))
    source = tone(tmp_path / "source.wav", 330)
    first_clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=960)
    second_clip = AudioClip(path=str(source), start_ticks=480, duration_ticks=960)
    untouched = AudioClip(path=str(source), start_ticks=2880, duration_ticks=960)
    first_track.clips = [first_clip, untouched]
    second_track.clips = [second_clip]

    results = consolidate_project_clips(project, [first_clip.id, second_clip.id], tmp_path / "out")

    assert len(results) == 2
    by_track = {track.id: (track, clip, output) for track, clip, output in results}
    assert len(first_track.clips) == 2
    assert len(second_track.clips) == 1
    assert by_track[first_track.id][1].id in {clip.id for clip in first_track.clips}
    assert by_track[second_track.id][1].id == second_track.clips[0].id
    assert by_track[first_track.id][2] != by_track[second_track.id][2]
    assert untouched.id in {clip.id for clip in first_track.clips}

    valid_before = list(first_track.clips)
    vocal_track = project.add_track(Track(name="Vocal", type=TrackType.VOCAL))
    vocal_audio = AudioClip(path=str(source), start_ticks=0, duration_ticks=960)
    vocal_track.clips = [vocal_audio]
    with pytest.raises(ValueError, match="vocal/MIDI"):
        consolidate_project_clips(project, [first_track.clips[0].id, vocal_audio.id], tmp_path / "atomic-out")
    assert first_track.clips == valid_before
    assert vocal_track.clips == [vocal_audio]
    assert not (tmp_path / "atomic-out").exists()


def test_consolidate_cli_and_http_endpoints(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    media = tmp_path / "cli-src.wav"
    tone(media, 330)
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "data")
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"

    def cli(*args):
        result = subprocess.run([sys.executable, "-m", "bdf_studio.cli", *args], cwd=os.getcwd(), env=env, encoding="utf-8", capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)

    project = cli("create-project", "--title", "CLI consolidate")
    audio_track = cli("add-track", project["id"], "--name", "Audio", "--type", "audio")
    accompaniment_track = cli("add-track", project["id"], "--name", "Accompaniment", "--type", "accompaniment")
    first = cli("upsert-clip", project["id"], audio_track["id"], json.dumps({"path": str(media), "start_ticks": 0, "duration_ticks": 960}))
    second = cli("upsert-clip", project["id"], audio_track["id"], json.dumps({"path": str(media), "start_ticks": 1440, "duration_ticks": 960}))
    third = cli("upsert-clip", project["id"], accompaniment_track["id"], json.dumps({"path": str(media), "start_ticks": 480, "duration_ticks": 960}))
    consolidated = cli("consolidate-clips", project["id"], audio_track["id"], f"{first['id']},{second['id']},{third['id']}")
    assert consolidated["clip"]["duration_ticks"] == 2400
    assert consolidated["media"]["valid"] is True
    assert len(consolidated["results"]) == 2
    assert {row["track"]["id"] for row in consolidated["results"]} == {audio_track["id"], accompaniment_track["id"]}

    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    uploads = tmp_path / "api-uploads"
    uploads.mkdir()
    monkeypatch.setattr(app_module, "UPLOADS", uploads)
    store = ProjectStore(tmp_path / "api-projects")
    monkeypatch.setattr(app_module, "store", store)
    api_project = store.create("API consolidate")
    api_project.tracks = []
    api_track = Track(name="Audio", type=TrackType.AUDIO)
    api_project.add_track(api_track)
    api_track.clips = [
        AudioClip(path=str(media), start_ticks=0, duration_ticks=960),
        AudioClip(path=str(media), start_ticks=1440, duration_ticks=960),
    ]
    store.save(api_project)
    client = TestClient(app_module.app)
    response = client.post(f"/api/projects/{api_project.id}/tracks/{api_track.id}/clips/consolidate", json={"clip_ids": [item.id for item in api_track.clips]})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["clip"]["duration_ticks"] == 2400
    assert len(payload["track"]["clips"]) == 1
    assert Path(payload["clip"]["path"]).exists()

    multi_project = store.create("API multi consolidate")
    multi_project.tracks = []
    multi_a = multi_project.add_track(Track(name="Audio A", type=TrackType.AUDIO))
    multi_b = multi_project.add_track(Track(name="Audio B", type=TrackType.ACCOMPANIMENT))
    multi_a.clips = [AudioClip(path=str(media), start_ticks=0, duration_ticks=960)]
    multi_b.clips = [AudioClip(path=str(media), start_ticks=480, duration_ticks=960)]
    store.save(multi_project)
    response = client.post(f"/api/projects/{multi_project.id}/clips/consolidate", json={"clip_ids": [multi_a.clips[0].id, multi_b.clips[0].id]})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["results"]) == 2
    assert {row["track"]["id"] for row in payload["results"]} == {multi_a.id, multi_b.id}

    import bdf_studio.mcp_server as mcp

    monkeypatch.setattr(mcp, "store", store)
    mcp_project = store.create("MCP multi consolidate")
    mcp_project.tracks = []
    mcp_a = mcp_project.add_track(Track(name="Audio A", type=TrackType.AUDIO))
    mcp_b = mcp_project.add_track(Track(name="Audio B", type=TrackType.ACCOMPANIMENT))
    mcp_a.clips = [AudioClip(path=str(media), start_ticks=0, duration_ticks=960)]
    mcp_b.clips = [AudioClip(path=str(media), start_ticks=480, duration_ticks=960)]
    store.save(mcp_project)
    mcp_payload = json.loads(mcp.consolidate_clips(mcp_project.id, mcp_a.id, [mcp_a.clips[0].id, mcp_b.clips[0].id]))
    assert len(mcp_payload["results"]) == 2
    assert {row["track"]["id"] for row in mcp_payload["results"]} == {mcp_a.id, mcp_b.id}
