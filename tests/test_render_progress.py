import asyncio

from bdf_studio.core.models import Note, RenderJobStatus, RenderMode
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.vocal_rendering import ClipLocalRenderUnsupported
from bdf_studio.server.render_service import RenderService


def test_fixture_vocal_render_publishes_truthful_stage_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("progress")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    service.store.save(project)
    events = []
    original_publish = service._publish_job

    def capture(job):
        events.append((job.progress, job.message, job.status))
        original_publish(job)

    service._publish_job = capture
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)

    result = asyncio.run(service.run_vocal_render(job.id))

    assert result.status == RenderJobStatus.COMPLETED
    messages = [message for _, message, _ in events]
    assert any("fixture vocal synthesis stage" in message for message in messages)
    assert any("applying expression and breath post-processing" in message for message in messages)
    assert any("writing acoustic diagnostic" in message for message in messages)
    progresses = [progress for progress, message, status in events if status == RenderJobStatus.RUNNING and "post-processing" in message or status == RenderJobStatus.RUNNING and "diagnostic" in message]
    assert progresses and max(progresses) >= 0.92
    assert events[-1][0] == 1.0


def test_fixture_clip_local_render_publishes_per_clip_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("clip progress")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.notes.append(Note(start_ticks=2880, duration_ticks=480, pitch=64, lyric="好"))
    service.store.save(project)
    project = service.store.get(project.id)
    clips = project.tracks[0].vocal_clips
    assert len(clips) == 2
    events = []
    original_publish = service._publish_job

    def capture(job):
        events.append((job.progress, dict(job.clip_progress), job.message, job.status))
        original_publish(job)

    service._publish_job = capture
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)

    result = asyncio.run(service.run_vocal_render(job.id))

    assert result.status == RenderJobStatus.COMPLETED
    clip_ids = [clip.id for clip in clips]
    assert result.clip_progress == {clip_id: 1.0 for clip_id in clip_ids}
    initialized = next((progress for _, progress, _, _ in events if set(progress) == set(clip_ids)), None)
    assert initialized == {clip_id: 0.0 for clip_id in clip_ids}
    for clip_id in clip_ids:
        values = [progress[clip_id] for _, progress, _, _ in events if clip_id in progress]
        assert values == sorted(values)
        assert values[-1] == 1.0
    assert any("cache reuse" in message or "complete" in message for _, _, message, _ in events)
    assert result.model_dump(mode="json")["clip_progress"][clip_ids[0]] == 1.0

    cache_events = []
    service._publish_job = lambda job: cache_events.append((dict(job.clip_progress), job.message)) or original_publish(job)
    cached_job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    cached = asyncio.run(service.run_vocal_render(cached_job.id))
    assert cached.status == RenderJobStatus.COMPLETED
    assert cached.clip_progress == {clip_id: 1.0 for clip_id in clip_ids}
    assert any("cache reuse" in message for _, message in cache_events)


def test_whole_track_fallback_leaves_clip_progress_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")

    def unsupported(project, track):
        raise ClipLocalRenderUnsupported("forced whole-track fallback for progress boundary test")

    monkeypatch.setattr("bdf_studio.server.render_service.build_vocal_clip_render_plan", unsupported)
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("whole-track progress")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    service.store.save(project)
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)

    result = asyncio.run(service.run_vocal_render(job.id))

    assert result.status == RenderJobStatus.COMPLETED
    assert result.clip_progress == {}


def test_requeue_recovery_clears_stale_clip_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("recover clip progress")
    track = project.tracks[0]
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    job.status = RenderJobStatus.RUNNING
    job.progress = 0.42
    job.clip_progress = {"stale-clip": 0.75}

    recovered = service.recover_interrupted_jobs()

    assert recovered == [job]
    assert job.status == RenderJobStatus.QUEUED
    assert job.progress == 0.0
    assert job.clip_progress == {}


def test_one_malformed_job_record_does_not_erase_valid_recovery_history(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("recover valid entries")
    track = project.tracks[0]
    service = RenderService(store, tmp_path / "renders")
    job = service.create_job(project.id, RenderMode.SVS_SCORE, track.id)
    service.jobs[job.id].status = RenderJobStatus.RUNNING
    service._publish_job(service.jobs[job.id])

    jobs_path = tmp_path / "renders" / "jobs.json"
    entries = json.loads(jobs_path.read_text(encoding="utf-8"))
    entries.append({"id": "job_bad", "project_id": project.id, "mode": "not-a-render-mode"})
    jobs_path.write_text(json.dumps(entries), encoding="utf-8")

    reloaded = RenderService(store, tmp_path / "renders")
    assert job.id in reloaded.jobs
    assert "job_bad" not in reloaded.jobs
    recovered = reloaded.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    assert reloaded.jobs[job.id].status == RenderJobStatus.QUEUED
