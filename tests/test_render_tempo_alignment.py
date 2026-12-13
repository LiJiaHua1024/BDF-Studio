import asyncio

import numpy as np
import soundfile as sf

from openace.core.models import AudioClip, RenderMode, TempoPoint, Track, TrackType
from openace.core.project_store import ProjectStore
from openace.server.render_service import RenderService


def test_fixture_separation_duration_uses_tempo_at_arrangement_start(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENACE_CI_SYNTH_FIXTURE", "1")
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
    monkeypatch.setenv("OPENACE_CI_SYNTH_FIXTURE", "1")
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
