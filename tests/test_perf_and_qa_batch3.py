from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

import bdf_studio.cli as cli_module
import bdf_studio.mcp_server as mcp_module
import bdf_studio.server.app as server_app
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.enhance_replace import (
    apply_enhancement_replacement,
    snapshot_contributing_sources,
)
from bdf_studio.core.models import (
    AudioClip,
    ChordClip,
    ChordEvent,
    EnvelopePoint,
    Note,
    Project,
    RenderJob,
    RenderMode,
    Track,
    TrackType,
    VocalClip,
)
from bdf_studio.core.phonemes import japanese_moras
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.engines import diffsinger as ds_mod
from bdf_studio.engines.acestep_worker import AceStepWorkerManager, resolve_acestep_precision
from bdf_studio.engines.diffsinger import (
    DIFFSINGER_QUALITY_PRESETS,
    DiffSingerEngine,
    resolve_diffsinger_quality_steps,
)
from bdf_studio.engines.soulx_worker import (
    SoulXWorkerManager,
    _protect_vocoder_fp32,
    resolve_soulx_precision,
)
from bdf_studio.engines.vram import VRAMManager
from bdf_studio.exporters.master import export_stems_zip
from bdf_studio.server.render_service import RenderService, _safe_audio_duration_ticks


def _write_tone(path: Path, freq_hz: float = 220.0, *, duration_s: float = 1.0, sr: int = 24000, amp: float = 0.15) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(max(1, int(round(duration_s * sr))), dtype=np.float32) / float(sr)
    wav = (amp * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)
    sf.write(str(path), wav, sr, subtype="PCM_16")
    return path


def _fake_meta(name: str, shape: list) -> SimpleNamespace:
    return SimpleNamespace(name=name, shape=shape)


class _Batch3FakeDsSession:
    def __init__(self, kind: str, calls: list[tuple[str, dict]]) -> None:
        self.kind = kind
        self.calls = calls
        if kind == "linguistic":
            self._inputs = [_fake_meta("tokens", [1, "T"]), _fake_meta("languages", [1, "T"]), _fake_meta("word_div", [1, "W"]), _fake_meta("word_dur", [1, "W"]), _fake_meta("ph_dur", [1, "T"])]
            self._outputs = [_fake_meta("encoder_out", [1, "T", 16]), _fake_meta("x_masks", [1, "T"])]
        elif kind == "dur":
            self._inputs = [_fake_meta("encoder_out", [1, "T", 16]), _fake_meta("x_masks", [1, "T"]), _fake_meta("ph_midi", [1, "T"])]
            self._outputs = [_fake_meta("ph_dur_pred", [1, "T"])]
        elif kind == "pitch":
            self._inputs = [
                _fake_meta("encoder_out", [1, "T", 16]),
                _fake_meta("ph_dur", [1, "T"]),
                _fake_meta("note_midi", [1, "N"]),
                _fake_meta("note_dur", [1, "N"]),
                _fake_meta("pitch", [1, "F"]),
                _fake_meta("expr", [1, "F"]),
                _fake_meta("retake", [1, "F"]),
                _fake_meta("steps", []),
            ]
            self._outputs = [_fake_meta("pitch_pred", [1, "F"])]
        elif kind == "variance":
            self._inputs = [
                _fake_meta("encoder_out", [1, "T", 16]),
                _fake_meta("ph_dur", [1, "T"]),
                _fake_meta("pitch", [1, "F"]),
                _fake_meta("breathiness", [1, "F"]),
                _fake_meta("tension", [1, "F"]),
                _fake_meta("retake", [1, "F", 2]),
                _fake_meta("steps", []),
            ]
            self._outputs = [_fake_meta("breathiness_pred", [1, "F"]), _fake_meta("tension_pred", [1, "F"])]
        elif kind == "acoustic":
            self._inputs = [
                _fake_meta("tokens", [1, "T"]),
                _fake_meta("languages", [1, "T"]),
                _fake_meta("durations", [1, "T"]),
                _fake_meta("f0", [1, "F"]),
                _fake_meta("breathiness", [1, "F"]),
                _fake_meta("tension", [1, "F"]),
                _fake_meta("depth", []),
                _fake_meta("steps", [1]),
            ]
            self._outputs = [_fake_meta("mel", [1, "F", 64])]
        else:
            self._inputs = [_fake_meta("mel", [1, "F", 64]), _fake_meta("f0", [1, "F"])]
            self._outputs = [_fake_meta("waveform", [1, "S"])]

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def get_providers(self):
        return ["CPUExecutionProvider"]

    def run(self, _output_names, feeds):
        self.calls.append((self.kind, feeds))
        if self.kind == "linguistic":
            t_len = feeds["tokens"].shape[1]
            return [np.ones((1, t_len, 16), dtype=np.float32), np.ones((1, t_len), dtype=bool)]
        if self.kind == "dur":
            t_len = feeds["encoder_out"].shape[1]
            return [np.full((1, t_len), 10.0, dtype=np.float32)]
        if self.kind in {"pitch"}:
            f_len = feeds["pitch"].shape[1]
            base = float(feeds["note_midi"][0][0])
            return [np.full((1, f_len), base, dtype=np.float32)]
        if self.kind == "variance":
            f_len = feeds["pitch"].shape[1]
            return [np.zeros((1, f_len), dtype=np.float32), np.zeros((1, f_len), dtype=np.float32)]
        if self.kind == "acoustic":
            f_len = feeds["f0"].shape[1]
            return [np.ones((1, f_len, 64), dtype=np.float32)]
        f0 = feeds["f0"].reshape(-1)
        phases = np.cumsum(np.repeat(f0, 512) / 44100.0)
        return [(0.2 * np.sin(2.0 * np.pi * phases)).astype(np.float32).reshape(1, -1)]


