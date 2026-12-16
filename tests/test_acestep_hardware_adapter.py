import sys
from types import SimpleNamespace
from unittest.mock import patch

from bdf_studio.engines.acestep import uses_pre_ampere_cuda


def test_pre_ampere_cuda_detection_for_auto_and_cuda(monkeypatch):
    fake_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx=0: (7, 5))
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    assert uses_pre_ampere_cuda("auto")
    assert uses_pre_ampere_cuda("cuda")
    assert not uses_pre_ampere_cuda("cpu")


def test_ampere_cuda_is_not_pre_ampere(monkeypatch):
    fake_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx=0: (8, 0))
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    assert not uses_pre_ampere_cuda("auto")


def test_cuda_unavailable_is_not_pre_ampere(monkeypatch):
    fake_torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    assert not uses_pre_ampere_cuda("auto")


def test_write_toml_escapes_multiline_lyrics_and_quotes(tmp_path):
    import tomllib

    from bdf_studio.engines.acestep import write_toml

    target = tmp_path / "generation.toml"
    write_toml(target, {"lyrics": "[verse]\nla \"bright\" lyrics", "caption": "pop\\bright", "instrumental": False, "duration": 4.0})

    parsed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert parsed["lyrics"] == "[verse]\nla \"bright\" lyrics"
    assert parsed["caption"] == "pop\\bright"
    assert parsed["instrumental"] is False
    assert parsed["duration"] == 4.0


def test_text_to_music_generates_at_upstream_minimum_then_fits_requested_duration(tmp_path):
    from bdf_studio.engines.acestep import ACEStepEngine

    engine = ACEStepEngine(repo_path=tmp_path)
    output = tmp_path / "music.wav"
    with patch.object(engine, "_run_generation", return_value=output) as generation:
        assert engine.text_to_music(output, "bright pop", 4.0, 120.0, lyrics="[Instrumental]") == output

    config = generation.call_args.args[0]
    assert config["task_type"] == "text2music"
    assert config["duration"] == 10.0
    assert generation.call_args.kwargs["fit_duration"] == 4.0


def test_text_to_music_preserves_already_safe_duration(tmp_path):
    from bdf_studio.engines.acestep import ACEStepEngine

    engine = ACEStepEngine(repo_path=tmp_path)
    output = tmp_path / "music.wav"
    with patch.object(engine, "_run_generation", return_value=output) as generation:
        engine.text_to_music(output, "bright pop", 12.0, 120.0)

    assert generation.call_args.args[0]["duration"] == 12.0
    assert generation.call_args.kwargs["fit_duration"] == 12.0


def test_composite_repaint_output_preserves_surrounds_and_crossfades_boundaries(tmp_path):
    import numpy as np
    import soundfile as sf

    from bdf_studio.engines.acestep import composite_repaint_output

    sample_rate = 1000
    time = np.arange(sample_rate, dtype=np.float64) / sample_rate
    source = np.column_stack([np.sin(2 * np.pi * 8 * time) * 0.2] * 2)
    generated = source + 0.35
    source_path = tmp_path / "source.wav"
    generated_path = tmp_path / "generated.wav"
    sf.write(source_path, source, sample_rate)
    sf.write(generated_path, generated, sample_rate)

    composite_repaint_output(generated_path, source_path, 0.2, 0.6, fade_seconds=0.05)
    result, result_rate = sf.read(generated_path, always_2d=True)

    assert result_rate == sample_rate
    assert np.allclose(result[:200], source[:200], atol=1e-4)
    assert np.allclose(result[600:], source[600:], atol=1e-4)
    assert np.allclose(result[250:550], generated[250:550], atol=1e-4)
    boundary = result[180:220].mean(axis=1)
    hard_cut = np.concatenate([source[:200], generated[200:]])
    assert np.max(np.abs(np.diff(boundary))) < np.max(np.abs(np.diff(hard_cut[180:220].mean(axis=1))))


