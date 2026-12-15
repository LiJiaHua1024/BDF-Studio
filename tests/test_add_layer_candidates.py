import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as app_module
import bdf_studio.server.render_service as render_service_module
from bdf_studio.core.models import (
    AudioClip,
    Note,
    Project,
    RenderJobStatus,
    TempoPoint,
    Track,
    TrackType,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.acestep import ACEStepEngine
from bdf_studio.engines.fixture import FixtureMusicEngine
from bdf_studio.server.render_service import RenderService, derive_backing_reference_lyrics


def write_sine(path: Path, seconds: float = 8.0, sample_rate: int = 48000, frequency: float = 220.0) -> None:
    t = np.arange(int(seconds * sample_rate)) / sample_rate
    sf.write(str(path), (0.2 * np.sin(2 * np.pi * frequency * t)).astype(np.float32), sample_rate)


def make_project(store: ProjectStore, tmp_path: Path, seconds: float = 8.0, with_lyric: bool = True) -> Project:
    project = store.create("add-layer-test")
    source = tmp_path / f"{project.id}-source.wav"
    write_sine(source, seconds)
    audio = project.add_track(Track(name="Context", type=TrackType.AUDIO))
    audio.clips.append(AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(seconds)))
    vocal = project.tracks[0]
    if with_lyric:
        vocal.add_note(Note(start_ticks=project.seconds_to_ticks(2.0), duration_ticks=project.seconds_to_ticks(1.0), pitch=60, lyric="hello"))
    store.save(project)
    return project


class RecordingLayerEngine(FixtureMusicEngine):
    def __init__(self):
        self.layer_calls = []

    def instrument_layer(self, source_audio: Path, output_path: Path, track_name: str, caption: str, duration: float, bpm: float, lyrics: str = "", custom_instrument: str | None = None, repaint_start_s: float | None = None, repaint_end_s: float | None = None, cancellation=None, progress=None) -> Path:
        self.layer_calls.append({
            "source": Path(source_audio),
            "track": track_name,
            "duration": duration,
            "lyrics": lyrics,
            "custom_instrument": custom_instrument,
            "repaint_start_s": repaint_start_s,
            "repaint_end_s": repaint_end_s,
        })
        return super().instrument_layer(
            source_audio,
            output_path,
            track_name,
            caption,
            duration,
            bpm,
            lyrics=lyrics,
            custom_instrument=custom_instrument,
            repaint_start_s=repaint_start_s,
            repaint_end_s=repaint_end_s,
            cancellation=cancellation,
            progress=progress,
        )


