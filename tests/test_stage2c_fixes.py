"""Regression tests for Stage 2C real-engine bug fixes (BUG-1..BUG-4, FLSH-05/08/11, VRND-11, BUG-10)."""
from __future__ import annotations

import importlib.metadata
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import numpy as np
import pytest

from bdf_studio.core import runtime_diagnostics
from bdf_studio.core.diffsinger_library import DiffSingerLibrary
from bdf_studio.core.models import (
    EffectInstance,
    ExternalPluginSettings,
    Note,
    Project,
    Track,
    TrackType,
)
from bdf_studio.engines import (
    _acestep_runner,
    acestep_worker,
    diffsinger,
    plugins,
)
from bdf_studio.engines import (
    acemusic_flash as flash_mod,
)
from bdf_studio.engines.acestep import ACEStepEngine
from bdf_studio.engines.acestep_worker import AceStepWorkerManager
from bdf_studio.engines.base import EngineUnavailable
from bdf_studio.engines.diffsinger import DiffSingerEngine, resolve_diffsinger_quality_steps
from bdf_studio.engines.processes import CancellationToken, JobCancelled
from bdf_studio.engines.speech import PiperSpeechEngine


def _make_fake_acestep_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ACE-Step-1.5"
    (repo / "acestep").mkdir(parents=True)
    (repo / "cli.py").write_text("# stub\n", encoding="utf-8")
    (repo / "acestep" / "inference.py").write_text("# stub\n", encoding="utf-8")
    return repo


# --- BUG-2 / MGEN-04: ACE-Step huggingface-hub compat shim ---


def test_acestep_worker_spawn_injects_hf_compat_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_fake_acestep_repo(tmp_path)
    captured: dict[str, object] = {}

    class _FakeProc:
        stdin = None
        stdout = None
        stderr = None
        pid = 1234

        def poll(self):
            return 0

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env") or {}
        return _FakeProc()

    monkeypatch.setattr(acestep_worker.subprocess, "Popen", _fake_popen)
    mgr = AceStepWorkerManager(repo, device="cpu", idle_timeout_s=0.0)
    mgr._spawn_locked()
    pp = str(captured["env"]["PYTHONPATH"])
    assert "_hf_compat_site" in pp


def test_acestep_direct_runner_spawn_injects_hf_compat_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_fake_acestep_repo(tmp_path)
    captured: dict[str, object] = {}

    def _fake_run(cmd, cancel, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env") or {}
        return SimpleNamespace(returncode=1, stdout="forced stop")

    import bdf_studio.engines.acestep as acestep_mod

    monkeypatch.setattr(acestep_mod, "run_cancellable", _fake_run)
    fake_vram = SimpleNamespace(
        acquire=lambda *a, **kw: nullcontext(),
        available_gb=lambda: 16.0,
    )
    eng = ACEStepEngine(repo_path=repo, device="cpu", vram=fake_vram, warm_worker=False)  # type: ignore[arg-type]
    with pytest.raises(EngineUnavailable):
        eng.text_to_music(tmp_path / "out.wav", caption="test", duration=10.0, bpm=120.0)
    pp = str(captured["env"]["PYTHONPATH"])
    assert "_hf_compat_site" in pp


def test_acestep_worker_and_runner_call_hf_compat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(acestep_worker, "ensure_huggingface_hub_compat", lambda: calls.append("worker"))
    with pytest.raises(acestep_worker._ProtocolFallbackError):
        acestep_worker._ensure_real_handler({}, {})
    assert calls == ["worker"]

    import bdf_studio.engines.downloader as downloader_mod

    monkeypatch.setattr(downloader_mod, "ensure_huggingface_hub_compat", lambda: calls.append("runner"))
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("{}", encoding="utf-8")
    fake_acestep = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "acestep", fake_acestep)
    monkeypatch.setitem(sys.modules, "acestep.constants", SimpleNamespace(TASK_INSTRUCTIONS={}))
    monkeypatch.setitem(sys.modules, "acestep.handler", None)
    with pytest.raises(ImportError):
        _acestep_runner.main(["--config", str(cfg_path)])
    assert "runner" in calls


# --- BUG-4 / PLGH-02: Windows VST3 bundle scanning ---