def _build_local_ds_bank(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "character.yaml").write_text(yaml.safe_dump({"name": "Batch3Singer", "author": "Test"}, sort_keys=False), encoding="utf-8")
    (root / "phonemes.json").write_text(
        json.dumps({"SP": 0, "AP": 1, "ja/s": 2, "ja/a": 3, "ja/k": 4, "ja/u": 5, "ja/r": 6, "zh/n": 7, "zh/i": 8, "zh/h": 9, "zh/ao": 10}),
        encoding="utf-8",
    )
    (root / "languages.json").write_text(json.dumps({"zh": 1, "ja": 2}), encoding="utf-8")
    (root / "dsdict-zh.yaml").write_text(
        yaml.safe_dump({
            "symbols": [{"symbol": "zh/n", "type": "stop"}, {"symbol": "zh/i", "type": "vowel"}, {"symbol": "zh/h", "type": "stop"}, {"symbol": "zh/ao", "type": "vowel"}],
            "entries": [{"grapheme": "ni", "phonemes": ["zh/n", "zh/i"]}, {"grapheme": "hao", "phonemes": ["zh/h", "zh/ao"]}],
        }),
        encoding="utf-8",
    )
    (root / "dsdict-ja.yaml").write_text(
        yaml.safe_dump({
            "symbols": [{"symbol": "ja/s", "type": "stop"}, {"symbol": "ja/a", "type": "vowel"}, {"symbol": "ja/k", "type": "stop"}, {"symbol": "ja/u", "type": "vowel"}, {"symbol": "ja/r", "type": "stop"}],
            "entries": [{"grapheme": "sa", "phonemes": ["ja/s", "ja/a"]}, {"grapheme": "ku", "phonemes": ["ja/k", "ja/u"]}, {"grapheme": "ra", "phonemes": ["ja/r", "ja/a"]}],
        }),
        encoding="utf-8",
    )
    for model_file in ("acoustic.onnx", "linguistic.onnx", "dur.onnx", "pitch.onnx", "variance.onnx"):
        (root / model_file).write_bytes(b"FAKE_ONNX")
    voc = root / "vocoder"
    voc.mkdir(exist_ok=True)
    (voc / "model.onnx").write_bytes(b"FAKE_VOCODER")
    (voc / "vocoder.yaml").write_text(
        yaml.safe_dump({
            "name": "LocalVocoder",
            "model": "model.onnx",
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 64,
            "mel_fmin": 40.0,
            "mel_fmax": 16000.0,
            "mel_base": "e",
            "mel_scale": "slaney",
        }),
        encoding="utf-8",
    )
    (root / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "linguistic": "linguistic.onnx",
            "dur": "dur.onnx",
            "pitch": "pitch.onnx",
            "variance": "variance.onnx",
            "vocoder": "vocoder",
            "phonemes": "phonemes.json",
            "languages": "languages.json",
            "hidden_size": 16,
            "sample_rate": 44100,
            "hop_size": 512,
            "win_size": 2048,
            "fft_size": 2048,
            "num_mel_bins": 64,
            "mel_fmin": 40.0,
            "mel_fmax": 16000.0,
            "mel_base": "e",
            "mel_scale": "slaney",
            "use_continuous_acceleration": True,
            "use_breathiness_embed": True,
            "use_tension_embed": True,
            "predict_dur": True,
        }),
        encoding="utf-8",
    )
    return root


