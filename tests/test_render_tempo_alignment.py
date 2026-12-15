import asyncio

import numpy as np
import pytest
import soundfile as sf

from bdf_studio.core.models import (
    AudioClip,
    RenderJobStatus,
    RenderMode,
    TempoPoint,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server.render_service import RenderService


def test_fixture_separation_duration_uses_tempo_at_arrangement_start(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("tempo aligned separation")
    # 120 BPM for the first two beats (0–1s), then 60 BPM. A 1s stem
    # starting at tick 960 lasts 480 ticks, not the 960 ticks that a
    # zero-origin seconds inversion returns.
    project.tempo_map = [TempoPoint(ticks=0, bpm=120.0), TempoPoint(ticks=960, bpm=60.0)]
    project.bpm = 120.0
    track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
    sr = 24000
    source = tmp_path / "source.wav"
    t = np.arange(sr) / sr
    sf.write(source, 0.2 * np.sin(2 * np.pi * 440 * t).astype(np.float32), sr)
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=480)
    track.clips.append(clip)
    service.store.save(project)

    job = service.create_job(project.id, RenderMode.SEPARATE, source_audio=str(source), clip_id=clip.id)
    result = asyncio.run(service.run_separation(job.id, str(source)))
    assert result.status == "completed", result.error or result.message

    completion = service.store.get(project.id)
    separated = [item for item in completion.tracks for item in item.clips if item.created_by_job_id == job.id]
    assert len(separated) == 2
    assert {item.start_ticks for item in separated} == {960}
    assert {item.duration_ticks for item in separated} == {480}


def test_fixture_svc_duration_uses_tempo_at_arrangement_start(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("tempo aligned svc")
    project.tempo_map = [TempoPoint(ticks=0, bpm=120.0), TempoPoint(ticks=960, bpm=60.0)]
    project.bpm = 120.0
    track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
    sr = 24000
    source = tmp_path / "source.wav"
    reference = tmp_path / "reference.wav"
    t = np.arange(sr) / sr
    tone = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    sf.write(source, tone, sr)
    sf.write(reference, tone, sr)
    clip = AudioClip(path=str(source), start_ticks=960, duration_ticks=480)
    track.clips.append(clip)
    service.store.save(project)

    job = service.create_job(project.id, RenderMode.SVC, source_audio=str(source), reference_voice=str(reference), clip_id=clip.id)
    result = asyncio.run(service.run_svc(job.id, str(source), str(reference)))
    assert result.status == "completed", result.error or result.message

    completion = service.store.get(project.id)
    converted = [item for item in completion.tracks for item in item.clips if item.created_by_job_id == job.id and item.label.startswith("SVC: ")]
    assert len(converted) == 1
    assert converted[0].start_ticks == 960
    assert converted[0].duration_ticks == 480


def test_fixture_separation_does_not_follow_trimmed_source_span(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    project = store.create("separation immutable source span")
    track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
    source = tmp_path / "source.wav"
    sr = 8000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    sf.write(source, (np.sin(2 * np.pi * 220 * t) * 0.2).astype(np.float32), sr)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, offset_ticks=0, duration_ticks=1920))
    store.save(project)

    job = service.create_job(project.id, RenderMode.SEPARATE, source_audio=str(source), clip_id=track.clips[0].id)
    assert job.arrangement_start_ticks == 0
    assert job.source_start_s == pytest.approx(0.0)
    assert job.source_end_s == pytest.approx(2.0)

    edited = store.get(project.id)
    edited_clip = edited.track(track.id).clips[0]
    edited_clip.start_ticks += 480
    edited_clip.offset_ticks += 480
    edited_clip.duration_ticks -= 480
    store.save(edited)

    finished = asyncio.run(service.run_separation(job.id, str(source)))
    assert finished.status == RenderJobStatus.COMPLETED, finished.error
    completed_project = store.get(project.id)
    output_clips = [clip for item in completed_project.tracks for clip in item.clips if clip.created_by_job_id == job.id]
    assert output_clips
    assert {clip.start_ticks for clip in output_clips} == {0}


def test_fixture_separation_follows_pure_source_clip_move(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    project = store.create("separation pure move")
    track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
    source = tmp_path / "source.wav"
    sr = 8000
    t = np.arange(sr * 2, dtype=np.float32) / sr
    sf.write(source, (np.sin(2 * np.pi * 220 * t) * 0.2).astype(np.float32), sr)
    track.clips.append(AudioClip(path=str(source), start_ticks=0, offset_ticks=0, duration_ticks=1920))
    store.save(project)

    job = service.create_job(project.id, RenderMode.SEPARATE, source_audio=str(source), clip_id=track.clips[0].id)
    edited = store.get(project.id)
    edited.track(track.id).clips[0].start_ticks = 960
    store.save(edited)

    finished = asyncio.run(service.run_separation(job.id, str(source)))
    assert finished.status == RenderJobStatus.COMPLETED, finished.error
    completed_project = store.get(project.id)
    output_clips = [clip for item in completed_project.tracks for clip in item.clips if clip.created_by_job_id == job.id]
    assert output_clips
    assert {clip.start_ticks for clip in output_clips} == {960}