def test_vst3_windows_bundle_expansion_prefers_x64_and_skips_other_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugins.sys, "platform", "win32")
    monkeypatch.setattr(plugins, "_windows_vst3_arch_order", lambda: ("x86_64-win", "x86-win"))

    # Standard bundle with both x86_64-win and x86-win
    hall = tmp_path / "Hall.vst3"
    hall_x64 = hall / "Contents" / "x86_64-win"
    hall_x86 = hall / "Contents" / "x86-win"
    hall_x64.mkdir(parents=True)
    hall_x86.mkdir(parents=True)
    expected_hall = hall_x64 / "Hall.vst3"
    expected_hall.write_bytes(b"mz")
    (hall_x86 / "Hall.vst3").write_bytes(b"mz")
    (hall_x64 / "ignored.dll").write_bytes(b"dll")
    (hall_x64 / "ignored.clap").write_bytes(b"clap")

    # x86-win fallback bundle
    legacy = tmp_path / "Legacy.vst3"
    legacy_x86 = legacy / "Contents" / "x86-win"
    legacy_x86.mkdir(parents=True)
    expected_legacy = legacy_x86 / "Legacy.vst3"
    expected_legacy.write_bytes(b"mz")

    # Flat single-file VST3
    flat = tmp_path / "Flat.vst3"
    flat.write_bytes(b"mz")

    # Unsupported top-level files
    (tmp_path / "Other.clap").write_bytes(b"x")
    (tmp_path / "Other.dll").write_bytes(b"x")

    found = list(plugins.iter_plugin_candidates(tmp_path))
    assert found == [expected_hall, expected_legacy, flat]

    # Direct root targeting a bundle dir also expands
    assert list(plugins.iter_plugin_candidates(hall)) == [expected_hall]


def test_vst3_bundle_expansion_blocks_path_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugins.sys, "platform", "win32")
    monkeypatch.setattr(plugins, "_windows_vst3_arch_order", lambda: ("x86_64-win",))

    bundle = tmp_path / "Escape.vst3"
    arch = bundle / "Contents" / "x86_64-win"
    arch.mkdir(parents=True)
    escaped = arch / "Evil.vst3"
    escaped.write_bytes(b"mz")
    outside = tmp_path / "outside.vst3"
    outside.write_bytes(b"mz")

    real_resolve = Path.resolve

    def _mock_resolve(self: Path, *args, **kwargs):
        if self == escaped:
            return outside
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _mock_resolve)
    # Escaping binary must NOT be yielded; falls back to outer bundle path (not outside.vst3)
    expanded = plugins._expand_vst3_bundle_candidates(bundle)
    assert outside not in expanded
    assert escaped not in expanded
    assert expanded == [bundle]


# --- BUG-1: onnxruntime CPU/GPU governance & diagnostics ---


def test_bootstrap_ort_gpu_requirement_matches_cuda_major() -> None:
    import scripts.bootstrap_models as bm

    assert bm._onnxruntime_gpu_requirement("12.8") == "onnxruntime-gpu>=1.20,<1.27"
    assert bm._onnxruntime_gpu_requirement(None) == "onnxruntime-gpu>=1.20,<1.27"
    assert bm._onnxruntime_gpu_requirement("13.0") == "onnxruntime-gpu>=1.27,<2"


def test_bootstrap_ensure_nvidia_ort_gpu_replaces_shadowed_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.bootstrap_models as bm

    monkeypatch.setattr(bm.sys, "platform", "win32")
    monkeypatch.setattr(bm, "find_nvidia_smi", lambda: r"C:\Windows\System32\nvidia-smi.exe")
    probes = iter([
        {"has_cpu_dist": True, "has_gpu_dist": True, "providers": ["CPUExecutionProvider"], "torch_cuda": "12.8"},
        {"has_cpu_dist": False, "has_gpu_dist": True, "providers": ["CUDAExecutionProvider", "CPUExecutionProvider"], "torch_cuda": "12.8"},
    ])
    monkeypatch.setattr(bm, "_probe_onnxruntime_status_subprocess", lambda: next(probes))
    ran: list[list[str]] = []
    monkeypatch.setattr(bm, "run", lambda cmd, **kw: ran.append(list(cmd)))
    monkeypatch.setattr(bm, "pip_install_packages", lambda pkgs, mirror="": ran.append(["pip_install", *pkgs]))

    changed = bm._ensure_nvidia_onnxruntime_gpu("")
    assert changed is True
    assert ran[0][-4:] == ["uninstall", "-y", "onnxruntime", "onnxruntime-gpu"]
    assert ran[1] == ["pip_install", "onnxruntime-gpu>=1.20,<1.27"]