def test_composite_repaint_output_resamples_mismatched_source_sample_rate(tmp_path):
    import numpy as np
    import soundfile as sf

    from bdf_studio.core.audio import resample_audio
    from bdf_studio.engines.acestep import composite_repaint_output

    src_sr, gen_sr = 44100, 48000
    t_src = np.arange(src_sr, dtype=np.float64) / src_sr
    t_gen = np.arange(gen_sr, dtype=np.float64) / gen_sr
    source = np.column_stack([0.2 * np.sin(2 * np.pi * 220 * t_src)] * 2)
    generated = np.column_stack([0.4 * np.sin(2 * np.pi * 330 * t_gen)] * 2)
    source_path = tmp_path / "source_44k.wav"
    generated_path = tmp_path / "generated_48k.wav"
    sf.write(source_path, source, src_sr, subtype="PCM_24")
    sf.write(generated_path, generated, gen_sr, subtype="PCM_24")

    composite_repaint_output(generated_path, source_path, 0.25, 0.75, fade_seconds=0.05)
    result, result_rate = sf.read(generated_path, always_2d=True)
    expected_source = resample_audio(source, src_sr, gen_sr)

    assert result_rate == gen_sr
    assert result.shape == generated.shape
    assert np.allclose(result[:12000], expected_source[:12000], atol=1e-4)
    assert np.allclose(result[36000:], expected_source[36000:], atol=1e-4)
    assert np.allclose(result[16000:32000], generated[16000:32000], atol=1e-4)


def test_composite_repaint_output_rejects_large_duration_mismatch(tmp_path):
    import numpy as np
    import pytest
    import soundfile as sf

    from bdf_studio.engines.acestep import composite_repaint_output
    from bdf_studio.engines.base import EngineUnavailable

    sr = 48000
    source_path = tmp_path / "source.wav"
    generated_path = tmp_path / "generated.wav"
    sf.write(source_path, np.zeros((sr, 2), dtype=np.float32), sr)
    sf.write(generated_path, np.zeros((sr * 2, 2), dtype=np.float32), sr)

    with pytest.raises(EngineUnavailable, match="does not match"):
        composite_repaint_output(generated_path, source_path, 0.2, 0.8)


def test_safe_text2music_generation_duration_rejects_invalid_values():
    import pytest

    from bdf_studio.engines.acestep import safe_text2music_generation_duration

    assert safe_text2music_generation_duration(4.0) == 10.0
    assert safe_text2music_generation_duration(15.0) == 15.0
    for invalid in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="positive"):
            safe_text2music_generation_duration(invalid)


def test_default_inference_steps_match_upstream_model_type():
    from bdf_studio.engines.acestep import (
        default_dcw_enabled_for_task,
        default_guidance_scale_for_task,
        default_inference_steps_for_task,
    )

    assert default_inference_steps_for_task("extract") == 32
    assert default_inference_steps_for_task("lego") == 50
    assert default_inference_steps_for_task("complete") == 32
    assert default_inference_steps_for_task("text2music") == 8
    assert default_inference_steps_for_task("cover") == 8
    assert default_inference_steps_for_task("repaint") == 8

    for base_task in ("extract", "lego", "complete"):
        assert default_guidance_scale_for_task(base_task) == 7.0
        assert default_dcw_enabled_for_task(base_task) is False
    for turbo_task in ("text2music", "cover", "repaint"):
        assert default_guidance_scale_for_task(turbo_task) == 1.0
        assert default_dcw_enabled_for_task(turbo_task) is True


def test_acestep_runner_resolves_checkpoints_and_preserves_dropped_cli_params():
    from dataclasses import dataclass

    import pytest

    from bdf_studio.engines._acestep_runner import (
        build_generation_config,
        build_generation_params,
        resolve_model_config_path,
    )

    available = ["acestep-v15-turbo", "acestep-v15-base"]
    assert resolve_model_config_path("lego", available) == "acestep-v15-base"
    assert resolve_model_config_path("complete", available) == "acestep-v15-base"
    assert resolve_model_config_path("extract", available) == "acestep-v15-base"
    assert resolve_model_config_path("repaint", available) == "acestep-v15-turbo"
    assert resolve_model_config_path("cover", available) == "acestep-v15-turbo"
    assert resolve_model_config_path("text2music", available) == "acestep-v15-turbo"
    with pytest.raises(ValueError, match="requires a base model config"):
        resolve_model_config_path("lego", available, requested="acestep-v15-turbo")

    @dataclass
    class FakeParams:
        task_type: str = "text2music"
        instruction: str = "default"
        src_audio: str | None = None
        caption: str = ""
        lyrics: str = ""
        instrumental: bool = False
        inference_steps: int = 8
        guidance_scale: float = 7.0
        shift: float = 1.0
        dcw_enabled: bool | None = None
        repainting_start: float = 0.0
        repainting_end: float = -1
        chunk_mask_mode: str = "auto"
        repaint_mode: str = "balanced"
        repaint_strength: float = 0.5
        audio_cover_strength: float = 1.0
        cover_noise_strength: float = 0.0

    @dataclass
    class FakeConfig:
        batch_size: int = 1
        use_random_seed: bool = True
        audio_format: str = "flac"

    cfg = {
        "task_type": "repaint",
        "instruction": "",
        "src_audio": "/tmp/source.wav",
        "caption": "warm ballad",
        "lyrics": "la",
        "instrumental": False,
        "inference_steps": 50,
        "guidance_scale": 7.0,
        "shift": 1.0,
        "dcw_enabled": False,
        "repainting_start": 5.0,
        "repainting_end": 10.0,
        "chunk_mask_mode": "explicit",
        "repaint_mode": "balanced",
        "repaint_strength": 0.55,
        "audio_cover_strength": 0.65,
        "cover_noise_strength": 0.35,
        "lego_track": "strings",
        "audio_format": "wav",
    }
    params = build_generation_params(cfg, FakeParams, {"repaint": "Repaint instr"})
    gen_config = build_generation_config(cfg, FakeConfig)

    assert params.instruction == "Repaint instr"
    assert params.chunk_mask_mode == "explicit"
    assert params.repaint_mode == "balanced"
    assert params.repaint_strength == 0.55
    assert params.cover_noise_strength == 0.35
    assert params.dcw_enabled is False
    assert params.guidance_scale == 7.0
    assert params.inference_steps == 50
    assert params.shift == 1.0
    assert gen_config.audio_format == "wav"


