import json
import os
import signal
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from bdf_studio.core.editing import update_track
from bdf_studio.core.fx_library import library_payload
from bdf_studio.core.models import Note, Project, Track, TrackType, VocalClip
from bdf_studio.core.render_fingerprint import vocal_render_input_hash
from bdf_studio.core.voice_library import VoiceLibrary, VoiceProfile, analyze_voice_quality
from bdf_studio.engines import soulx as soulx_module
from bdf_studio.engines.processes import CancellationToken, JobCancelled
from bdf_studio.engines.soulx import SoulXSingerEngine, prepare_normalized_reference
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.server import app as server_app


def _write_sine_wav(path: Path, freq_hz: float, *, duration_s: float = 0.8, sr: int = 24000, amp: float = 0.18) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(round(duration_s * sr)), dtype=np.float32) / float(sr)
    audio = (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)
    sf.write(str(path), audio, sr, subtype="PCM_16")
    return path


def _fake_soulx_repo(root: Path) -> Path:
    repo = root / "SoulX-Singer"
    (repo / "cli").mkdir(parents=True, exist_ok=True)
    (repo / "cli" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "cli" / "inference.py").write_text("# stub without build_model\n", encoding="utf-8")
    (repo / "cli" / "inference_svc.py").write_text("# stub without build_model\n", encoding="utf-8")
    phones_dir = repo / "soulxsinger" / "utils" / "phoneme"
    phones_dir.mkdir(parents=True, exist_ok=True)
    (phones_dir / "phone_set.json").write_text(
        json.dumps(["zh_ni3", "zh_hao3", "zh_feng1", "en_L", "en_AA1", "<SP>"]),
        encoding="utf-8",
    )
    ckpt_dir = repo / "pretrained_models" / "SoulX-Singer"
    ckpt_dir.mkdir(parents=True, exist_ok=True)
    (ckpt_dir / "model.pt").write_bytes(b"stub-svs")
    (ckpt_dir / "model-svc.pt").write_bytes(b"stub-svc")
    return repo


def _stub_preprocess_helpers(monkeypatch, engine: SoulXSingerEngine, tmp_path: Path) -> None:
    meta_file = tmp_path / "prompt_meta.json"
    meta_file.write_text(json.dumps([{"duration": "0.5", "phoneme": "zh_ni3"}]), encoding="utf-8")
    f0_file = tmp_path / "f0.npy"
    np.save(f0_file, np.full(40, 220.0, dtype=np.float32))
    monkeypatch.setattr(engine, "preprocess_reference", lambda *_args, **_kwargs: meta_file)
    monkeypatch.setattr(engine, "_extract_f0_with_preprocess", lambda *_args, **_kwargs: f0_file)


def _sample_vocal_track_project(ref_path: Path, pitch_shift: int = 0, auto_shift: bool = False) -> tuple[Project, Track]:
    project = Project(title="WarmTest", bpm=120, ppq=480)
    track = project.add_track(
        Track(
            name="Lead",
            type=TrackType.VOCAL,
            language="zh",
            reference_voice_path=str(ref_path),
            vocal_pitch_shift=pitch_shift,
            vocal_auto_shift=auto_shift,
        )
    )
    clip = VocalClip(name="Verse", start_ticks=0, duration_ticks=1920)
    track.vocal_clips = [clip]
    track.notes = [
        Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你", clip_id=clip.id),
        Note(start_ticks=480, duration_ticks=480, pitch=62, lyric="好", clip_id=clip.id),
    ]
    return project, track


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_warm_worker_reuse_mode_switch_vram_eviction_and_idle_timeout(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "soulx-cache"))
    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "mock")
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram.lock"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")

    repo = _fake_soulx_repo(tmp_path)
    ref_wav = _write_sine_wav(tmp_path / "ref.wav", 330.0)
    src_wav = _write_sine_wav(tmp_path / "src.wav", 261.63)
    vram = VRAMManager(budget_gb=12.0)
    engine = SoulXSingerEngine(repo_path=repo, device="cpu", vram=vram, warm_worker=True, idle_timeout_s=0.45)
    _stub_preprocess_helpers(monkeypatch, engine, tmp_path)

    try:
        project, track = _sample_vocal_track_project(ref_wav)

        out1 = engine.render_score(project, track, tmp_path / "out1.wav")
        assert out1.exists() and sf.info(str(out1)).frames > 0
        st1 = engine.worker_status()
        assert st1["alive"] is True
        assert st1["mode"] == "svs"
        assert st1["renders_completed"] == 1
        assert st1["warm_hits"] == 0
        pid1 = st1["pid"]
        assert isinstance(pid1, int)

        # Second SVS render must NOT self-evict via SVC hook and must reuse same worker PID.
        out2 = engine.render_score(project, track, tmp_path / "out2.wav")
        assert out2.exists()
        st2 = engine.worker_status()
        assert st2["alive"] is True
        assert st2["pid"] == pid1
        assert st2["renders_completed"] == 2
        assert st2["warm_hits"] == 1

        # Cross-engine VRAM acquisition evicts the resident SoulX worker cleanly.
        with vram.acquire("ace-step", estimated_gb=4.0):
            pass
        st_evicted = engine.worker_status()
        assert st_evicted["alive"] is False

        # Switching into SVC starts a resident SVC worker and second SVC call is a warm hit.
        svc1 = engine.convert_voice(src_wav, ref_wav, tmp_path / "svc1.wav", pitch_shift=2)
        svc2 = engine.convert_voice(src_wav, ref_wav, tmp_path / "svc2.wav", auto_shift=True)
        assert svc1.exists() and svc2.exists()
        st_svc = engine.worker_status()
        assert st_svc["alive"] is True
        assert st_svc["mode"] == "svc"
        assert st_svc["warm_hits"] >= 2

        # Idle timeout unloads worker automatically after 0.45s of inactivity.
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline and engine.worker_status()["alive"]:
            time.sleep(0.05)
        assert engine.worker_status()["alive"] is False
    finally:
        engine.shutdown()