def test_diffsinger_status_and_diagnostics_warn_on_cpu_ort_with_cuda_gpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(diffsinger, "query_cuda_visible_nvidia_gpu", lambda: {"name": "RTX 4070S", "total_gb": 12.0, "free_gb": 9.0})
    monkeypatch.setattr(diffsinger, "_detect_ort_package_conflict", lambda: (True, True))
    monkeypatch.setattr(diffsinger.ort, "get_available_providers", lambda: ["CPUExecutionProvider"])

    eng = DiffSingerEngine(library=DiffSingerLibrary(data_dir=tmp_path))
    st = eng.status()
    assert st["cuda_gpu_detected"] is True
    assert st["onnxruntime_package_conflict"] is True
    assert "shadowed CUDAExecutionProvider" in st["cpu_fallback_warning"]

    # Explicit CPU mode suppresses the fallback warning
    eng_cpu = DiffSingerEngine(library=DiffSingerLibrary(data_dir=tmp_path), force_cpu=True)
    assert eng_cpu.status()["cpu_fallback_warning"] == ""

    # Runtime diagnostics surfaces the same warning
    monkeypatch.setattr(
        runtime_diagnostics,
        "_inspect_ort_providers_lightweight",
        lambda: {
            "providers": ["CPUExecutionProvider"],
            "has_cpu_dist": True,
            "has_gpu_dist": True,
            "package_conflict": True,
            "gpu_ready": False,
        },
    )
    ds_diag = runtime_diagnostics._collect_diffsinger_status(tmp_path, cuda_capable=True)
    assert ds_diag["onnxruntime_package_conflict"] is True
    assert "CUDAExecutionProvider" in ds_diag["warning"]


# --- BUG-3 / SPCH-15: Piper Chinese missing deps message + HF compat ---


def test_piper_zh_missing_deps_actionable_error_and_hf_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import bdf_studio.engines.speech as speech_mod

    eng = PiperSpeechEngine(voices_root=tmp_path)
    monkeypatch.setattr(speech_mod, "_missing_piper_zh_dependencies", lambda: ["unicode_rbnf", "g2pw"])
    with pytest.raises(RuntimeError, match=r"\[speech-zh\].*--ensure-ort-gpu"):
        eng._load_voice("zh_CN-huayan-medium")

    compat_called: list[bool] = []
    monkeypatch.setattr(speech_mod, "_missing_piper_zh_dependencies", lambda: [])
    monkeypatch.setattr(speech_mod, "ensure_huggingface_hub_compat", lambda: compat_called.append(True))
    (tmp_path / "zh_CN-huayan-medium.onnx").write_bytes(b"stub")
    (tmp_path / "zh_CN-huayan-medium.onnx.json").write_text("{}", encoding="utf-8")
    fake_piper = SimpleNamespace(PiperVoice=SimpleNamespace(load=lambda *a, **kw: "loaded-voice"))
    monkeypatch.setitem(sys.modules, "piper_tts", fake_piper)
    assert eng._load_voice("zh_CN-huayan-medium") == "loaded-voice"
    assert compat_called == [True]


def test_runtime_diagnostics_reports_piper_zh_readiness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runtime_diagnostics,
        "_missing_python_modules",
        lambda mods: ["g2pw"] if "g2pw" in mods else [],
    )
    models = runtime_diagnostics._collect_models_status(tmp_path, tmp_path, cuda_capable=False)
    piper_entry = next(m for m in models if m["id"] == "piper_tts")
    assert "zh_ready" in piper_entry
    assert piper_entry["zh_ready"] is False
    assert piper_entry["zh_missing"] == ["g2pw"]


# --- FLSH-08, FLSH-11, FLSH-05 ---


def test_flash_cancel_raises_job_cancelled_and_windows_hint_has_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hint = flash_mod.windows_flash_start_hint()
    assert "$env:TEMP=" in hint
    assert "$env:TMP=" in hint
    assert "$env:ACEMUSIC_RUNTIME_DIR=" in hint

    client = flash_mod.AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(client, "control_session", lambda sid, action: stopped.append((sid, action)) or {})
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        client.wait_and_download("sess123", tmp_path / "out.wav", cancellation=token)
    assert stopped == [("sess123", "stop")]