def test_acestep_instrument_layer_uses_explicit_mask_and_base_model_defaults(tmp_path, monkeypatch):
    import json
    from contextlib import contextmanager
    from pathlib import Path
    from types import SimpleNamespace

    import numpy as np
    import soundfile as sf

    import bdf_studio.engines.acestep as acestep_module
    from bdf_studio.engines.acestep import ACEStepEngine

    (tmp_path / "acestep").mkdir()
    (tmp_path / "cli.py").write_text("# fake upstream cli\n", encoding="utf-8")
    (tmp_path / "acestep" / "inference.py").write_text("# fake upstream inference\n", encoding="utf-8")
    src = tmp_path / "src.wav"
    sf.write(src, np.zeros((24000, 2), dtype=np.float32), 48000)
    captured = {}

    class RecordingVRAM:
        @contextmanager
        def acquire(self, engine_name, estimated_gb):
            yield

    def fake_run_cancellable(cmd, cancellation, **kwargs):
        config = json.loads(Path(cmd[cmd.index("--config") + 1]).read_text(encoding="utf-8"))
        captured.update(config)
        save_dir = Path(config["save_dir"])
        sf.write(save_dir / "lego.wav", np.zeros((24000, 2), dtype=np.float32), 48000)
        return SimpleNamespace(returncode=0, stdout="ok")

    engine = ACEStepEngine(repo_path=tmp_path, vram=RecordingVRAM())
    monkeypatch.setattr(acestep_module, "run_cancellable", fake_run_cancellable)
    engine.instrument_layer(src, tmp_path / "layer.wav", "strings", "legato strings", 0.5, 120.0)

    assert captured["task_type"] == "lego"
    assert captured["chunk_mask_mode"] == "explicit"
    assert captured["repainting_start"] == 0.0
    assert captured["repainting_end"] == -1
    assert captured["dcw_enabled"] is False
    assert captured["guidance_scale"] == 7.0
    assert captured["inference_steps"] == 50
    assert captured["shift"] == 1.0


def test_default_shift_matches_upstream_model_type():
    from bdf_studio.engines.acestep import default_shift_for_task

    assert default_shift_for_task("extract") == 1.0
    assert default_shift_for_task("lego") == 1.0
    assert default_shift_for_task("complete") == 1.0
    assert default_shift_for_task("text2music") == 3.0
    assert default_shift_for_task("cover") == 3.0
    assert default_shift_for_task("repaint") == 3.0


