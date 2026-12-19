import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from bdf_studio.core.models import AudioClip, Note, RenderJobStatus, RenderMode, Track, TrackType
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines.processes import (
    CancellationToken,
    JobCancelled,
    run_cancellable,
    terminate_process_tree,
)
from bdf_studio.server.render_service import RenderService


def test_cancellable_subprocess_is_terminated():
    token = CancellationToken()
    started = time.time()
    result = {}

    def target():
        try:
            run_cancellable([sys.executable, "-c", "import time; time.sleep(30)"], token)
        except BaseException as exc:
            result["error"] = exc

    import threading
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    time.sleep(0.15)
    token.cancel()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert time.time() - started < 3
    assert isinstance(result.get("error"), JobCancelled)


@pytest.mark.skipif(not Path("/proc").exists(), reason="requires Linux /proc zombie state")
def test_sigkill_escalation_reaps_process_instead_of_leaving_zombie():
    process = subprocess.Popen(
        [sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"],
        start_new_session=True,
    )
    try:
        terminate_process_tree(process)
        assert process.returncode is not None
        proc_stat = Path(f"/proc/{process.pid}/stat")
        if proc_stat.exists():
            assert proc_stat.read_text(encoding="utf-8").split()[2] != "Z"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)


def test_cancellable_subprocess_raises_job_cancelled():
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        run_cancellable([sys.executable, "-c", "print('never')"], token)


def test_render_service_cancels_queued_job(tmp_path):
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cancel queued")
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)
    cancelled = service.cancel_job(job.id)
    assert cancelled.status == RenderJobStatus.CANCELED
    assert cancelled.message == "cancelled before engine start"
    reloaded = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    assert reloaded.jobs[job.id].status == RenderJobStatus.CANCELED


def test_concurrent_cancellation_token_creation_returns_one_shared_token(tmp_path):
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cancel token race")
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)

    class InstrumentedTokens(dict):
        def __init__(self):
            super().__init__()
            self.calls = 0
            self.entered = threading.Event()
            self.release = threading.Event()
            self.count_lock = threading.Lock()

        def get(self, key, default=None):
            with self.count_lock:
                call_index = self.calls
                self.calls += 1
            if call_index == 0:
                self.entered.set()
                if not self.release.wait(2):
                    raise AssertionError("test coordination timed out")
            return super().get(key, default)

    tokens = InstrumentedTokens()
    service._cancel_tokens = tokens
    results = {}

    def worker(name):
        results[name] = service.cancellation_token(job.id)

    first = threading.Thread(target=worker, args=("first",))
    second = threading.Thread(target=worker, args=("second",))
    first.start()
    assert tokens.entered.wait(1)
    second.start()
    time.sleep(0.1)
    calls_before_release = tokens.calls
    tokens.release.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert calls_before_release == 1
    assert results["first"] is results["second"]


def test_render_service_cancels_running_engine_subprocess(tmp_path):
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cancel running")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    service.store.save(project)

    class SlowEngine:
        def render_score(self, project, track, output_path, cancellation=None, progress=None):
            run_cancellable([sys.executable, "-c", "import time; time.sleep(30)"], cancellation)

    service.vocal_engine = SlowEngine()
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=track.id)

    async def run_test():
        task = asyncio.create_task(service.run_vocal_render(job.id))
        for _ in range(100):
            if service.jobs[job.id].status == RenderJobStatus.RUNNING:
                break
            await asyncio.sleep(0.01)
        assert service.jobs[job.id].status == RenderJobStatus.RUNNING
        started = time.time()
        service.cancel_job(job.id)
        result = await asyncio.wait_for(task, timeout=4)
        assert time.time() - started < 4
        return result

    result = asyncio.run(run_test())
    assert result.status == RenderJobStatus.CANCELED
    assert result.error is None
    assert result.message == "cancelled"


def test_cancel_endpoint_and_conflict_states(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    monkeypatch.setattr(app_module, "render_service", service)
    client = TestClient(app_module.app)
    project = service.store.create("cancel api")
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "canceled"
    assert client.post(f"/api/jobs/{job.id}/cancel").status_code == 409
    assert client.post("/api/jobs/job_missing/cancel").status_code == 404


def test_cli_cancel_queued_job_without_server(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    import bdf_studio.cli as cli

    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(cli, "server_cancel_job", lambda job_id: None)
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cli cancel")
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)

    cli.cmd_cancel_render_job(SimpleNamespace(job=job.id))
    output = capsys.readouterr().out
    assert '"status": "canceled"' in output
    reloaded = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    assert reloaded.jobs[job.id].status == RenderJobStatus.CANCELED


def test_job_persist_snapshot_does_not_walk_dict_while_create_inserts(tmp_path, monkeypatch):
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("job persist race")
    seed = service.create_job(project.id, mode=RenderMode.TEXT2MUSIC, caption="seed", duration_seconds=3.0)
    entered_values = threading.Event()
    release_values = threading.Event()

    class YieldingValues(dict):
        def values(self):
            first = True
            for value in super().values():
                if first:
                    entered_values.set()
                    if not release_values.wait(2):
                        raise AssertionError("test coordination timed out")
                    first = False
                yield value

    jobs = YieldingValues(service.jobs)
    service.jobs = jobs
    errors = []

    def persist():
        try:
            service._persist_jobs()
        except Exception as exc:
            errors.append(exc)

    creator_validating = threading.Event()
    original_get = service.store.get

    def slow_get(project_id):
        creator_validating.set()
        return original_get(project_id)

    monkeypatch.setattr(service.store, "get", slow_get)

    def create():
        try:
            service.create_job(project.id, mode=RenderMode.TEXT2MUSIC, caption="concurrent", duration_seconds=3.0)
        except Exception as exc:
            errors.append(exc)

    persister = threading.Thread(target=persist)
    persister.start()
    assert entered_values.wait(1)
    creator = threading.Thread(target=create)
    creator.start()
    assert creator_validating.wait(1)
    time.sleep(0.02)
    release_values.set()
    persister.join(timeout=3)
    creator.join(timeout=3)

    assert not persister.is_alive()
    assert not creator.is_alive()
    assert errors == []
    assert seed.id in service.jobs


def test_vocal_completion_save_commit_wins_over_late_cancellation(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cancel commit race")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", velocity=90))
    service.store.save(project)
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=track.id)

    original_save = service.store.save

    def cancel_inside_committed_save(next_project):
        service.cancel_job(job.id)
        return original_save(next_project)

    monkeypatch.setattr(service.store, "save", cancel_inside_committed_save)
    result = asyncio.run(service.run_vocal_render(job.id))

    completion = service.store.get(project.id)
    completed_track = completion.track(track.id)
    assert completed_track.render_path == result.output_path
    assert completed_track.render_fingerprint
    assert result.status == RenderJobStatus.COMPLETED
    assert result.message != "cancelled"