def test_flash_download_error_sanitized_and_param_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = flash_mod.AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    monkeypatch.setattr(client, "discover", lambda force=False: "http://127.0.0.1:23765")

    html_body = b"<html><body>Internal Secret Traceback: C:\\Users\\foo\\secret.py</body></html>" * 10

    class _StreamClient:
        def __init__(self, status: int, body: bytes):
            self._status = status
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            return self

        @property
        def status_code(self):
            return self._status

        def read(self):
            return self._body

        @property
        def text(self):
            return self._body.decode("utf-8", errors="replace")

        def json(self):
            return json.loads(self.text)

    monkeypatch.setattr(flash_mod, "_http_client", lambda *a, **kw: _StreamClient(400, html_body))
    with pytest.raises(flash_mod.FlashRequestError) as exc_info:
        client.download_audio("sess123", tmp_path / "a.wav")
    assert "Traceback" not in str(exc_info.value)
    assert "audio download rejected (400)" == str(exc_info.value)

    monkeypatch.setattr(flash_mod, "_http_client", lambda *a, **kw: _StreamClient(404, b'{"error":"session expired"}'))
    with pytest.raises(flash_mod.FlashRequestError, match="session expired"):
        client.download_audio("sess123", tmp_path / "a.wav")

    monkeypatch.setattr(flash_mod, "_http_client", lambda *a, **kw: _StreamClient(502, html_body))
    with pytest.raises(flash_mod.FlashUnavailableError, match=r"audio download failed \(502\)"):
        client.download_audio("sess123", tmp_path / "a.wav")

    # Param bounds
    for kwargs in (
        {"duration": True},
        {"seed": True},
        {"seed": -2},
        {"seed": 1 << 63},
        {"bpm": True},
        {"bpm": 10.0},
        {"bpm": 500.0},
        {"keyscale": "C major\nEVIL"},
        {"keyscale": "K" * 65},
        {"timesignature": True},
        {"timesignature": 0},
        {"timesignature": 17},
    ):
        with pytest.raises(flash_mod.FlashRequestError):
            client.create_session(caption="pop", **kwargs)

    for kwargs in (
        {"seconds": True},
        {"seconds": 1.0, "seed": True},
        {"seconds": 1.0, "seed": -5},
        {"abc_prefix": "X:1\x00bad"},
        {"abc_prefix": "A" * 32769},
    ):
        with pytest.raises(flash_mod.FlashRequestError):
            client.retake_session("sess123", **kwargs)


def test_flash_shutdown_respects_timeout_above_six_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    client = flash_mod.AceMusicFlashClient(base_url="http://127.0.0.1:23765")
    monkeypatch.setattr(client, "discover", lambda force=False: "http://127.0.0.1:23765")
    fake_now = {"t": 0.0}
    monkeypatch.setattr(flash_mod.time, "monotonic", lambda: fake_now["t"])
    monkeypatch.setattr(flash_mod.time, "sleep", lambda dt: fake_now.__setitem__("t", fake_now["t"] + 1.0))

    class _OkClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None):
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(flash_mod, "_http_client", lambda *a, **kw: _OkClient())
    monkeypatch.setattr(
        client,
        "status",
        lambda force=False: {"available": fake_now["t"] < 8.0, "readiness": "ready" if fake_now["t"] < 8.0 else "cold"},
    )
    res = client.shutdown_service(timeout_s=10.0)
    assert res["ok"] is True
    assert res["released"] is True
    assert fake_now["t"] >= 8.0


# --- VRND-11: DiffSinger steps validation & non-finite guard ---


def test_diffsinger_steps_validation_rejects_bool_and_out_of_range(tmp_path: Path) -> None:
    for bad in (True, False, 0, -5, 201, 12.5, float("nan")):
        with pytest.raises(ValueError):
            resolve_diffsinger_quality_steps(steps=bad)  # type: ignore[arg-type]

    proj = Project(title="VRND-11", tempo_bpm=120.0)
    trk = Track(name="Vocal", type=TrackType.VOCAL, language="zh")
    trk.notes.append(Note(lyric="你", pitch=64, start_ticks=0, duration_ticks=480, language="zh"))
    proj.tracks.append(trk)

    eng = DiffSingerEngine(library=DiffSingerLibrary(data_dir=tmp_path))
    eng.library.select_voicebank = MagicMock(
        return_value=SimpleNamespace(
            name="fake",
            variance_capabilities={},
            mel_spec=SimpleNamespace(hop_size=512, sample_rate=44100),
        )
    )  # type: ignore[method-assign]
    eng.library.resolve_vocoder_for_voicebank = MagicMock(return_value=SimpleNamespace())  # type: ignore[method-assign]
    orig_load = diffsinger.load_voicebank_phoneme_resources
    try:
        diffsinger.load_voicebank_phoneme_resources = lambda _vb: SimpleNamespace()  # type: ignore[assignment]
        for bad in (True, False, 0, -1, 500, 10.5):
            with pytest.raises(ValueError):
                eng.synthesize(proj, trk, tmp_path / "out.wav", steps=bad)  # type: ignore[arg-type]
    finally:
        diffsinger.load_voicebank_phoneme_resources = orig_load