def test_generation_reserves_physically_measured_t4_cuda_memory(tmp_path, monkeypatch):
    import json
    import os
    from contextlib import contextmanager
    from pathlib import Path
    from types import SimpleNamespace

    import numpy as np
    import soundfile as sf

    import bdf_studio.engines.acestep as acestep_module
    from bdf_studio.engines.acestep import ACESTEP_CUDA_ESTIMATED_GB, ACEStepEngine

    (tmp_path / "acestep").mkdir()
    (tmp_path / "cli.py").write_text("# fake upstream cli\n", encoding="utf-8")
    (tmp_path / "acestep" / "inference.py").write_text("# fake upstream inference\n", encoding="utf-8")
    engine = ACEStepEngine(repo_path=tmp_path)
    acquired = []
    captured_cmd = []
    captured_env = {}

    class RecordingVRAM:
        @contextmanager
        def acquire(self, engine_name, estimated_gb):
            acquired.append((engine_name, estimated_gb))
            yield

    def fake_run_cancellable(cmd, cancellation, **kwargs):
        captured_cmd[:] = cmd
        captured_env.update(kwargs.get("env") or {})
        config = json.loads(Path(cmd[cmd.index("--config") + 1]).read_text(encoding="utf-8"))
        save_dir = Path(config["save_dir"])
        sf.write(save_dir / "generated.wav", np.zeros((2000, 2), dtype=np.float32), 8000)
        return SimpleNamespace(returncode=0, stdout="ok")

    fake_t4_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True, get_device_capability=lambda _idx=0: (7, 5))
    )
    monkeypatch.setitem(sys.modules, "torch", fake_t4_torch)
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_PRECISION", raising=False)
    monkeypatch.delenv("BDF_STUDIO_ACESTEP_OFFLOAD", raising=False)
    engine.vram = RecordingVRAM()
    monkeypatch.setattr(acestep_module, "run_cancellable", fake_run_cancellable)
    output = engine._run_generation({"task_type": "text2music", "duration": 1.0}, tmp_path / "out.wav")

    assert output.exists()
    assert captured_cmd[:3] == [sys.executable, "-m", "bdf_studio.engines._acestep_runner"]
    pythonpath_entries = captured_env["PYTHONPATH"].split(os.pathsep)
    assert str(tmp_path) in pythonpath_entries
    assert str(Path(acestep_module.__file__).resolve().parents[2]) in pythonpath_entries
    assert acquired == [("ace-step-1.5", ACESTEP_CUDA_ESTIMATED_GB)]
    assert ACESTEP_CUDA_ESTIMATED_GB >= 10.0


def test_acestep_runner_pre_ampere_float32_resolution_and_handler_casting(monkeypatch):
    import os
    import sys
    from types import SimpleNamespace

    from bdf_studio.engines import _acestep_runner as runner

    class _FakeParam:
        def __init__(self, dtype: str):
            self.dtype = dtype

        def is_floating_point(self) -> bool:
            return True

    class _FakeModule:
        def __init__(self, dtype: str):
            self._param = _FakeParam(dtype)

        def parameters(self):
            return [self._param]

        def to(self, *, dtype: str):
            self._param.dtype = dtype
            return self

    class _FakeTensor:
        def __init__(self, dtype: str):
            self.dtype = dtype

        def to(self, *, dtype: str):
            return _FakeTensor(dtype)

    cap_box = {"cap": (7, 5)}
    fake_torch = SimpleNamespace(
        float32="torch.float32",
        float16="torch.float16",
        bfloat16="torch.bfloat16",
        cuda=SimpleNamespace(
            is_available=lambda: True,
            get_device_capability=lambda idx=0: cap_box["cap"],
        ),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    assert runner.resolve_runner_cuda_dtype("cuda") == "float32"
    assert os.environ.get("ACESTEP_DTYPE") == "float32"

    # Explicit override wins on any hardware.
    monkeypatch.setenv("ACESTEP_DTYPE", "float16")
    assert runner.resolve_runner_cuda_dtype("cuda") == "float16"

    # Ampere+ does not force float32 when ACESTEP_DTYPE is unset.
    monkeypatch.delenv("ACESTEP_DTYPE", raising=False)
    cap_box["cap"] = (8, 6)
    assert runner.resolve_runner_cuda_dtype("cuda") is None

    # enforce_handler_dtype overrides _get_vae_dtype (even before module load) and casts modules to fp32.
    pre_handler = SimpleNamespace(_get_vae_dtype=lambda device="cuda": fake_torch.float16)
    assert runner.enforce_handler_dtype(pre_handler, "float32", cast_modules=False) is True
    assert pre_handler._get_vae_dtype("cuda") == fake_torch.float32
    assert pre_handler._get_vae_dtype("cpu") == fake_torch.float32

    handler = SimpleNamespace(
        dtype=fake_torch.float16,
        _get_vae_dtype=lambda device="cuda": fake_torch.float16,
        model=_FakeModule(fake_torch.float16),
        vae=_FakeModule(fake_torch.float16),
        text_encoder=_FakeModule(fake_torch.float16),
        silence_latent=_FakeTensor(fake_torch.float16),
    )
    assert runner.enforce_handler_dtype(handler, "float32", cast_modules=True) is True
    assert handler.dtype == fake_torch.float32
    assert handler._get_vae_dtype("cuda") == fake_torch.float32
    assert next(iter(handler.model.parameters())).dtype == fake_torch.float32
    assert next(iter(handler.vae.parameters())).dtype == fake_torch.float32
    assert next(iter(handler.text_encoder.parameters())).dtype == fake_torch.float32
    assert handler.silence_latent.dtype == fake_torch.float32