def test_add_layer_candidates_stay_unplaced_and_commit_is_exact_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingLayerEngine()
    service.music_engine = recorder

    jobs = service.create_add_layer_candidate_jobs(
        project.id,
        "backing_vocals",
        "airy supportive harmony",
        2.0,
        4.0,
        use_full_project_context=False,
        candidate_count=2,
    )
    assert len(jobs) == 2
    assert len({job.id for job in jobs}) == 2
    assert len({job.candidate_index for job in jobs}) == 2
    assert {job.candidate_group_id for job in jobs} == {jobs[0].candidate_group_id}
    assert len({job.source_audio for job in jobs}) == 1
    assert all(job.mode == "add_layer" for job in jobs)
    assert all(job.lyrics == "hello" for job in jobs)
    context_info = sf.info(jobs[0].source_audio)
    assert context_info.frames / context_info.samplerate == pytest.approx(2.0, abs=0.001)
    context_audio, context_sr = sf.read(jobs[0].source_audio, always_2d=True)
    expected_t = 2.0 + np.arange(int(2.0 * context_sr)) / context_sr
    expected = (0.8 / np.sqrt(2.0)) * 0.2 * np.sin(2 * np.pi * 220.0 * expected_t)
    assert np.max(np.abs(context_audio[:, 0] - expected)) < 2e-5
    assert jobs[0].arrangement_start_ticks == project.seconds_to_ticks(2.0)

    before = store.get(project.id)
    before_track_count = len(before.tracks)
    results = [asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption)) for job in jobs]
    assert all(result.status == RenderJobStatus.COMPLETED for result in results)
    assert all("uncommitted candidate" in result.message for result in results)
    assert len(recorder.layer_calls) == 2
    assert all(call["source"] == Path(jobs[0].source_audio) for call in recorder.layer_calls)
    assert all(call["repaint_start_s"] is None and call["repaint_end_s"] is None for call in recorder.layer_calls)
    assert len({result.output_path for result in results}) == 2
    first_audio, first_sr = sf.read(results[0].output_path or "", always_2d=True)
    second_audio, second_sr = sf.read(results[1].output_path or "", always_2d=True)
    assert first_sr == second_sr
    assert np.max(np.abs(first_audio - second_audio)) > 1e-3
    unchanged = store.get(project.id)
    assert len(unchanged.tracks) == before_track_count
    assert not any(clip.created_by_job_id in {job.id for job in jobs} for track in unchanged.tracks for clip in track.clips)
    for result in results:
        info = sf.info(result.output_path)
        assert info.frames / info.samplerate == pytest.approx(2.0, abs=0.001)

    committed = service.commit_add_layer_candidate(jobs[0].id)
    clip = committed["clip"]
    track = committed["track"]
    assert committed["already_committed"] is False
    assert track.type == TrackType.ACCOMPANIMENT
    assert track.name == "ACE-Step Backing Vocals"
    assert track.created_by_job_id == jobs[0].id
    assert clip.created_by_job_id == jobs[0].id
    assert clip.start_ticks == project.seconds_to_ticks(2.0)
    assert clip.duration_ticks == project.seconds_to_ticks_from(clip.start_ticks, 2.0)
    assert clip.label == "Backing Vocals layer"

    again = service.commit_add_layer_candidate(jobs[0].id)
    assert again["already_committed"] is True
    assert again["clip"].id == clip.id
    assert len(store.get(project.id).tracks) == before_track_count + 1

    removed = store.get(project.id)
    removed.tracks = [item for item in removed.tracks if item.id != track.id]
    store.save(removed)
    recreated = service.commit_add_layer_candidate(jobs[0].id)
    assert recreated["already_committed"] is False
    assert recreated["clip"].id != clip.id
    assert recreated["clip"].start_ticks == clip.start_ticks
    assert len(store.get(project.id).tracks) == before_track_count + 1

    second = service.commit_add_layer_candidate(jobs[1].id)
    assert second["already_committed"] is False
    assert second["track"].id != track.id
    assert len(store.get(project.id).tracks) == before_track_count + 2