def test_render_job_stage_timings_async_diagnostics_and_snapshot_jobs(tmp_path: Path, monkeypatch):
    job = RenderJob(id="j1", mode=RenderMode.SVS_SCORE, project_id="p1")
    assert job.stage_timings_ms == {}

    monkeypatch.setenv("BDF_STUDIO_CI_SYNTH_FIXTURE", "1")
    monkeypatch.setenv("BDF_STUDIO_ASYNC_DIAGNOSTICS", "auto")
    svc = RenderService(ProjectStore(tmp_path / "projects"), tmp_path / "renders")
    assert svc._use_async_diagnostics() is False

    monkeypatch.setenv("BDF_STUDIO_ASYNC_DIAGNOSTICS", "1")
    assert svc._use_async_diagnostics() is True

    svc.fixture_mode = False
    monkeypatch.setenv("BDF_STUDIO_ASYNC_DIAGNOSTICS", "auto")
    assert svc._use_async_diagnostics() is True
    monkeypatch.setenv("BDF_STUDIO_ASYNC_DIAGNOSTICS", "0")
    assert svc._use_async_diagnostics() is False

    svc._record_stage_timing(job, "infer_ms", 12.345)
    svc.jobs[job.id] = job
    assert [j.id for j in svc.snapshot_jobs()] == ["j1"]
    assert svc.get_job_snapshot("j1") is job
    assert job.stage_timings_ms["infer_ms"] == 12.35

    diag_out = tmp_path / "diag.png"

    async def _run_bg():
        def _write_png():
            diag_out.write_bytes(b"PNG")

        svc._spawn_background_diagnostic(svc._run_simple_diagnostic_bg(job, diag_out, _write_png))
        await svc.flush_background_diagnostics(timeout=2.0)

    asyncio.run(_run_bg())
    assert diag_out.is_file()
    assert job.diagnostic_path == str(diag_out)
    assert "diagnostics_ms" in job.stage_timings_ms


