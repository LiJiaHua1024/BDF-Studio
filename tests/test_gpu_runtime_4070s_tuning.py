from __future__ import annotations

import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import yaml

import bdf_studio.core.platform_utils as platform_utils
import bdf_studio.engines.acestep as acestep_mod
import bdf_studio.engines.diffsinger as ds_mod
import bdf_studio.engines.soulx_worker as sx_worker
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.engines.acestep import (
    ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB,
    ACESTEP_AMPERE_BF16_HYBRID_OFFLOAD_GB,
    ACESTEP_AMPERE_BF16_NO_OFFLOAD_GB,
    ACESTEP_AUTO_NO_OFFLOAD_FREE_GB,
    ACESTEP_CUDA_ESTIMATED_GB,
    ACEStepEngine,
    resolve_acestep_estimated_vram_gb,
    resolve_acestep_offload_mode,
)
from bdf_studio.engines.diffsinger import DiffSingerEngine, preload_ort_cuda_libraries
from bdf_studio.engines.soulx_worker import (
    _configure_soulx_mixed_precision,
    _enable_soulx_sdpa_attention,
    _maybe_compile_soulx_model,
    resolve_soulx_precision,
)
from bdf_studio.engines.vram import VRAMManager


def test_runtime_cache_dir_and_torch_compile_cache_windows_ascii_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("TORCHINDUCTOR_CACHE_DIR", raising=False)
    monkeypatch.delenv("TORCHINDUCTOR_FX_GRAPH_CACHE", raising=False)
    monkeypatch.delenv("TRITON_CACHE_DIR", raising=False)
    monkeypatch.delenv("BDF_STUDIO_TORCH_CACHE_DIR", raising=False)

    explicit = tmp_path / "custom_cache"
    monkeypatch.setenv("BDF_STUDIO_CACHE_DIR", str(explicit))
    resolved = platform_utils.runtime_cache_dir("ort_trt")
    assert resolved == explicit / "ort_trt"
    assert resolved.is_dir()

    # Simulate Windows with a non-ASCII user cache directory -> falls back to ASCII ProgramData path.
    cjk_cache = tmp_path / "用户缓存"
    ascii_program_data = tmp_path / "ProgramDataAscii"
    monkeypatch.setenv("BDF_STUDIO_CACHE_DIR", str(cjk_cache))
    monkeypatch.setattr(platform_utils, "is_windows", lambda: True)
    monkeypatch.setenv("ProgramData", str(ascii_program_data))
    if str(ascii_program_data).isascii():
        chosen = platform_utils.configure_torch_compile_cache("torchinductor")
        assert str(chosen).isascii()
        assert chosen == ascii_program_data / "bdf-studio" / "cache" / "torchinductor"
        assert chosen.is_dir()
        assert platform_utils.os.environ["TORCHINDUCTOR_CACHE_DIR"] == str(chosen)
        assert platform_utils.os.environ["TORCHINDUCTOR_FX_GRAPH_CACHE"] == "1"
        assert platform_utils.os.environ["TRITON_CACHE_DIR"] == str(chosen.parent / "triton")
    else:
        # Even if tmp_path itself contains non-ASCII characters on a developer machine,
        # configure_torch_compile_cache must never crash and always set TORCHINDUCTOR_CACHE_DIR.
        chosen = platform_utils.configure_torch_compile_cache("torchinductor")
        assert chosen.is_dir()
        assert platform_utils.os.environ["TORCHINDUCTOR_CACHE_DIR"] == str(chosen)