def test_add_layer_preserves_sub_millisecond_selection_and_repaint_times(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    project.bpm = 97.0
    store.save(project)
    service = RenderService(store, tmp_path / "renders")
    start = project.ticks_to_seconds(1)
    end = project.ticks_to_seconds(961)
    assert end - start >= 1.0
    assert start != round(start, 3)

    jobs = service.create_add_layer_candidate_jobs(
        project.id,
        layer_type="drums",
        caption="crisp exact-time drums",
        lyrics="",
        candidate_count=1,
        start_s=start,
        end_s=end,
        use_full_project_context=True,
    )
    job = jobs[0]
    assert job.start_s == pytest.approx(start, abs=1e-12)
    assert job.end_s == pytest.approx(end, abs=1e-12)
    assert job.duration_seconds == pytest.approx(end - start, abs=1e-12)

    captured = {}
    engine = service.music_engine
    original = engine.instrument_layer

    def capture(source_audio, output_path, track_name, caption, duration, bpm, **kwargs):
        captured.update({"duration": duration, **kwargs})
        return original(source_audio, output_path, track_name, caption, duration, bpm, **kwargs)

    monkeypatch.setattr(engine, "instrument_layer", capture)
    asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    context_info = sf.info(job.source_audio)
    context_seconds = context_info.frames / float(context_info.samplerate)
    assert captured["duration"] == pytest.approx(context_seconds, abs=1e-12)
    assert captured["repaint_start_s"] == pytest.approx(start, abs=1e-12)
    assert captured["repaint_end_s"] == pytest.approx(end, abs=1e-12)


def test_add_layer_commit_measures_real_output_through_tempo_map(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    project.tempo_map = [TempoPoint(ticks=960, bpm=60.0)]
    store.save(project)
    service = RenderService(store, tmp_path / "renders")

    job = service.create_add_layer_candidate_jobs(project.id, "drums", "tight dry drums", 2.0, 3.0, candidate_count=1)[0]
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    assert result.status == RenderJobStatus.COMPLETED
    committed = service.commit_add_layer_candidate(job.id)
    assert committed["clip"].start_ticks == 1440
    assert committed["clip"].duration_ticks == 480
    assert committed["clip"].duration_ticks == project.seconds_to_ticks_from(1440, 1.0)


def test_add_layer_queued_candidate_cancellation_is_durable_and_non_mutating(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    jobs = service.create_add_layer_candidate_jobs(project.id, "drums", "tight dry drums", 0.0, 1.0, candidate_count=2)
    track_count = len(store.get(project.id).tracks)

    cancelled = service.cancel_job(jobs[1].id)
    assert cancelled.status == RenderJobStatus.CANCELED
    assert service.jobs[jobs[0].id].status == RenderJobStatus.QUEUED
    reloaded = RenderService(store, tmp_path / "renders")
    assert reloaded.jobs[jobs[1].id].status == RenderJobStatus.CANCELED
    assert len(store.get(project.id).tracks) == track_count


def test_add_layer_commit_rejects_missing_or_corrupt_candidate_output_actionably(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_add_layer_candidate_jobs(project.id, "drums", "tight dry drums", 0.0, 1.0, candidate_count=1)[0]
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    assert result.status == RenderJobStatus.COMPLETED

    output = Path(result.output_path or "")
    output.write_bytes(b"not a wav file")
    with pytest.raises(ValueError, match="not a readable audio file"):
        service.commit_add_layer_candidate(job.id)
    output.unlink()
    with pytest.raises(ValueError, match="output file is missing"):
        service.commit_add_layer_candidate(job.id)
    assert not any(clip.created_by_job_id == job.id for track in store.get(project.id).tracks for clip in track.clips)


def test_add_layer_full_context_uses_repaint_region_and_crops_exact_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path, seconds=6.0, with_lyric=False)
    service = RenderService(store, tmp_path / "renders")
    recorder = RecordingLayerEngine()
    service.music_engine = recorder

    job = service.create_add_layer_candidate_jobs(
        project.id,
        "custom",
        "glassy sparse counterline",
        6.5,
        7.5,
        use_full_project_context=True,
        candidate_count=1,
        custom_instrument="glass harmonica",
    )[0]
    assert job.music_track == "custom"
    assert job.custom_instrument == "glass harmonica"
    assert job.use_full_project_context is True
    context_info = sf.info(job.source_audio)
    assert context_info.frames / context_info.samplerate == pytest.approx(7.5, abs=0.001)
    context_audio, context_sr = sf.read(job.source_audio, always_2d=True)
    assert np.max(np.abs(context_audio[: int(5.95 * context_sr)])) > 0.1
    assert np.max(np.abs(context_audio[int(6.01 * context_sr):])) == 0.0
    assert job.source_end_s == pytest.approx(7.5, abs=0.001)
    assert job.duration_seconds == pytest.approx(1.0)

    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    assert result.status == RenderJobStatus.COMPLETED
    assert len(recorder.layer_calls) == 1
    call = recorder.layer_calls[0]
    assert call["track"] == "custom"
    assert call["custom_instrument"] == "glass harmonica"
    assert call["duration"] == pytest.approx(7.5, abs=0.001)
    assert call["repaint_start_s"] == pytest.approx(6.5)
    assert call["repaint_end_s"] == pytest.approx(7.5)
    output_info = sf.info(result.output_path)
    assert output_info.frames / output_info.samplerate == pytest.approx(1.0, abs=0.001)


def test_acestep_custom_layer_config_injects_instrument_and_repaint_region(tmp_path, monkeypatch):
    source = tmp_path / "context.wav"
    write_sine(source, 2.0, sample_rate=24000)
    output = tmp_path / "out.wav"
    engine = ACEStepEngine(repo_path=tmp_path / "missing-acestep")
    captured = {}

    def fake_run(config, output_path, cancellation=None, progress=None, fit_duration=None):
        captured.update(config)
        sf.write(str(output_path), np.zeros(2400, dtype=np.float32), 24000)
        return output_path

    monkeypatch.setattr(engine, "_run_generation", fake_run)
    engine.instrument_layer(
        source,
        output,
        "custom",
        "sparse icy texture",
        2.345678,
        120.0,
        custom_instrument="glass harmonica",
        repaint_start_s=0.5,
        repaint_end_s=1.5,
    )
    assert captured["task_type"] == "lego"
    assert captured["duration"] == pytest.approx(2.345678, abs=1e-12)
    assert captured["instruction"] == "Generate the GLASS HARMONICA track based on the audio context:"
    assert "lego_track" not in captured
    assert captured["caption"] == "glass harmonica, sparse icy texture"
    assert captured["instrumental"] is True
    assert captured["lyrics"] == "[Instrumental]"
    assert captured["repainting_start"] == pytest.approx(0.5)
    assert captured["repainting_end"] == pytest.approx(1.5)


def test_backing_reference_lyrics_are_ordered_overlapping_nonempty_notes(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("lyric-derivation")
    vocal = project.tracks[0]
    one = project.seconds_to_ticks(1.0)
    two = project.seconds_to_ticks(2.0)
    three = project.seconds_to_ticks(3.0)
    vocal.add_note(Note(start_ticks=two, duration_ticks=one, pitch=60, lyric="  second  lyric  "))
    vocal.add_note(Note(start_ticks=one, duration_ticks=one, pitch=60, lyric="first"))
    vocal.add_note(Note(start_ticks=0, duration_ticks=one, pitch=60, lyric=" "))
    vocal.add_note(Note(start_ticks=three, duration_ticks=one, pitch=60, lyric="touching end excluded"))

    assert derive_backing_reference_lyrics(project, 1.5, 3.0) == "first second lyric"
    assert derive_backing_reference_lyrics(project, 3.0, 4.0) == "touching end excluded"
    assert derive_backing_reference_lyrics(project, 0.0, 1.0) == ""


def test_add_layer_validation_is_actionable_and_non_mutating(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    empty = store.create("add-layer-empty")
    service = RenderService(store, tmp_path / "renders")

    invalid_calls = [
        (dict(layer_type="custom", caption="style", start_s=0.0, end_s=1.0), "non-empty custom instrument"),
        (dict(layer_type="custom", caption="style", start_s=0.0, end_s=1.0, custom_instrument="bad\x01instrument"), "control characters"),
        (dict(layer_type="custom", caption="style", start_s=0.0, end_s=1.0, custom_instrument="bad\x85instrument"), "control characters"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=1.0, custom_instrument="taiko"), "Custom Add a Layer type"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=1.0, lyrics="words"), "Backing Vocals"),
        (dict(layer_type="vocals", caption="style", start_s=0.0, end_s=1.0), "supports backing_vocals"),
        (dict(layer_type="drums", caption=" ", start_s=0.0, end_s=1.0), "non-empty style caption"),
        (dict(layer_type="drums", caption="style", start_s=2.0, end_s=1.0), "end must be greater"),
        (dict(layer_type="drums", caption="style", start_s=-0.1, end_s=1.0), "start must be nonnegative"),
        (dict(layer_type="drums", caption="style", start_s=float("nan"), end_s=1.0), "finite arrangement time selection"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=float("inf")), "finite arrangement time selection"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=0.4), "between 1 and 120 seconds"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=120.1), "between 1 and 120 seconds"),
        (dict(layer_type="drums", caption="x" * 513, start_s=0.0, end_s=1.0), "at most 512 characters"),
        (dict(layer_type="custom", caption="style", start_s=0.0, end_s=1.0, custom_instrument="x" * 121), "at most 120 characters"),
        (dict(layer_type="custom", caption="x" * 410, start_s=0.0, end_s=1.0, custom_instrument="x" * 120), "combined custom-instrument/style caption"),
        (dict(layer_type="backing_vocals", caption="style", start_s=0.0, end_s=1.0, lyrics="x" * 4097), "at most 4096 characters"),
        (dict(layer_type="drums", caption="style", start_s=600.0, end_s=601.0, use_full_project_context=True), "600-second source limit"),
        (dict(layer_type="drums", caption="style", start_s=0.0, end_s=1.0, candidate_count=5), "between 1 and 4"),
    ]
    for kwargs, message in invalid_calls:
        before = len(service.jobs)
        with pytest.raises(ValueError, match=message):
            service.create_add_layer_candidate_jobs(project.id, **kwargs)
        assert len(service.jobs) == before
    with pytest.raises(ValueError, match="no active vocal lyrics overlap"):
        service.create_add_layer_candidate_jobs(empty.id, "backing_vocals", "style", 0.0, 1.0)
    with pytest.raises(ValueError, match="no audible audio"):
        service.create_add_layer_candidate_jobs(empty.id, "drums", "style", 0.0, 1.0)
    assert not (tmp_path / "renders" / project.id / "add_layer_inputs").exists()


