"""Wave 2 remediation behavioral tests for Render Queue, CLI, and MCP.

All tests run cleanly on headless Linux hosts without external `ffmpeg` or `torch` binaries.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from bdf_studio import cli as cli_mod
from bdf_studio import mcp_server as mcp_mod
from bdf_studio.core import editing
from bdf_studio.core.models import (
    AudioClip,
    ChordClip,
    ChordEvent,
    MidiClip,
    MidiNote,
    Note,
    Project,
    RenderJob,
    RenderJobStatus,
    RenderMode,
    TempoPoint,
    Track,
    TrackType,
    UnisonVoice,
    VideoClip,
)
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.video_composer import resolve_video_composer_backend, video_composer_range
from bdf_studio.exporters.midi_lrc import export_midi
from bdf_studio.server import render_service as render_mod
from bdf_studio.server.bootstrap_manager import BootstrapInstallManager
from bdf_studio.server.events import EventBus
from bdf_studio.server.render_service import RenderService


def _write_sine_wav(path: Path, seconds: float = 1.0, sample_rate: int = 24000, freq: float = 220.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.linspace(0.0, seconds, max(1, int(round(seconds * sample_rate))), endpoint=False, dtype=np.float32)
    samples = 0.25 * np.sin(2.0 * np.pi * freq * t)
    sf.write(str(path), samples, sample_rate, subtype="PCM_24")
    return path


def _make_project_with_vocal(store: ProjectStore, title: str = "Wave2 Test") -> tuple[Project, Track]:
    project = store.create(title)
    vocal = project.add_track(Track(name="Lead Vocal", type=TrackType.VOCAL, language="en"))
    note = Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la")
    vocal.add_note(note)
    store.save(project)
    return project, vocal


def _make_service(
    store: ProjectStore,
    render_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    fixture: bool = True,
    flash_client=None,
) -> RenderService:
    if fixture:
        monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    else:
        monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
        monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    return RenderService(store, render_root, flash_client=flash_client)


# ---------------------------------------------------------------------------
# CHILD-COMPOSER-01
# ---------------------------------------------------------------------------


def test_video_composer_auto_backend_uses_flash_limit_when_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_CI_SYNTH_FIXTURE", raising=False)

    project = Project(title="Composer Limits")
    project.video_track.clip = VideoClip(
        path=str(tmp_path / "video.mp4"),
        start_ticks=0,
        duration_ticks=project.seconds_to_ticks(240.0),
        duration_seconds=240.0,
    )
    flash_running = SimpleNamespace(discover=lambda force=False: {"url": "http://127.0.0.1:8789"})
    flash_down = SimpleNamespace(discover=lambda force=False: None)

    assert resolve_video_composer_backend("auto", flash_client=flash_running) == "flash"
    assert resolve_video_composer_backend("auto", flash_client=flash_down) == "acestep"

    info = video_composer_range(
        project, use_loop=False, backend="auto", flash_client=flash_running
    )
    assert info["start_ticks"] == 0
    assert info["end_ticks"] > 0
    assert info["duration_seconds"] == pytest.approx(240.0)
    assert info["resolved_backend"] == "flash"

    with pytest.raises(ValueError, match="180-second"):
        video_composer_range(project, use_loop=False, backend="acestep", flash_client=flash_running)
    with pytest.raises(ValueError, match="180-second"):
        video_composer_range(project, use_loop=False, backend="auto", flash_client=flash_down)

    store = ProjectStore(tmp_path / "projects")
    saved = store.create("SVC Composer Cap")
    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=False, flash_client=flash_running)
    job = service.create_job(saved.id, RenderMode.TEXT2MUSIC, caption="epic", duration_seconds=240.0, music_backend="auto")
    assert job.engine == "ACE Music v1 Flash"

    with pytest.raises(ValueError, match="600 seconds"):
        service.create_job(saved.id, RenderMode.TEXT2MUSIC, caption="too long", duration_seconds=601.0, music_backend="auto")

    service.flash_client = flash_down
    with pytest.raises(ValueError, match="180 seconds"):
        service.create_job(saved.id, RenderMode.TEXT2MUSIC, caption="acestep cap", duration_seconds=240.0, music_backend="auto")


# ---------------------------------------------------------------------------
# CHILD-BOOTSTRAP-01, CHILD-BOOTSTRAP-02, CHILD-BOOTSTRAP-04
# ---------------------------------------------------------------------------


def test_bootstrap_cancel_kills_process_tree_and_allows_restart(tmp_path: Path) -> None:
    child_pid_file = tmp_path / "child.pid"
    ready_file = tmp_path / "ready.flag"
    script = (
        "import pathlib, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
        f"pathlib.Path({str(ready_file)!r}).write_text('ok', encoding='utf-8')\n"
        "p.wait()\n"
    )
    mgr = BootstrapInstallManager(
        repo_root=tmp_path,
        event_bus=None,
        command_builder=lambda **_kw: [sys.executable, "-c", script],
    )
    status = mgr.start(profile="vocal", install_deps=False)
    assert status["status"] == "running"

    deadline = time.monotonic() + 10.0
    while not ready_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready_file.exists()
    child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())

    def _pid_alive(pid: int) -> bool:
        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_uint(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    assert _pid_alive(child_pid), f"expected child pid {child_pid} to be alive before cancel()"

    cancelled = mgr.cancel()
    assert cancelled["status"] == "cancelled"
    assert mgr._thread is None or not mgr._thread.is_alive()

    dead = False
    for _ in range(40):
        if not _pid_alive(child_pid):
            dead = True
            break
        time.sleep(0.05)
    assert dead, f"child pid {child_pid} survived parent cancel()"

    restarted = BootstrapInstallManager(
        repo_root=tmp_path,
        event_bus=None,
        command_builder=lambda **_kw: [sys.executable, "-c", "print('[1/1] done')"],
    )
    assert restarted.start(profile="vocal", install_deps=False)["status"] == "running"
    restarted._thread.join(timeout=5.0)
    assert restarted.status_dict()["status"] == "completed"


def test_bootstrap_thread_start_failure_rolls_back_status(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mgr = BootstrapInstallManager(
        repo_root=tmp_path,
        event_bus=None,
        command_builder=lambda **_kw: [sys.executable, "-c", "print('ok')"],
    )
    real_start = threading.Thread.start

    def _boom(self_thread: threading.Thread) -> None:
        raise RuntimeError("cannot spawn thread")

    monkeypatch.setattr(threading.Thread, "start", _boom)
    with pytest.raises(RuntimeError, match="cannot spawn thread"):
        mgr.start(profile="vocal", install_deps=False)

    snap = mgr.status_dict()
    assert snap["status"] == "failed"
    assert mgr._thread is None
    assert mgr.cancel()["status"] == "failed"

    monkeypatch.setattr(threading.Thread, "start", real_start)
    started = mgr.start(profile="vocal", install_deps=False)
    assert started["status"] == "running"
    mgr._thread.join(timeout=5.0)


@pytest.mark.asyncio
async def test_event_bus_evicted_slow_subscriber_wakes_and_exits() -> None:
    bus = EventBus()
    q = bus.subscribe()
    for i in range(256):
        bus.publish("tick", {"index": i})
    assert q.full()
    bus.publish("overflow", {"index": 256})
    assert q.closed is True

    for _ in range(256):
        item = await q.get()
        assert item["type"] == "tick"

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(q.get(), timeout=1.0)

    q2 = bus.subscribe()
    getter = asyncio.create_task(q2.get())
    await asyncio.sleep(0.02)
    bus.unsubscribe(q2)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(getter, timeout=1.0)


# ---------------------------------------------------------------------------
# CHILD-MEDIA-01, CHILD-MEDIA-02, CHILD-MEDIA-03
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_svc_reanchors_notes_across_tempo_map(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Tempo Reanchor SVC")
    project.bpm = 120.0
    project.tempo_map = [
        TempoPoint(ticks=0, bpm=120.0),
        TempoPoint(ticks=960, bpm=180.0),
    ]
    source_wav = _write_sine_wav(tmp_path / "src.wav", seconds=1.5)
    ref_wav = _write_sine_wav(tmp_path / "ref.wav", seconds=1.0)
    src_track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    src_clip = AudioClip(path=str(source_wav), start_ticks=960, duration_ticks=1440)
    src_track.clips.append(src_clip)
    store.save(project)

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    # 0.5s at tick 0 (120 BPM) = 480 ticks; at tick 960 (180 BPM) = 720 ticks
    monkeypatch.setattr(
        "bdf_studio.importers.audio.audio_to_midi_notes",
        lambda *_a, **_kw: [Note(start_ticks=0, duration_ticks=480, pitch=62, lyric="a")],
    )
    monkeypatch.setattr(
        "bdf_studio.importers.audio.transcribe_lyric_words",
        lambda *_a, **_kw: ([{"text": "hello", "start": 0.0, "end": 0.45}], "en"),
    )
    captured_words: list[list[dict]] = []

    def _capture_assign(notes, words, *_a, **_kw):
        captured_words.append(words)
        return len(words)

    monkeypatch.setattr("bdf_studio.importers.audio.assign_lyrics_to_notes", _capture_assign)

    job = service.create_job(
        project.id,
        RenderMode.SVC,
        source_audio=str(source_wav),
        reference_voice=str(ref_wav),
        clip_id=src_clip.id,
        arrangement_start_ticks=960,
    )
    res = await service.run_svc(job.id, str(source_wav), str(ref_wav))
    assert res.status == RenderJobStatus.COMPLETED

    updated = store.get(project.id)
    vocal_track = next(t for t in updated.tracks if t.type == TrackType.VOCAL and t.created_by_job_id == job.id)
    assert vocal_track.notes[0].start_ticks == 960
    assert vocal_track.notes[0].duration_ticks == 720
    assert captured_words and captured_words[0][0]["start"] == pytest.approx(1.0)


def test_prepare_source_segment_input_falls_back_to_read_audio_for_non_soundfile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_m4a = tmp_path / "clip.m4a"
    fake_m4a.write_bytes(b"FAKE_M4A_BYTES")
    workdir = tmp_path / "work"

    real_info = sf.info
    monkeypatch.setattr(
        render_mod.sf,
        "info",
        lambda path: (_ for _ in ()).throw(RuntimeError("Format not recognised")) if str(path).endswith(".m4a") else real_info(path),
    )
    monkeypatch.setattr(
        render_mod,
        "read_audio",
        lambda _path: (np.ones(24000, dtype=np.float32) * 0.1, 24000),
    )

    out_full, dur_full = render_mod.prepare_source_segment_input(fake_m4a, workdir, None, None)
    assert out_full.exists()
    assert out_full.suffix == ".wav"
    assert dur_full == pytest.approx(1.0)

    out_slice, dur_slice = render_mod.prepare_source_segment_input(fake_m4a, workdir, 0.25, 0.75)
    assert out_slice.exists()
    assert dur_slice == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_run_separation_survives_optional_vocal_midi_extraction_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Sep MIDI Fallback")
    src = _write_sine_wav(tmp_path / "mix.wav", seconds=1.0)
    store.save(project)

    monkeypatch.setattr(
        render_mod,
        "vocal_midi_track_from_clip",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("no monophonic pitch")),
    )

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    job = service.create_job(
        project.id,
        RenderMode.SEPARATE,
        source_audio=str(src),
        auto_extract_vocal_midi=True,
    )
    res = await service.run_separation(job.id, str(src))
    assert res.status == RenderJobStatus.COMPLETED
    assert "Skipping auto_extract_vocal_midi" in caplog.text
    saved = store.get(project.id)
    assert len(saved.tracks) == 3
    assert len(saved.metadata["stem_separations"]) == 1
    assert "extracted_vocal_track_id" not in saved.metadata["stem_separations"][0]


# ---------------------------------------------------------------------------
# CHILD-PIPELINE-01, CHILD-PIPELINE-02, CHILD-PIPELINE-03, CHILD-PIPELINE-04, CHILD-PIPELINE-05
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_soulx_vocal_unison_resolves_builtin_default_references(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project, vocal = _make_project_with_vocal(store, "SoulX Unison Refs")
    vocal.vocal_engine = "soulx"
    vocal.unison_enabled = True
    vocal.unison_voices = [
        UnisonVoice(voice_id="zero-shot-reference", reference_voice_path=None, gain=1.0),
        UnisonVoice(voice_id="zero-shot-reference", reference_voice_path=None, gain=0.8),
    ]

    resolved_track = RenderService._with_resolved_vocal_reference(vocal)
    assert resolved_track.reference_voice_path is not None and Path(resolved_track.reference_voice_path).exists()
    assert all(v.reference_voice_path and Path(v.reference_voice_path).exists() for v in resolved_track.unison_voices)

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=False)
    seen_refs: list[Path | None] = []

    class _FakeSoulX:
        def render_score(self, proj, layer_track, out_wav, *, reference_voice=None, **_kw):
            seen_refs.append(reference_voice)
            _write_sine_wav(out_wav, seconds=0.5)

    service.vocal_engine = _FakeSoulX()
    out_wav = tmp_path / "out" / "unison.wav"
    await service._render_vocal_source("job-unison", project, vocal, out_wav, progress=lambda *_a: None)
    assert len(seen_refs) == 2
    assert all(ref is not None and ref.exists() for ref in seen_refs)


@pytest.mark.asyncio
async def test_diffsinger_unison_passes_distinct_voicebank_per_layer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project, vocal = _make_project_with_vocal(store, "DiffSinger Unison")
    vocal.vocal_engine = "diffsinger"
    vocal.diffsinger_voicebank_id = "vb-main"
    vocal.unison_enabled = True
    vocal.unison_voices = [
        UnisonVoice(voice_id="vb-soprano", reference_voice_path=None, gain=1.0),
        UnisonVoice(voice_id="vb-alto", reference_voice_path=None, gain=0.85),
    ]

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    seen_vbs: list[tuple[str | None, str]] = []

    class _FakeLibrary:
        def select_voicebank(self, voicebank_id: str = "", language: str = ""):
            vb_id = voicebank_id or "vb-main"
            return SimpleNamespace(id=vb_id, root_dir=tmp_path / vb_id)

    class _FakeDiffSinger:
        def synthesize(self, proj, layer_track, out_wav, *, voicebank_id="", **_kw):
            seen_vbs.append((voicebank_id, layer_track.diffsinger_voicebank_id))
            _write_sine_wav(out_wav, seconds=0.5)
            return SimpleNamespace(
                voicebank_id=voicebank_id or layer_track.diffsinger_voicebank_id,
                vocoder_id="nsf_hifigan",
                expression_mode="neural_variance",
                neural_channels=["pitd"],
                predicted_times=np.array([0.0, 0.5]),
                predicted_f0_hz=np.array([220.0, 220.0]),
                stage_timings_ms={},
            )

    service.diffsinger_library = _FakeLibrary()
    service.diffsinger_engine = _FakeDiffSinger()
    service.vocal_engine_name = "DiffSinger"

    out_wav = tmp_path / "out" / "ds_unison.wav"
    await service._render_vocal_source("job-ds", project, vocal, out_wav, progress=lambda *_a: None)
    assert seen_vbs == [("vb-soprano", "vb-soprano"), ("vb-alto", "vb-alto")]


@pytest.mark.asyncio
async def test_async_music_render_preserves_concurrent_user_edits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Original Title")
    store.save(project)

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)

    def _concurrent_edit_during_analyze(proj, clip):
        with render_mod.project_mutation_lock(store, project.id):
            latest = store.get(project.id)
            latest.title = "User Renamed Concurrent"
            latest.add_track(Track(name="User Concurrent Track", type=TrackType.AUDIO))
            store.save(latest)

    monkeypatch.setattr(render_mod, "auto_analyze_clip_on_placement", _concurrent_edit_during_analyze)

    job = service.create_job(project.id, RenderMode.TEXT2MUSIC, caption="ambient pad", duration_seconds=2.0)
    res = await service.run_music_generation(job.id, None, "ambient pad")
    assert res.status == RenderJobStatus.COMPLETED

    final = store.get(project.id)
    assert final.title == "User Renamed Concurrent"
    names = [t.name for t in final.tracks]
    assert "User Concurrent Track" in names
    assert any(t.created_by_job_id == job.id for t in final.tracks)


@pytest.mark.asyncio
async def test_flash_cover_and_enhance_slice_and_rebase_abc_for_nonzero_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Nonzero Flash ABC")
    project.bpm = 120.0
    vocal = project.add_track(Track(name="Lead", type=TrackType.VOCAL, language="en"))
    # At 120 BPM, 1920 ticks == 2.0 seconds, duration 960 ticks == 1.0 second
    vocal.add_note(Note(start_ticks=1920, duration_ticks=960, pitch=60, lyric="sky"))
    project.chord_track.clips.append(
        ChordClip(
            start_ticks=1920,
            duration_ticks=960,
            chords=[ChordEvent(start_ticks=0, duration_ticks=960, root=0, quality="maj")],
        )
    )
    src = _write_sine_wav(tmp_path / "full.wav", seconds=4.0)
    store.save(project)

    flash_up = SimpleNamespace(discover=lambda force=False: {"url": "http://127.0.0.1:8789"})
    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=False, flash_client=flash_up)
    captured_scores: list[dict] = []

    def _fake_flash(_client, out_wav, **kwargs):
        captured_scores.append({"score": kwargs.get("score"), "duration": kwargs.get("duration")})
        _write_sine_wav(out_wav, seconds=float(kwargs.get("duration") or 1.0))
        return {"session_id": "s1"}

    monkeypatch.setattr(render_mod, "generate_flash_audio_file", _fake_flash)

    job = service.create_job(
        project.id,
        RenderMode.MUSIC_ENHANCE,
        source_audio=str(src),
        caption="warm studio polish",
        start_s=2.0,
        end_s=3.0,
        arrangement_start_ticks=1920,
        music_backend="flash",
    )
    res = await service.run_music_generation(job.id, str(src), "warm studio polish", 2.0, 3.0)
    assert res.status == RenderJobStatus.COMPLETED
    assert len(captured_scores) == 1
    assert captured_scores[0]["score"] is not None
    assert '"Cmaj"C8' in captured_scores[0]["score"]


def test_prepare_music_enhancement_input_cleans_mixture_on_validation_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Cleanup Mix")
    src = _write_sine_wav(tmp_path / "clip.wav", seconds=2.0)
    t = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    t.clips.append(AudioClip(path=str(src), start_ticks=0, duration_ticks=1920))
    store.save(project)

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    monkeypatch.setattr(
        render_mod,
        "valid_user_keyscale",
        lambda _val: (_ for _ in ()).throw(ValueError("bad user key")),
    )

    with pytest.raises(ValueError, match="bad user key"):
        service.prepare_music_enhancement_input(project.id, 0.0, 1.0, "clean", key_override="INVALID")

    mix_dir = tmp_path / "renders" / project.id / "music_enhance_inputs"
    assert not list(mix_dir.glob("*.wav"))


# ---------------------------------------------------------------------------
# CHILD-QUEUE-01, CHILD-QUEUE-02, CHILD-QUEUE-03, CHILD-QUEUE-04
# ---------------------------------------------------------------------------


def test_jobs_ledger_multiwriter_merge_prevents_loss_and_status_regression(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Multiwriter Jobs")
    renders = tmp_path / "renders"

    svc_a = _make_service(store, renders, monkeypatch, fixture=True)
    svc_b = _make_service(store, renders, monkeypatch, fixture=True)

    job_a = svc_a.create_job(project.id, RenderMode.TEXT2MUSIC, caption="A", duration_seconds=2.0)
    job_b = svc_b.create_job(project.id, RenderMode.TEXT2MUSIC, caption="B", duration_seconds=2.0)

    with svc_a._state_lock:
        svc_a.jobs[job_a.id].status = RenderJobStatus.COMPLETED
        svc_a.jobs[job_a.id].progress = 1.0
        svc_a.jobs[job_a.id].finished_at = time.time()
    svc_a._persist_jobs(force_ids={job_a.id})

    with svc_b._state_lock:
        svc_b.jobs[job_a.id] = job_a.model_copy(deep=True)
        svc_b.jobs[job_b.id].status = RenderJobStatus.RUNNING
    svc_b._persist_jobs(force_ids={job_b.id})

    snap = svc_a.load_jobs_snapshot()
    assert set(snap.keys()) >= {job_a.id, job_b.id}
    assert snap[job_a.id].status == RenderJobStatus.COMPLETED
    assert snap[job_b.id].status == RenderJobStatus.RUNNING


@pytest.mark.asyncio
async def test_shutdown_and_flush_catch_asyncio_timeout_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)

    async def _raise_asyncio_timeout(awaitable, timeout=None):
        if hasattr(awaitable, "close"):
            awaitable.close()
        raise asyncio.TimeoutError("simulated 3.10 wait_for timeout")

    monkeypatch.setattr(render_mod.asyncio, "wait_for", _raise_asyncio_timeout)
    service._diag_tasks.add(asyncio.create_task(asyncio.sleep(0.05)))
    await service.flush_background_diagnostics(timeout=0.01)

    service._diag_tasks.add(asyncio.create_task(asyncio.sleep(0.05)))
    await service.shutdown(grace_timeout=0.01)


def test_vocal_reference_cache_token_varies_with_engine_voicebank_vocoder_and_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=False)

    track = Track(name="Vocal", type=TrackType.VOCAL, vocal_engine="soulx")
    service.vocal_engine = SimpleNamespace(model_dir="/models/soulx-v1", preset="hq")
    token_soulx_v1 = service._vocal_reference_cache_token(track)

    service.vocal_engine = SimpleNamespace(model_dir="/models/soulx-v2", preset="hq")
    token_soulx_v2 = service._vocal_reference_cache_token(track)
    assert token_soulx_v1 != token_soulx_v2

    class _FakeDSLib:
        def __init__(self, vb_id: str, voc_id: str) -> None:
            self.vb_id = vb_id
            self.voc_id = voc_id

        def select_voicebank(self, voicebank_id: str = "", language: str = ""):
            chosen = voicebank_id or self.vb_id
            return SimpleNamespace(id=chosen, root_dir=tmp_path / "vbs" / chosen)

        def resolve_vocoder_for_voicebank(self, vb, vocoder_id: str = ""):
            chosen = vocoder_id or self.voc_id
            return SimpleNamespace(id=chosen, root_dir=tmp_path / "vocs" / chosen)

    ds_track = Track(
        name="Vocal",
        type=TrackType.VOCAL,
        vocal_engine="diffsinger",
        diffsinger_voicebank_id="vb-alpha",
        diffsinger_vocoder_id="voc-1",
    )
    service.diffsinger_library = _FakeDSLib("vb-alpha", "voc-1")
    service.diffsinger_engine = SimpleNamespace(library=service.diffsinger_library, preset="fast")
    tok_ds_1 = service._vocal_reference_cache_token(ds_track)
    assert tok_ds_1 != token_soulx_v1

    ds_track_vb2 = ds_track.model_copy(update={"diffsinger_voicebank_id": "vb-beta"})
    assert service._vocal_reference_cache_token(ds_track_vb2) != tok_ds_1

    ds_track_voc2 = ds_track.model_copy(update={"diffsinger_vocoder_id": "voc-2"})
    assert service._vocal_reference_cache_token(ds_track_voc2) != tok_ds_1

    service.diffsinger_engine = SimpleNamespace(library=service.diffsinger_library, preset="ultra")
    assert service._vocal_reference_cache_token(ds_track) != tok_ds_1


def test_can_recover_repaint_with_omitted_optional_bounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Recover Repaint")
    src = _write_sine_wav(tmp_path / "repaint_src.wav", seconds=2.0)

    svc = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    job = RenderJob(
        project_id=project.id,
        mode=RenderMode.REPAINT,
        status=RenderJobStatus.RUNNING,
        source_audio=str(src),
        start_s=None,
        end_s=None,
    )
    svc.jobs[job.id] = job
    svc._persist_jobs(force_ids={job.id})

    svc_restarted = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    recovered = svc_restarted.recover_interrupted_jobs()
    assert [item.id for item in recovered] == [job.id]
    assert svc_restarted.jobs[job.id].status == RenderJobStatus.QUEUED


# ---------------------------------------------------------------------------
# CLI-EDIT-01, CLI-EDIT-03, CLI-EDIT-04, CLI-INTEROP-01..04
# ---------------------------------------------------------------------------


def _patch_cli_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ProjectStore:
    monkeypatch.setattr(cli_mod, "DATA", tmp_path)
    return ProjectStore(tmp_path / "projects")


def test_cli_add_note_rejects_overlapping_vocal_note(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    project = store.create("CLI Overlap")
    vocal = project.add_track(Track(name="Vocal", type=TrackType.VOCAL, language="en"))
    store.save(project)

    cli_mod.main(["add-note", project.id, vocal.id, "--start", "0", "--duration", "480", "--pitch", "60", "--lyric", "hello"])
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        cli_mod.main(["add-note", project.id, vocal.id, "--start", "240", "--duration", "480", "--pitch", "62", "--lyric", "world"])
    assert exc_info.value.code == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert "overlap" in err_payload["error"].lower()

    saved = store.get(project.id)
    assert len(saved.track(vocal.id).notes) == 1


def test_cli_set_tempo_and_signature_preserve_later_map_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    project = store.create("Preserve Maps")
    editing.set_tempo_map(project, 120.0, [{"ticks": 960, "bpm": 150.0, "curve": "step"}])
    editing.set_signature_map(project, {"numerator": 4, "denominator": 4}, [{"bar": 5, "numerator": 3, "denominator": 4}])
    store.save(project)

    cli_mod.main(["set-tempo", project.id, "--bpm", "105"])
    cli_mod.main(["set-signature", project.id, "--numerator", "6", "--denominator", "8"])
    capsys.readouterr()

    updated = store.get(project.id)
    assert updated.bpm == pytest.approx(105.0)
    assert len(updated.tempo_map) == 1
    assert updated.tempo_map[0].ticks == 960 and updated.tempo_map[0].bpm == pytest.approx(150.0)
    assert updated.time_signature.numerator == 6 and updated.time_signature.denominator == 8
    assert len(updated.signature_map) == 1
    assert updated.signature_map[0].bar == 5 and updated.signature_map[0].numerator == 3


def test_cli_midi_clip_accepts_json_file_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    project = store.create("CLI MIDI Clip JSON File")
    track = project.add_track(Track(name="Piano", type=TrackType.MIDI))
    clip = MidiClip(start_ticks=0, duration_ticks=1920)
    track.midi_clips.append(clip)
    store.save(project)

    notes_file = tmp_path / "notes.json"
    notes_file.write_text(json.dumps([{"start_ticks": 0, "duration_ticks": 480, "pitch": 64, "velocity": 100}]), encoding="utf-8")
    cli_mod.main(["midi-clip", project.id, "notes", "--clip", clip.id, "--notes-json", f"@{notes_file}"])

    patch_file = tmp_path / "patch.json"
    patch_file.write_text(json.dumps({"name": "FromFile"}), encoding="utf-8")
    cli_mod.main(["midi-clip", project.id, "update", "--clip", clip.id, "--patch-json", str(patch_file)])

    ctrl_file = tmp_path / "ctrl.json"
    ctrl_file.write_text(json.dumps([{"tick": 0, "value": 1024}]), encoding="utf-8")
    cli_mod.main(["midi-clip", project.id, "controllers", "--clip", clip.id, "--controller", "pitch_bend", "--points-json", f"@{ctrl_file}"])
    capsys.readouterr()

    saved = store.get(project.id)
    saved_clip = saved.track(track.id).midi_clips[0]
    assert saved_clip.name == "FromFile"
    assert len(saved_clip.notes) == 1 and saved_clip.notes[0].pitch == 64
    assert len(saved_clip.controller_curves["pitch_bend"]) == 1


def test_cli_chord_track_duplicate_respects_start_ticks_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    project = store.create("CLI Chord Duplicate 0")
    clip = ChordClip(
        start_ticks=1920,
        duration_ticks=1920,
        chords=[ChordEvent(start_ticks=0, duration_ticks=1920, root=0, quality="major")],
    )
    project.chord_track.clips.append(clip)
    store.save(project)

    cli_mod.main(["chord-track", project.id, "duplicate", "--clip", clip.id, "--start-ticks", "0"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["start_ticks"] == 0


def test_cli_import_midi_general_flag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    mid_path = tmp_path / "gm.mid"
    src_proj = Project(title="SrcGM", ppq=480, bpm=120.0)
    src_midi = src_proj.add_track(Track(name="Keys", type=TrackType.MIDI))
    src_midi.midi_clips.append(
        MidiClip(
            start_ticks=0,
            duration_ticks=480,
            notes=[MidiNote(start_ticks=0, duration_ticks=480, pitch=60, velocity=90)],
        )
    )
    export_midi(src_proj, mid_path)
    cli_mod.main(["import-midi", str(mid_path), "--general", "--title", "GM Import"])
    payload = json.loads(capsys.readouterr().out)
    saved = store.get(payload["id"])
    assert any(t.type == TrackType.MIDI and t.midi_clips for t in saved.tracks)


def test_cli_catalog_install_guards_category(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _patch_cli_store(monkeypatch, tmp_path)
    calls: list[str] = []

    class _FakeInstaller:
        def get_item(self, item_id: str):
            cats = {"sf-mini": "gm_soundfont", "ds-vb": "diffsinger_voicebank"}
            return SimpleNamespace(id=item_id, category=cats[item_id])

        def install_item(self, item_id: str, **_kw):
            calls.append(item_id)
            return {"id": item_id}

    fake_service = SimpleNamespace(catalog_installer=_FakeInstaller())
    monkeypatch.setattr(cli_mod, "services", lambda: (store, fake_service))

    with pytest.raises(SystemExit) as exc_sf:
        cli_mod.main(["soundfont", "install", "ds-vb"])
    assert exc_sf.value.code == 2
    assert "gm soundfont" in json.loads(capsys.readouterr().out)["error"].lower()

    with pytest.raises(SystemExit) as exc_ds:
        cli_mod.main(["diffsinger", "install", "sf-mini"])
    assert exc_ds.value.code == 2
    assert "diffsinger" in json.loads(capsys.readouterr().out)["error"].lower()
    assert calls == []


def test_cli_import_voice_rejects_blank_name_before_creating_orphan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_cli_store(monkeypatch, tmp_path)
    wav = _write_sine_wav(tmp_path / "voice.wav", seconds=1.0)
    with pytest.raises(SystemExit) as exc_info:
        cli_mod.main(["import-voice", str(wav), "--name", "   "])
    assert exc_info.value.code == 2
    assert "empty" in json.loads(capsys.readouterr().out)["error"].lower()
    custom_voices = [v for v in cli_mod.VoiceLibrary(tmp_path / "voices").list() if not v.id.startswith("premade-")]
    assert custom_voices == []


# ---------------------------------------------------------------------------
# MCP-TOOLS-02, MCP-TOOLS-05, MCP-TOOLS-07, MCP-TRANSPORT-01, MCP-TRANSPORT-02
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_render_task_cancellation_transitions_job_to_cancelled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("MCP Cancel")
    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    entered = asyncio.Event()
    release = asyncio.Event()

    monkeypatch.setattr(mcp_mod, "DATA", tmp_path)
    monkeypatch.setattr(mcp_mod, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(mcp_mod, "store", store)
    monkeypatch.setattr(mcp_mod, "render_service", service)

    async def _slow_runner(job_id: str, *_a, **_kw):
        job = service.jobs[job_id]
        job.status = RenderJobStatus.RUNNING
        service._publish_job(job)
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            service._cancel_job_on_task_cancel(job)
            raise

    monkeypatch.setattr(service, "run_music_generation", _slow_runner)

    task = asyncio.create_task(mcp_mod.text2music(project.id, "slow pad", 4.0))
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    snap = service.load_jobs_snapshot()
    assert len(snap) == 1
    assert next(iter(snap.values())).status == RenderJobStatus.CANCELED

    vocal_track = project.add_track(Track(name="V", type=TrackType.VOCAL, language="en"))
    vocal_track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
    store.save(project)
    entered_v = asyncio.Event()
    release_v = asyncio.Event()

    async def _slow_render_vocal(*_a, **_kw):
        entered_v.set()
        await release_v.wait()
        return {"engine_kind": "soulx", "engine_name": "fixture", "expression_mode": "post_render_dsp", "neural_channels": []}

    monkeypatch.setattr(service, "_render_vocal_source", _slow_render_vocal)
    vjob = service.create_job(project.id, RenderMode.SVS_SCORE, vocal_track.id)
    vtask = asyncio.create_task(service.run_vocal_render(vjob.id))
    await asyncio.wait_for(entered_v.wait(), timeout=2.0)
    vtask.cancel()
    with pytest.raises(asyncio.CancelledError):
        await vtask
    assert service.load_jobs_snapshot()[vjob.id].status == RenderJobStatus.CANCELED


@pytest.mark.asyncio
async def test_mcp_async_tools_preserve_concurrent_edits_and_organize_touches_updated_at(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = ProjectStore(tmp_path / "projects")
    project = store.create("MCP Lock Race")
    src = _write_sine_wav(tmp_path / "v.wav", seconds=1.0)
    audio_track = project.add_track(Track(name="Audio", type=TrackType.AUDIO))
    clip = AudioClip(path=str(src), start_ticks=0, duration_ticks=960)
    audio_track.clips.append(clip)
    store.save(project)

    service = _make_service(store, tmp_path / "renders", monkeypatch, fixture=True)
    monkeypatch.setattr(mcp_mod, "DATA", tmp_path)
    monkeypatch.setattr(mcp_mod, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(mcp_mod, "store", store)
    monkeypatch.setattr(mcp_mod, "render_service", service)

    def _fake_vocal_midi(analysis_proj, _clip):
        mcp_mod.add_track(project.id, "Concurrent MCP Track", track_type="audio")
        t = analysis_proj.add_track(Track(name="Vocal MIDI — v", type=TrackType.VOCAL, language="en"))
        t.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="la"))
        return t, {"note_count": 1}

    monkeypatch.setattr(mcp_mod, "vocal_midi_track_from_clip", _fake_vocal_midi)
    await mcp_mod.clip_vocal_to_midi(project.id, audio_track.id, clip.id)

    merged = store.get(project.id)
    track_names = [t.name for t in merged.tracks]
    assert "Concurrent MCP Track" in track_names
    assert "Vocal MIDI — v" in track_names
    assert merged.metadata["vocal_midi_conversions"][-1]["note_count"] == 1

    # Organize intentionally preserves updated_at (see test_project_organization.py).
    before_ts = merged.updated_at
    time.sleep(0.02)
    organized = json.loads(mcp_mod.organize_project(project.id, pinned=True, tags=["demo"], folders=["album"]))
    assert organized["updated_at"] == before_ts
    assert organized["metadata"]["pinned"] is True
    assert organized["metadata"]["tags"] == ["demo"]
    assert store.get(project.id).updated_at == before_ts


def test_mcp_transport_security_allows_configured_host_with_and_without_port() -> None:
    from mcp.server.transport_security import TransportSecurityMiddleware

    server = mcp_mod.build_mcp_server(host="192.168.1.50", port=9001)
    sec = server.settings.transport_security
    assert sec is not None
    assert sec.enable_dns_rebinding_protection is True
    assert "192.168.1.50" in sec.allowed_hosts
    assert "192.168.1.50:9001" in sec.allowed_hosts
    assert "192.168.1.50:*" not in sec.allowed_hosts
    assert "http://192.168.1.50" in sec.allowed_origins
    assert "http://192.168.1.50:9001" in sec.allowed_origins
    assert "http://192.168.1.50:*" not in sec.allowed_origins

    mw = TransportSecurityMiddleware(sec)
    assert mw._validate_host("192.168.1.50") is True
    assert mw._validate_host("192.168.1.50:9001") is True
    assert mw._validate_host("evil.example.com:9001") is False
    assert mw._validate_origin("http://192.168.1.50") is True
    assert mw._validate_origin("http://192.168.1.50:9001") is True
    assert mw._validate_origin("http://evil.example.com") is False

    ipv6_sec = mcp_mod.build_transport_security_settings(host="::1", port=8788)
    assert "[::1]" in ipv6_sec.allowed_hosts
    assert "[::1]:8788" in ipv6_sec.allowed_hosts
    assert "[::1]:*" not in ipv6_sec.allowed_hosts


def test_mcp_help_does_not_create_data_dirs_in_readonly_env(tmp_path: Path) -> None:
    readonly_parent = tmp_path / "readonly_parent"
    readonly_parent.mkdir(parents=True, exist_ok=True)
    readonly_parent.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        env = os.environ.copy()
        env["BDF_STUDIO_DATA_DIR"] = str(readonly_parent / "unwritable_data")
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; import bdf_studio.mcp_server as m; sys.argv=['bdf-mcp','--help']; m.main()",
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "bdf-mcp" in proc.stdout
        assert not (readonly_parent / "unwritable_data").exists()
    finally:
        readonly_parent.chmod(stat.S_IRWXU)