def _create_minimal_diffsinger_bank(root: Path, name: str = "SingerA") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "character.yaml").write_text(yaml.safe_dump({"name": name, "author": "CI"}, sort_keys=False), encoding="utf-8")
    (root / "phonemes.json").write_text(json.dumps({"SP": 0, "AP": 1, "zh/a": 2}), encoding="utf-8")
    (root / "acoustic.onnx").write_bytes(b"FAKE_ACOUSTIC")
    voc = root / "vocoder"
    voc.mkdir(exist_ok=True)
    (voc / "model.onnx").write_bytes(b"FAKE_VOC")
    (voc / "vocoder.yaml").write_text(
        yaml.safe_dump({"name": "VocA", "model": "model.onnx", "sample_rate": 44100, "hop_size": 512, "num_mel_bins": 64}),
        encoding="utf-8",
    )
    (root / "dsconfig.yaml").write_text(
        yaml.safe_dump({
            "acoustic": "acoustic.onnx",
            "vocoder": "vocoder",
            "phonemes": "phonemes.json",
            "sample_rate": 44100,
            "hop_size": 512,
            "num_mel_bins": 64,
        }),
        encoding="utf-8",
    )
    return root


def test_diffsinger_library_mtime_signature_cache_hits_and_invalidates(tmp_path: Path, monkeypatch):
    vb_dir = tmp_path / "vbs"
    voc_dir = tmp_path / "vocs"
    _create_minimal_diffsinger_bank(vb_dir / "bank1", name="SingerOne")
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=vb_dir, vocoders_dir=voc_dir)

    parse_calls = 0
    orig_parse = lib._parse_voicebank_config

    def _counting_parse(entry: Path):
        nonlocal parse_calls
        parse_calls += 1
        return orig_parse(entry)

    monkeypatch.setattr(lib, "_parse_voicebank_config", _counting_parse)
    first = lib.list_voicebanks()
    second = lib.list_voicebanks()
    assert len(first) == 1 and first[0].name == "SingerOne"
    assert len(second) == 1 and second[0].name == "SingerOne"
    assert parse_calls == 1

    # Editing character.yaml bumps mtime/size -> cache automatically invalidates.
    char_yaml = vb_dir / "bank1" / "character.yaml"
    time.sleep(0.02)
    char_yaml.write_text(yaml.safe_dump({"name": "SingerRenamed", "author": "CI-Updated"}, sort_keys=False), encoding="utf-8")
    third = lib.list_voicebanks()
    assert len(third) == 1 and third[0].name == "SingerRenamed"
    assert parse_calls == 2


def test_diffsinger_fp16_failure_stays_on_gpu_and_directml_falls_back_per_model(tmp_path: Path, monkeypatch):
    vb_dir = tmp_path / "vbs"
    _create_minimal_diffsinger_bank(vb_dir / "bank1", name="SingerGPU")
    lib = DiffSingerLibrary(data_dir=tmp_path / "data", voicebanks_dir=vb_dir)
    engine = DiffSingerEngine(library=lib, force_cpu=False)

    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "cuda")
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PRECISION", "fp16")
    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])

    fp16_path = tmp_path / "acoustic_fp16.onnx"
    fp16_path.write_bytes(b"FAKE_FP16")
    fp32_path = vb_dir / "bank1" / "acoustic.onnx"

    monkeypatch.setattr(engine, "_maybe_fp16_model_path", lambda resolved, primary, precision: (fp16_path, "fp16"))

    created_calls: list[tuple[Path, list]] = []

    class _FakeCudaSession:
        def __init__(self, path: Path, providers: list) -> None:
            self.path = path
            self._providers = [p[0] if isinstance(p, tuple) else p for p in providers]

        def get_providers(self):
            return self._providers

        def run(self, _out, feeds):
            return [feeds["x"] * 2.0]

    def _fake_session(path, sess_options=None, providers=None):
        p = Path(path)
        created_calls.append((p, list(providers or [])))
        if p == fp16_path:
            raise RuntimeError("Type Error: Cast output type mismatch in fp16 model")
        return _FakeCudaSession(p, list(providers or []))

    monkeypatch.setattr(ds_mod.ort, "InferenceSession", _fake_session)
    sess = engine._get_session(fp32_path)
    # Must retry FP32 on CUDAExecutionProvider instead of blacklisting CUDA to CPU!
    assert sess.get_providers()[0] == "CUDAExecutionProvider"
    assert engine._last_precision_fallback == "fp32"
    assert engine._providers()[0] == "CUDAExecutionProvider"
    assert created_calls[0][0] == fp16_path
    assert created_calls[1][0] == fp32_path.resolve()

    # Now test DirectML per-model runtime execution fallback (including localized UnicodeDecodeError).
    engine_dml = DiffSingerEngine(library=lib, force_cpu=False)
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PROVIDER", "directml")
    monkeypatch.setenv("BDF_STUDIO_DIFFSINGER_PRECISION", "auto")
    monkeypatch.setattr(ds_mod.ort, "get_available_providers", lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])

    class _FailingDmlSession:
        def get_providers(self):
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

        def run(self, _out, _feeds):
            raise UnicodeDecodeError("utf-8", b"\xb2\xce", 0, 1, "localized DirectML error 0x80070057")

    class _CpuOkSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def run(self, _out, feeds):
            return [feeds["x"] + 1.0]

    def _fake_dml_factory(path, sess_options=None, providers=None):
        first_p = providers[0][0] if isinstance(providers[0], tuple) else providers[0]
        if first_p == "DmlExecutionProvider":
            return _FailingDmlSession()
        return _CpuOkSession()

    monkeypatch.setattr(ds_mod.ort, "InferenceSession", _fake_dml_factory)
    dml_sess = engine_dml._get_session(fp32_path)
    out = engine_dml._run_ort_session(dml_sess, {"x": np.array([3.0], dtype=np.float32)}, model_path=fp32_path)
    assert float(out[0][0]) == pytest.approx(4.0)
    assert str(fp32_path.resolve()) in engine_dml._cpu_fallback_models
    # Other models on DirectML remain unaffected (DmlExecutionProvider is NOT globally blacklisted).
    assert engine_dml._providers()[0] == "DmlExecutionProvider"