def test_add_layer_full_project_rendered_context_over_limit_is_rejected_without_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")

    def fake_context_render(_project, output_path, **_kwargs):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        write_sine(output_path, 1.0)
        return output_path

    real_info = sf.info

    def fake_info(path):
        if str(path).endswith("-context.wav"):
            return SimpleNamespace(frames=int(600.01 * 48000), samplerate=48000)
        return real_info(path)

    monkeypatch.setattr(render_service_module, "render_master_context_input", fake_context_render)
    monkeypatch.setattr(render_service_module.sf, "info", fake_info)
    before = len(service.jobs)
    with pytest.raises(ValueError, match="600-second source limit"):
        service.create_add_layer_candidate_jobs(
            project.id,
            "drums",
            "tight dry drums",
            1.0,
            2.0,
            use_full_project_context=True,
        )
    assert len(service.jobs) == before
    assert not list((tmp_path / "renders" / project.id / "add_layer_inputs").glob("*-context.wav"))


def test_add_layer_jobs_persist_candidate_metadata_across_service_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = make_project(store, tmp_path)
    service = RenderService(store, tmp_path / "renders")
    job = service.create_add_layer_candidate_jobs(project.id, "synth", "wide pad", 1.0, 2.5, candidate_count=1)[0]

    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    reloaded = RenderService(store, tmp_path / "renders")
    recovered_job = reloaded.jobs[job.id]
    assert recovered_job.mode == "add_layer"
    assert recovered_job.music_track == "synth"
    assert recovered_job.candidate_group_id == job.candidate_group_id
    assert recovered_job.candidate_index == 1
    assert recovered_job.use_full_project_context is False
    assert recovered_job.arrangement_start_ticks == project.seconds_to_ticks(1.0)
    assert reloaded._can_recover(recovered_job)
    recovered = reloaded.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    assert recovered_job.status == RenderJobStatus.QUEUED
    assert recovered_job.message == "requeued after backend restart"
    result = asyncio.run(reloaded.recovery_coro(recovered[0]))
    assert result.status == RenderJobStatus.COMPLETED
    assert "uncommitted candidate" in result.message
    assert not any(clip.created_by_job_id == job.id for track in store.get(project.id).tracks for clip in track.clips)