def test_warm_worker_cancellation_kills_process_and_protocol_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "soulx-cache"))
    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "mock")
    monkeypatch.setenv("BDF_STUDIO_SOULX_MOCK_DELAY_S", "2.0")
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram.lock"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")

    repo = _fake_soulx_repo(tmp_path)
    ref_wav = _write_sine_wav(tmp_path / "ref.wav", 330.0)
    vram = VRAMManager(budget_gb=12.0)
    engine = SoulXSingerEngine(repo_path=repo, device="cpu", vram=vram, warm_worker=True, idle_timeout_s=30.0)
    _stub_preprocess_helpers(monkeypatch, engine, tmp_path)

    try:
        project, track = _sample_vocal_track_project(ref_wav)
        # Spawn resident worker with bounded delay so an active request outlives the 0.25s cancel trigger.
        monkeypatch.setenv("BDF_STUDIO_SOULX_MOCK_DELAY_S", "0.9")
        engine.render_score(project, track, tmp_path / "warm.wav")
        worker_pid = engine.worker_status()["pid"]
        assert isinstance(worker_pid, int) and _pid_alive(worker_pid)

        token = CancellationToken()

        def cancel_soon() -> None:
            time.sleep(0.25)
            token.cancel()

        import threading

        t = threading.Thread(target=cancel_soon, daemon=True)
        t.start()
        with pytest.raises(JobCancelled):
            engine.render_score(project, track, tmp_path / "cancelled.wav", cancellation=token)
        t.join(timeout=2.0)
        assert engine.worker_status()["alive"] is False
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _pid_alive(worker_pid):
            time.sleep(0.05)
        assert not _pid_alive(worker_pid)
    finally:
        engine.shutdown()

    # Now verify real-backend entrypoint mismatch emits protocol_fallback and cleanly falls back to CLI.
    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "real")
    monkeypatch.delenv("BDF_STUDIO_SOULX_MOCK_DELAY_S", raising=False)
    monkeypatch.delenv("BDF_STUDIO_SOULX_MOCK_DELAY_S", raising=False)
    cli_calls: list[list[str]] = []
    engine2 = SoulXSingerEngine(repo_path=repo, device="cpu", vram=VRAMManager(budget_gb=12.0), warm_worker=True)
    _stub_preprocess_helpers(monkeypatch, engine2, tmp_path)

    def fake_run_checked(cmd, _cancel, _cwd, _env, _label):
        cli_calls.append(list(cmd))
        save_dir = Path(cmd[cmd.index("--save_dir") + 1])
        save_dir.mkdir(parents=True, exist_ok=True)
        _write_sine_wav(save_dir / "generated.wav", 440.0, duration_s=0.4)

    monkeypatch.setattr("bdf_studio.engines.soulx._run_checked", fake_run_checked)
    try:
        project2, track2 = _sample_vocal_track_project(ref_wav, pitch_shift=-2, auto_shift=False)
        out = engine2.render_score(project2, track2, tmp_path / "fallback.wav")
        assert out.exists()
        assert len(cli_calls) == 1
        assert cli_calls[0][cli_calls[0].index("--pitch_shift") + 1] == "-2"
        assert "--auto_shift" not in cli_calls[0]
        assert engine2.worker_status()["alive"] is False

        # When pitch_shift == 0 and auto_shift == True, --auto_shift is passed cleanly.
        project3, track3 = _sample_vocal_track_project(ref_wav, pitch_shift=0, auto_shift=True)
        engine2.render_score(project3, track3, tmp_path / "fallback_auto.wav")
        assert "--auto_shift" in cli_calls[1]
    finally:
        engine2.shutdown()