def test_preload_ort_cuda_libraries_is_safe_on_non_windows(monkeypatch):
    monkeypatch.setattr(ds_mod, "is_windows", lambda: False)
    assert preload_ort_cuda_libraries(force=True) == []


def test_soulx_sdpa_native_bf16_whisper_fp32_and_compile_target(monkeypatch):
    assert resolve_soulx_precision("cuda", "auto", is_cuda_available=True, sm_major=8) == ("bf16", False)
    assert resolve_soulx_precision("cuda", "auto", is_cuda_available=True, sm_major=9) == ("bf16", False)
    assert resolve_soulx_precision("cuda", "auto", is_cuda_available=True, sm_major=7) == ("fp32", False)
    assert resolve_soulx_precision("cpu", "auto", is_cuda_available=False, sm_major=None) == ("fp32", False)

    # SDPA activation guard switches eager DiffLlama layers to non-causal sdpa.
    shared_cfg = SimpleNamespace(_attn_implementation="eager")
    layer0 = SimpleNamespace(self_attn=SimpleNamespace(config=shared_cfg, is_causal=True))
    layer1 = SimpleNamespace(self_attn=SimpleNamespace(config=shared_cfg, is_causal=True))
    diff_est = SimpleNamespace(config=shared_cfg, layers=[layer0, layer1])
    fake_model = SimpleNamespace(cfm_decoder=SimpleNamespace(model=SimpleNamespace(diff_estimator=diff_est)))
    assert _enable_soulx_sdpa_attention(fake_model) is True
    assert shared_cfg._attn_implementation == "sdpa"
    assert layer0.self_attn.is_causal is False and layer1.self_attn.is_causal is False

    # Native BF16 casts diffusion/encoders to bfloat16 while isolating mel, vocoder, and whisper_encoder in FP32.
    torch = pytest.importorskip("torch")

    class _LinearHolder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.lin = torch.nn.Linear(4, 4)

        def forward(self, x):
            return self.lin(x)

        def encode(self, x, sr=16000):
            self.last_encode_input_dtype = x.dtype
            return self.lin(x)

    class _DummySoulX(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.note_pitch_encoder = _LinearHolder()
            self.cfm_decoder = _LinearHolder()
            self.mel = _LinearHolder()
            self.vocoder = _LinearHolder()
            self.whisper_encoder = _LinearHolder()

    model = _DummySoulX()
    _configure_soulx_mixed_precision(model, "bf16")
    assert next(model.note_pitch_encoder.parameters()).dtype == torch.bfloat16
    assert next(model.cfm_decoder.parameters()).dtype == torch.bfloat16
    assert next(model.mel.parameters()).dtype == torch.float32
    assert next(model.vocoder.parameters()).dtype == torch.float32
    assert next(model.whisper_encoder.parameters()).dtype == torch.float32
    # Calling wrapped FP32 modules with BF16 tensor casts inputs to FP32 without error;
    # whisper_encoder casts its embedding output back to BF16 for downstream diffusion layers.
    y_voc = model.vocoder(torch.ones((1, 4), dtype=torch.bfloat16))
    y_wh = model.whisper_encoder.encode(torch.ones((1, 4), dtype=torch.bfloat16), 16000)
    assert y_voc.dtype == torch.float32
    assert model.whisper_encoder.last_encode_input_dtype == torch.float32
    assert y_wh.dtype == torch.bfloat16

    # _maybe_compile_soulx_model targets diff_estimator (not the top-level wrapper) when enabled.
    compiled_targets: list[tuple[object, dict]] = []
    monkeypatch.setenv("BDF_STUDIO_SOULX_COMPILE", "1")
    monkeypatch.setattr(sx_worker, "configure_torch_compile_cache", lambda _sub="torchinductor": Path("."))
    monkeypatch.setattr(
        torch,
        "compile",
        lambda target, **kwargs: (compiled_targets.append((target, kwargs)), target)[1],
    )
    _maybe_compile_soulx_model(fake_model)
    assert len(compiled_targets) == 1
    assert compiled_targets[0][0] is diff_est
    assert compiled_targets[0][1].get("dynamic") is True


def test_acestep_adaptive_offload_vram_gate_and_preferred_flash_release(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_PRECISION", raising=False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_OFFLOAD", raising=False)

    # Pre-Ampere (SM 7.5), CPU, and explicit FP32 preserve full 10.5 GB gate + full offload.
    assert resolve_acestep_estimated_vram_gb("auto", is_cuda_available=True, sm_major=7) == (ACESTEP_CUDA_ESTIMATED_GB, None)
    assert resolve_acestep_estimated_vram_gb("cpu", is_cuda_available=False, sm_major=None) == (ACESTEP_CUDA_ESTIMATED_GB, None)
    assert resolve_acestep_estimated_vram_gb("cuda", precision="fp32", is_cuda_available=True, sm_major=8) == (ACESTEP_CUDA_ESTIMATED_GB, None)
    assert resolve_acestep_offload_mode("cuda", available_gb=11.0, is_cuda_available=True, sm_major=7) == ("full", True, True)
    assert resolve_acestep_offload_mode("cuda", available_gb=11.0, precision="fp32", is_cuda_available=True, sm_major=8) == ("full", True, True)

    # Ampere+ (SM >= 8.0) BF16/auto adapts cleanly to available VRAM & requests preferred headroom.
    assert resolve_acestep_estimated_vram_gb("auto", is_cuda_available=True, sm_major=8) == (
        ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB,
        ACESTEP_AUTO_NO_OFFLOAD_FREE_GB,
    )
    assert resolve_acestep_estimated_vram_gb("cuda", raw_offload="none", is_cuda_available=True, sm_major=8) == (
        ACESTEP_AMPERE_BF16_NO_OFFLOAD_GB,
        None,
    )
    assert resolve_acestep_estimated_vram_gb("cuda", raw_offload="hybrid", is_cuda_available=True, sm_major=8) == (
        ACESTEP_AMPERE_BF16_HYBRID_OFFLOAD_GB,
        None,
    )
    assert resolve_acestep_offload_mode("auto", available_gb=10.5, is_cuda_available=True, sm_major=8) == ("none", False, False)
    assert resolve_acestep_offload_mode("auto", available_gb=7.8, is_cuda_available=True, sm_major=8) == ("hybrid", True, False)
    assert resolve_acestep_offload_mode("auto", available_gb=6.2, is_cuda_available=True, sm_major=8) == ("full", True, True)
    # Sticky mode prevents warm worker cache thrashing on consecutive renders.
    assert resolve_acestep_offload_mode("auto", available_gb=2.5, is_cuda_available=True, sm_major=8, sticky_mode="none") == ("none", False, False)
    # Explicit env override wins.
    monkeypatch.setenv("BDF_STUDIO_ACESTEP_OFFLOAD", "hybrid")
    assert resolve_acestep_offload_mode("auto", available_gb=11.0, is_cuda_available=True, sm_major=8) == ("hybrid", True, False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_OFFLOAD", raising=False)

    # VRAMManager preferred_gb triggers Flash auto-release even when hard floor (5.8 GB) is already met!
    monkeypatch.setenv("BDF_STUDIO_VRAM_LOCK_PATH", str(tmp_path / "vram.lock"))
    vram = VRAMManager(budget_gb=12.0)
    avail = {"gb": 6.4}
    released: list[bool] = []
    monkeypatch.setattr(vram, "available_gb", lambda: avail["gb"])
    vram.register_external_vram_hint(
        "acemusic-flash",
        lambda: (4.4, "ACE Music v1 Flash server") if avail["gb"] < 9.0 else (0.0, ""),
        release_callback=lambda: (released.append(True), avail.__setitem__("gb", 10.8)),
    )
    monkeypatch.setenv("BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM", "1")
    with vram.acquire("ace-step-1.5", estimated_gb=5.8, preferred_gb=8.8):
        assert avail["gb"] == 10.8
    assert released == [True]

    # When auto-release is disabled and avail >= hard floor, Flash stays running and acquire succeeds.
    avail["gb"] = 6.4
    released.clear()
    monkeypatch.setenv("BDF_STUDIO_AUTO_RELEASE_FLASH_VRAM", "0")
    with vram.acquire("ace-step-1.5", estimated_gb=5.8, preferred_gb=8.8):
        assert avail["gb"] == 6.4
    assert released == []

    # Verify ACEStepEngine injects adaptive offload flags on SM >= 8.0 and reports offload_mode.
    repo = tmp_path / "ACE-Step-1.5"
    (repo / "acestep").mkdir(parents=True)
    (repo / "cli.py").write_text("# fake\n", encoding="utf-8")
    (repo / "acestep" / "inference.py").write_text("# fake\n", encoding="utf-8")
    fake_ada_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx=0: (8, 9))
    )
    monkeypatch.setitem(sys.modules, "torch", fake_ada_torch)
    captured_cfg: dict = {}

    class _AvailVRAM:
        def available_gb(self) -> float:
            return 10.6

        @contextmanager
        def acquire(self, _engine: str, estimated_gb: float, already_resident_gb: float = 0.0, preferred_gb: float | None = None):
            captured_cfg["_vram_call"] = (estimated_gb, already_resident_gb, preferred_gb)
            yield

    def _fake_runner(cmd, cancellation, **kwargs):
        cfg = json.loads(Path(cmd[cmd.index("--config") + 1]).read_text(encoding="utf-8"))
        captured_cfg.update(cfg)
        sf.write(Path(cfg["save_dir"]) / "out.wav", np.zeros((2000, 2), dtype=np.float32), 8000)
        return SimpleNamespace(returncode=0, stdout="ok")

    eng = ACEStepEngine(repo_path=repo, device="auto", vram=_AvailVRAM())
    monkeypatch.setattr(acestep_mod, "run_cancellable", _fake_runner)
    out_wav = eng._run_generation({"task_type": "text2music", "duration": 1.0}, tmp_path / "out.wav")
    assert out_wav.is_file()
    assert captured_cfg["offload_to_cpu"] is False
    assert captured_cfg["offload_dit_to_cpu"] is False
    assert captured_cfg["_vram_call"] == (ACESTEP_AMPERE_BF16_FULL_OFFLOAD_GB, 0.0, ACESTEP_AUTO_NO_OFFLOAD_FREE_GB)