def make_client(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    service = RenderService(store, tmp_path / "renders")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "render_service", service)
    return TestClient(app_module.app), store, service


def test_add_layer_fastapi_batch_commit_and_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    client, store, service = make_client(tmp_path, monkeypatch)
    project = make_project(store, tmp_path)

    before = len(service.jobs)
    response = client.post(
        f"/api/projects/{project.id}/render/add-layer/candidates",
        json={"layer_type": "custom", "caption": "style", "start_s": 0.0, "end_s": 1.0},
    )
    assert response.status_code == 422
    assert "non-empty custom instrument" in response.json()["detail"]
    assert len(service.jobs) == before

    enqueue_order = []
    monkeypatch.setattr(service, "enqueue_job", lambda job_id: enqueue_order.append(job_id))
    response = client.post(
        f"/api/projects/{project.id}/render/add-layer/candidates",
        json={"layer_type": "drums", "caption": "tight dry drums", "start_s": 0.0, "end_s": 1.0, "candidate_count": 1},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert len(payload["jobs"]) == 1
    job_id = payload["jobs"][0]["id"]
    assert payload["jobs"][0]["mode"] == "add_layer"
    assert enqueue_order == [job_id]

    # TestClient does not keep the endpoint event loop alive between requests long
    # enough to drain the production FIFO. The FIFO itself is covered elsewhere; here
    # execute the durable job directly so this test focuses on API validation/commit.
    job = service.jobs[job_id]
    result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
    assert result.status == RenderJobStatus.COMPLETED

    track_count_before = len(store.get(project.id).tracks)
    commit = client.post(f"/api/projects/{project.id}/render/add-layer/{job_id}/commit")
    assert commit.status_code == 200, commit.text
    committed = commit.json()
    assert committed["already_committed"] is False
    assert committed["clip"]["created_by_job_id"] == job_id
    assert committed["clip"]["start_ticks"] == 0
    assert len(store.get(project.id).tracks) == track_count_before + 1

    again = client.post(f"/api/projects/{project.id}/render/add-layer/{job_id}/commit")
    assert again.status_code == 200
    assert again.json()["already_committed"] is True
    assert len(store.get(project.id).tracks) == track_count_before + 1


def test_add_layer_cli_and_mcp_share_commit_atoms(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    data = tmp_path / "data"
    store = ProjectStore(data / "projects")
    project = make_project(store, tmp_path)

    env = os.environ.copy()
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    generate = subprocess.run(
        [
            sys.executable, "-m", "bdf_studio.cli", "add-layer-candidates", project.id,
            "--layer-type", "drums", "--caption", "tight dry drums",
            "--start-s", "0.0", "--end-s", "1.0", "--candidates", "1",
        ],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert generate.returncode == 0, generate.stderr + generate.stdout
    generated = json.loads(generate.stdout)
    job_id = generated["jobs"][0]["id"]
    assert generated["jobs"][0]["status"] == "completed"

    commit = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "commit-add-layer", job_id],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert commit.returncode == 0, commit.stderr + commit.stdout
    committed = json.loads(commit.stdout)
    assert committed["clip"]["created_by_job_id"] == job_id
    assert committed["clip"]["start_ticks"] == 0

    service = RenderService(store, data / "renders")
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "render_service", service)
    payload = json.loads(asyncio.run(mcp_module.add_layer_candidates(
        project.id,
        "synth",
        "wide pad",
        1.0,
        2.0,
        candidate_count=1,
    )))
    mcp_job_id = payload["jobs"][0]["id"]
    assert payload["jobs"][0]["status"] == "completed"
    committed_payload = json.loads(asyncio.run(mcp_module.commit_add_layer_candidate(mcp_job_id)))
    assert committed_payload["clip"]["created_by_job_id"] == mcp_job_id
    assert committed_payload["clip"]["start_ticks"] == project.seconds_to_ticks(1.0)