def test_acestep_warm_worker_reuse_nan_fallback_precision_and_rest_api(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_PRECISION", raising=False)
    assert resolve_acestep_precision("cuda", "auto", is_cuda_available=True, sm_major=7) == ("float32", "fp32")
    assert resolve_acestep_precision("cuda", "bf16", is_cuda_available=True, sm_major=7) == ("float32", "fp32")
    assert resolve_acestep_precision("cuda", "bf16", is_cuda_available=True, sm_major=8) == ("bfloat16", "bf16")
    assert resolve_acestep_precision("cuda", "auto", is_cuda_available=True, sm_major=8) == (None, "auto")
    assert resolve_acestep_precision("cpu", "auto", is_cuda_available=False, sm_major=None) == ("float32", "fp32")

    repo = tmp_path / "ACE-Step-1.5"
    repo.mkdir()
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_WORKER_BACKEND", "mock")
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_PRECISION", "bf16")
    mgr = AceStepWorkerManager(repo, device="cpu", idle_timeout_s=30.0)
    try:
        save1 = tmp_path / "out1"
        res1 = mgr.request({"op": "generate", "config": {"task_type": "text2music", "device": "cpu", "duration": 1.0, "save_dir": str(save1)}})
        assert res1["ok"] is True
        assert res1["warm_hit"] is False
        assert res1["stage_timings_ms"]["load_ms"] >= 0.0
        pid1 = res1["pid"]

        save2 = tmp_path / "out2"
        res2 = mgr.request({"op": "generate", "config": {"task_type": "text2music", "device": "cpu", "duration": 1.0, "save_dir": str(save2)}})
        assert res2["ok"] is True
        assert res2["warm_hit"] is True
        assert res2["pid"] == pid1
        assert res2["stage_timings_ms"]["load_ms"] == 0.0
        st = mgr.status()
        assert st["alive"] is True
        assert st["warm_hits"] == 1
        assert st["renders_completed"] == 2

        monkeypatch.setenv("BDF_STUDIO_ACESTEP_MOCK_NAN_ONCE", "1")
        nan_mgr = AceStepWorkerManager(repo, device="cpu", idle_timeout_s=30.0)
        try:
            res_nan = nan_mgr.request({"op": "generate", "config": {"task_type": "text2music", "device": "cpu", "duration": 1.0, "save_dir": str(tmp_path / "out_nan")}})
            assert res_nan["ok"] is True
            assert res_nan["precision_fallback"] == "float32"
            assert res_nan["precision"] == "fp32"
            assert Path(res_nan["output_path"]).is_file()
        finally:
            nan_mgr.unload()

        fake_engine = SimpleNamespace(
            worker_status=mgr.status,
            unload_worker=mgr.unload,
        )
        fake_svc = SimpleNamespace(music_engine=fake_engine)
        fake_vram = VRAMManager(budget_gb=12.0)
        monkeypatch.setattr(server_app, "render_service", fake_svc)
        monkeypatch.setattr(server_app, "vram_manager", fake_vram)
        client = TestClient(server_app.app)
        resp_get = client.get("/api/system/acestep-worker")
        assert resp_get.status_code == 200
        assert resp_get.json()["alive"] is True

        resp_unload = client.post("/api/system/acestep-worker/unload")
        assert resp_unload.status_code == 200
        assert resp_unload.json()["unloaded"] is True
        assert resp_unload.json()["status"]["alive"] is False
    finally:
        mgr.unload()


def test_soulx_precision_policy_vocoder_fp32_and_mock_silence_fallback(tmp_path: Path, monkeypatch):
    assert resolve_soulx_precision("cuda", "auto", is_cuda_available=True, sm_major=8) == ("bf16", False)
    assert resolve_soulx_precision("cuda", "auto", is_cuda_available=True, sm_major=7) == ("fp32", False)
    assert resolve_soulx_precision("cuda", "bf16", is_cuda_available=True, sm_major=7) == ("fp32", False)
    assert resolve_soulx_precision("cuda", "bf16", is_cuda_available=True, sm_major=8) == ("bf16", False)
    assert resolve_soulx_precision("cuda", "fp16", is_cuda_available=True, sm_major=8) == ("fp16", True)
    assert resolve_soulx_precision("cpu", "fp16", is_cuda_available=True, sm_major=8) == ("fp32", False)

    called: list[str] = []

    class _FakeSub:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def float(self) -> None:
            called.append(self.tag)

    _protect_vocoder_fp32(SimpleNamespace(vocoder=_FakeSub("vocoder"), hifigan=_FakeSub("hifigan")))
    assert called == ["vocoder", "hifigan"]

    monkeypatch.setenv("BDF_STUDIO_SOULX_WORKER_BACKEND", "mock")
    monkeypatch.setenv("BDF_STUDIO_SOULX_PRECISION", "fp16")
    monkeypatch.setenv("BDF_STUDIO_SOULX_MOCK_SILENCE_ONCE", "1")
    meta_path = tmp_path / "target_meta.json"
    meta_path.write_text(json.dumps([{"time": [0, 800], "note_pitch": "60"}]), encoding="utf-8")
    repo = tmp_path / "SoulX-Singer"
    repo.mkdir()
    mgr = SoulXWorkerManager(repo, device="cpu", idle_timeout_s=30.0)
    try:
        res = mgr.request({
            "op": "render_score",
            "repo": str(repo),
            "model_path": "model.pt",
            "config_path": "cfg.yaml",
            "device": "cpu",
            "precision": "fp16",
            "target_metadata_path": str(meta_path),
            "save_dir": str(tmp_path / "sx_out"),
        })
        assert res["ok"] is True
        assert res["precision_fallback"] == "fp32"
        assert res["precision"] == "fp32"
        assert "load_ms" in res["stage_timings_ms"] and "infer_ms" in res["stage_timings_ms"]
        audio, _ = sf.read(res["output_path"])
        assert float(np.max(np.abs(audio))) > 0.05
    finally:
        mgr.unload()


def test_diffsinger_ort_options_presets_caches_and_surface_wiring(tmp_path: Path, monkeypatch):
    assert DIFFSINGER_QUALITY_PRESETS == {"draft": 8, "balanced": 12, "hq": 20}
    assert resolve_diffsinger_quality_steps("draft") == 8
    assert resolve_diffsinger_quality_steps("balanced") == 12
    assert resolve_diffsinger_quality_steps("hq") == 20
    assert resolve_diffsinger_quality_steps(None, None) == 20
    assert resolve_diffsinger_quality_steps("draft", 15) == 15
    with pytest.raises(ValueError, match="draft, balanced, or hq"):
        resolve_diffsinger_quality_steps("ultra")
    with pytest.raises(ValueError, match="between 1 and 200"):
        resolve_diffsinger_quality_steps(steps=0)

    vb_root = _build_local_ds_bank(tmp_path / "vbs" / "Batch3Singer")
    lib = DiffSingerLibrary(data_dir=tmp_path / "ds_data", voicebanks_dir=tmp_path / "vbs")
    lib.import_path(vb_root)
    engine = DiffSingerEngine(library=lib, force_cpu=False)

    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["TensorrtExecutionProvider", "CUDAExecutionProvider", "CPUExecutionProvider"])
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "auto")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_TRT", "0")
    assert engine._providers() == ("CUDAExecutionProvider", "CPUExecutionProvider")
    built = engine._build_provider_list(("CUDAExecutionProvider", "CPUExecutionProvider"))
    assert built[0][0] == "CUDAExecutionProvider"
    assert built[0][1]["cudnn_conv_algo_search"] == "HEURISTIC"
    assert built[0][1]["do_copy_in_default_stream"] == "1"
    assert built[1] == "CPUExecutionProvider"

    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_TRT", "1")
    built_trt = engine._build_provider_list(("CUDAExecutionProvider", "CPUExecutionProvider"))
    assert built_trt[0][0] == "TensorrtExecutionProvider"
    assert built_trt[1][0] == "CUDAExecutionProvider"
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_TRT", "0")

    calls: list[tuple[str, dict]] = []

    def fake_session_factory(path, sess_options=None, providers=None):
        name = Path(path).name
        for kind in ("linguistic", "dur", "pitch", "variance", "acoustic"):
            if kind in name:
                return _Batch3FakeDsSession(kind, calls)
        return _Batch3FakeDsSession("vocoder", calls)

    monkeypatch.setattr("onnxruntime.InferenceSession", fake_session_factory)
    cpu_engine = DiffSingerEngine(library=lib, force_cpu=True)

    proj = Project(bpm=120, ppq=480)
    track = Track(name="Lead", type=TrackType.VOCAL, language="zh", vocal_engine="diffsinger", diffsinger_steps=8)
    # Two phrases separated by 1.0s (>= 250ms rest threshold) at 120 BPM (960 ticks/s -> 480 + 960 = 1440 rest gap).
    track.add_note(Note(start_ticks=0, duration_ticks=480, pitch=60, lyric="你"))
    track.add_note(Note(start_ticks=1440, duration_ticks=480, pitch=62, lyric="好"))
    proj.add_track(track)

    res1 = cpu_engine.synthesize(proj, track, tmp_path / "phrase1.wav", target_sample_rate=44100)
    assert res1.stage_timings_ms["total_ms"] >= 0.0
    assert cpu_engine.status()["phrase_cache_hits"] == 0

    # Modify ONLY note 2 (pitch +2): phrase 1 stays identical and must hit _phrase_cache!
    track.notes[1].pitch = 64
    res2 = cpu_engine.synthesize(proj, track, tmp_path / "phrase2.wav", target_sample_rate=44100)
    assert res2.audio.size > 0
    assert cpu_engine.status()["phrase_cache_hits"] >= 1
    assert cpu_engine.status()["predictor_cache_hits"] >= 1

    # REST + editing + CLI + MCP wiring for diffsinger_quality
    store = ProjectStore(tmp_path / "store")
    p = store.create("QualityPresetTest")
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)
    created = client.post(
        f"/api/projects/{p.id}/tracks",
        json={"name": "VocalDraft", "type": "vocal", "language": "zh", "vocal_engine": "diffsinger", "diffsinger_quality": "draft"},
    )
    assert created.status_code == 200
    tid = created.json()["id"]
    assert created.json()["diffsinger_steps"] == 8

    patched = client.patch(f"/api/projects/{p.id}/tracks/{tid}", json={"diffsinger_quality": "balanced"})
    assert patched.status_code == 200
    assert patched.json()["diffsinger_steps"] == 12

    monkeypatch.setattr(cli_module, "services", lambda: (store, SimpleNamespace()))
    monkeypatch.setattr(cli_module, "save_and_notify", lambda st, pr: st.save(pr))
    monkeypatch.setattr(mcp_module, "store", store)
    monkeypatch.setattr(mcp_module, "save_and_notify", lambda pr: store.save(pr))
    mcp_res = json.loads(mcp_module.set_track_vocal_engine(p.id, tid, vocal_engine="diffsinger", diffsinger_quality="draft"))
    assert mcp_res["diffsinger_steps"] == 8
    cli_module.cmd_update_track(SimpleNamespace(project=p.id, track=tid, patch_json="{}", vocal_engine=None, diffsinger_voicebank_id=None, diffsinger_vocoder_id=None, diffsinger_language=None, diffsinger_quality="hq", diffsinger_steps=None, diffsinger_depth=None))
    assert store.get(p.id).track(tid).diffsinger_steps == 20