def test_vocal_completion_cancellation_before_integration_save_is_not_adopted(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    service = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    project = service.store.create("cancel before commit")
    track = project.tracks[0]
    track.notes.append(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", velocity=90))
    service.store.save(project)
    job = service.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=track.id)

    import bdf_studio.server.render_service as render_service_module

    original_hash = render_service_module.vocal_render_input_hash

    def cancel_before_commit(*args, **kwargs):
        digest = original_hash(*args, **kwargs)
        service.cancel_job(job.id)
        return digest

    monkeypatch.setattr(render_service_module, "vocal_render_input_hash", cancel_before_commit)
    result = asyncio.run(service.run_vocal_render(job.id))

    completion = service.store.get(project.id)
    completed_track = completion.track(track.id)
    assert result.status == RenderJobStatus.CANCELED
    assert result.message == "cancelled"
    assert not completed_track.render_path
    assert not completed_track.render_fingerprint


def _write_test_tone(path, seconds=1.0, sr=24000):
    import numpy as np
    import soundfile as sf

    t = np.arange(int(seconds * sr)) / sr
    sf.write(path, (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), sr)


def test_arrangement_ai_completion_save_commit_wins_over_late_cancellation(tmp_path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    import bdf_studio.server.render_service as render_service_module

    scenarios = []
    for mode in (RenderMode.TEXT2MUSIC, RenderMode.SEPARATE, RenderMode.SVC):
        root = tmp_path / mode.value
        root.mkdir()
        service = RenderService(ProjectStore(root / "projects"), root / "renders")
        project = service.store.create(f"cancel commit race {mode.value}")
        kwargs = {}
        if mode == RenderMode.TEXT2MUSIC:
            kwargs = {"caption": "fixture instrumental", "duration_seconds": 1.0, "arrangement_start_ticks": 0}
        else:
            source = root / "source.wav"
            reference = root / "reference.wav"
            _write_test_tone(source)
            _write_test_tone(reference)
            audio_track = next((item for item in project.tracks if item.type == TrackType.AUDIO), None)
            if audio_track is None:
                audio_track = project.add_track(Track(name="Source", type=TrackType.AUDIO))
            clip = AudioClip(path=str(source), start_ticks=0, duration_ticks=project.seconds_to_ticks(1.0))
            audio_track.clips.append(clip)
            service.store.save(project)
            kwargs = {"source_audio": str(source), "clip_id": clip.id}
            if mode == RenderMode.SVC:
                kwargs["reference_voice"] = str(reference)
        job = service.create_job(project.id, mode=mode, **kwargs)
        scenarios.append((mode, service, project.id, job, reference if mode == RenderMode.SVC else None))

    original_diagnostic = render_service_module.write_diagnostic
    current_target = []

    def cancel_during_post_commit_diagnostic(*args, **kwargs):
        original_diagnostic(*args, **kwargs)
        if current_target:
            service, job = current_target[0]
            if service.jobs[job.id].status == RenderJobStatus.RUNNING:
                service.cancel_job(job.id)

    monkeypatch.setattr(render_service_module, "write_diagnostic", cancel_during_post_commit_diagnostic)
    for mode, service, project_id, job, reference in scenarios:
        current_target[:] = [(service, job)]
        try:
            if mode == RenderMode.TEXT2MUSIC:
                result = asyncio.run(service.run_music_generation(job.id, job.source_audio, job.caption))
            elif mode == RenderMode.SEPARATE:
                result = asyncio.run(service.run_separation(job.id, job.source_audio or ""))
            else:
                result = asyncio.run(service.run_svc(job.id, job.source_audio or "", str(reference)))
        finally:
            current_target.clear()
        completion = service.store.get(project_id)
        adopted = [clip for track in completion.tracks for clip in track.clips if clip.created_by_job_id == job.id]
        assert adopted, f"{mode.value} did not commit arrangement media"
        assert result.status == RenderJobStatus.COMPLETED, f"{mode.value}: {result.status} {result.message}"
