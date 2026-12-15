"""M4.3 contract tests: sound loop/pool, speech storyboard, creative-library media samples."""

import asyncio
import os
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.audio import read_audio
from bdf_studio.core.models import AudioClip, RenderMode, Track, TrackType, VideoClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.sample_library import LocalSampleLibrary
from bdf_studio.core.sound_pool import (
    delete_pool_entry,
    load_pool_index,
    pool_root,
    rename_pool_entry,
    resolve_pool_audio,
)
from bdf_studio.core.soundloop import (
    apply_loop_ready_crossfade,
    beat_quantized_duration_seconds,
    loop_boundary_step,
    validate_loop_crossfade_ms,
)
from bdf_studio.core.speech import storyboard_rows_from_script, validate_storyboard_rows
from bdf_studio.server.render_service import RenderService

os.environ.setdefault("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")


def make_service(tmp_path):
    os.environ["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    store = ProjectStore(tmp_path / "projects")
    project = store.create("m43-test")
    project.bpm = 120
    store.save(project)
    return store, RenderService(store, tmp_path / "renders"), project


# ---------------------------------------------------------------- sound loop DSP

def test_loop_crossfade_exact_frames_and_wrap_continuity():
    sr = 44100
    loop_frames = sr  # 1 second loop
    rng = np.random.default_rng(7)
    source = (rng.standard_normal(loop_frames + int(0.25 * sr)) * 0.4).astype(np.float32)
    out = apply_loop_ready_crossfade(source, sr, loop_frames, 250.0)
    assert len(out) == loop_frames, "output must be exactly loop_frames"
    # frame 0 must be pure continuation material (cos(0)=1): the wrap is an exact natural continuation
    assert abs(float(out[0]) - float(source[loop_frames])) < 1e-6
    natural_continuation_step = abs(float(source[loop_frames]) - float(source[loop_frames - 1]))
    assert loop_boundary_step(out) == pytest.approx(natural_continuation_step, abs=1e-5)
    t = np.arange(loop_frames + 4410) / sr
    sine = (0.6 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    looped = apply_loop_ready_crossfade(sine, sr, loop_frames, 100.0)
    natural_step = 0.6 * 2 * np.pi * 220 / sr
    assert loop_boundary_step(looped) < natural_step * 1.5, "sine wrap should be near-perfect continuation"
    with pytest.raises(ValueError, match="between"):
        validate_loop_crossfade_ms(5.0)
    with pytest.raises(ValueError, match="between"):
        validate_loop_crossfade_ms(3000.0)
    with pytest.raises(ValueError, match="too long"):
        apply_loop_ready_crossfade(source, sr, loop_frames, 900.0)  # 900ms*2 > 1s loop


def test_loop_beat_quantization():
    quantized, beats = beat_quantized_duration_seconds(1.2, 120.0)
    assert beats == 3 and quantized == pytest.approx(1.5)
    quantized2, beats2 = beat_quantized_duration_seconds(2.0, 120.0)
    assert beats2 == 4 and quantized2 == pytest.approx(2.0)
    quantized3, beats3 = beat_quantized_duration_seconds(0.1, 120.0)
    assert beats3 == 1 and quantized3 == pytest.approx(0.5)
    with pytest.raises(ValueError):
        beat_quantized_duration_seconds(0, 120.0)
    with pytest.raises(ValueError):
        beat_quantized_duration_seconds(1.0, 0)


# ---------------------------------------------------------------- sound pool backend

def test_sound_loop_generation_and_pool_roundtrip(tmp_path):
    store, service, project = make_service(tmp_path)
    job = service.create_job(
        project.id,
        RenderMode.SOUND_GENERATE,
        caption="loop texture",
        start_s=0.0,
        end_s=1.2,
        arrangement_start_ticks=0,
        sound_loop_ready=True,
        sound_loop_crossfade_ms=250.0,
    )
    assert job.sound_loop_ready is True
    result = asyncio.run(service.run_music_generation(job.id, None, job.caption))
    assert result.status == "completed", result.error
    audio, sr = read_audio(Path(result.output_path))
    # 1.2s at 120bpm quantizes to 1.5s (3 beats)
    assert len(audio) / sr == pytest.approx(1.5, abs=0.001)
    # pool recorded exactly one durable entry with loop metadata at render_root.parent/sound_pool
    entries = load_pool_index(pool_root(service.render_root.parent, project.id))
    assert len(entries) == 1
    entry = entries[0]
    assert entry["loop_ready"] is True
    assert entry["loop_beats"] == 3
    assert float(entry["loop_crossfade_ms"]) == 250.0
    assert entry["prompt"] == "loop texture"
    stored_audio = resolve_pool_audio(pool_root(service.render_root.parent, project.id), entry["id"])
    assert stored_audio.exists(), "pool copy is immutable and durable"


def test_sound_pool_entry_lifecycle(tmp_path):
    store, service, project = make_service(tmp_path)
    job = service.create_job(
        project.id,
        RenderMode.SOUND_GENERATE,
        caption="pool lifecycle",
        start_s=0.0,
        end_s=1.0,
        arrangement_start_ticks=0,
    )
    result = asyncio.run(service.run_music_generation(job.id, None, job.caption))
    assert result.status == "completed", result.error
    root = pool_root(service.render_root.parent, project.id)
    entries = load_pool_index(root)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["prompt"] == "pool lifecycle"
    audio_path = resolve_pool_audio(root, entry["id"])
    assert audio_path.exists()
    renamed = rename_pool_entry(root, entry["id"], "renamed texture")
    assert renamed["name"] == "renamed texture"
    delete_pool_entry(root, entry["id"])
    assert load_pool_index(root) == []


# ---------------------------------------------------------------- speech storyboard core

def test_storyboard_row_validation():
    rows = validate_storyboard_rows([
        {"voice": "en_US-lessac-medium", "text": "hello", "speed": 1.5, "pitch": -2, "pause_after_ms": 300},
    ])
    assert rows[0].speed == 1.5 and rows[0].pause_after_ms == 300.0
    with pytest.raises(ValueError, match="no spoken text"):
        validate_storyboard_rows([{"voice": "en_US-lessac-medium", "text": " ", "speed": 1, "pitch": 0, "pause_after_ms": 0}])
    with pytest.raises(ValueError, match="speed"):
        validate_storyboard_rows([{"voice": "en_US-lessac-medium", "text": "hi", "speed": 3.0, "pitch": 0, "pause_after_ms": 0}])
    with pytest.raises(ValueError, match="pitch"):
        validate_storyboard_rows([{"voice": "en_US-lessac-medium", "text": "hi", "speed": 1, "pitch": 13, "pause_after_ms": 0}])
    with pytest.raises(ValueError, match="pause"):
        validate_storyboard_rows([{"voice": "en_US-lessac-medium", "text": "hi", "speed": 1, "pitch": 0, "pause_after_ms": 5001}])
    with pytest.raises(ValueError, match="unsupported Piper"):
        validate_storyboard_rows([{"voice": "nope", "text": "hi", "speed": 1, "pitch": 0, "pause_after_ms": 0}])
    many = [{"voice": v, "text": "hi", "speed": 1, "pitch": 0, "pause_after_ms": 0} for v in ["en_US-lessac-medium", "en_US-ryan-medium", "zh_CN-huayan-medium", "en_US-amy-medium", "zh_CN-chaowen-medium"]]
    with pytest.raises(ValueError, match="at most four"):
        validate_storyboard_rows(many)
    parsed = storyboard_rows_from_script("@en_US-lessac-medium Hi there. @zh_CN-huayan-medium 你好", "en_US-lessac-medium")
    assert len(parsed) == 2 and parsed[1]["voice"] == "zh_CN-huayan-medium" and parsed[0]["pause_after_ms"] == 160.0


def test_speech_storyboard_exact_pause_concatenation(tmp_path):
    store, service, project = make_service(tmp_path)
    rows = [
        {"voice": "en_US-lessac-medium", "text": "x" * 20, "speed": 1.0, "pitch": 0.0, "pause_after_ms": 400.0},
        {"voice": "en_US-lessac-medium", "text": "x" * 20, "speed": 1.0, "pitch": 0.0, "pause_after_ms": 0.0},
    ]
    job = service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="", arrangement_start_ticks=0, speech_rows=rows)
    assert len(job.speech_rows) == 2
    assert job.caption.startswith("@en_US-lessac-medium"), "caption is reconstructed for display durability"
    result = asyncio.run(service.run_music_generation(job.id, None, job.caption))
    assert result.status == "completed", result.error
    audio, sr = read_audio(Path(result.output_path))
    # fixture: 20 chars * 0.035 = 0.7s per row at 22050 sr. Expected: 0.7 + 0.4 pause + 0.7 = 1.8s
    assert len(audio) / sr == pytest.approx(1.8, abs=0.02)
    # no trailing pause inflation: compare against a trailing-pause variant
    rows_trailing = [rows[0], {**rows[1], "pause_after_ms": 900.0}]
    job2 = service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="", arrangement_start_ticks=0, speech_rows=rows_trailing)
    result2 = asyncio.run(service.run_music_generation(job2.id, None, job2.caption))
    audio2, sr2 = read_audio(Path(result2.output_path))
    assert abs(len(audio2) - len(audio)) / sr < 0.05, "final row pause must never inflate concatenated duration"