def test_vram_external_flash_auto_release_and_shutdown_endpoint(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram.lock"))
    vram = VRAMManager(budget_gb=12.0)
    avail = {"gb": 8.0}
    released_calls = []

    monkeypatch.setattr(vram, "available_gb", lambda: avail["gb"])

    def _hint():
        return (4.0, "ACE Music v1 Flash server") if avail["gb"] < 11.0 else (0.0, "")

    def _release():
        released_calls.append(True)
        avail["gb"] = 11.8

    vram.register_external_vram_hint("acemusic-flash", _hint, release_callback=_release)
    monkeypatch.setenv("BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM", "0")
    with pytest.raises(RuntimeError, match="ACE Music v1 Flash server"):
        with vram.acquire("ace-step-1.5", 10.5):
            pass
    assert released_calls == []

    monkeypatch.setenv("BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM", "1")
    with vram.acquire("ace-step-1.5", 10.5) as reservation:
        assert reservation.engine == "ace-step-1.5"
    assert released_calls == [True]

    monkeypatch.setattr(
        server_app.flash_client,
        "shutdown_service",
        lambda timeout_s=10.0: {"ok": True, "released": True, "was_running": True, "method": "/api/shutdown", "message": "stopped"},
    )
    monkeypatch.setattr(
        server_app.flash_client,
        "status",
        lambda force=False: {"available": False, "base_url": None, "readiness": "offline"},
    )
    client = TestClient(server_app.app)
    resp = client.post("/api/flash/shutdown")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["released"] is True


def test_qa_p1_09_enhance_sliver_pruning_and_safe_duration_ticks(tmp_path: Path):
    proj = Project(bpm=120, ppq=480)
    # 8.08s = 7756.8 ticks -> replacing [0, 7680] leaves a ~77-tick (80ms) tail sliver!
    wav = _write_tone(tmp_path / "src_8s.wav", 330.0, duration_s=8.08)
    track = proj.add_track(Track(name="Inst", type=TrackType.AUDIO))
    clip = AudioClip(name="Full", path=str(wav), start_ticks=0, duration_ticks=7757, offset_seconds=0.0)
    clip_none_dur = AudioClip(name="NoneDur", path=str(wav), start_ticks=0, duration_ticks=None, offset_seconds=0.0)
    track.clips = [clip]

    snap = snapshot_contributing_sources(proj, 0, 7680)
    apply_enhancement_replacement(proj, snap)
    assert track.clips == []

    # Same behavior when clip.duration_ticks starts as None (measured cleanly via sf.info).
    proj2 = Project(bpm=120, ppq=480)
    t2 = proj2.add_track(Track(name="Inst2", type=TrackType.AUDIO))
    t2.clips = [clip_none_dur]
    snap2 = {"range_start_ticks": 0, "range_end_ticks": 7680, "audio_clip_ids": [clip_none_dur.id], "midi_clip_ids": [], "vocal_notes": {}, "chord_clip_ids": [], "chord_looped_clip_ids": [], "video_audio": False, "frozen_track_ids": []}
    apply_enhancement_replacement(proj2, snap2)
    assert t2.clips == []

    # Partial replacement ([0, 3840] of 7757 ticks -> 49% replaced) preserves legitimate second half.
    proj3 = Project(bpm=120, ppq=480)
    t3 = proj3.add_track(Track(name="Inst3", type=TrackType.AUDIO))
    c3 = AudioClip(name="Half", path=str(wav), start_ticks=0, duration_ticks=7757, offset_seconds=0.0)
    t3.clips = [c3]
    snap3 = snapshot_contributing_sources(proj3, 0, 3840)
    apply_enhancement_replacement(proj3, snap3)
    assert len(t3.clips) == 1
    assert t3.clips[0].start_ticks == 3840 and t3.clips[0].duration_ticks == 3917

    assert _safe_audio_duration_ticks(proj, 0, wav, np.zeros(0, dtype=np.float32), 24000) == 7757
    assert _safe_audio_duration_ticks(proj, 0, tmp_path / "missing.wav", np.zeros(0, dtype=np.float32), 24000) == 1


def test_qa_p2_01_japanese_kanji_lyrics_to_moras():
    assert japanese_moras("桜") == ["sa", "ku", "ra"]
    assert japanese_moras("未来") == ["mi", "ra", "i"]
    assert japanese_moras("日々の花") == ["hi", "bi", "no", "ha", "na"]
    assert japanese_moras("咲く") == ["sa", "ku"]
    assert japanese_moras("来る") == ["ku", "ru"]
    assert japanese_moras("来") == ["ra", "i"]
    assert japanese_moras("愛") == ["a", "i"]
    assert japanese_moras("さくら") == ["sa", "ku", "ra"]
    assert japanese_moras("mirai") == ["mi", "ra", "i"]
    with pytest.raises(ValueError, match="unsupported"):
        japanese_moras("hello@world")


def test_qa_p2_05_and_p2_06_vocal_automation_put_and_patch_persistence(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    proj = store.create("AutomationPersistence")
    track = proj.add_track(Track(name="Lead", type=TrackType.VOCAL, language="zh", vocal_engine="diffsinger"))
    clip = VocalClip(name="V1", start_ticks=0, duration_ticks=7680)
    clip.automation.air = [EnvelopePoint(ticks=0, value=0.5, curve="linear")]
    track.vocal_clips = [clip]
    track.notes = [Note(start_ticks=0, duration_ticks=7680, pitch=60, lyric="风", clip_id=clip.id)]
    store.save(proj)

    # Full PUT carrying edited track.automation points while clip.automation stays unmodified
    body = store.get(proj.id).model_dump(mode="json")
    t_idx = next(idx for idx, item in enumerate(body["tracks"]) if item["id"] == track.id)
    body["tracks"][t_idx]["automation"]["air"] = [
        {"ticks": 0, "value": 0.25, "curve": "linear"},
        {"ticks": 1920, "value": 0.85, "curve": "linear"},
        {"ticks": 3840, "value": 0.45, "curve": "linear"},
        {"ticks": 7680, "value": 0.05, "curve": "linear"},
    ]
    body["tracks"][t_idx]["automation"]["tension"] = [
        {"ticks": 0, "value": 0.2, "curve": "linear"},
        {"ticks": 2400, "value": 0.7, "curve": "linear"},
        {"ticks": 4800, "value": 0.6, "curve": "linear"},
        {"ticks": 7680, "value": 0.9, "curve": "linear"},
    ]
    put_res = client.put(f"/api/projects/{proj.id}", json=body)
    assert put_res.status_code == 200

    reloaded = store.get(proj.id)
    effective_air = reloaded.track(track.id).active_vocal_automation().air
    effective_tension = reloaded.track(track.id).active_vocal_automation().tension
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in effective_air] == [
        (0, 0.25),
        (1920, 0.85),
        (3840, 0.45),
        (7680, 0.05),
    ]
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in effective_tension] == [
        (0, 0.2),
        (2400, 0.7),
        (4800, 0.6),
        (7680, 0.9),
    ]

    # P2-06: Track PATCH with automation cleanly replaces effective points (no stale leftover points)
    patch_res = client.patch(
        f"/api/projects/{proj.id}/tracks/{track.id}",
        json={
            "automation": {
                "air": [{"ticks": 0, "value": 0.1, "curve": "linear"}, {"ticks": 3840, "value": 0.9, "curve": "linear"}],
                "tension": [{"ticks": 480, "value": 0.35, "curve": "linear"}],
            }
        },
    )
    assert patch_res.status_code == 200
    reloaded2 = store.get(proj.id)
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in reloaded2.track(track.id).active_vocal_automation().air] == [
        (0, 0.1),
        (3840, 0.9),
    ]
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in reloaded2.track(track.id).active_vocal_automation().tension] == [
        (480, 0.35),
    ]