# --- BUG-10: VST3 metadata filtering, continuous heuristic, duplicate error prefix ---


def test_vst3_parameter_metadata_filters_host_params_and_fixes_continuous_discrete() -> None:
    def _param(name, ptype=float, discrete=True, valid_count=1001, boolean=False):
        return SimpleNamespace(
            python_name=name,
            name=name,
            min_value=0.0,
            max_value=100.0,
            step_size=0.1,
            approximate_step_size=None,
            type=ptype,
            units="%",
            is_discrete=discrete,
            is_boolean=boolean,
            valid_values=[float(i) for i in range(valid_count)] if ptype is float else [f"opt_{i}" for i in range(valid_count)],
            default_raw_value=0.5,
        )

    plugin_stub = SimpleNamespace(
        parameters={
            "buffer_size_frames": _param("buffer_size_frames"),
            "sample_rate_frames": _param("sample_rate_frames"),
            "decay_s": _param("decay_s", ptype=float, discrete=True, valid_count=1001),
            "mode": _param("mode", ptype=str, discrete=True, valid_count=200),
        },
        buffer_size_frames=512.0,
        sample_rate_frames=44100.0,
        decay_s=1.3,
        mode="opt_0",
    )
    meta, errs = plugins._parameter_metadata(plugin_stub)
    names = [m["name"] for m in meta]
    assert "buffer_size_frames" not in names
    assert "sample_rate_frames" not in names
    decay_meta = next(m for m in meta if m["name"] == "decay_s")
    assert decay_meta["discrete"] is False
    assert decay_meta["options"] == []
    mode_meta = next(m for m in meta if m["name"] == "mode")
    assert mode_meta["discrete"] is True
    assert mode_meta["options"] == []
    assert any(e.startswith("mode:") for e in errs)
    assert not any(e.startswith("decay_s:") for e in errs)


def test_vst3_isolated_errors_strip_duplicate_prefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert plugins._strip_plugin_host_error_prefix("PluginHostError: PluginHostError: bad") == "bad"
    assert plugins._strip_plugin_host_error_prefix("ValueError: keep me") == "ValueError: keep me"

    fake_vst = tmp_path / "Bad.vst3"
    fake_vst.write_bytes(b"corrupt")
    ext = ExternalPluginSettings(path=str(fake_vst), format="vst3", name="Bad", kind="effect")
    eff = EffectInstance(type="external_plugin", external_plugin=ext)

    def _fake_render_worker(cmd, timeout):
        res_path = Path(cmd[-1])
        res_path.write_text(
            json.dumps({"ok": False, "error": "PluginHostError: failed to load external plugin Bad: RuntimeError: nope"}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(plugins, "_run_inspection_worker", _fake_render_worker)
    with pytest.raises(plugins.PluginHostError) as exc_render:
        plugins._process_external_plugin_isolated(eff, np.zeros((16, 2), dtype=np.float32), 44100)
    assert not str(exc_render.value).startswith("PluginHostError:")

    def _fake_inspect_worker(cmd, timeout):
        out_path = Path(cmd[4])
        out_path.write_text(
            json.dumps({"ok": False, "error": "PluginHostError: failed to inspect"}),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(plugins, "_run_inspection_worker", _fake_inspect_worker)
    with pytest.raises(plugins.PluginHostError) as exc_inspect:
        plugins.inspect_plugins_isolated(fake_vst)
    assert not str(exc_inspect.value).startswith("PluginHostError:")


def test_no_unused_import_sanity() -> None:
    # Ensure importlib.metadata version check works cleanly in this test environment.
    assert importlib.metadata.version("bdf-studio")