def test_speech_rows_validation_non_mutating(tmp_path):
    store, service, project = make_service(tmp_path)
    before = len(service.jobs)
    with pytest.raises(ValueError, match="pause"):
        service.create_job(project.id, RenderMode.SPEECH_GENERATE, caption="", arrangement_start_ticks=0, speech_rows=[{"voice": "en_US-lessac-medium", "text": "hi", "speed": 1, "pitch": 0, "pause_after_ms": 99999}])
    assert len(service.jobs) == before, "rejected rows must not create jobs"


# ---------------------------------------------------------------- creative library media samples

def _library_project(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("lib-test")
    project.bpm = 120
    audio_path = tmp_path / "source.wav"
    sf.write(str(audio_path), (np.ones((44100 * 4, 1)) * 0.1).astype(np.float32), 44100, subtype="PCM_24")
    video_path = tmp_path / "source.mp4"
    video_path.write_bytes(b"\x00" * 4096)
    track = Track(name="bed", type=TrackType.AUDIO)
    track.clips.append(AudioClip(path=str(audio_path), start_ticks=960, duration_ticks=1920, offset_ticks=240, label="bed"))
    project.tracks.append(track)
    project.video_track.clip = VideoClip(path=str(video_path), start_ticks=0, duration_ticks=3840, duration_seconds=8.0, width=1920, height=1080, has_audio=True, label="intro")
    store.save(project)
    return store, project, audio_path, video_path


def test_audio_sample_slice_exact_ticks_and_insert(tmp_path):
    store, project, audio_path, _ = _library_project(tmp_path)
    library = LocalSampleLibrary(tmp_path / "samples")
    clip = next(track for track in project.tracks if track.type == TrackType.AUDIO).clips[0]
    saved = library.save_audio_sample(project, clip.id, "slice", start_ticks=1440, end_ticks=1920)
    full = library._read(saved["id"])
    assert full["payload"]["slice_offset_ticks"] == 720, "240 base offset + 480 intersection offset"
    assert full["payload"]["slice_duration_ticks"] == 480
    stored = library.resolve_media_file(saved["id"])
    assert stored.exists() and stored.read_bytes() == audio_path.read_bytes(), "library copy is byte-exact"
    project2 = store.get(project.id)
    result = library.insert_audio_sample(project2, saved["id"], 4800)
    assert result["clip"].start_ticks == 4800
    assert result["clip"].duration_ticks == 480
    assert result["clip"].offset_ticks == 720
    assert result["clip"].path == str(stored), "placed clip references the immutable library copy"
    # whole-clip save without selection
    whole = library.save_audio_sample(project, clip.id, "whole")
    full_whole = library._read(whole["id"])
    assert full_whole["payload"]["slice_offset_ticks"] == 240
    assert full_whole["payload"]["slice_duration_ticks"] == 1920


def test_audio_sample_validation_loud(tmp_path):
    store, project, _, _ = _library_project(tmp_path)
    library = LocalSampleLibrary(tmp_path / "samples")
    clip = next(track for track in project.tracks if track.type == TrackType.AUDIO).clips[0]
    with pytest.raises(KeyError):
        library.save_audio_sample(project, "missing-clip", "x")
    with pytest.raises(ValueError, match="does not intersect"):
        library.save_audio_sample(project, clip.id, "x", start_ticks=99999, end_ticks=100000)
    with pytest.raises(ValueError, match="end after start"):
        library.save_audio_sample(project, clip.id, "x", start_ticks=1500, end_ticks=1000)
    with pytest.raises(KeyError):
        library.insert_audio_sample(project, "nonexistent", 0)
    video_saved = library.save_video_sample(project, "vid")
    with pytest.raises(ValueError, match="not an audio sample"):
        library.insert_audio_sample(project, video_saved["id"], 0)


def test_video_sample_roundtrip_and_occupied_rejection(tmp_path):
    store, project, _, _ = _library_project(tmp_path)
    library = LocalSampleLibrary(tmp_path / "samples")
    saved = library.save_video_sample(project, "intro template")
    assert saved["kind"] == "video" and saved["duration_seconds"] == pytest.approx(8.0)
    project2 = store.get(project.id)
    project2.video_track.clip = None
    result = library.insert_video_sample(project2, saved["id"], 960)
    assert result["clip"].start_ticks == 960
    assert project2.video_track.visible is True
    assert result["clip"].width == 1920 and result["clip"].has_audio is True
    with pytest.raises(ValueError, match="already holds a clip"):
        library.insert_video_sample(project2, saved["id"], 0)
    empty = ProjectStore(tmp_path / "other").create("empty")
    with pytest.raises(ValueError, match="no clip"):
        library.save_video_sample(empty, "x")


def test_media_sample_search_and_media_resolution(tmp_path):
    store, project, _, _ = _library_project(tmp_path)
    library = LocalSampleLibrary(tmp_path / "samples")
    clip = next(track for track in project.tracks if track.type == TrackType.AUDIO).clips[0]
    saved = library.save_audio_sample(project, clip.id, "percussive bed", tags=["drums", "loop"])
    hits = library.list_samples("drums")
    assert len(hits) == 1 and hits[0]["id"] == saved["id"]
    hits2 = library.list_samples("percussive")
    assert len(hits2) == 1
    assert library.list_samples("nonexistent-tag") == []