def test_qa_p2_07_stems_zip_includes_audible_chord_track_and_skips_muted(tmp_path: Path):
    proj = Project(bpm=120, ppq=480)
    proj.chord_track.clips = [
        ChordClip(
            start_ticks=0,
            duration_ticks=1920,
            chords=[ChordEvent(start_ticks=0, duration_ticks=1920, root=0, quality="major")],
        )
    ]
    wav = _write_tone(tmp_path / "lead.wav", 440.0, duration_s=1.0)
    track = proj.add_track(Track(name="Lead", type=TrackType.AUDIO))
    track.clips = [AudioClip(name="Clip", path=str(wav), start_ticks=0, duration_ticks=960)]

    out_with_chord = tmp_path / "stems_with_chord.zip"
    export_stems_zip(proj, out_with_chord, sample_rate=24000)
    with zipfile.ZipFile(out_with_chord) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("stems_manifest.json").decode("utf-8"))
    assert "00_Chord_Track.wav" in names
    chord_entry = next(item for item in manifest["tracks"] if item["track_id"] == "chord_track")
    assert chord_entry["type"] == "chord" and chord_entry["peak"] > 0.01
    assert "audible chord track stem" in manifest["processing"]

    proj.chord_track.mute = True
    out_muted_chord = tmp_path / "stems_muted_chord.zip"
    export_stems_zip(proj, out_muted_chord, sample_rate=24000)
    with zipfile.ZipFile(out_muted_chord) as zf:
        names_muted = set(zf.namelist())
    assert "00_Chord_Track.wav" not in names_muted