def test_prepare_normalized_reference_boosts_quiet_and_preserves_healthy_and_placeholders(tmp_path: Path):
    cache_root = tmp_path / "cache"
    quiet_path = _write_sine_wav(tmp_path / "quiet.wav", 300.0, duration_s=1.0, sr=24000, amp=0.056)  # ~ -28 dBFS RMS
    healthy_path = _write_sine_wav(tmp_path / "healthy.wav", 300.0, duration_s=1.0, sr=24000, amp=0.178)  # ~ -18 dBFS RMS
    fake_path = tmp_path / "fake.wav"
    fake_path.write_bytes(b"wav")

    assert prepare_normalized_reference(healthy_path, cache_root=cache_root) == healthy_path
    assert prepare_normalized_reference(fake_path, cache_root=cache_root) == fake_path

    norm_path = prepare_normalized_reference(quiet_path, cache_root=cache_root)
    assert norm_path != quiet_path
    assert norm_path.exists()
    data, _sr = sf.read(str(norm_path), dtype="float32")
    rms_db = 20.0 * float(np.log10(np.sqrt(np.mean(np.square(data)))))
    peak = float(np.max(np.abs(data)))
    assert -19.0 <= rms_db <= -17.0
    assert peak <= 0.892

    # Content-addressed cache hit on second call
    assert prepare_normalized_reference(quiet_path, cache_root=cache_root) == norm_path