def test_qa_p1_01_unrelated_put_preserves_patched_vocal_clip_automation(tmp_path: Path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(server_app, "store", store)
    client = TestClient(server_app.app)

    proj = store.create("AutomationPreservation")
    zh_track = proj.add_track(Track(name="Lead ZH", type=TrackType.VOCAL, language="zh", vocal_engine="diffsinger"))
    clip = VocalClip(name="V1", start_ticks=0, duration_ticks=7680)
    zh_track.vocal_clips = [clip]
    zh_track.notes = [Note(start_ticks=0, duration_ticks=7680, pitch=60, lyric="风", clip_id=clip.id)]
    ja_track = proj.add_track(Track(name="Lead JA", type=TrackType.VOCAL, language="ja", vocal_engine="diffsinger"))
    ja_clip = VocalClip(name="J1", start_ticks=0, duration_ticks=3840)
    ja_track.vocal_clips = [ja_clip]
    ja_track.notes = [Note(start_ticks=0, duration_ticks=3840, pitch=62, lyric="桜", clip_id=ja_clip.id)]
    store.save(proj)

    air_pts = [
        {"ticks": 0, "value": 0.1, "curve": "linear"},
        {"ticks": 1920, "value": 0.55, "curve": "linear"},
        {"ticks": 3840, "value": 0.9, "curve": "linear"},
        {"ticks": 7680, "value": 0.2, "curve": "linear"},
    ]
    tension_pts = [
        {"ticks": 0, "value": 0.15, "curve": "linear"},
        {"ticks": 2560, "value": 0.45, "curve": "linear"},
        {"ticks": 5120, "value": 0.75, "curve": "linear"},
        {"ticks": 7680, "value": 0.95, "curve": "linear"},
    ]
    patch_res = client.patch(
        f"/api/projects/{proj.id}/tracks/{zh_track.id}",
        json={"automation": {"air": air_pts, "tension": tension_pts}},
    )
    assert patch_res.status_code == 200

    # 1. Unrelated full-project PUT (title rename) preserves all 4+4 effective points
    body = store.get(proj.id).model_dump(mode="json")
    body["title"] = "Renamed Project"
    put_rename = client.put(f"/api/projects/{proj.id}", json=body)
    assert put_rename.status_code == 200
    reloaded = store.get(proj.id)
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in reloaded.track(zh_track.id).active_vocal_automation().air] == [
        (0, 0.1), (1920, 0.55), (3840, 0.9), (7680, 0.2),
    ]
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in reloaded.track(zh_track.id).active_vocal_automation().tension] == [
        (0, 0.15), (2560, 0.45), (5120, 0.75), (7680, 0.95),
    ]

    # 2. Quality preset PUTs (steps 8 -> 12 -> 20) persist steps and preserve all 4+4 points
    for steps in (8, 12, 20):
        q_body = store.get(proj.id).model_dump(mode="json")
        t_idx = next(idx for idx, item in enumerate(q_body["tracks"]) if item["id"] == zh_track.id)
        q_body["tracks"][t_idx]["diffsinger_steps"] = steps
        q_res = client.put(f"/api/projects/{proj.id}", json=q_body)
        assert q_res.status_code == 200
        q_reloaded = store.get(proj.id)
        assert q_reloaded.track(zh_track.id).diffsinger_steps == steps
        assert len(q_reloaded.track(zh_track.id).active_vocal_automation().air) == 4
        assert len(q_reloaded.track(zh_track.id).active_vocal_automation().tension) == 4

    # 3. PUT editing ONLY track end-boundary (7680) or adding orphan point (9600) preserves clip interior points
    boundary_body = store.get(proj.id).model_dump(mode="json")
    t_idx = next(idx for idx, item in enumerate(boundary_body["tracks"]) if item["id"] == zh_track.id)
    boundary_body["tracks"][t_idx]["automation"]["air"] = [
        {"ticks": 7680, "value": 0.6, "curve": "linear"},
        {"ticks": 9600, "value": 0.7, "curve": "linear"},
    ]
    b_res = client.put(f"/api/projects/{proj.id}", json=boundary_body)
    assert b_res.status_code == 200
    b_reloaded = store.get(proj.id)
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in b_reloaded.track(zh_track.id).active_vocal_automation().air] == [
        (0, 0.1), (1920, 0.55), (3840, 0.9), (7680, 0.6), (9600, 0.7),
    ]

    # 4. Clip-editor moving end-boundary point (7680) into clip.automation and clearing track.automation preserves all points
    clip_move_body = store.get(proj.id).model_dump(mode="json")
    t_idx = next(idx for idx, item in enumerate(clip_move_body["tracks"]) if item["id"] == zh_track.id)
    clip_move_body["tracks"][t_idx]["automation"]["air"] = []
    clip_move_body["tracks"][t_idx]["vocal_clips"][0]["automation"]["air"] = [
        {"ticks": 0, "value": 0.1, "curve": "linear"},
        {"ticks": 1920, "value": 0.55, "curve": "linear"},
        {"ticks": 3840, "value": 0.9, "curve": "linear"},
        {"ticks": 7680, "value": 0.42, "curve": "linear"},
    ]
    cm_res = client.put(f"/api/projects/{proj.id}", json=clip_move_body)
    assert cm_res.status_code == 200
    cm_reloaded = store.get(proj.id)
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in cm_reloaded.track(zh_track.id).active_vocal_automation().air] == [
        (0, 0.1), (1920, 0.55), (3840, 0.9), (7680, 0.42),
    ]

    # 5. Intentional full track-level interior PUT replacement replaces clip interior points cleanly
    replace_body = store.get(proj.id).model_dump(mode="json")
    t_idx = next(idx for idx, item in enumerate(replace_body["tracks"]) if item["id"] == zh_track.id)
    replace_body["tracks"][t_idx]["automation"]["air"] = [
        {"ticks": 0, "value": 0.3, "curve": "linear"},
        {"ticks": 1920, "value": 0.4, "curve": "linear"},
        {"ticks": 3840, "value": 0.5, "curve": "linear"},
        {"ticks": 7680, "value": 0.8, "curve": "linear"},
    ]
    rep_res = client.put(f"/api/projects/{proj.id}", json=replace_body)
    assert rep_res.status_code == 200
    rep_reloaded = store.get(proj.id)
    assert [(p.ticks, pytest.approx(p.value, abs=1e-6)) for p in rep_reloaded.track(zh_track.id).active_vocal_automation().air] == [
        (0, 0.3), (1920, 0.4), (3840, 0.5), (7680, 0.8),
    ]