def test_voice_profile_pitch_range_backfill_fx_preset_and_fingerprint_parity(tmp_path: Path):
    wav_a3 = _write_sine_wav(tmp_path / "a3.wav", 220.0, duration_s=1.0, sr=24000, amp=0.2)
    wav_a4 = _write_sine_wav(tmp_path / "a4.wav", 440.0, duration_s=1.0, sr=24000, amp=0.2)

    q_a3 = analyze_voice_quality(wav_a3, 1.0, 24000)
    q_a4 = analyze_voice_quality(wav_a4, 1.0, 24000)
    assert abs(float(q_a3["pitch_median_midi"]) - 57.0) <= 0.6
    assert abs(float(q_a4["pitch_median_midi"]) - 69.0) <= 0.6

    # Lazy backfill of legacy custom voice profile without pitch range metadata
    lib = VoiceLibrary(tmp_path / "voices")
    legacy_profile = VoiceProfile(
        id="voice_legacy",
        name="Legacy",
        path=str(wav_a4),
        created_at=100.0,
        duration_seconds=1.0,
        sample_rate=24000,
        channels=1,
        voiced_seconds=0.95,
    )
    lib._save([legacy_profile])
    listed = lib.list()
    backfilled = next(v for v in listed if v.id == "voice_legacy")
    assert abs(float(backfilled.pitch_median_midi) - 69.0) <= 0.6

    # Vocal Polish preset exists in library chains and Track update_track validates bounds
    fx_data = library_payload(tmp_path / "fx_lib")
    polish = next((c for c in fx_data["chains"] if c["id"] == "openace_vocal_polish"), None)
    assert polish is not None
    assert [ef["type"] for ef in polish["effects"]] == [
        "vocal_eq",
        "little_deesser",
        "little_compressor",
        "little_reverb",
    ]

    proj, track = _sample_vocal_track_project(wav_a4)
    base_hash = vocal_render_input_hash(proj, track)
    update_track(proj, track.id, {"vocal_pitch_shift": -4, "vocal_auto_shift": False})
    assert track.vocal_pitch_shift == -4
    assert vocal_render_input_hash(proj, track) != base_hash
    update_track(proj, track.id, {"vocal_pitch_shift": 0, "vocal_auto_shift": True})
    auto_hash = vocal_render_input_hash(proj, track)
    assert auto_hash != base_hash
    with pytest.raises(ValueError, match="-12 and 12"):
        update_track(proj, track.id, {"vocal_pitch_shift": 15})
    with pytest.raises(ValueError, match="boolean"):
        update_track(proj, track.id, {"vocal_auto_shift": "yes"})

    # Verify exact Python <-> TypeScript renderFingerprint hash parity across shift/auto_shift
    frontend_dir = Path(__file__).resolve().parents[1] / "frontend"
    tsc_bin = frontend_dir / "node_modules" / "typescript" / "bin" / "tsc"
    out_dir = tmp_path / "ts_fp"
    subprocess.run(
        [
            "node",
            str(tsc_bin),
            "src/renderFingerprint.ts",
            "--outDir",
            str(out_dir),
            "--module",
            "commonjs",
            "--target",
            "es2020",
            "--skipLibCheck",
            "--ignoreConfig",
        ],
        cwd=str(frontend_dir),
        check=True,
    )
    js_proj = json.dumps(proj.model_dump(mode="json"))
    js_track_auto = json.dumps(track.model_dump(mode="json"))
    update_track(proj, track.id, {"vocal_pitch_shift": 3, "vocal_auto_shift": False})
    shifted_hash = vocal_render_input_hash(proj, track)
    js_track_shifted = json.dumps(track.model_dump(mode="json"))

    node_out = subprocess.run(
        [
            "node",
            "-e",
            (
                f"const fp = require({json.dumps(str(out_dir / 'renderFingerprint.js'))});"
                f"const p = {js_proj};"
                f"console.log(JSON.stringify([fp.vocalRenderInputHash(p, {js_track_auto}), fp.vocalRenderInputHash(p, {js_track_shifted})]));"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    ts_auto_hash, ts_shifted_hash = json.loads(node_out.stdout.strip())
    assert ts_auto_hash == auto_hash
    assert ts_shifted_hash == shifted_hash


def test_warm_worker_idle_clock_starts_after_host_output_adoption(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "soulx-cache"))
    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "mock")
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram.lock"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")

    repo = _fake_soulx_repo(tmp_path)
    ref_wav = _write_sine_wav(tmp_path / "ref.wav", 330.0)
    engine = SoulXSingerEngine(repo_path=repo, device="cpu", vram=VRAMManager(budget_gb=12.0), warm_worker=True, idle_timeout_s=0.2)
    _stub_preprocess_helpers(monkeypatch, engine, tmp_path)
    original_trim = soulx_module._trim_score_preroll

    def slow_trim(*args, **kwargs):
        # Torch import/cache cleanup and output adoption can legitimately exceed a
        # short idle timeout. The resident worker must not be torn down mid-render.
        time.sleep(0.35)
        return original_trim(*args, **kwargs)

    monkeypatch.setattr(soulx_module, "_trim_score_preroll", slow_trim)
    try:
        project, track = _sample_vocal_track_project(ref_wav)
        engine.render_score(project, track, tmp_path / "out.wav")
        assert engine.worker_status()["alive"] is True

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and engine.worker_status()["alive"]:
            time.sleep(0.05)
        assert engine.worker_status()["alive"] is False
    finally:
        engine._worker.unload()


def test_rest_soulx_worker_status_and_unload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_SOULX_CACHE", str(tmp_path / "soulx-cache"))
    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "mock")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")

    repo = _fake_soulx_repo(tmp_path)
    ref_wav = _write_sine_wav(tmp_path / "ref.wav", 330.0)
    vram = VRAMManager(budget_gb=12.0)
    engine = SoulXSingerEngine(repo_path=repo, device="cpu", vram=vram, warm_worker=True)
    _stub_preprocess_helpers(monkeypatch, engine, tmp_path)

    class _FakeService:
        def __init__(self, vocal_engine):
            self.vocal_engine = vocal_engine

    monkeypatch.setattr(server_app, "render_service", _FakeService(engine))
    monkeypatch.setattr(server_app, "vram_manager", vram)
    released_transcription_models = []
    monkeypatch.setattr(
        server_app,
        "release_cached_transcription_models",
        lambda: released_transcription_models.append(True),
    )

    try:
        project, track = _sample_vocal_track_project(ref_wav)
        engine.render_score(project, track, tmp_path / "warm_api.wav")

        client = TestClient(server_app.app)
        st = client.get("/api/system/soulx-worker")
        assert st.status_code == 200
        assert st.json()["alive"] is True
        assert st.json()["mode"] == "svs"

        unloaded = client.post("/api/system/soulx-worker/unload")
        assert unloaded.status_code == 200
        assert unloaded.json()["unloaded"] is True
        assert unloaded.json()["status"]["alive"] is False
        assert released_transcription_models == [True]
    finally:
        engine.shutdown()
        # Avoid unused import lint warning on signal while verifying signal exists on POSIX
        assert signal.SIGTERM is not None
